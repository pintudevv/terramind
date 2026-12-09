"""Behaviour tests for the streaming granule downloader.

The downloader is the only component that writes into ``data/raw``, so its
contract is narrow and deliberately pessimistic:

* a file must not appear under its final name until the byte count has been
  checked, so an interrupted transfer can never be mistaken for a small granule;
* a transfer that was cut short must resume instead of restarting, because one
  SMAP granule is ~145 MiB and ninety-two of them are 13 GiB;
* ``401``/``403``/``404`` must not be retried, because repeating them only
  wastes time and hammers NASA's servers;
* nothing may be overwritten unless the caller explicitly asked for it.

Every HTTP answer below is a hand-written fake. No network, no credentials.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest
import requests

from terramind.acquisition.download import (
    SIZE_TOLERANCE_BYTES,
    download_file,
    free_disk_space,
    sha256_file,
)
from terramind.acquisition.errors import (
    DownloadAuthError,
    DownloadError,
    DownloadTransientError,
)

BODY = b"0123456789" * 10  # 100 bytes, easy to slice for resume tests
DIGEST = hashlib.sha256(BODY).hexdigest()


class FakeResponse:
    """Only the pieces :func:`download_file` reads from a response."""

    def __init__(
        self,
        *,
        status_code: int = 200,
        chunks: tuple[bytes, ...] = (),
        headers: dict[str, str] | None = None,
        error_after: int | None = None,
    ) -> None:
        self.status_code = status_code
        self._chunks = chunks
        self._error_after = error_after
        # A real response always carries a dict; a test that wants to model an
        # absent Content-Length simply omits the key.
        self.headers = headers if headers is not None else {}
        self.closed = False

    def iter_content(self, chunk_size: int = 1024) -> Any:
        assert chunk_size > 0
        for index, chunk in enumerate(self._chunks):
            if self._error_after is not None and index == self._error_after:
                raise requests.ConnectionError("connection reset by peer")
            yield chunk
        if self._error_after is not None and self._error_after >= len(self._chunks):
            raise requests.ConnectionError("connection reset by peer")

    def close(self) -> None:
        self.closed = True


class FakeSession:
    """Hands out queued responses and records every request."""

    def __init__(self, *responses: FakeResponse) -> None:
        self._queue = list(responses)
        self._current: FakeResponse | None = None
        self.calls: list[dict[str, Any]] = []

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"url": url, **kwargs})
        if self._queue:
            self._current = self._queue.pop(0)
        assert self._current is not None, "FakeSession was given no responses"
        return self._current


class FakeClock:
    def __init__(self) -> None:
        self.sleeps: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)


def _ok(
    chunks: tuple[bytes, ...] | None = None, *, headers: dict[str, str] | None = None
) -> FakeResponse:
    payload = chunks if chunks is not None else (BODY,)
    length = sum(len(chunk) for chunk in payload)
    return FakeResponse(
        status_code=200,
        chunks=payload,
        headers=headers if headers is not None else {"Content-Length": str(length)},
    )


def _download(tmp_path: Path, *responses: FakeResponse, **kwargs: Any):
    clock = FakeClock()
    session = FakeSession(*responses)
    target = kwargs.pop("target", None) or (tmp_path / "granule.h5")
    result = download_file(
        "https://example.invalid/granule.h5",
        target,
        session,  # type: ignore[arg-type]
        sleep=clock.sleep,
        retry_delay=0.0,
        **kwargs,
    )
    return result, session, clock, target


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


def test_fresh_download_writes_the_file_and_returns_its_digest(tmp_path: Path) -> None:
    result, session, _, target = _download(tmp_path, _ok())

    assert target.read_bytes() == BODY
    assert result.path == target
    assert result.bytes_written == len(BODY)
    assert result.server_size == len(BODY)
    assert result.sha256 == DIGEST
    assert result.attempts == 1
    assert result.resumed is False
    assert result.skipped is False
    assert not (tmp_path / "granule.h5.part").exists(), "the .part file must be renamed away"
    assert session.calls[0]["stream"] is True
    assert "Range" not in session.calls[0]["headers"]


def test_download_creates_missing_parent_directories(tmp_path: Path) -> None:
    target = tmp_path / "2023" / "06" / "granule.h5"
    result, _, _, _ = _download(tmp_path, _ok(), target=target)
    assert result.path == target
    assert target.read_bytes() == BODY


def test_download_accepts_a_published_checksum(tmp_path: Path) -> None:
    result, _, _, _ = _download(tmp_path, _ok(), expected_sha256=DIGEST.upper())
    assert result.sha256 == DIGEST


def test_download_rejects_a_checksum_mismatch_and_removes_the_part(tmp_path: Path) -> None:
    with pytest.raises(DownloadError, match="SHA-256 mismatch"):
        _download(tmp_path, _ok(), expected_sha256="0" * 64)
    assert not (tmp_path / "granule.h5").exists()
    assert not (tmp_path / "granule.h5.part").exists()


# ---------------------------------------------------------------------------
# Exact size checks
# ---------------------------------------------------------------------------


def test_short_body_is_retried_against_the_server_length(tmp_path: Path) -> None:
    short = FakeResponse(
        status_code=200,
        chunks=(BODY[:40],),
        headers={"Content-Length": str(len(BODY))},
    )
    remainder = FakeResponse(
        status_code=206,
        chunks=(BODY[40:],),
        headers={
            "Content-Length": str(len(BODY) - 40),
            "Content-Range": f"bytes 40-{len(BODY) - 1}/{len(BODY)}",
        },
    )
    result, session, clock, target = _download(tmp_path, short, remainder)

    assert target.read_bytes() == BODY
    assert result.attempts == 2
    assert result.resumed is True
    assert session.calls[1]["headers"] == {"Range": "bytes=40-"}
    assert clock.sleeps == [0.0]


def test_exhausted_short_bodies_raise_but_keep_the_part(tmp_path: Path) -> None:
    short = FakeResponse(
        status_code=200,
        chunks=(BODY[:40],),
        headers={"Content-Length": str(len(BODY))},
    )
    with pytest.raises(DownloadTransientError, match="failed after 2 attempts"):
        _download(tmp_path, short, short, max_attempts=2)

    part = tmp_path / "granule.h5.part"
    assert part.exists()
    assert part.stat().st_size == 40
    assert not (tmp_path / "granule.h5").exists()


def test_catalogue_size_is_a_tolerance_bounded_fallback_without_content_length(
    tmp_path: Path,
) -> None:
    # CMR rounds to whole MiB, so the catalogue figure can never be exact.
    response = _ok(headers={})
    result, _, _, _ = _download(
        tmp_path, response, expected_size=len(BODY) + SIZE_TOLERANCE_BYTES // 2
    )
    assert result.bytes_written == len(BODY)


def test_catalogue_size_mismatch_beyond_one_mib_is_retried(tmp_path: Path) -> None:
    response = _ok(headers={})
    with pytest.raises(DownloadTransientError, match="more than one MiB away"):
        _download(
            tmp_path,
            response,
            response,
            expected_size=len(BODY) + 2 * SIZE_TOLERANCE_BYTES,
            max_attempts=2,
        )


# ---------------------------------------------------------------------------
# Resume behaviour
# ---------------------------------------------------------------------------


def test_resume_from_a_part_file_uses_a_range_request(tmp_path: Path) -> None:
    part = tmp_path / "granule.h5.part"
    part.write_bytes(BODY[:60])
    response = FakeResponse(
        status_code=206,
        chunks=(BODY[60:],),
        headers={
            "Content-Length": str(len(BODY) - 60),
            "Content-Range": f"bytes 60-{len(BODY) - 1}/{len(BODY)}",
        },
    )

    result, session, _, target = _download(tmp_path, response)

    assert target.read_bytes() == BODY
    assert result.resumed is True
    assert result.attempts == 1
    assert session.calls[0]["headers"] == {"Range": "bytes=60-"}
    assert not part.exists()


def test_a_server_that_ignores_range_restarts_from_zero(tmp_path: Path) -> None:
    part = tmp_path / "granule.h5.part"
    part.write_bytes(b"stale bytes from another object")
    response = _ok()

    result, _, _, target = _download(tmp_path, response)

    assert target.read_bytes() == BODY
    assert result.resumed is False
    assert result.attempts == 1


def test_416_discards_the_part_and_retries_the_whole_file(tmp_path: Path) -> None:
    part = tmp_path / "granule.h5.part"
    part.write_bytes(b"x" * 200)  # longer than the object
    unsatisfiable = FakeResponse(status_code=416, headers={})
    response = _ok()

    result, session, clock, target = _download(tmp_path, unsatisfiable, response)

    assert target.read_bytes() == BODY
    assert result.attempts == 2
    assert result.resumed is False
    assert session.calls[1]["headers"] == {}
    assert clock.sleeps == [0.0]


def test_a_206_with_the_wrong_content_range_is_an_error(tmp_path: Path) -> None:
    part = tmp_path / "granule.h5.part"
    part.write_bytes(BODY[:60])
    wrong = FakeResponse(
        status_code=206,
        chunks=(BODY[50:],),
        headers={"Content-Range": f"bytes 50-{len(BODY) - 1}/{len(BODY)}"},
    )

    with pytest.raises(DownloadTransientError, match="expected offset 60"):
        _download(tmp_path, wrong, max_attempts=1)


def test_a_directory_dropped_mid_transfer_resumes_on_the_next_attempt(tmp_path: Path) -> None:
    drop = FakeResponse(
        status_code=200,
        chunks=(BODY[:30], BODY[30:60]),
        headers={"Content-Length": str(len(BODY))},
        error_after=2,
    )
    resume = FakeResponse(
        status_code=206,
        chunks=(BODY[60:],),
        headers={
            "Content-Length": str(len(BODY) - 60),
            "Content-Range": f"bytes 60-{len(BODY) - 1}/{len(BODY)}",
        },
    )

    result, session, clock, target = _download(tmp_path, drop, resume)

    assert target.read_bytes() == BODY
    assert result.resumed is True
    assert result.attempts == 2
    assert session.calls[1]["headers"] == {"Range": "bytes=60-"}
    assert clock.sleeps == [0.0]


# ---------------------------------------------------------------------------
# Retry classification
# ---------------------------------------------------------------------------


def test_server_errors_are_retried_then_succeed(tmp_path: Path) -> None:
    outage = FakeResponse(status_code=503, headers={})
    result, session, clock, target = _download(tmp_path, outage, _ok())

    assert target.read_bytes() == BODY
    assert result.attempts == 2
    assert clock.sleeps == [0.0]
    assert len(session.calls) == 2


def test_exhausted_server_errors_leave_the_part_for_the_next_run(tmp_path: Path) -> None:
    outage = FakeResponse(status_code=503, headers={})
    with pytest.raises(DownloadTransientError, match="HTTP 503"):
        _download(tmp_path, outage, max_attempts=1)
    assert not (tmp_path / "granule.h5").exists()


def test_unauthorised_is_not_retried(tmp_path: Path) -> None:
    for status in (401, 403):
        session = FakeSession(FakeResponse(status_code=status, headers={}))
        with pytest.raises(DownloadAuthError, match=f"HTTP {status}"):
            download_file(
                "https://example.invalid/granule.h5",
                tmp_path / f"{status}.h5",
                session,  # type: ignore[arg-type]
                sleep=FakeClock().sleep,
                retry_delay=0.0,
            )
        assert len(session.calls) == 1, "an auth failure must not be retried"


def test_missing_object_is_final(tmp_path: Path) -> None:
    session = FakeSession(FakeResponse(status_code=404, headers={}))
    with pytest.raises(DownloadError, match="HTTP 404"):
        download_file(
            "https://example.invalid/granule.h5",
            tmp_path / "granule.h5",
            session,  # type: ignore[arg-type]
            sleep=FakeClock().sleep,
            retry_delay=0.0,
        )
    assert len(session.calls) == 1


def test_unexpected_status_is_final(tmp_path: Path) -> None:
    session = FakeSession(FakeResponse(status_code=302, headers={}))
    with pytest.raises(DownloadError, match="unexpected HTTP 302"):
        download_file(
            "https://example.invalid/granule.h5",
            tmp_path / "granule.h5",
            session,  # type: ignore[arg-type]
            sleep=FakeClock().sleep,
            retry_delay=0.0,
        )


def test_an_empty_body_is_an_error(tmp_path: Path) -> None:
    empty = FakeResponse(status_code=200, chunks=(), headers={"Content-Length": "0"})
    with pytest.raises(DownloadTransientError, match="empty body"):
        _download(tmp_path, empty, max_attempts=1)


def test_a_write_failure_is_not_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import terramind.acquisition.download as module

    def fail_fsync(fd: int) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(module.os, "fsync", fail_fsync)

    with pytest.raises(DownloadError, match="could not write"):
        _download(tmp_path, _ok())


# ---------------------------------------------------------------------------
# Existing-file policy
# ---------------------------------------------------------------------------


def test_existing_file_is_refused_by_default(tmp_path: Path) -> None:
    target = tmp_path / "granule.h5"
    target.write_bytes(b"do not lose me")

    with pytest.raises(DownloadError, match="refusing to overwrite"):
        _download(tmp_path, _ok(), target=target)

    assert target.read_bytes() == b"do not lose me"


def test_skip_accepts_an_existing_file_after_a_size_check(tmp_path: Path) -> None:
    target = tmp_path / "granule.h5"
    target.write_bytes(BODY)

    result, session, _, _ = _download(
        tmp_path, target=target, existing="skip", expected_size=len(BODY)
    )

    assert result.skipped is True
    assert result.attempts == 0
    assert result.sha256 is None
    assert result.bytes_written == len(BODY)
    assert session.calls == [], "a skipped file must not be requested again"


def test_skip_refuses_an_existing_file_of_the_wrong_size(tmp_path: Path) -> None:
    target = tmp_path / "granule.h5"
    target.write_bytes(b"short")

    with pytest.raises(DownloadError, match="refusing to accept a partial file"):
        _download(tmp_path, target=target, existing="skip", expected_size=len(BODY))


def test_skip_refuses_an_empty_existing_file(tmp_path: Path) -> None:
    target = tmp_path / "granule.h5"
    target.touch()

    with pytest.raises(DownloadError, match="is empty"):
        _download(tmp_path, target=target, existing="skip")


def test_replace_overwrites_an_existing_file(tmp_path: Path) -> None:
    target = tmp_path / "granule.h5"
    target.write_bytes(b"old contents")

    result, _, _, _ = _download(tmp_path, _ok(), target=target, existing="replace")

    assert target.read_bytes() == BODY
    assert result.skipped is False
    assert result.sha256 == DIGEST


def test_an_invalid_existing_policy_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="existing must be"):
        download_file(
            "https://example.invalid/granule.h5",
            tmp_path / "granule.h5",
            FakeSession(),  # type: ignore[arg-type]
            existing="maybe",  # type: ignore[arg-type]
        )


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def test_sha256_file_matches_hashlib(tmp_path: Path) -> None:
    path = tmp_path / "sample.bin"
    path.write_bytes(BODY)
    assert sha256_file(path) == DIGEST


def test_free_disk_space_works_for_a_path_that_does_not_exist_yet(tmp_path: Path) -> None:
    assert free_disk_space(tmp_path / "not" / "created" / "yet") > 0
