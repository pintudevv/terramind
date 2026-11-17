"""Load and validate ``configs/data.yaml`` for Phase 2 discovery.

Why this module exists
----------------------
The discovery code must never carry its own copy of a bounding box, a date
range, or a NASA concept ID. Those values live in one place, ``data.yaml``,
and every discovery call reads them from here. A typo in a concept ID is a
silent, expensive failure: CMR will happily return granules for the wrong
product, or nothing at all, and the mistake only surfaces much later.

Validation is intentionally strict
----------------------------------
The checks below are not decorative. They reject a bounding box with swapped
longitudes, a backwards time window, or a dataset entry without the
identifier its access route needs. Failing at load time with a readable
message is far cheaper than failing during a multi-gigabyte download.

This module touches no network and no credentials.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Final

import yaml

#: ``src/terramind/acquisition/config.py`` -> repository root.
REPO_ROOT: Final[Path] = Path(__file__).resolve().parents[3]

#: The single source of truth for region, window and dataset identifiers.
DEFAULT_DATA_CONFIG: Final[Path] = REPO_ROOT / "configs" / "data.yaml"


class ConfigError(ValueError):
    """``data.yaml`` is missing, malformed, or internally inconsistent."""


@dataclass(frozen=True, slots=True)
class RegionConfig:
    """The rectangular search envelope and its coordinate reference system."""

    name: str
    country: str
    search_bbox: tuple[float, float, float, float]
    """``(west, south, east, north)`` in WGS84 degrees.

    This is a CMR query envelope, **not** the Gujarat state boundary.
    """

    crs: str

    @property
    def bounding_box(self) -> tuple[float, float, float, float]:
        """Alias matching the argument name used by ``earthaccess``."""
        return self.search_bbox

    @property
    def centre(self) -> tuple[float, float]:
        """Point used for NASA POWER, which is a point API, not a grid."""
        west, south, east, north = self.search_bbox
        return ((west + east) / 2.0, (south + north) / 2.0)


@dataclass(frozen=True, slots=True)
class SearchWindow:
    """Closed date interval used as the temporal search filter."""

    start: date
    end: date

    def cmr_temporal(self) -> str:
        """CMR's ``start,end`` temporal string, with full-day endpoints."""
        return f"{self.start.isoformat()}T00:00:00Z,{self.end.isoformat()}T23:59:59Z"

    def as_tuple(self) -> tuple[str, str]:
        """The ``(start, end)`` form ``earthaccess.search_data`` accepts."""
        return (self.start.isoformat(), self.end.isoformat())


@dataclass(frozen=True, slots=True)
class DatasetConfig:
    """One dataset entry from ``data.yaml``.

    Not every dataset has every field: NASA POWER is an API with no CMR
    concept ID or short name, so those fields are ``None`` rather than being
    filled with a plausible-looking placeholder.
    """

    key: str
    name: str
    short_name: str | None
    concept_id: str | None
    version: str | None
    provider: str | None
    access: str | None
    requires_auth: bool
    endpoint: str | None = None
    parameters: Mapping[str, str] = field(default_factory=dict)
    """Named parameters and their descriptions, as written in ``data.yaml``.

    Only NASA POWER has this. It is kept as a mapping so a discovery run asks
    for exactly the parameters the catalogue promises, instead of carrying a
    second hard-coded list that can drift out of sync.
    """

    @property
    def product_and_version(self) -> str:
        """``SHORT_NAME.VERSION`` - the key AppEEARS uses (e.g. ``MOD13Q1.061``)."""
        if not self.short_name or not self.version:
            raise ConfigError(
                f"dataset '{self.key}' has no short_name/version pair, "
                "so it has no AppEEARS product identifier"
            )
        return f"{self.short_name}.{self.version}"

    def require_cmr_identifiers(self) -> tuple[str, str, str]:
        """Return ``(short_name, version, concept_id)`` or explain what is missing."""
        missing = [
            label
            for label, value in (
                ("short_name", self.short_name),
                ("version", self.version),
                ("concept_id", self.concept_id),
            )
            if not value
        ]
        if missing:
            raise ConfigError(
                f"dataset '{self.key}' cannot be searched in CMR: "
                f"{' and '.join(missing)} missing from data.yaml"
            )
        # The None checks above are what make these casts safe.
        return (self.short_name or "", self.version or "", self.concept_id or "")


@dataclass(frozen=True, slots=True)
class DataConfig:
    """Validated view of ``configs/data.yaml``."""

    region: RegionConfig
    window: SearchWindow
    datasets: Mapping[str, DatasetConfig]
    storage: Mapping[str, str]

    def dataset(self, key: str) -> DatasetConfig:
        try:
            return self.datasets[key]
        except KeyError as exc:
            available = ", ".join(sorted(self.datasets))
            raise ConfigError(f"unknown dataset '{key}'; available: {available}") from exc


