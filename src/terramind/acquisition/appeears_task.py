"""Submit, track and download an AppEEARS *area* extraction task.

Why this is separate from ``appeears.py``
-----------------------------------------
``appeears.py`` only reads the public product catalogue: no login, no state,
safe to call anonymously. Extraction is the opposite - it authenticates,
creates a server-side job that costs shared computing time, and later hands
back a file bundle. Keeping the two apart means a catalogue probe can never
accidentally submit a task.

The lifecycle this module models, in order
-----------------------------------------
1. ``POST /api/login``      basic auth with the Earthdata username/password,
                            returns a bearer token valid for roughly 48 hours.
2. ``POST /api/task``       the job description (product, layers, dates,
                            polygon, output format). Returns ``202`` plus a
                            task id; doing work is asynchronous from here.
3. ``GET /api/status/{id}`` poll. ``pending`` -> ``processing`` -> ``done``
                            (or ``error``). A ``303`` redirect also means done.
4. ``GET /api/bundle/{id}`` the manifest of produced files, each with a
                            server-computed size and SHA-256.
5. ``GET /api/bundle/{id}/{file_id}`` the bytes themselves.

Two rules that shape the code
-----------------------------
* Never resubmit automatically. A transient poll or download failure is
retried; a failed ``POST /api/task`` is not, because a retry can create a
second identical extraction job. That is why :class:`AppEEARSTransientError`
exists as its own class: only the retry loops catch it.

* Trust the server's checksum, not the network. A download is written to a
``.part`` file and renamed only after its byte count and SHA-256 match the
values AppEEARS published in the bundle. A truncated GeoTIFF would otherwise
look like a successful acquisition until much later in the pipeline.
"""

from __future__ import annotations

import hashlib
import os
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Final, Literal

import requests

from terramind.acquisition.appeears import APPEEARS_API
from terramind.acquisition.errors import (
    AppEEARSDownloadError,
    AppEEARSError,
    AppEEARSLoginError,
    AppEEARSTaskError,
    AppEEARSTaskFailedError,
    AppEEARSTransientError,
)

LOGIN_URL: Final[str] = f"{APPEEARS_API}/login"
TASK_URL: Final[str] = f"{APPEEARS_API}/task"

#: Projections the area API documents. ``native`` keeps the product's own grid
#: (MODIS sinusoidal) and therefore performs no resampling on the server.
PROJECTIONS: Final[tuple[str, ...]] = ("native", "geographic")

#: Formats the area API documents. GeoTIFF needs ``filename_date``; NetCDF-4
#: does not accept it.
OUTPUT_FORMATS: Final[tuple[str, ...]] = ("geotiff", "netcdf4")

#: Terminal states, spelled as AppEEARS spells them.
TaskState = Literal["pending", "processing", "done", "error"]

DEFAULT_TIMEOUT: Final[float] = 60.0
DEFAULT_POLL_INTERVAL: Final[float] = 30.0
DEFAULT_TASK_TIMEOUT: Final[float] = 3600.0
DEFAULT_DOWNLOAD_CHUNK: Final[int] = 1024 * 1024


@dataclass(frozen=True, slots=True)
class AuthToken:
    """A short-lived AppEEARS bearer token.

    The token is a secret, so it is excluded from ``repr``. Code that needs it
    on the wire asks for :attr:`header` rather than reading the field, which
    keeps accidental printing of the dataclass harmless.
    """

    token: str = field(repr=False)
    token_type: str = "Bearer"
    expiration: str | None = None

    @property
    def header(self) -> dict[str, str]:
        """Request headers that carry the token."""
        return {"Authorization": f"{self.token_type} {self.token}"}


def polygon_ring(bbox: Sequence[float]) -> list[list[float]]:
    """Closed counterclockwise ring around a bounding box, as ``[lon, lat]``.

    AppEEARS rejects unclosed or clockwise polygons, so the first corner is
    repeated at the end and the winding is anticlockwise in a north-up map.
    """
    west, south, east, north = _checked_bbox(bbox)
    return [
        [west, south],
        [east, south],
        [east, north],
        [west, north],
        [west, south],
    ]


def polygon_feature_collection(bbox: Sequence[float]) -> dict[str, Any]:
    """The GeoJSON ``FeatureCollection`` shape ``params.geo`` expects."""
    return {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Polygon", "coordinates": [polygon_ring(bbox)]},
                "properties": {},
            }
        ],
    }


