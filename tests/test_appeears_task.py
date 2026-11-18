"""Behaviour tests for the AppEEARS extraction client.

Offline, like the rest of the suite: every HTTP answer is a hand-written fake
whose shape was copied from the live AppEEARS API documentation on 2026-11-17
(``POST /api/login`` -> token, ``POST /api/task`` -> ``202`` + ``task_id``,
``GET /api/status`` -> ``303`` when finished, ``GET /api/bundle`` -> files with
``sha256`` and ``file_size``).

Two contracts are worth more than the happy path and get most of the space:

* a rejected submission must never be retried, because a retry creates a
  second extraction job on NASA's servers;
* a download must not appear at its destination until its byte count and
  SHA-256 match what the server published, because a truncated GeoTIFF looks
  like a normal file to everything downstream.

No test needs real credentials or a network connection.
"""

from __future__ import annotations

import hashlib
import itertools
import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import requests

from terramind.acquisition import appeears_task as at
from terramind.acquisition.errors import (
    AppEEARSDownloadError,
    AppEEARSError,
    AppEEARSLoginError,
    AppEEARSTaskError,
    AppEEARSTaskFailedError,
    AppEEARSTransientError,
)

# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeResponse:
    """The attributes this module reads from a ``requests.Response``."""

    def __init__(
        self,
        *,
        status_code: int = 200,
        payload: Any = None,
        chunks: tuple[bytes, ...] = (),
        headers: dict[str, str] | None = None,
        text: str = "",
    ) -> None:
        self.status_code = status_code
        self._payload = payload
        self._chunks = chunks
        self._text = text
        self.headers = headers if headers is not None else {}

    @property
    def text(self) -> str:
        if self._text:
            return self._text
        if self._payload is None:
            return ""
        return json.dumps(self._payload)

    def json(self) -> Any:
        if self._payload is None:
            # A real response with an empty or text-only body raises here.
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
        return self._payload

    def iter_content(self, chunk_size: int = 1024) -> Any:
        assert chunk_size > 0
        yield from self._chunks


class FakeSession:
    """Answers requests from a queue, repeating the last answer when drained.

    Repeating the last response keeps the polling tests short; tests that care
    about call counts assert on :attr:`calls` instead of relying on exhaustion.
    """

    def __init__(
        self,
        *responses: FakeResponse,
        error: Exception | None = None,
    ) -> None:
        self._queue = list(responses)
        self._current: FakeResponse | None = None
        self.error = error
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append((method, url, kwargs))
        if self.error is not None:
            raise self.error
        if self._queue:
            self._current = self._queue.pop(0)
        assert self._current is not None, "FakeSession was given no responses"
        return self._current


