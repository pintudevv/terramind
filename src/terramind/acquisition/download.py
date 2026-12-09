"""Stream a remote file to disk with resume, retries and exact-size checks.

Design rules, and the reason for each
-------------------------------------
*Bytes go to a ``.part`` file first.* A download that is interrupted must never
leave a truncated file under the final name, because later phases cannot tell
"short file" from "small granule". The rename is atomic and happens only after
the byte count has been verified.

*Resume, don't restart.* A dropped connection on a 145 MiB granule should cost
the bytes that were lost, not the whole transfer. If a ``.part`` file survives,
the next attempt asks for ``Range: bytes=<size>-`` and appends. A server that
answers ``200`` instead of ``206`` is telling us it ignored the range, so the
partial file is truncated and the transfer restarts from zero rather than
welding two different bodies together.

*Do not retry a permissions problem.* ``401`` and ``403`` raise
:class:`~terramind.acquisition.errors.DownloadAuthError` immediately; the loop
would only repeat the same failure. ``404`` is equally final.

*Never overwrite by accident.* The caller chooses ``error`` (default), ``skip``
or ``replace``. ``skip`` verifies the existing file's size before accepting it,
so a half-written file left by an older tool is not mistaken for a good one.

*The server's ``Content-Length`` outranks the catalogue's estimate.* CMR
reports size in whole MiB, so it can be off by up to a megabyte. It is used for
the pre-download budget and, when a response omits ``Content-Length``, as a
tolerance-bounded comparison; the byte count of an actual transfer is checked
exactly against the response itself.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

import requests

from terramind.acquisition.errors import (
    DownloadAuthError,
    DownloadError,
    DownloadTransientError,
)

#: Read size for streaming. One MiB keeps progress responsive without syscall noise.
DEFAULT_CHUNK_SIZE: Final[int] = 1024 * 1024

#: Per-request socket timeout, in seconds.
DEFAULT_TIMEOUT: Final[float] = 120.0

#: Total attempts per file, including the first.
DEFAULT_MAX_ATTEMPTS: Final[int] = 3

#: Base delay between attempts; the n-th retry waits ``retry_delay * n``.
DEFAULT_RETRY_DELAY: Final[float] = 5.0

#: CMR rounds granule size to whole MiB, so a catalogue figure can differ from
#: the real body by up to one MiB in either direction. Used only when a
#: response carries no ``Content-Length``; a server-provided length is compared
#: exactly.
SIZE_TOLERANCE_BYTES: Final[int] = 1024 * 1024

#: Status codes worth another attempt. 408 is a request timeout, 429 a soft rate
#: limit, and 5xx a server-side problem - all can succeed unchanged later.
_TRANSIENT_STATUS: Final[frozenset[int]] = frozenset({408, 425, 429, 500, 502, 503, 504})

ExistingPolicy = Literal["error", "skip", "replace"]


@dataclass(frozen=True, slots=True)
class DownloadResult:
    """What one transfer actually did, for the manifest."""

    path: Path
    bytes_written: int
    server_size: int | None
    resumed: bool
    attempts: int
    sha256: str | None
    skipped: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path.as_posix(),
            "bytes_written": self.bytes_written,
            "server_size": self.server_size,
            "resumed": self.resumed,
            "attempts": self.attempts,
            "sha256": self.sha256,
            "skipped": self.skipped,
        }


def free_disk_space(path: Path) -> int:
    """Free bytes on the volume that contains ``path``.

    ``path`` need not exist; the nearest existing parent is used so the check
    can run before the destination directory is created.
    """
    candidate = Path(path)
    while not candidate.exists():
        parent = candidate.parent
        if parent == candidate:
            break
        candidate = parent
    return shutil.disk_usage(candidate).free


def sha256_file(path: Path, *, chunk_size: int = DEFAULT_CHUNK_SIZE) -> str:
    """Hex SHA-256 of a file on disk."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def _content_range_start(value: str | None) -> int | None:
    """Starting byte offset from a ``Content-Range: bytes 100-999/1000`` header."""
    if not value or not value.startswith("bytes "):
        return None
    try:
        return int(value[6:].split("-", 1)[0])
    except (ValueError, IndexError):
        return None