def _checked_bbox(bbox: Sequence[float]) -> tuple[float, float, float, float]:
    """Validate a ``(west, south, east, north)`` tuple and return it as floats."""
    values = [float(value) for value in bbox]
    if len(values) != 4:
        raise ValueError(f"bbox needs four numbers (west, south, east, north), got {len(values)}")
    west, south, east, north = values
    if west >= east:
        raise ValueError(f"bbox west ({west}) must be smaller than east ({east})")
    if south >= north:
        raise ValueError(f"bbox south ({south}) must be smaller than north ({north})")
    if not -180.0 <= west <= 180.0 or not -180.0 <= east <= 180.0:
        raise ValueError("bbox longitudes must lie within -180..180")
    if not -90.0 <= south <= 90.0 or not -90.0 <= north <= 90.0:
        raise ValueError("bbox latitudes must lie within -90..90")
    return west, south, east, north


def appeears_date(value: date) -> str:
    """Format a date the way AppEEARS wants it: ``MM-DD-YYYY``.

    Deliberately not ``%d-%m-%Y``: this is a different order from ISO and from
    most of the rest of the project, so the conversion is named once instead
    of being retyped at every call site.
    """
    return value.strftime("%m-%d-%Y")


@dataclass(frozen=True, slots=True)
class AreaRequest:
    """A validated description of one AppEEARS extraction job.

    Immutable and self-validating, so a bad request fails here - before a
    network call and before any shared computing time is spent.
    """

    task_name: str
    product: str
    layers: tuple[str, ...]
    start: date
    end: date
    bbox: tuple[float, float, float, float]
    projection: str = "native"
    output_format: str = "geotiff"

    def __post_init__(self) -> None:
        name = self.task_name.strip()
        if not name:
            raise ValueError("task_name must not be empty")
        if len(name) > 100:
            raise ValueError(f"task_name must be at most 100 characters, got {len(name)}")
        if not self.product.strip():
            raise ValueError("product must not be empty")
        if not self.layers:
            raise ValueError("layers must contain at least one layer name")
        for layer in self.layers:
            if not layer.strip():
                raise ValueError("layer names must not be empty")
        if len(set(self.layers)) != len(self.layers):
            raise ValueError("duplicate layer names in request")
        if self.start > self.end:
            raise ValueError(f"start ({self.start}) is after end ({self.end})")
        if self.projection not in PROJECTIONS:
            raise ValueError(f"projection must be one of {PROJECTIONS}, got {self.projection!r}")
        if self.output_format not in OUTPUT_FORMATS:
            raise ValueError(
                f"output_format must be one of {OUTPUT_FORMATS}, got {self.output_format!r}"
            )
        _checked_bbox(self.bbox)

    @property
    def layer_labels(self) -> tuple[str, ...]:
        """Bare layer stems, used to match bundle filenames back to layers.

        AppEEARS names GeoTIFFs after the layer without its leading underscore
        (``_250m_16_days_NDVI`` becomes ``..._250m_16_days_NDVI_...tif``), so
        comparisons happen on the stripped form.
        """
        return tuple(layer.lstrip("_") for layer in self.layers)

    def to_payload(self) -> dict[str, Any]:
        """The exact JSON body for ``POST /api/task``."""
        output_format: dict[str, Any] = {"type": self.output_format}
        if self.output_format == "geotiff":
            # Only GeoTIFF accepts this key; sending it to NetCDF-4 is rejected.
            output_format["filename_date"] = "calendar"
        return {
            "task_type": "area",
            "task_name": self.task_name,
            "params": {
                "dates": [
                    {"startDate": appeears_date(self.start), "endDate": appeears_date(self.end)}
                ],
                "layers": [{"product": self.product, "layer": layer} for layer in self.layers],
                "output": {"format": output_format, "projection": self.projection},
                "geo": polygon_feature_collection(self.bbox),
            },
        }


@dataclass(frozen=True, slots=True)
class TaskSubmission:
    """The ``202`` answer to ``POST /api/task``."""

    task_id: str
    status: str
    location: str | None = None


@dataclass(frozen=True, slots=True)
class BundleFile:
    """One downloadable file as described by ``GET /api/bundle``."""

    file_id: str
    file_name: str
    file_size: int
    file_type: str = ""
    sha256: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """JSON-friendly view, used in the acquisition manifest."""
        return {
            "file_id": self.file_id,
            "file_name": self.file_name,
            "file_size": self.file_size,
            "file_type": self.file_type,
            "sha256": self.sha256,
        }


