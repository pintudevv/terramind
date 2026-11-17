"""Data model for Phase 2 discovery results.

Two objects live here:

``GranuleRecord``
    One row of a CMR search result, normalised into the fields TerraMind
    actually needs. NASA's Unified Metadata Model (UMM-G) is rich but nested;
    storing the raw JSON in a manifest would make later phases re-learn the
    same six paths. This is the flat, stable shape.

``SearchManifest``
    The envelope written to disk. It records *what was asked* as well as *what
    came back*, so a search can be replayed months later and produce the same
    answer.

A deliberate omission
---------------------
Nothing here invents metadata. If CMR does not report a bounding box, the
field is ``None`` and the granule is marked ``incomplete``. A plausible-looking
guess in a manifest is worse than a visible gap, because the gap is
investigated and the guess is trusted.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final, Literal

#: ``ok``       - every required field was present.
#: ``incomplete`` - the granule was found but at least one field was missing.
SearchStatus = Literal["ok", "incomplete"]

#: A granule covering essentially the whole planet. Used to explain why an
#: area filter did not reduce the result count, instead of calling it a bug.
GLOBAL_EXTENT_TOLERANCE_DEG: Final[float] = 0.1


def utc_now_iso() -> str:
    """Current UTC time as a second-precision ISO-8601 string.

    Manifests are committed as text and compared by eye; microseconds add
    noise without adding meaning.
    """
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass(frozen=True, slots=True)
class SpatialExtent:
    """A bounding rectangle in WGS84 degrees, in the conventional order."""

    west: float
    south: float
    east: float
    north: float

    @property
    def is_global(self) -> bool:
        """True if this rectangle spans the whole globe to within a rounding error.

        IMERG and SMAP L4 both publish global granules. Filtering their CMR
        search by a Gujarat bounding box still returns them, because the
        server matches *any* overlap. Recording this property lets the
        discovery report say so explicitly.
        """
        return (
            self.west <= -180.0 + GLOBAL_EXTENT_TOLERANCE_DEG
            and self.east >= 180.0 - GLOBAL_EXTENT_TOLERANCE_DEG
            and self.south <= -90.0 + GLOBAL_EXTENT_TOLERANCE_DEG
            and self.north >= 90.0 - GLOBAL_EXTENT_TOLERANCE_DEG
        )

    def to_dict(self) -> dict[str, float]:
        return {
            "west": self.west,
            "south": self.south,
            "east": self.east,
            "north": self.north,
        }


@dataclass(frozen=True, slots=True)
class GranuleRecord:
    """One discovered granule, flattened to the fields later phases need.

    Attributes
    ----------
    dataset_name:
        Human-readable product name, e.g. ``"GPM IMERG Final Precipitation L3"``.
    product_short_name / collection_version / cmr_concept_id:
        The three identifiers needed to re-run the search unambiguously.
        CMR concept IDs are version-specific, so all three are recorded.
    granule_id:
        CMR ``GranuleUR`` (the provider's filename-like identifier).
    observation_date:
        ``YYYY-MM-DD`` derived from the granule's temporal extent, or ``None``
        when CMR reports no temporal extent.
    temporal_range:
        The full ``begin``/``end`` timestamps, because a 3-hourly SMAP granule
        and a daily IMERG granule are not distinguishable by date alone.
    spatial_extent:
        The granule's own footprint (not the search bounding box).
    download_url:
        The first ``GET DATA`` HTTPS link, or ``None``.
    access_metadata:
        Provider, granule concept ID and cloud-hosted flag - the bookkeeping
        needed to retrieve the same object again.
    file_format:
        Derived from the filename suffix. CMR reports ``"Not provided"`` in
        ``ArchiveAndDistributionInformation[0].Name`` for both IMERG and SMAP,
        so the suffix is the only reliable signal.
    file_size_mb:
        As reported by ``earthaccess`` (UMM-G ``Size`` is in megabytes).
    search_status:
        ``ok`` only if granule ID, temporal extent, spatial extent, URL and
        size were all present.
    """

    dataset_name: str
    product_short_name: str
    collection_version: str
    cmr_concept_id: str
    granule_id: str
    observation_date: str | None
    temporal_range: Mapping[str, str] | None
    spatial_extent: SpatialExtent | None
    download_url: str | None
    access_metadata: Mapping[str, str]
    file_format: str
    file_size_mb: float | None
    search_status: SearchStatus

    def to_dict(self) -> dict[str, Any]:
        """JSON-safe representation, stable key order for readable diffs."""
        return {
            "dataset_name": self.dataset_name,
            "product_short_name": self.product_short_name,
            "collection_version": self.collection_version,
            "cmr_concept_id": self.cmr_concept_id,
            "granule_id": self.granule_id,
            "observation_date": self.observation_date,
            "temporal_range": dict(self.temporal_range) if self.temporal_range else None,
            "spatial_extent": self.spatial_extent.to_dict() if self.spatial_extent else None,
            "spatial_extent_is_global": self.spatial_extent.is_global
            if self.spatial_extent
            else None,
            "download_url": self.download_url,
            "access_metadata": dict(self.access_metadata),
            "file_format": self.file_format,
            "file_size_mb": self.file_size_mb,
            "search_status": self.search_status,
        }


@dataclass(frozen=True, slots=True)
class SearchManifest:
    """A reproducible record of one discovery request and its outcome.

    ``search_parameters`` is the exact query, including identifiers, bounding
    box, temporal window and result limit. ``errors`` holds human-readable
    failures rather than hiding them, so a source that was down is visible in
    the artefact instead of silently absent from it.
    """

    source: str
    """``"cmr"``, ``"power"`` or ``"appeears"`` - which route was used."""

    dataset_key: str
    """Key in ``configs/data.yaml``, e.g. ``"imerg"``."""

    dataset_name: str
    generated_at: str
    search_parameters: Mapping[str, Any]
    results: Sequence[Mapping[str, Any]]
    errors: Sequence[str] = field(default_factory=tuple)

    @classmethod
    def create(
        cls,
        *,
        source: str,
        dataset_key: str,
        dataset_name: str,
        search_parameters: Mapping[str, Any],
        results: Sequence[Mapping[str, Any]],
        errors: Sequence[str] = (),
    ) -> SearchManifest:
        """Build a manifest stamped with the current UTC time."""
        return cls(
            source=source,
            dataset_key=dataset_key,
            dataset_name=dataset_name,
            generated_at=utc_now_iso(),
            search_parameters=dict(search_parameters),
            results=tuple(results),
            errors=tuple(errors),
        )

    @property
    def ok(self) -> bool:
        """True only if there were no errors and at least one result."""
        return not self.errors and bool(self.results)

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "dataset_key": self.dataset_key,
            "dataset_name": self.dataset_name,
            "generated_at": self.generated_at,
            "search_parameters": dict(self.search_parameters),
            "result_count": len(self.results),
            "results": [dict(item) for item in self.results],
            "errors": list(self.errors),
        }
