"""NASA AppEEARS discovery: product catalogue, layer metadata, auth check.

Why AppEEARS at all
-------------------
MODIS MOD13Q1 ships as HDF4 tiles on a sinusoidal grid. Reading that with the
pip-built GDAL wheels is unreliable, and it would force every later phase to
hand-roll sinusoidal reprojection. AppEEARS does the subsetting and the
reprojection server-side and hands back a GeoTIFF that covers only the
requested area. For a 250 m product over Gujarat that is the difference
between "one small raster" and "a 4800 x 4800 tile per 16 days".

What this module deliberately does NOT do
-----------------------------------------
* It never logs in. ``POST /api/login`` would mint a bearer token and create an
  authenticated session; discovery only needs to prove that authentication is
  *required*, so it reads the public endpoints and records the 403.
* It never submits an extraction task. A task consumes server-side quota and
  produces files that expire in about 30 days. That has to be an explicit,
  approved action, not a side effect of a discovery run.

Which endpoints are public
--------------------------
``GET /api/product`` and ``GET /api/product/{ProductAndVersion}`` answer
anonymously. ``GET /api/task`` is read-protected and answers **403** with a
JSON message. That 403 is the evidence that task operations need a token.

Response shapes (verified live, 2026-11-16)
-------------------------------------------
``GET /api/product`` returns a **list** of product dictionaries.

``GET /api/product/MOD13Q1.061`` returns a **dict keyed by layer name** - there
is no wrapper object and no ``Layers`` key. Iterating the payload's ``items()``
is the only correct parse.

Two numeric traps in layer metadata:

* ``ScaleFactor`` and ``AddOffset`` are ``""`` for QA layers, not ``0``.
* ``DataType`` is the AppEEARS **output** type (NDVI: ``float32``) while
  ``OrigDataType`` is the value stored in the source file (``int16``). Scaling
  must be applied to the original integers, so both are kept.
"""

from __future__ import annotations

import ast
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

import requests

from terramind.acquisition.errors import AppEEARSError

#: Base URL for the AppEEARS REST API.
APPEEARS_API: Final[str] = "https://appeears.earthdatacloud.nasa.gov/api"

#: Product catalogue (anonymous).
PRODUCTS_URL: Final[str] = f"{APPEEARS_API}/product"

#: Read-protected task list, used as authentication evidence only.
TASKS_URL: Final[str] = f"{APPEEARS_API}/task"


def _number(value: Any) -> float | None:
    """Parse a numeric field, tolerating ``""``, ``None`` and numeric strings.

    AppEEARS leaves ``ScaleFactor``/``AddOffset``/``Units`` as empty strings on
    QA layers, so ``float("")`` must not be allowed to escape as an exception.
    """
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _parse_quality_layers(value: Any) -> tuple[str, ...]:
    """Turn ``QualityLayers`` into a tuple of names.

    The field is a *stringified Python list* - ``"['_250m_16_days_VI_Quality']"``
    - not a JSON array. ``ast.literal_eval`` handles that faithfully; a
    comma-split fallback covers a bare name if the format ever changes, and an
    empty field yields no names.
    """
    if value is None:
        return ()
    if isinstance(value, (list, tuple)):
        return tuple(str(item).strip() for item in value if str(item).strip())

    text = str(value).strip()
    if not text:
        return ()

    try:
        parsed = ast.literal_eval(text)
    except (ValueError, SyntaxError):
        parsed = None

    if isinstance(parsed, (list, tuple)):
        return tuple(str(item).strip() for item in parsed if str(item).strip())
    return (text,)


@dataclass(frozen=True, slots=True)
class AppEEARSLayer:
    """One variable inside an AppEEARS product, with its scaling contract."""

    name: str
    description: str
    output_type: str
    """``DataType`` - the type AppEEARS writes (e.g. ``float32``)."""
    source_type: str
    """``OrigDataType`` - the type stored in the source granule (e.g. ``int16``)."""
    scale_factor: float | None
    add_offset: float | None
    fill_value: float | None
    valid_min: float | None
    valid_max: float | None
    units: str
    is_quality: bool
    quality_layers: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "output_type": self.output_type,
            "source_type": self.source_type,
            "scale_factor": self.scale_factor,
            "add_offset": self.add_offset,
            "fill_value": self.fill_value,
            "valid_min": self.valid_min,
            "valid_max": self.valid_max,
            "units": self.units,
            "is_quality": self.is_quality,
            "quality_layers": list(self.quality_layers),
        }