class FakeTimer:
    """Injected clock/sleep pair so a 3600 s wait runs in microseconds."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _token(token: str = "secret-token-value") -> at.AuthToken:
    return at.AuthToken(token=token, token_type="Bearer", expiration="2026-11-19T00:00:00Z")


def _request(**overrides: Any) -> at.AreaRequest:
    fields: dict[str, Any] = {
        "task_name": "terramind-modis-pilot",
        "product": "MOD13Q1.061",
        "layers": ("_250m_16_days_NDVI", "_250m_16_days_VI_Quality"),
        "start": date(2023, 6, 1),
        "end": date(2023, 6, 30),
        "bbox": (68.1, 20.1, 74.5, 24.7),
    }
    fields.update(overrides)
    return at.AreaRequest(**fields)


def _bundle_file(
    name: str,
    *,
    file_id: str = "file-1",
    size: int = 0,
    sha: str | None = None,
) -> at.BundleFile:
    return at.BundleFile(
        file_id=file_id,
        file_name=name,
        file_size=size,
        file_type="tif",
        sha256=sha,
    )


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------


def test_polygon_ring_is_closed_and_counterclockwise() -> None:
    ring = at.polygon_ring([68.1, 20.1, 74.5, 24.7])

    assert ring[0] == ring[-1], "the ring must be closed or AppEEARS rejects it"
    assert ring == [
        [68.1, 20.1],
        [74.5, 20.1],
        [74.5, 24.7],
        [68.1, 24.7],
        [68.1, 20.1],
    ]

    # Shoelace sum > 0 is the counterclockwise winding in a north-up map.
    signed_area = 0.0
    for (x1, y1), (x2, y2) in itertools.pairwise(ring):
        signed_area += x1 * y2 - x2 * y1
    assert signed_area > 0


def test_polygon_feature_collection_wraps_one_feature() -> None:
    geo = at.polygon_feature_collection([0.0, 0.0, 1.0, 1.0])

    assert geo["type"] == "FeatureCollection"
    assert len(geo["features"]) == 1
    feature = geo["features"][0]
    assert feature["type"] == "Feature"
    assert feature["geometry"]["type"] == "Polygon"
    assert feature["geometry"]["coordinates"] == [at.polygon_ring([0.0, 0.0, 1.0, 1.0])]


@pytest.mark.parametrize(
    ("bbox", "fragment"),
    [
        ((70.0, 20.0, 70.0, 25.0), "west"),
        ((74.0, 20.0, 68.0, 25.0), "west"),
        ((68.0, 25.0, 74.0, 25.0), "south"),
        ((68.0, 24.0, 74.0, 20.0), "south"),
        ((-181.0, 20.0, 74.0, 25.0), "longitude"),
        ((68.0, -91.0, 74.0, 25.0), "latitude"),
        ((68.0, 20.0, 74.0), "four numbers"),
    ],
)
def test_polygon_ring_rejects_a_nonsense_bbox(bbox: Any, fragment: str) -> None:
    with pytest.raises(ValueError, match=fragment):
        at.polygon_ring(bbox)


def test_appeears_date_is_month_first() -> None:
    # Deliberately different from ISO order: this is the only place the swap
    # is spelled out, so a regression here is one failing test, not a silently
    # wrong extraction window.
    assert at.appeears_date(date(2023, 6, 1)) == "06-01-2023"
    assert at.appeears_date(date(2023, 12, 31)) == "12-31-2023"


# ---------------------------------------------------------------------------
# Request payload
# ---------------------------------------------------------------------------


def test_to_payload_matches_the_documented_area_schema() -> None:
    payload = _request().to_payload()

    assert payload["task_type"] == "area"
    assert payload["task_name"] == "terramind-modis-pilot"
    params = payload["params"]
    assert params["dates"] == [{"startDate": "06-01-2023", "endDate": "06-30-2023"}]
    assert params["layers"] == [
        {"product": "MOD13Q1.061", "layer": "_250m_16_days_NDVI"},
        {"product": "MOD13Q1.061", "layer": "_250m_16_days_VI_Quality"},
    ]
    assert params["output"] == {
        "format": {"type": "geotiff", "filename_date": "calendar"},
        "projection": "native",
    }
    assert params["geo"]["type"] == "FeatureCollection"


def test_to_payload_omits_filename_date_for_netcdf4() -> None:
    payload = _request(output_format="netcdf4").to_payload()

    assert payload["params"]["output"]["format"] == {"type": "netcdf4"}


def test_layer_labels_strip_the_leading_underscore() -> None:
    assert _request().layer_labels == ("250m_16_days_NDVI", "250m_16_days_VI_Quality")


def test_area_request_trims_nothing_but_validates_task_name() -> None:
    with pytest.raises(ValueError, match="task_name must not be empty"):
        _request(task_name="   ")
    with pytest.raises(ValueError, match="at most 100 characters"):
        _request(task_name="x" * 101)


@pytest.mark.parametrize(
    ("overrides", "fragment"),
    [
        ({"product": " "}, "product must not be empty"),
        ({"layers": ()}, "at least one layer"),
        ({"layers": ("_a", " ")}, "layer names must not be empty"),
        ({"layers": ("_a", "_a")}, "duplicate layer"),
        ({"start": date(2023, 7, 1)}, "is after end"),
        ({"projection": "sinusoidal"}, "projection must be one of"),
        ({"output_format": "csv"}, "output_format must be one of"),
    ],
)
def test_area_request_rejects_invalid_fields(overrides: dict[str, Any], fragment: str) -> None:
    with pytest.raises(ValueError, match=fragment):
        _request(**overrides)


# ---------------------------------------------------------------------------
# Login
# ---------------------------------------------------------------------------


def test_login_returns_a_token_that_hides_itself_from_repr() -> None:
    session = FakeSession(
        FakeResponse(
            payload={
                "token_type": "Bearer",
                "token": "abc123",
                "expiration": "2026-11-19T10:00:00Z",
            }
        )
    )

    token = at.login("fake-user", "hunter2", session=session)

    assert token.token == "abc123"
    assert token.token_type == "Bearer"
    assert token.expiration == "2026-11-19T10:00:00Z"
    assert token.header == {"Authorization": "Bearer abc123"}
    assert "abc123" not in repr(token)

    method, url, kwargs = session.calls[0]
    assert (method, url) == ("POST", f"{at.APPEEARS_API}/login")
    assert kwargs["auth"] == ("fake-user", "hunter2")
    assert kwargs["timeout"] == at.DEFAULT_TIMEOUT


def test_login_defaults_token_type_when_the_server_omits_it() -> None:
    session = FakeSession(FakeResponse(payload={"token": "abc123"}))

    token = at.login("fake-user", "hunter2", session=session)

    assert token.token_type == "Bearer"
    assert token.expiration is None


@pytest.mark.parametrize("status", [401, 403])
def test_login_rejects_bad_credentials_without_echoing_the_password(status: int) -> None:
    session = FakeSession(FakeResponse(status_code=status))

    with pytest.raises(AppEEARSLoginError) as excinfo:
        at.login("fake-user", "hunter2", session=session)

    message = str(excinfo.value)
    assert str(status) in message
    assert "hunter2" not in message


def test_login_treats_5xx_as_transient_so_a_caller_may_retry() -> None:
    session = FakeSession(FakeResponse(status_code=503))

    with pytest.raises(AppEEARSTransientError):
        at.login("fake-user", "hunter2", session=session)


def test_login_500_is_transient_and_400_is_not() -> None:
    with pytest.raises(AppEEARSTransientError):
        at.login("u", "p", session=FakeSession(FakeResponse(status_code=500)))
    with pytest.raises(AppEEARSLoginError):
        at.login("u", "p", session=FakeSession(FakeResponse(status_code=400)))


def test_login_requires_both_credentials_before_any_network_call() -> None:
    session = FakeSession()

    with pytest.raises(AppEEARSLoginError):
        at.login("", "p", session=session)
    with pytest.raises(AppEEARSLoginError):
        at.login("u", "", session=session)
    assert session.calls == []


def test_login_rejects_a_response_without_a_token() -> None:
    with pytest.raises(AppEEARSLoginError, match="no token"):
        at.login("u", "p", session=FakeSession(FakeResponse(payload={"token_type": "Bearer"})))


def test_login_reports_a_non_json_or_non_object_body_as_an_api_error() -> None:
    with pytest.raises(AppEEARSError, match="not JSON"):
        at.login("u", "p", session=FakeSession(FakeResponse(status_code=200)))
    with pytest.raises(AppEEARSError, match="JSON object"):
        at.login("u", "p", session=FakeSession(FakeResponse(payload=["not", "an", "object"])))


def test_login_wraps_transport_failures_as_transient() -> None:
    session = FakeSession(error=requests.ConnectionError("temporary DNS failure"))

    with pytest.raises(AppEEARSTransientError, match="network error"):
        at.login("u", "p", session=session)


# ---------------------------------------------------------------------------
# Submission
# ---------------------------------------------------------------------------


def test_submit_task_posts_the_payload_once_and_reads_the_location_header() -> None:
    session = FakeSession(
        FakeResponse(
            status_code=202,
            payload={"task_id": "task-abc", "status": "pending"},
            headers={"Location": "/api/status/task-abc"},
        )
    )
    request = _request()

    submission = at.submit_task(request, _token(), session=session)

    assert submission.task_id == "task-abc"
    assert submission.status == "pending"
    assert submission.location == "/api/status/task-abc"
    assert len(session.calls) == 1

    method, url, kwargs = session.calls[0]
    assert (method, url) == ("POST", f"{at.APPEEARS_API}/task")
    assert kwargs["headers"] == {"Authorization": "Bearer secret-token-value"}
    assert kwargs["json"] == request.to_payload()


def test_submit_task_defaults_status_when_the_body_omits_it() -> None:
    session = FakeSession(FakeResponse(status_code=202, payload={"task_id": "t1"}))

    submission = at.submit_task(_request(), _token(), session=session)

    assert submission.status == "pending"
    assert submission.location is None


def test_submit_task_rejected_token_raises_a_login_error() -> None:
    with pytest.raises(AppEEARSLoginError):
        at.submit_task(_request(), _token(), session=FakeSession(FakeResponse(status_code=403)))


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_submit_task_server_failures_are_transient_but_not_retried_here(status: int) -> None:
    session = FakeSession(FakeResponse(status_code=status))

    with pytest.raises(AppEEARSTransientError):
        at.submit_task(_request(), _token(), session=session)

    assert len(session.calls) == 1, "a retry would create a second extraction job"


def test_submit_task_surfaces_the_server_message_for_a_rejected_request() -> None:
    session = FakeSession(
        FakeResponse(status_code=422, payload={"message": "Layer _250m_16_days_NDVI unknown"})
    )

    with pytest.raises(AppEEARSTaskError, match="Layer _250m_16_days_NDVI unknown"):
        at.submit_task(_request(), _token(), session=session)


def test_submit_task_also_reads_detail_from_the_error_body() -> None:
    session = FakeSession(FakeResponse(status_code=400, payload={"detail": "bad task_name"}))

    with pytest.raises(AppEEARSTaskError, match="bad task_name"):
        at.submit_task(_request(), _token(), session=session)


def test_submit_task_tolerates_an_error_body_that_is_not_json() -> None:
    session = FakeSession(FakeResponse(status_code=422))

    with pytest.raises(AppEEARSTaskError, match="HTTP 422"):
        at.submit_task(_request(), _token(), session=session)


def test_submit_task_without_a_task_id_is_an_error_not_a_silent_success() -> None:
    session = FakeSession(FakeResponse(status_code=202, payload={"status": "pending"}))

    with pytest.raises(AppEEARSTaskError, match="no task_id"):
        at.submit_task(_request(), _token(), session=session)


# ---------------------------------------------------------------------------
# Polling
# ---------------------------------------------------------------------------


def test_fetch_status_maps_303_to_done_and_does_not_follow_the_redirect() -> None:
    session = FakeSession(FakeResponse(status_code=303))

    assert at.fetch_status("t1", _token(), session=session) == "done"

    _, url, kwargs = session.calls[0]
    assert url == f"{at.APPEEARS_API}/status/t1"
    assert kwargs["allow_redirects"] is False


def test_fetch_status_lowercases_the_reported_state() -> None:
    session = FakeSession(FakeResponse(payload={"status": "Processing"}))

    assert at.fetch_status("t1", _token(), session=session) == "processing"


def test_fetch_status_5xx_is_transient_and_404_is_not() -> None:
    with pytest.raises(AppEEARSTransientError):
        at.fetch_status("t1", _token(), session=FakeSession(FakeResponse(status_code=502)))
    with pytest.raises(AppEEARSTaskError, match="does not know task"):
        at.fetch_status("t1", _token(), session=FakeSession(FakeResponse(status_code=404)))


def test_fetch_status_without_a_status_field_is_transient_so_polling_retries() -> None:
    """Seen live on 2026-11-17: a mid-run poll returned a body with no status.

    That answer says nothing about the task, so abandoning a real extraction
    over it would be wrong; the poller must treat it as retryable.
    """
    session = FakeSession(FakeResponse(payload={"task_id": "t1"}))

    with pytest.raises(AppEEARSTransientError, match="no usable 'status' field"):
        at.fetch_status("t1", _token(), session=session)


def test_fetch_status_with_a_non_json_body_is_also_transient() -> None:
    session = FakeSession(FakeResponse(status_code=200, text="<html>maintenance</html>"))

    with pytest.raises(AppEEARSTransientError, match="not JSON"):
        at.fetch_status("t1", _token(), session=session)


def test_wait_for_task_survives_an_unusable_status_body() -> None:
    session = FakeSession(
        FakeResponse(payload={"status": "processing"}),
        FakeResponse(payload={"task_id": "t1"}),  # garbled poll
        FakeResponse(status_code=303),
        FakeResponse(payload={"task_id": "t1", "status": "done", "summary": {"empty": False}}),
    )
    timer = FakeTimer()

    record = at.wait_for_task(
        "t1",
        _token(),
        session=session,
        sleep=timer.sleep,
        clock=timer.clock,
        interval=5.0,
    )

    assert record["status"] == "done"
    assert timer.sleeps == [5.0, 5.0]


def test_wait_for_task_polls_until_done_then_fetches_the_record() -> None:
    session = FakeSession(
        FakeResponse(payload={"status": "pending"}),
        FakeResponse(payload={"status": "processing"}),
        FakeResponse(status_code=303),
        FakeResponse(payload={"task_id": "t1", "status": "done", "summary": {"empty": False}}),
    )
    timer = FakeTimer()
    seen: list[str] = []

    record = at.wait_for_task(
        "t1",
        _token(),
        session=session,
        interval=30.0,
        sleep=timer.sleep,
        clock=timer.clock,
        on_poll=seen.append,
    )

    assert seen == ["pending", "processing", "done"]
    assert record["status"] == "done"
    assert timer.sleeps == [30.0, 30.0], "done must not sleep again after the final poll"
    assert len(session.calls) == 4


def test_wait_for_task_raises_when_the_task_reports_error() -> None:
    session = FakeSession(FakeResponse(payload={"status": "error"}))
    timer = FakeTimer()

    with pytest.raises(AppEEARSTaskFailedError) as excinfo:
        at.wait_for_task("t1", _token(), session=session, sleep=timer.sleep, clock=timer.clock)

    assert excinfo.value.task_id == "t1"
    assert excinfo.value.status == "error"
    assert excinfo.value.empty is False


def test_wait_for_task_flags_a_done_task_that_produced_nothing() -> None:
    session = FakeSession(
        FakeResponse(status_code=303),
        FakeResponse(
            payload={
                "task_id": "t1",
                "status": "done",
                "summary": {"empty": True, "description": "No data found for the polygon"},
            }
        ),
    )
    timer = FakeTimer()

    with pytest.raises(AppEEARSTaskFailedError) as excinfo:
        at.wait_for_task("t1", _token(), session=session, sleep=timer.sleep, clock=timer.clock)

    assert excinfo.value.empty is True
    assert "No data found for the polygon" in str(excinfo.value)


def test_wait_for_task_survives_a_transient_failure_and_keeps_polling() -> None:
    session = FakeSession(
        FakeResponse(status_code=503),
        FakeResponse(status_code=303),
        FakeResponse(payload={"task_id": "t1", "status": "done"}),
    )
    timer = FakeTimer()

    record = at.wait_for_task(
        "t1", _token(), session=session, interval=15.0, sleep=timer.sleep, clock=timer.clock
    )

    assert record["status"] == "done"
    assert timer.sleeps == [15.0]


def test_wait_for_task_gives_up_after_too_many_consecutive_transient_failures() -> None:
    session = FakeSession(FakeResponse(status_code=503))
    timer = FakeTimer()

    with pytest.raises(AppEEARSTransientError):
        at.wait_for_task(
            "t1",
            _token(),
            session=session,
            max_transient_failures=2,
            sleep=timer.sleep,
            clock=timer.clock,
        )

    assert len(session.calls) == 2


def test_wait_for_task_stops_at_the_timeout_and_says_the_task_may_still_run() -> None:
    session = FakeSession(FakeResponse(payload={"status": "pending"}))
    timer = FakeTimer()

    with pytest.raises(AppEEARSTaskError) as excinfo:
        at.wait_for_task(
            "t1",
            _token(),
            session=session,
            timeout=10.0,
            interval=5.0,
            sleep=timer.sleep,
            clock=timer.clock,
        )

    message = str(excinfo.value)
    assert "still pending" in message
    assert "may still be running" in message


def test_wait_for_task_does_not_retry_a_missing_task() -> None:
    session = FakeSession(FakeResponse(status_code=404))
    timer = FakeTimer()

    with pytest.raises(AppEEARSTaskError, match="does not know task"):
        at.wait_for_task("t1", _token(), session=session, sleep=timer.sleep, clock=timer.clock)

    assert len(session.calls) == 1


# ---------------------------------------------------------------------------
# Bundle listing and layer matching
# ---------------------------------------------------------------------------


def test_list_bundle_parses_sizes_and_checksums() -> None:
    session = FakeSession(
        FakeResponse(
            payload={
                "files": [
                    {
                        "file_id": "f1",
                        "file_name": "MOD13Q1.061_250m_16_days_NDVI_doy2023161.tif",
                        "file_size": 12_345,
                        "file_type": "tif",
                        "sha256": "ABCDEF",
                    },
                    {"file_id": "f2", "file_name": "MOD13Q1.061-061-results.csv"},
                    "not-a-mapping",
                ]
            }
        )
    )

    files = at.list_bundle("t1", _token(), session=session)

    assert [entry.file_id for entry in files] == ["f1", "f2"]
    assert files[0].file_size == 12_345
    assert files[0].sha256 == "ABCDEF"
    assert files[0].to_dict() == {
        "file_id": "f1",
        "file_name": "MOD13Q1.061_250m_16_days_NDVI_doy2023161.tif",
        "file_size": 12_345,
        "file_type": "tif",
        "sha256": "ABCDEF",
    }
    assert files[1].file_size == 0
    assert files[1].file_type == ""
    assert files[1].sha256 is None


def test_list_bundle_404_means_the_bundle_was_empty() -> None:
    session = FakeSession(FakeResponse(status_code=404))

    with pytest.raises(AppEEARSTaskFailedError) as excinfo:
        at.list_bundle("t1", _token(), session=session)

    assert excinfo.value.empty is True
    assert excinfo.value.task_id == "t1"


def test_list_bundle_5xx_is_transient_and_a_missing_files_key_is_an_api_error() -> None:
    with pytest.raises(AppEEARSTransientError):
        at.list_bundle("t1", _token(), session=FakeSession(FakeResponse(status_code=500)))
    with pytest.raises(AppEEARSError, match="no 'files' list"):
        at.list_bundle("t1", _token(), session=FakeSession(FakeResponse(payload={"task_id": "t1"})))


def test_select_layer_files_groups_per_composite_and_sorts() -> None:
    ndvi_177 = _bundle_file("MOD13Q1.061_250m_16_days_NDVI_doy2023177_aid0001.tif", file_id="3")
    ndvi_161 = _bundle_file("MOD13Q1.061_250m_16_days_NDVI_doy2023161_aid0001.tif", file_id="2")
    qa_161 = _bundle_file("MOD13Q1.061_250m_16_days_VI_Quality_doy2023161_aid0001.tif", file_id="4")
    sidecar = _bundle_file("MOD13Q1.061-061-results.csv", file_id="5")

    grouped = at.select_layer_files(
        [ndvi_177, ndvi_161, qa_161, sidecar],
        ("_250m_16_days_NDVI", "_250m_16_days_VI_Quality"),
    )

    assert [entry.file_name for entry in grouped["_250m_16_days_NDVI"]] == [
        ndvi_161.file_name,
        ndvi_177.file_name,
    ]
    assert grouped["_250m_16_days_VI_Quality"] == [qa_161]


def test_select_layer_files_prefers_the_longest_matching_layer_name() -> None:
    vi = _bundle_file("MOD13Q1.061_250m_16_days_VI_doy2023161.tif", file_id="1")
    quality = _bundle_file("MOD13Q1.061_250m_16_days_VI_Quality_doy2023161.tif", file_id="2")

    grouped = at.select_layer_files([vi, quality], ("_250m_16_days_VI", "_250m_16_days_VI_Quality"))

    assert grouped["_250m_16_days_VI"] == [vi]
    assert grouped["_250m_16_days_VI_Quality"] == [quality]


def test_select_layer_files_reports_a_layer_that_produced_nothing() -> None:
    only_ndvi = _bundle_file("MOD13Q1.061_250m_16_days_NDVI_doy2023161.tif")

    with pytest.raises(AppEEARSTaskFailedError) as excinfo:
        at.select_layer_files([only_ndvi], ("_250m_16_days_NDVI", "_250m_16_days_VI_Quality"))

    assert excinfo.value.empty is True
    assert "_250m_16_days_VI_Quality" in str(excinfo.value)


def test_select_layer_files_rejects_two_layers_that_collide_when_stripped() -> None:
    with pytest.raises(ValueError, match="same name"):
        at.select_layer_files([], ("_250m_16_days_NDVI", "250m_16_days_NDVI"))


# ---------------------------------------------------------------------------
# Download and integrity
# ---------------------------------------------------------------------------


def test_sha256_file_and_verify_sha256_agree(tmp_path: Path) -> None:
    target = tmp_path / "sample.bin"
    target.write_bytes(b"terramind")

    digest = at.sha256_file(target)

    assert digest == hashlib.sha256(b"terramind").hexdigest()
    assert at.verify_sha256(target, digest.upper()) is True
    assert at.verify_sha256(target, "0" * 64) is False


def test_download_streams_verifies_then_renames_into_place(tmp_path: Path) -> None:
    content = b"fake-geotiff-bytes"
    sha = hashlib.sha256(content).hexdigest()
    session = FakeSession(
        FakeResponse(chunks=(content[:7], content[7:]), headers={"Content-Type": "image/tiff"})
    )
    entry = _bundle_file("layer.tif", size=len(content), sha=sha)
    destination = tmp_path / "raw" / "modis" / "layer.tif"

    result = at.download_bundle_file("t1", entry, destination, _token(), session=session)

    assert result == destination
    assert destination.read_bytes() == content
    assert not destination.with_name(destination.name + ".part").exists()
    _, url, kwargs = session.calls[0]
    assert url == f"{at.APPEEARS_API}/bundle/t1/file-1"
    assert kwargs["stream"] is True


def test_download_refuses_to_overwrite_an_existing_file(tmp_path: Path) -> None:
    destination = tmp_path / "already-here.tif"
    destination.write_bytes(b"original")
    session = FakeSession(FakeResponse(chunks=(b"new",)))

    with pytest.raises(AppEEARSDownloadError, match="refusing to overwrite"):
        at.download_bundle_file(
            "t1", _bundle_file("x.tif", size=3), destination, _token(), session=session
        )

    assert destination.read_bytes() == b"original"
    assert session.calls == []


def test_download_rejects_a_size_mismatch_and_leaves_nothing_behind(tmp_path: Path) -> None:
    content = b"short"
    session = FakeSession(FakeResponse(chunks=(content,)))
    entry = _bundle_file("layer.tif", size=9_999)
    destination = tmp_path / "layer.tif"
    timer = FakeTimer()

    with pytest.raises(AppEEARSDownloadError, match="after 2 attempts"):
        at.download_bundle_file(
            "t1",
            entry,
            destination,
            _token(),
            session=session,
            max_attempts=2,
            sleep=timer.sleep,
        )

    assert not destination.exists()
    assert not destination.with_name(destination.name + ".part").exists()
    assert timer.sleeps == [5.0]


def test_download_rejects_a_checksum_mismatch(tmp_path: Path) -> None:
    content = b"corrupt"
    session = FakeSession(FakeResponse(chunks=(content,)))
    entry = _bundle_file("layer.tif", size=len(content), sha="0" * 64)
    destination = tmp_path / "layer.tif"

    with pytest.raises(AppEEARSDownloadError, match="SHA-256"):
        at.download_bundle_file("t1", entry, destination, _token(), session=session, max_attempts=1)

    assert not destination.exists()


def test_download_retries_a_transient_failure_then_succeeds(tmp_path: Path) -> None:
    content = b"ok-bytes"
    sha = hashlib.sha256(content).hexdigest()
    session = FakeSession(
        FakeResponse(status_code=503),
        FakeResponse(chunks=(content,)),
    )
    entry = _bundle_file("layer.tif", size=len(content), sha=sha)
    destination = tmp_path / "layer.tif"
    timer = FakeTimer()

    at.download_bundle_file(
        "t1",
        entry,
        destination,
        _token(),
        session=session,
        max_attempts=2,
        sleep=timer.sleep,
    )

    assert destination.read_bytes() == content
    assert timer.sleeps == [5.0]
    assert len(session.calls) == 2


def test_download_404_is_final_and_mentions_bundle_expiry(tmp_path: Path) -> None:
    session = FakeSession(FakeResponse(status_code=404))

    with pytest.raises(AppEEARSDownloadError, match="expire"):
        at.download_bundle_file(
            "t1", _bundle_file("gone.tif", size=1), tmp_path / "gone.tif", _token(), session=session
        )

    assert len(session.calls) == 1


def test_download_rejects_a_token_the_server_no_longer_accepts(tmp_path: Path) -> None:
    session = FakeSession(FakeResponse(status_code=401))

    with pytest.raises(AppEEARSLoginError):
        at.download_bundle_file(
            "t1", _bundle_file("x.tif", size=1), tmp_path / "x.tif", _token(), session=session
        )

    assert len(session.calls) == 1