def _content_length(response: requests.Response) -> int | None:
    raw = response.headers.get("Content-Length")
    if raw is None:
        return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def _discard(part: Path) -> None:
    """Remove a partial file that cannot be resumed."""
    # A leftover part is preferable to crashing while reporting another
    # failure; the next run will still validate it before use.
    with contextlib.suppress(OSError):
        part.unlink(missing_ok=True)


def download_file(
    url: str,
    destination: Path,
    session: requests.Session,
    *,
    expected_size: int | None = None,
    expected_sha256: str | None = None,
    existing: ExistingPolicy = "error",
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    retry_delay: float = DEFAULT_RETRY_DELAY,
    timeout: float = DEFAULT_TIMEOUT,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    sleep: Callable[[float], None] = time.sleep,
) -> DownloadResult:
    """Download ``url`` to ``destination``, atomically, with resume and retries.

    Parameters
    ----------
    expected_size:
        Byte count derived from the catalogue. Used when a response omits
        ``Content-Length`` (compared with a one-MiB tolerance) and to reject a
        part file that is longer than the object could be. Not treated as exact,
        because the catalogue rounds to whole MiB.
    expected_sha256:
        Optional published checksum. When the source does not publish one, pass
        ``None``; the SHA-256 of the received bytes is still recorded.
    existing:
        ``error`` refuses an existing destination, ``skip`` accepts it after a
        size check, ``replace`` overwrites it once the new file is complete.

    Raises
    ------
    DownloadAuthError
        HTTP 401/403. Never retried, never includes a credential.
    DownloadError
        A final failure: 404, an unusable response, a write error, a checksum
        mismatch, or an existing file that does not match ``expected_size``.
    DownloadTransientError
        Retries exhausted on a retryable failure. The ``.part`` file is kept so
        the next run resumes rather than restarts.
    """
    if existing not in ("error", "skip", "replace"):
        raise ValueError(f"existing must be 'error', 'skip' or 'replace', got {existing!r}")

    target = Path(destination)
    part = target.with_name(f"{target.name}.part")

    if existing != "replace" and target.exists():
        if existing == "error":
            raise DownloadError(
                f"refusing to overwrite existing file '{target}'; pass "
                "existing='skip' or existing='replace' to allow it"
            )
        actual = target.stat().st_size
        if actual == 0:
            raise DownloadError(f"existing file '{target}' is empty; delete it and retry")
        if expected_size is not None and actual != expected_size:
            raise DownloadError(
                f"existing file '{target}' is {actual} bytes but the catalogue "
                f"expects {expected_size}; refusing to accept a partial file"
            )
        return DownloadResult(
            path=target,
            bytes_written=actual,
            server_size=actual,
            resumed=False,
            attempts=0,
            sha256=None,
            skipped=True,
        )

    target.parent.mkdir(parents=True, exist_ok=True)

    resumed = False
    attempts = 0
    last_error = "no attempt was made"

    while attempts < max_attempts:
        attempts += 1
        offset = part.stat().st_size if part.exists() else 0
        if offset and expected_size is not None and offset > expected_size:
            # A longer part than the catalogue expects cannot be a prefix of the
            # server's body; it is debris, not progress.
            _discard(part)
            offset = 0
        headers = {"Range": f"bytes={offset}-"} if offset else {}

        try:
            response = session.get(url, headers=headers, stream=True, timeout=timeout)
        except requests.RequestException as exc:
            last_error = f"transport error: {exc.__class__.__name__}: {exc}"
            if attempts < max_attempts:
                sleep(retry_delay * attempts)
                continue
            raise DownloadTransientError(
                f"download of '{target.name}' failed after {attempts} attempts: {last_error}"
            ) from exc

        try:
            status = response.status_code

            if status in (401, 403):
                _discard(part)
                raise DownloadAuthError(
                    f"HTTP {status} for '{target.name}': the server rejected the "
                    "credentials or the data-access agreement"
                )
            if status == 404:
                _discard(part)
                raise DownloadError(f"HTTP 404 for '{target.name}': the object does not exist")
            if status == 416:
                # The range is not satisfiable, so the part does not line up with
                # the server's body. Drop it and request the whole file again.
                _discard(part)
                last_error = "HTTP 416: partial file discarded"
                if attempts < max_attempts:
                    sleep(retry_delay * attempts)
                    continue
                raise DownloadTransientError(
                    f"download of '{target.name}' failed after {attempts} attempts: {last_error}"
                )
            if status in _TRANSIENT_STATUS:
                last_error = f"HTTP {status}"
                if attempts < max_attempts:
                    sleep(retry_delay * attempts)
                    continue
                raise DownloadTransientError(
                    f"download of '{target.name}' failed after {attempts} attempts: {last_error}"
                )
            if status not in (200, 206):
                _discard(part)
                raise DownloadError(f"unexpected HTTP {status} for '{target.name}'")

            if status == 206:
                start = _content_range_start(response.headers.get("Content-Range"))
                if start is None or start != offset:
                    _discard(part)
                    raise DownloadTransientError(
                        f"server sent 206 for '{target.name}' with Content-Range "
                        f"{response.headers.get('Content-Range')!r}, expected offset {offset}"
                    )
                # Only a 206 that actually appended to a pre-existing part counts
                # as a resume. A plain retry from zero is not one.
                resumed = True
            elif offset:
                # 200 means the server ignored (or there was no) Range request.
                # Anything already in the part file is not a prefix of this body.
                _discard(part)
                offset = 0

            content_length = _content_length(response)

            written_this_attempt = 0
            written_now = offset
            try:
                with part.open("ab") as handle:
                    for chunk in response.iter_content(chunk_size=chunk_size):
                        if not chunk:
                            continue
                        handle.write(chunk)
                        written_this_attempt += len(chunk)
                        written_now += len(chunk)
                    handle.flush()
                    os.fsync(handle.fileno())
            except requests.RequestException as exc:
                # The connection died after the headers arrived. Keep whatever
                # reached the disk; the next attempt resumes from there.
                last_error = f"connection dropped mid-transfer: {exc.__class__.__name__}: {exc}"
                if attempts < max_attempts:
                    sleep(retry_delay * attempts)
                    continue
                raise DownloadTransientError(
                    f"download of '{target.name}' failed after {attempts} attempts: {last_error}"
                ) from exc
            except OSError as exc:
                # Disk full, a read-only volume, a vanished directory: retrying
                # the same write will fail the same way.
                raise DownloadError(
                    f"could not write '{part.name}': {exc.__class__.__name__}: {exc}"
                ) from exc

            if written_now == 0:
                _discard(part)
                raise DownloadTransientError(f"server returned an empty body for '{target.name}'")

            if content_length is not None:
                expected_total = offset + content_length
                if written_now != expected_total:
                    last_error = (
                        f"received {written_now} bytes but the server announced {expected_total}"
                    )
                    if attempts < max_attempts:
                        sleep(retry_delay * attempts)
                        continue
                    raise DownloadTransientError(
                        f"download of '{target.name}' failed after {attempts} attempts: "
                        f"{last_error}"
                    )
            elif written_this_attempt == 0:
                last_error = "server closed the connection before sending data"
                if attempts < max_attempts:
                    sleep(retry_delay * attempts)
                    continue
                raise DownloadTransientError(
                    f"download of '{target.name}' failed after {attempts} attempts: {last_error}"
                )
            elif expected_size is not None and (
                abs(written_now - expected_size) > SIZE_TOLERANCE_BYTES
            ):
                last_error = (
                    f"received {written_now} bytes, which is more than one MiB away from "
                    f"the catalogue's {expected_size}"
                )
                if attempts < max_attempts:
                    sleep(retry_delay * attempts)
                    continue
                raise DownloadTransientError(
                    f"download of '{target.name}' failed after {attempts} attempts: {last_error}"
                )
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()

        digest = sha256_file(part)
        if expected_sha256 is not None and digest.lower() != expected_sha256.strip().lower():
            _discard(part)
            raise DownloadError(
                f"SHA-256 mismatch for '{target.name}': expected {expected_sha256}, "
                f"received {digest}"
            )

        os.replace(part, target)
        size = target.stat().st_size
        return DownloadResult(
            path=target,
            bytes_written=size,
            server_size=written_now,
            resumed=resumed,
            attempts=attempts,
            sha256=digest,
        )

    raise DownloadTransientError(
        f"download of '{target.name}' failed after {attempts} attempts: {last_error}"
    )