@dataclass(frozen=True, slots=True)
class AppEEARSProduct:
    """Catalogue entry for one ``ProductAndVersion``.

    ``layers`` is empty for catalogue listings, because listing all layers for
    all 193 products would mean 193 extra requests.
    """

    product: str
    platform: str
    description: str
    raster_type: str
    resolution: str
    temporal_granularity: str
    version: str
    available: bool
    doi: str
    temporal_extent_start: str
    temporal_extent_end: str
    collection_concept_id: str
    provider_id: str
    product_and_version: str
    layers: tuple[AppEEARSLayer, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "product": self.product,
            "product_and_version": self.product_and_version,
            "platform": self.platform,
            "description": self.description,
            "raster_type": self.raster_type,
            "resolution": self.resolution,
            "temporal_granularity": self.temporal_granularity,
            "version": self.version,
            "available": self.available,
            "doi": self.doi,
            "temporal_extent_start": self.temporal_extent_start,
            "temporal_extent_end": self.temporal_extent_end,
            "collection_concept_id": self.collection_concept_id,
            "provider_id": self.provider_id,
            "layers": [layer.to_dict() for layer in self.layers],
        }


@dataclass(frozen=True, slots=True)
class TaskAuthProbe:
    """Evidence that task operations are read-protected.

    A ``403`` here is the *healthy* answer: it proves the endpoint exists and
    that an anonymous caller cannot list tasks. A ``200`` would mean the
    endpoint is open and the report must say so rather than claim a barrier
    that is not there.
    """

    http_status: int
    message: str
    protected: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "endpoint": TASKS_URL,
            "http_status": self.http_status,
            "protected": self.protected,
            "message": self.message,
        }


def _get_json(
    url: str,
    *,
    timeout: float,
    session: requests.Session | None,
    what: str,
) -> Any:
    owns_session = session is None
    http = requests.Session() if session is None else session
    try:
        response = http.get(url, timeout=timeout, headers={"Accept": "application/json"})
    except requests.RequestException as exc:
        raise AppEEARSError(f"AppEEARS request failed for {what}: {exc}") from exc
    finally:
        if owns_session:
            http.close()

    if response.status_code != 200:
        body = (response.text or "").strip()[:300] or "no response body"
        raise AppEEARSError(f"AppEEARS returned HTTP {response.status_code} for {what}: {body}")

    try:
        return response.json()
    except ValueError as exc:
        raise AppEEARSError(f"AppEEARS returned non-JSON content for {what}: {exc}") from exc


def _parse_product(entry: Mapping[str, Any]) -> AppEEARSProduct:
    info = entry.get("Info")
    info = info if isinstance(info, Mapping) else {}
    return AppEEARSProduct(
        product=_text(entry.get("Product")),
        platform=_text(entry.get("Platform")),
        description=_text(entry.get("Description")),
        raster_type=_text(entry.get("RasterType")),
        resolution=_text(entry.get("Resolution")),
        temporal_granularity=_text(entry.get("TemporalGranularity")),
        version=_text(entry.get("Version")),
        available=bool(entry.get("Available", False)),
        doi=_text(entry.get("DOI")),
        temporal_extent_start=_text(entry.get("TemporalExtentStart")),
        temporal_extent_end=_text(entry.get("TemporalExtentEnd")),
        collection_concept_id=_text(info.get("collection_concept_id")),
        provider_id=_text(info.get("provider_id")),
        product_and_version=_text(entry.get("ProductAndVersion")),
    )