def _as_mapping(value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ConfigError(f"{where} must be a mapping, got {type(value).__name__}")
    return value


def _as_text(value: Any, where: str, *, required: bool = True) -> str | None:
    if value is None:
        if required:
            raise ConfigError(f"{where} is required")
        return None
    text = str(value).strip()
    if not text:
        if required:
            raise ConfigError(f"{where} must not be empty")
        return None
    return text


def _parse_bbox(value: Any) -> tuple[float, float, float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise ConfigError("region.search_bbox must be a list of four numbers")
    try:
        west, south, east, north = (float(item) for item in value)
    except (TypeError, ValueError) as exc:
        raise ConfigError("region.search_bbox must contain only numbers") from exc

    if not -180.0 <= west < east <= 180.0:
        raise ConfigError(
            f"region.search_bbox longitude bounds are invalid: west={west}, east={east}"
        )
    if not -90.0 <= south < north <= 90.0:
        raise ConfigError(
            f"region.search_bbox latitude bounds are invalid: south={south}, north={north}"
        )
    return (west, south, east, north)


def _parse_date(value: Any, where: str) -> date:
    text = _as_text(value, where)
    assert text is not None  # required=True
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise ConfigError(f"{where} must be an ISO date (YYYY-MM-DD), got '{text}'") from exc


def _parse_parameters(value: Any, where: str) -> dict[str, str]:
    """Parse a ``name: description`` mapping of API parameters.

    Empty descriptions are allowed: the *name* is what the request sends, and
    the description is documentation. The name, however, must be present and
    unique, because a duplicate would silently send one parameter twice.
    """
    if value is None:
        return {}
    entry = _as_mapping(value, where)

    parameters: dict[str, str] = {}
    for raw_name, raw_description in entry.items():
        name = _as_text(raw_name, f"{where} name")
        assert name is not None  # required=True
        if name in parameters:
            raise ConfigError(f"{where} names '{name}' more than once")
        parameters[name] = "" if raw_description is None else str(raw_description).strip()
    return parameters


def _parse_dataset(key: str, value: Any) -> DatasetConfig:
    entry = _as_mapping(value, f"datasets.{key}")
    requires_auth = entry.get("requires_auth", False)
    if not isinstance(requires_auth, bool):
        raise ConfigError(f"datasets.{key}.requires_auth must be true or false")

    access = _as_text(entry.get("access"), f"datasets.{key}.access", required=False)
    endpoint = _as_text(entry.get("endpoint"), f"datasets.{key}.endpoint", required=False)
    parameters = _parse_parameters(entry.get("parameters"), f"datasets.{key}.parameters")

    if endpoint is not None and not endpoint.startswith("https://"):
        raise ConfigError(f"datasets.{key}.endpoint must be an https URL, got '{endpoint}'")
    if access == "rest-api":
        missing = [
            label
            for label, present in (("endpoint", endpoint), ("parameters", parameters))
            if not present
        ]
        if missing:
            raise ConfigError(
                f"dataset '{key}' uses a REST API but has no {' and '.join(missing)} in data.yaml"
            )

    return DatasetConfig(
        key=key,
        name=_as_text(entry.get("name"), f"datasets.{key}.name") or key,
        short_name=_as_text(entry.get("short_name"), f"datasets.{key}.short_name", required=False),
        concept_id=_as_text(entry.get("concept_id"), f"datasets.{key}.concept_id", required=False),
        version=_as_text(entry.get("version"), f"datasets.{key}.version", required=False),
        provider=_as_text(entry.get("provider"), f"datasets.{key}.provider", required=False),
        access=access,
        requires_auth=requires_auth,
        endpoint=endpoint,
        parameters=parameters,
    )


def load_data_config(path: Path | None = None) -> DataConfig:
    """Read, validate and return the data catalogue.

    Parameters
    ----------
    path:
        Override for the config file. Tests use this; production callers
        should leave it unset so :data:`DEFAULT_DATA_CONFIG` is used.

    Raises
    ------
    ConfigError
        If the file is missing, is not valid YAML, or fails any validation.
    """
    config_path = DEFAULT_DATA_CONFIG if path is None else path
    if not config_path.is_file():
        raise ConfigError(f"data config not found: {config_path}")

    try:
        payload = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"data config is not valid YAML: {config_path}\n{exc}") from exc

    root = _as_mapping(payload, "data config")

    region_entry = _as_mapping(root.get("region"), "region")
    region = RegionConfig(
        name=_as_text(region_entry.get("name"), "region.name") or "unknown",
        country=_as_text(region_entry.get("country"), "region.country") or "unknown",
        search_bbox=_parse_bbox(region_entry.get("search_bbox")),
        crs=_as_text(region_entry.get("crs"), "region.crs") or "EPSG:4326",
    )

    temporal_entry = _as_mapping(root.get("temporal"), "temporal")
    window = SearchWindow(
        start=_parse_date(temporal_entry.get("start"), "temporal.start"),
        end=_parse_date(temporal_entry.get("end"), "temporal.end"),
    )
    if window.start >= window.end:
        raise ConfigError(f"temporal window is not ordered: start={window.start} end={window.end}")

    datasets_entry = _as_mapping(root.get("datasets"), "datasets")
    if not datasets_entry:
        raise ConfigError("datasets must contain at least one entry")
    datasets = {key: _parse_dataset(key, value) for key, value in datasets_entry.items()}

    storage_entry = _as_mapping(root.get("storage"), "storage")
    storage = {key: str(value) for key, value in storage_entry.items()}

    return DataConfig(region=region, window=window, datasets=datasets, storage=storage)