def _json_object(response: requests.Response, what: str) -> dict[str, Any]:
    """Decode a response body as a JSON object or raise a clear error."""
    try:
        body = response.json()
    except ValueError as exc:  # requests raises ValueError for invalid JSON
        raise AppEEARSError(f"{what}: response was not JSON (HTTP {response.status_code})") from exc
    if not isinstance(body, dict):
        raise AppEEARSError(f"{what}: expected a JSON object, got {type(body).__name__}")
    return body


def _transport_error(exc: Exception, what: str) -> AppEEARSTransientError:
    """Wrap a requests-layer failure without leaking URLs that carry secrets."""
    return AppEEARSTransientError(f"{what}: network error ({type(exc).__name__})")


def _request(
    session: requests.Session,
    method: str,
    url: str,
    *,
    what: str,
    timeout: float,
    **kwargs: Any,
) -> requests.Response:
    """Perform a request, mapping transport failures to a transient error."""
    try:
        return session.request(method, url, timeout=timeout, **kwargs)
    except requests.RequestException as exc:
        raise _transport_error(exc, what) from exc


def _new_session(session: requests.Session | None) -> requests.Session:
    return requests.Session() if session is None else session


def login(
    username: str,
    password: str,
    *,
    session: requests.Session | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> AuthToken:
    """Exchange Earthdata credentials for an AppEEARS bearer token.

    The password never appears in an exception message; only the HTTP status
    and a short explanation do.
    """
    if not username or not password:
        raise AppEEARSLoginError("AppEEARS login needs both a username and a password")

    client = _new_session(session)
    response = _request(
        client,
        "POST",
        LOGIN_URL,
        what="AppEEARS login",
        timeout=timeout,
        auth=(username, password),
    )

    if response.status_code in (401, 403):
        raise AppEEARSLoginError(
            f"AppEEARS login rejected the credentials (HTTP {response.status_code})"
        )
    if response.status_code >= 500 or response.status_code == 429:
        raise AppEEARSTransientError(f"AppEEARS login failed with HTTP {response.status_code}")
    if response.status_code != 200:
        raise AppEEARSLoginError(f"AppEEARS login failed with HTTP {response.status_code}")

    body = _json_object(response, "AppEEARS login")
    token = body.get("token")
    if not isinstance(token, str) or not token:
        raise AppEEARSLoginError("AppEEARS login response contained no token")
    token_type = body.get("token_type") or "Bearer"
    expiration = body.get("expiration")
    return AuthToken(
        token=token,
        token_type=str(token_type),
        expiration=str(expiration) if expiration is not None else None,
    )


def submit_task(
    request: AreaRequest,
    token: AuthToken,
    *,
    session: requests.Session | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> TaskSubmission:
    """Submit ``request`` once. Never retried by this module.

    A retry here could create a duplicate job, so the caller sees the failure
    and decides. ``5xx``/``429`` are raised as transient to make the reason
    explicit without inviting an automatic resubmission.
    """
    client = _new_session(session)
    response = _request(
        client,
        "POST",
        TASK_URL,
        what="AppEEARS task submission",
        timeout=timeout,
        headers=token.header,
        json=request.to_payload(),
    )

    if response.status_code in (401, 403):
        raise AppEEARSLoginError(
            f"AppEEARS rejected the bearer token (HTTP {response.status_code})"
        )
    if response.status_code in (429, 500, 502, 503, 504):
        raise AppEEARSTransientError(
            f"AppEEARS task submission failed with HTTP {response.status_code}"
        )
    if response.status_code != 202:
        detail = ""
        try:
            body = response.json()
        except ValueError:
            body = None
        if isinstance(body, dict):
            message = body.get("message") or body.get("detail")
            if isinstance(message, str) and message:
                detail = f": {message}"
        raise AppEEARSTaskError(f"AppEEARS rejected the task (HTTP {response.status_code}){detail}")

    body = _json_object(response, "AppEEARS task submission")
    task_id = body.get("task_id")
    if not isinstance(task_id, str) or not task_id:
        raise AppEEARSTaskError("AppEEARS accepted the task but returned no task_id")
    return TaskSubmission(
        task_id=task_id,
        status=str(body.get("status", "pending")),
        location=response.headers.get("Location"),
    )


def fetch_task(
    task_id: str,
    token: AuthToken,
    *,
    session: requests.Session | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Full task record, including the per-layer status details."""
    client = _new_session(session)
    response = _request(
        client,
        "GET",
        f"{TASK_URL}/{task_id}",
        what=f"AppEEARS task {task_id}",
        timeout=timeout,
        headers=token.header,
    )
    if response.status_code in (401, 403):
        raise AppEEARSLoginError(
            f"AppEEARS rejected the bearer token (HTTP {response.status_code})"
        )
    if response.status_code == 404:
        raise AppEEARSTaskError(f"AppEEARS does not know task {task_id} (HTTP 404)")
    if response.status_code >= 500 or response.status_code == 429:
        raise AppEEARSTransientError(
            f"AppEEARS task lookup failed with HTTP {response.status_code}"
        )
    if response.status_code != 200:
        raise AppEEARSTaskError(f"AppEEARS task lookup failed with HTTP {response.status_code}")
    return _json_object(response, f"AppEEARS task {task_id}")


def fetch_status(
    task_id: str,
    token: AuthToken,
    *,
    session: requests.Session | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> str:
    """One poll of ``/api/status``, returning a lowercase state name.

    ``303 See Other`` is the documented "finished, look at the task" answer, so
    it maps to ``done`` even though the redirect body is not parsed.

    A ``200`` whose body is not a JSON object, or that carries no ``status``
    string, is treated as *transient*. It says nothing about the task - the
    job may well be running or finished - so the poller retries it instead of
    abandoning a real extraction. This was observed in practice: a poll in the
    middle of a run returned an unusable body a few seconds before the task
    completed.
    """
    client = _new_session(session)
    response = _request(
        client,
        "GET",
        f"{APPEEARS_API}/status/{task_id}",
        what=f"AppEEARS status {task_id}",
        timeout=timeout,
        headers=token.header,
        allow_redirects=False,
    )
    if response.status_code == 303:
        return "done"
    if response.status_code in (401, 403):
        raise AppEEARSLoginError(
            f"AppEEARS rejected the bearer token (HTTP {response.status_code})"
        )
    if response.status_code == 404:
        raise AppEEARSTaskError(f"AppEEARS does not know task {task_id} (HTTP 404)")
    if response.status_code >= 500 or response.status_code == 429:
        raise AppEEARSTransientError(
            f"AppEEARS status check failed with HTTP {response.status_code}"
        )
    if response.status_code != 200:
        raise AppEEARSTaskError(f"AppEEARS status check failed with HTTP {response.status_code}")

    try:
        body = _json_object(response, f"AppEEARS status {task_id}")
    except AppEEARSError as exc:
        # A 200 that is not a JSON object is a garbled answer, not a verdict
        # about the task, so it belongs to the retry loop.
        raise AppEEARSTransientError(str(exc)) from exc

    status = body.get("status")
    if not isinstance(status, str) or not status:
        snippet = " ".join(response.text.split())[:120]
        raise AppEEARSTransientError(
            f"AppEEARS status for {task_id} had no usable 'status' field (body starts {snippet!r})"
        )
    return status.lower()


def wait_for_task(
    task_id: str,
    token: AuthToken,
    *,
    session: requests.Session | None = None,
    timeout: float = DEFAULT_TASK_TIMEOUT,
    interval: float = DEFAULT_POLL_INTERVAL,
    max_transient_failures: int = 5,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    on_poll: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Poll until the task finishes, then return its final task record.

    Parameters
    ----------
    timeout:
        Wall-clock budget for the whole wait. Exceeding it raises
        :class:`AppEEARSTaskError`; the task keeps running on NASA's side and
        can be picked up later with the recorded task id.
    max_transient_failures:
        Consecutive network/5xx failures tolerated before giving up. Resets
        after each successful poll, so a long task survives a flaky link.
    sleep, clock:
        Injected so tests run instantly instead of waiting real minutes.
    """
    started = clock()
    consecutive_failures = 0
    last_status = "unknown"

    while True:
        elapsed = clock() - started
        if elapsed > timeout:
            raise AppEEARSTaskError(
                f"AppEEARS task {task_id} still {last_status} after {elapsed:.0f}s "
                f"(limit {timeout:.0f}s); it may still be running"
            )

        try:
            status = fetch_status(task_id, token, session=session)
            consecutive_failures = 0
        except AppEEARSTransientError:
            consecutive_failures += 1
            if consecutive_failures >= max_transient_failures:
                raise
            sleep(interval)
            continue

        last_status = status
        if on_poll is not None:
            on_poll(status)

        if status == "error":
            raise AppEEARSTaskFailedError(
                f"AppEEARS task {task_id} finished in state 'error'",
                task_id=task_id,
                status=status,
            )
        if status == "done":
            record = fetch_task(task_id, token, session=session)
            summary = record.get("summary")
            if isinstance(summary, Mapping) and summary.get("empty") is True:
                description = summary.get("description")
                detail = f": {description}" if isinstance(description, str) and description else ""
                raise AppEEARSTaskFailedError(
                    f"AppEEARS task {task_id} finished with no output{detail}",
                    task_id=task_id,
                    status=status,
                    empty=True,
                )
            return record

        sleep(interval)


def _bundle_entries(body: Mapping[str, Any]) -> Iterable[Mapping[str, Any]]:
    files = body.get("files")
    if not isinstance(files, list):
        raise AppEEARSError("AppEEARS bundle response contained no 'files' list")
    for entry in files:
        if isinstance(entry, Mapping):
            yield entry


def list_bundle(
    task_id: str,
    token: AuthToken,
    *,
    session: requests.Session | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> list[BundleFile]:
    """List the files the finished task produced."""
    client = _new_session(session)
    response = _request(
        client,
        "GET",
        f"{APPEEARS_API}/bundle/{task_id}",
        what=f"AppEEARS bundle {task_id}",
        timeout=timeout,
        headers=token.header,
    )
    if response.status_code in (401, 403):
        raise AppEEARSLoginError(
            f"AppEEARS rejected the bearer token (HTTP {response.status_code})"
        )
    if response.status_code == 404:
        raise AppEEARSTaskFailedError(
            f"AppEEARS has no bundle for task {task_id} (HTTP 404)",
            task_id=task_id,
            status="done",
            empty=True,
        )
    if response.status_code >= 500 or response.status_code == 429:
        raise AppEEARSTransientError(
            f"AppEEARS bundle listing failed with HTTP {response.status_code}"
        )
    if response.status_code != 200:
        raise AppEEARSTaskError(f"AppEEARS bundle listing failed with HTTP {response.status_code}")

    body = _json_object(response, f"AppEEARS bundle {task_id}")
    files: list[BundleFile] = []
    for entry in _bundle_entries(body):
        file_id = entry.get("file_id")
        file_name = entry.get("file_name")
        if not isinstance(file_id, str) or not isinstance(file_name, str):
            continue
        raw_size = entry.get("file_size")
        size = int(raw_size) if isinstance(raw_size, (int, float)) else 0
        sha = entry.get("sha256")
        files.append(
            BundleFile(
                file_id=file_id,
                file_name=file_name,
                file_size=size,
                file_type=str(entry.get("file_type") or ""),
                sha256=str(sha) if isinstance(sha, str) and sha else None,
            )
        )
    return files


def select_layer_files(
    files: Sequence[BundleFile],
    layers: Sequence[str],
) -> dict[str, list[BundleFile]]:
    """Group bundle files by the layer they belong to.

    One layer can yield several files (one per composite period), so the
    result maps a layer to a list rather than to a single file. When two layer
    names both appear in one filename the longest wins, so ``VI_Quality`` is
    never attributed to a shorter name that happens to be its prefix.
    """
    stems = {layer.lstrip("_"): layer for layer in layers}
    if len(stems) != len(layers):
        raise ValueError("two requested layers have the same name once underscores are stripped")

    grouped: dict[str, list[BundleFile]] = {layer: [] for layer in layers}
    for entry in files:
        if not entry.file_name.lower().endswith((".tif", ".tiff", ".nc", ".nc4")):
            continue
        matches = [stem for stem in stems if stem in entry.file_name]
        if not matches:
            continue
        grouped[stems[max(matches, key=len)]].append(entry)

    missing = [layer for layer, found in grouped.items() if not found]
    if missing:
        available = sorted(entry.file_name for entry in files)
        raise AppEEARSTaskFailedError(
            f"bundle is missing files for {missing}; bundle contained {available}",
            task_id="",
            status="done",
            empty=True,
        )

    for found in grouped.values():
        found.sort(key=lambda item: item.file_name)
    return grouped


def sha256_file(path: Path, *, chunk_size: int = DEFAULT_DOWNLOAD_CHUNK) -> str:
    """Hex SHA-256 of a file on disk."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def verify_sha256(path: Path, expected: str) -> bool:
    """True when ``path`` hashes to ``expected`` (case-insensitive)."""
    return sha256_file(path).lower() == expected.strip().lower()


def download_bundle_file(
    task_id: str,
    entry: BundleFile,
    destination: Path,
    token: AuthToken,
    *,
    session: requests.Session | None = None,
    timeout: float = 300.0,
    chunk_size: int = DEFAULT_DOWNLOAD_CHUNK,
    max_attempts: int = 3,
    retry_delay: float = 5.0,
    sleep: Callable[[float], None] = time.sleep,
) -> Path:
    """Download one bundle file, verifying it before it appears in place.

    The bytes are streamed to ``<name>.part`` and only renamed to the final
    name once the size and SHA-256 both match what AppEEARS published. An
    existing destination is refused rather than overwritten: the raw data
    directory is meant to be append-only evidence.
    """
    destination = Path(destination)
    if destination.exists():
        raise AppEEARSDownloadError(
            f"refusing to overwrite existing file {destination}",
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    part = destination.with_name(destination.name + ".part")

    client = _new_session(session)
    url = f"{APPEEARS_API}/bundle/{task_id}/{entry.file_id}"
    last_error: Exception | None = None

    for attempt in range(1, max_attempts + 1):
        part.unlink(missing_ok=True)
        try:
            response = _request(
                client,
                "GET",
                url,
                what=f"download of {entry.file_name}",
                timeout=timeout,
                headers=token.header,
                stream=True,
            )
            if response.status_code in (401, 403):
                raise AppEEARSLoginError(
                    f"AppEEARS rejected the bearer token while downloading {entry.file_name}"
                )
            if response.status_code == 404:
                raise AppEEARSDownloadError(
                    f"AppEEARS no longer has {entry.file_name} (HTTP 404); "
                    "bundle files expire about 30 days after the task finishes"
                )
            if response.status_code >= 500 or response.status_code == 429:
                raise AppEEARSTransientError(
                    f"download of {entry.file_name} failed with HTTP {response.status_code}"
                )
            if response.status_code != 200:
                raise AppEEARSDownloadError(
                    f"download of {entry.file_name} failed with HTTP {response.status_code}"
                )

            written = 0
            with part.open("wb") as handle:
                for chunk in response.iter_content(chunk_size=chunk_size):
                    if chunk:
                        handle.write(chunk)
                        written += len(chunk)
                handle.flush()
                os.fsync(handle.fileno())

            if entry.file_size and written != entry.file_size:
                raise AppEEARSTransientError(
                    f"{entry.file_name}: received {written} bytes, bundle says {entry.file_size}"
                )
            if entry.sha256 and not verify_sha256(part, entry.sha256):
                # A hash mismatch means the bytes on the wire were wrong, which
                # is worth one more attempt before declaring the file corrupt.
                raise AppEEARSTransientError(
                    f"{entry.file_name}: SHA-256 does not match the bundle manifest"
                )

            os.replace(part, destination)
            return destination
        except AppEEARSTransientError as exc:
            last_error = exc
            part.unlink(missing_ok=True)
            if attempt < max_attempts:
                sleep(retry_delay)
        except BaseException:
            part.unlink(missing_ok=True)
            raise

    raise AppEEARSDownloadError(
        f"could not download {entry.file_name} after {max_attempts} attempts: {last_error}"
    )


# ``AppEEARSDownloadError`` is re-exported for callers that only import this
# module; keeping the alias avoids a second import line in the CLI script.
__all__ = [
    "APPEEARS_API",
    "DEFAULT_POLL_INTERVAL",
    "DEFAULT_TASK_TIMEOUT",
    "OUTPUT_FORMATS",
    "PROJECTIONS",
    "AreaRequest",
    "AuthToken",
    "BundleFile",
    "TaskSubmission",
    "appeears_date",
    "download_bundle_file",
    "fetch_status",
    "fetch_task",
    "list_bundle",
    "login",
    "polygon_feature_collection",
    "polygon_ring",
    "select_layer_files",
    "sha256_file",
    "submit_task",
    "verify_sha256",
    "wait_for_task",
]