def fetch_products(
    *,
    timeout: float = 60.0,
    session: requests.Session | None = None,
) -> list[AppEEARSProduct]:
    """Return the full public product catalogue.

    Raises
    ------
    AppEEARSError
        On a transport failure, a non-200 status, or a payload that is not the
        documented list of product dictionaries.
    """
    payload = _get_json(PRODUCTS_URL, timeout=timeout, session=session, what="product catalogue")
    if not isinstance(payload, list):
        raise AppEEARSError(f"product catalogue should be a list, got {type(payload).__name__}")
    return [_parse_product(entry) for entry in payload if isinstance(entry, Mapping)]


def find_product(
    products: Sequence[AppEEARSProduct],
    product_and_version: str,
) -> AppEEARSProduct | None:
    """Look up one catalogue entry by ``ProductAndVersion`` (e.g. ``MOD13Q1.061``)."""
    for product in products:
        if product.product_and_version == product_and_version:
            return product
    return None


def _parse_layer(name: str, entry: Mapping[str, Any]) -> AppEEARSLayer:
    return AppEEARSLayer(
        name=_text(entry.get("Layer")) or name,
        description=_text(entry.get("Description")),
        output_type=_text(entry.get("DataType")),
        source_type=_text(entry.get("OrigDataType")),
        scale_factor=_number(entry.get("ScaleFactor")),
        add_offset=_number(entry.get("AddOffset")),
        fill_value=_number(entry.get("FillValue")),
        valid_min=_number(entry.get("ValidMin")),
        valid_max=_number(entry.get("ValidMax")),
        units=_text(entry.get("Units")),
        is_quality=bool(entry.get("IsQA", False)),
        quality_layers=_parse_quality_layers(entry.get("QualityLayers")),
    )


def fetch_layers(
    product_and_version: str,
    *,
    timeout: float = 60.0,
    session: requests.Session | None = None,
) -> dict[str, AppEEARSLayer]:
    """Return the layers of one product, keyed by layer name.

    The response is a bare dict keyed by layer name - there is no ``Layers``
    list to iterate. A missing product answers **404** with
    ``{"message": "Product not found"}``.

    Raises
    ------
    AppEEARSError
        On a transport failure, a non-200 status, or a malformed payload.
    """
    url = f"{PRODUCTS_URL}/{product_and_version}"
    payload = _get_json(url, timeout=timeout, session=session, what=product_and_version)
    if not isinstance(payload, Mapping):
        raise AppEEARSError(
            f"layer metadata for {product_and_version} should be an object, "
            f"got {type(payload).__name__}"
        )

    layers: dict[str, AppEEARSLayer] = {}
    for name, entry in payload.items():
        if isinstance(entry, Mapping):
            layers[str(name)] = _parse_layer(str(name), entry)
    if not layers:
        raise AppEEARSError(f"layer metadata for {product_and_version} contained no layers")
    return layers


def probe_task_auth(
    *,
    timeout: float = 60.0,
    session: requests.Session | None = None,
) -> TaskAuthProbe:
    """Check that task operations are read-protected, without logging in.

    Any HTTP status is returned as a fact. Transport failures raise, because
    "could not ask" is different from "asked and was refused".
    """
    owns_session = session is None
    http = requests.Session() if session is None else session
    try:
        response = http.get(TASKS_URL, timeout=timeout, headers={"Accept": "application/json"})
    except requests.RequestException as exc:
        raise AppEEARSError(f"AppEEARS task probe failed: {exc}") from exc
    finally:
        if owns_session:
            http.close()

    message = ""
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if isinstance(payload, Mapping):
        message = _text(payload.get("message"))
    if not message:
        message = (response.text or "").strip()[:300]

    return TaskAuthProbe(
        http_status=response.status_code,
        message=message,
        protected=response.status_code in {401, 403},
    )


def summarise_layers(layers: Mapping[str, AppEEARSLayer]) -> dict[str, Any]:
    """Count the layers by role, so the report can quote a real number."""
    quality = [layer for layer in layers.values() if layer.is_quality]
    data = [layer for layer in layers.values() if not layer.is_quality]
    return {
        "layer_count": len(layers),
        "data_layer_count": len(data),
        "quality_layer_count": len(quality),
        "data_layers": [layer.name for layer in data],
        "quality_layers": [layer.name for layer in quality],
    }
