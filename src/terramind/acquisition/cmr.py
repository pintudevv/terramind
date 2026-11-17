"""CMR granule discovery and normalisation.

Two different jobs share this module because they must agree with each other:

1. **Count** - "how many granules exist for this product, area and window?"
   answered by CMR's search endpoint directly, because the number is not in
   the granules feed. CMR returns it in the ``CMR-Hits`` response header.

2. **List** - the first *N* of those granules, fetched through ``earthaccess``
   so that the result objects are the same ones the download phase will use
   later. No re-implementation of CMR paging, and no second URL format.

If the count and the list were obtained with different filters, the report
would claim "741 granules" next to "12 discovered" for unrelated reasons.
Both functions therefore build their filters from the same
:class:`~terramind.acquisition.config.DatasetConfig` and
:class:`~terramind.acquisition.config.SearchWindow`.

Discovery reads metadata only. No granule bytes are requested here.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import PurePosixPath
from typing import Any, Final

import earthaccess
import requests

from terramind.acquisition.config import DatasetConfig, SearchWindow
from terramind.acquisition.errors import CMRError
from terramind.acquisition.models import GranuleRecord, SpatialExtent

#: CMR's public search endpoint. Metadata only; no Earthdata Login required.
CMR_GRANULES_URL: Final[str] = "https://cmr.earthdata.nasa.gov/search/granules.json"

#: Filename suffix -> human-readable format. CMR leaves
#: ``ArchiveAndDistributionInformation[0].Name`` as ``"Not provided"`` for both
#: IMERG and SMAP, so the suffix is the only signal that is actually there.
_FORMAT_BY_SUFFIX: Final[dict[str, str]] = {
    ".nc4": "NetCDF-4",
    ".nc": "NetCDF-3",
    ".h5": "HDF5",
    ".hdf5": "HDF5",
    ".hdf": "HDF4",
    ".hdfeos": "HDF-EOS",
    ".tif": "GeoTIFF",
    ".tiff": "GeoTIFF",
    ".zip": "ZIP",
    ".tar": "TAR",
    ".gz": "GZIP",
    ".csv": "CSV",
    ".json": "JSON",
}


def _cmr_filter(dataset: DatasetConfig, window: SearchWindow) -> dict[str, str]:
    """Shared filter for counting and listing, so the two can never diverge."""
    short_name, version, _ = dataset.require_cmr_identifiers()
    return {
        "short_name": short_name,
        "version": version,
        "temporal": window.cmr_temporal(),
    }


def count_granules(
    dataset: DatasetConfig,
    window: SearchWindow,
    bbox: tuple[float, float, float, float],
    *,
    timeout: float = 60.0,
    session: requests.Session | None = None,
) -> int:
    """Return how many granules CMR matches, without downloading any metadata.

    ``page_size=1`` keeps the response body tiny: the number we want is in the
    header, not the payload.

    Raises
    ------
    CMRError
        On a non-200 response or a missing/non-numeric ``CMR-Hits`` header.
    """
    params = _cmr_filter(dataset, window)
    params["bounding_box"] = ",".join(f"{value:g}" for value in bbox)
    params["page_size"] = "1"

    owns_session = session is None
    http = requests.Session() if session is None else session
    try:
        response = http.get(CMR_GRANULES_URL, params=params, timeout=timeout)
    except requests.RequestException as exc:
        raise CMRError(f"CMR count request failed for '{dataset.key}': {exc}") from exc
    finally:
        if owns_session:
            http.close()

    if response.status_code != 200:
        raise CMRError(
            f"CMR count returned HTTP {response.status_code} for '{dataset.key}' "
            f"({dataset.short_name} v{dataset.version})"
        )

    hits = response.headers.get("CMR-Hits")
    if hits is None:
        raise CMRError(
            f"CMR count response for '{dataset.key}' had no CMR-Hits header; "
            "the endpoint or its behaviour has changed"
        )
    try:
        return int(hits)
    except ValueError as exc:
        raise CMRError(f"CMR-Hits was not an integer: {hits!r}") from exc


def search_granules(
    dataset: DatasetConfig,
    window: SearchWindow,
    bbox: tuple[float, float, float, float],
    *,
    limit: int,
) -> list[earthaccess.results.DataGranule]:
    """Return at most ``limit`` granules for one dataset.

    The limit is explicit on purpose: ``earthaccess.search_data`` defaults to
    ``count=-1``, which fetches *every* match. For SMAP L4 over this window
    that is 741 granules of metadata, which is both slow and pointless when
    only a handful are being inspected.
    """
    if limit < 1:
        raise ValueError(f"limit must be at least 1, got {limit}")

    short_name, version, _ = dataset.require_cmr_identifiers()
    return earthaccess.search_data(
        short_name=short_name,
        version=version,
        bounding_box=bbox,
        temporal=window.as_tuple(),
        count=limit,
    )


def _first_bounding_rect(umm: dict[str, Any]) -> dict[str, Any] | None:
    geometry = umm.get("SpatialExtent", {}).get("HorizontalSpatialDomain", {}).get("Geometry", {})
    rectangles = geometry.get("BoundingRectangles") or []
    return rectangles[0] if rectangles else None


def _to_extent(rectangle: dict[str, Any] | None) -> SpatialExtent | None:
    if not rectangle:
        return None
    try:
        return SpatialExtent(
            west=float(rectangle["WestBoundingCoordinate"]),
            south=float(rectangle["SouthBoundingCoordinate"]),
            east=float(rectangle["EastBoundingCoordinate"]),
            north=float(rectangle["NorthBoundingCoordinate"]),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _to_temporal(umm: dict[str, Any]) -> dict[str, str] | None:
    range_date_time = umm.get("TemporalExtent", {}).get("RangeDateTime")
    if not isinstance(range_date_time, dict):
        return None
    begin = range_date_time.get("BeginningDateTime")
    end = range_date_time.get("EndDateTime")
    if not begin and not end:
        return None
    return {"begin": str(begin or ""), "end": str(end or "")}


def format_from_url(url: str | None) -> str:
    """Infer a file format from a URL's suffix, without touching the network."""
    if not url:
        return "unknown"
    # Strip query strings and fragments before taking the suffix: signed URLs
    # carry long query strings that would otherwise swallow the extension.
    path = PurePosixPath(url.split("?", 1)[0].split("#", 1)[0])
    return _FORMAT_BY_SUFFIX.get(path.suffix.lower(), "unknown")


def _pick_download_url(granule: earthaccess.results.DataGranule) -> str | None:
    for link in granule.data_links():
        if isinstance(link, str) and link.startswith("https://"):
            return link
    return None


def extract_granule(
    granule: earthaccess.results.DataGranule,
    dataset: DatasetConfig,
) -> GranuleRecord:
    """Normalise one ``earthaccess`` granule into a :class:`GranuleRecord`.

    Every optional lookup is defensive. A granule with no spatial extent is a
    fact to record, not an exception to raise mid-loop.
    """
    short_name, version, concept_id = dataset.require_cmr_identifiers()
    umm: dict[str, Any] = granule.get("umm") or {}
    meta: dict[str, Any] = granule.get("meta") or {}

    granule_id = str(umm.get("GranuleUR") or meta.get("native-id") or "")
    temporal = _to_temporal(umm)
    extent = _to_extent(_first_bounding_rect(umm))
    url = _pick_download_url(granule)

    # ``earthaccess`` reports 0.0 when UMM-G carries no size information, so a
    # zero is "unknown", not "empty file".
    raw_size = getattr(granule, "size", None)
    size_mb: float | None
    try:
        size_mb = float(raw_size) if raw_size is not None else None
    except (TypeError, ValueError):
        size_mb = None
    if size_mb is not None and size_mb <= 0.0:
        size_mb = None

    observation_date = None
    if temporal and temporal["begin"]:
        observation_date = temporal["begin"][:10]

    complete = all((granule_id, temporal, extent, url, size_mb is not None))

    file_format = format_from_url(url)
    if file_format == "unknown":
        # No link, or an extension the table does not know: try the granule ID,
        # which for these providers is the filename.
        file_format = _format_from_name(granule_id)

    return GranuleRecord(
        dataset_name=dataset.name,
        product_short_name=short_name,
        collection_version=version,
        cmr_concept_id=concept_id,
        granule_id=granule_id,
        observation_date=observation_date,
        temporal_range=temporal,
        spatial_extent=extent,
        download_url=url,
        access_metadata={
            "provider_id": str(meta.get("provider-id") or dataset.provider or ""),
            "granule_concept_id": str(meta.get("concept-id") or ""),
            "native_id": str(meta.get("native-id") or ""),
        },
        file_format=file_format,
        file_size_mb=size_mb,
        search_status="ok" if complete else "incomplete",
    )


def _format_from_name(name: str) -> str:
    """Fallback: the granule ID is usually the filename."""
    if not name:
        return "unknown"
    return _FORMAT_BY_SUFFIX.get(PurePosixPath(name.split("?", 1)[0]).suffix.lower(), "unknown")


def summarise(records: Sequence[GranuleRecord]) -> dict[str, Any]:
    """Aggregate a discovered set for the report and the manifest.

    The numbers are deliberately blunt: how many, how big, how many are
    global, and the date span actually covered. Anything cleverer belongs in
    the analysis phase, not in discovery.
    """
    if not records:
        return {
            "count": 0,
            "total_size_mb": 0.0,
            "global_extent_count": 0,
            "formats": {},
            "first_date": None,
            "last_date": None,
            "incomplete_count": 0,
        }

    dates = sorted(r.observation_date for r in records if r.observation_date)
    formats: dict[str, int] = {}
    for record in records:
        formats[record.file_format] = formats.get(record.file_format, 0) + 1

    return {
        "count": len(records),
        "total_size_mb": round(
            sum(r.file_size_mb for r in records if r.file_size_mb is not None), 3
        ),
        "global_extent_count": sum(
            1 for r in records if r.spatial_extent is not None and r.spatial_extent.is_global
        ),
        "formats": formats,
        "first_date": dates[0] if dates else None,
        "last_date": dates[-1] if dates else None,
        "incomplete_count": sum(1 for r in records if r.search_status != "ok"),
    }
