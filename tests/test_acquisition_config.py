"""Validation tests for the Phase 2 configuration, manifest and record models.

The identifiers in ``configs/data.yaml`` were verified against live NASA
catalogues, so the first block of tests freezes them: if someone edits a
concept ID by hand, these fail before a discovery run can quietly query the
wrong collection.

The second block drives the loader with deliberately broken YAML. Each test
asserts the *message*, not just the exception type, because these strings are
what a user sees when their config is wrong.
"""

from __future__ import annotations

import copy
import json
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from terramind.acquisition.config import (
    ConfigError,
    DataConfig,
    DatasetConfig,
    load_data_config,
)
from terramind.acquisition.manifest import manifest_filename, write_manifest
from terramind.acquisition.models import (
    GLOBAL_EXTENT_TOLERANCE_DEG,
    GranuleRecord,
    SearchManifest,
    SpatialExtent,
    utc_now_iso,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_CONFIG = PROJECT_ROOT / "configs" / "data.yaml"


# ---------------------------------------------------------------------------
# The real catalogue, as committed
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def config() -> DataConfig:
    assert DATA_CONFIG.is_file(), f"missing: {DATA_CONFIG}"
    return load_data_config(DATA_CONFIG)


def test_window_is_the_verified_monsoon_period(config: DataConfig) -> None:
    assert config.window.start == date(2023, 6, 1)
    assert config.window.end == date(2023, 8, 31)


def test_window_renders_both_cmr_forms(config: DataConfig) -> None:
    assert config.window.cmr_temporal() == ("2023-06-01T00:00:00Z,2023-08-31T23:59:59Z")
    assert config.window.as_tuple() == ("2023-06-01", "2023-08-31")


def test_region_envelope_and_centre(config: DataConfig) -> None:
    region = config.region
    assert region.search_bbox == (68.1, 20.1, 74.5, 24.7)
    assert region.bounding_box == region.search_bbox
    assert region.crs == "EPSG:4326"
    # POWER is a point API, so the envelope is reduced to its midpoint.
    assert region.centre == pytest.approx((71.3, 22.4))


def test_all_four_datasets_are_present(config: DataConfig) -> None:
    assert set(config.datasets) == {
        "imerg",
        "smap_l4",
        "modis_mod13q1",
        "power",
    }
    assert config.dataset("imerg") is config.datasets["imerg"]


@pytest.mark.parametrize(
    ("key", "short_name", "version", "concept_id"),
    [
        ("imerg", "GPM_3IMERGDF", "07", "C2723754864-GES_DISC"),
        ("smap_l4", "SPL4SMGP", "008", "C3480440870-NSIDC_CPRD"),
        ("modis_mod13q1", "MOD13Q1", "061", "C1748066515-LPCLOUD"),
    ],
)
def test_cmr_identifiers_survive_the_round_trip(
    config: DataConfig,
    key: str,
    short_name: str,
    version: str,
    concept_id: str,
) -> None:
    dataset = config.dataset(key)
    assert dataset.require_cmr_identifiers() == (short_name, version, concept_id)


def test_appeears_product_identifier_matches_the_catalogue(config: DataConfig) -> None:
    assert config.dataset("modis_mod13q1").product_and_version == "MOD13Q1.061"


def test_power_is_a_keyless_rest_endpoint(config: DataConfig) -> None:
    power = config.dataset("power")
    assert power.access == "rest-api"
    assert power.requires_auth is False
    assert power.endpoint == "https://power.larc.nasa.gov/api/temporal/daily/point"
    assert set(power.parameters) == {"T2M", "PRECTOTCORR", "ALLSKY_SFC_SW_DWN"}
    # The descriptions travel with the request, so they must not be blank.
    assert all(power.parameters.values())


def test_storage_paths_are_relative_and_complete(config: DataConfig) -> None:
    assert set(config.storage) == {
        "raw",
        "interim",
        "processed",
        "external",
        "manifests",
    }
    assert config.storage["manifests"] == "data/interim/manifests"
    for value in config.storage.values():
        assert not Path(value).is_absolute()


def test_unknown_dataset_lists_the_alternatives(config: DataConfig) -> None:
    with pytest.raises(ConfigError) as caught:
        config.dataset("nope")
    assert str(caught.value) == (
        "unknown dataset 'nope'; available: imerg, modis_mod13q1, power, smap_l4"
    )


# ---------------------------------------------------------------------------
# Broken YAML: every failure names the offending field
# ---------------------------------------------------------------------------


def _base_payload() -> dict[str, Any]:
    """A minimal config that passes validation, for tests to damage."""
    return {
        "region": {
            "name": "gujarat",
            "country": "India",
            "search_bbox": [68.1, 20.1, 74.5, 24.7],
            "crs": "EPSG:4326",
        },
        "temporal": {"start": "2023-06-01", "end": "2023-08-31"},
        "datasets": {
            "imerg": {
                "name": "GPM IMERG Final Precipitation L3",
                "short_name": "GPM_3IMERGDF",
                "concept_id": "C2723754864-GES_DISC",
                "version": "07",
                "access": "earthaccess",
                "requires_auth": True,
            }
        },
        "storage": {"raw": "data/raw", "manifests": "data/interim/manifests"},
    }


def _write_config(tmp_path: Path, payload: Any) -> Path:
    path = tmp_path / "data.yaml"
    path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
    return path


def _broken(tmp_path: Path, mutate: Any) -> Path:
    payload = copy.deepcopy(_base_payload())
    mutate(payload)
    return _write_config(tmp_path, payload)


def test_missing_file_is_reported_with_its_path(tmp_path: Path) -> None:
    missing = tmp_path / "absent.yaml"
    with pytest.raises(ConfigError) as caught:
        load_data_config(missing)
    assert str(caught.value) == f"data config not found: {missing}"


def test_invalid_yaml_is_reported_as_yaml(tmp_path: Path) -> None:
    path = tmp_path / "data.yaml"
    path.write_text("region: [unclosed\n", encoding="utf-8")
    with pytest.raises(ConfigError) as caught:
        load_data_config(path)
    assert str(caught.value).startswith(f"data config is not valid YAML: {path}")


def test_root_must_be_a_mapping(tmp_path: Path) -> None:
    path = _write_config(tmp_path, ["not", "a", "mapping"])
    with pytest.raises(ConfigError) as caught:
        load_data_config(path)
    assert str(caught.value) == "data config must be a mapping, got list"


def test_region_must_be_a_mapping(tmp_path: Path) -> None:
    path = _broken(tmp_path, lambda p: p.__setitem__("region", "gujarat"))
    with pytest.raises(ConfigError) as caught:
        load_data_config(path)
    assert str(caught.value) == "region must be a mapping, got str"


def test_region_name_must_not_be_blank(tmp_path: Path) -> None:
    path = _broken(tmp_path, lambda p: p["region"].__setitem__("name", "  "))
    with pytest.raises(ConfigError) as caught:
        load_data_config(path)
    assert str(caught.value) == "region.name must not be empty"


@pytest.mark.parametrize(
    ("bbox", "message"),
    [
        (
            [68.1, 20.1, 74.5],
            "region.search_bbox must be a list of four numbers",
        ),
        (
            [68.1, 20.1, "east", 24.7],
            "region.search_bbox must contain only numbers",
        ),
        (
            [74.5, 20.1, 68.1, 24.7],
            "region.search_bbox longitude bounds are invalid: west=74.5, east=68.1",
        ),
        (
            [68.1, 24.7, 74.5, 20.1],
            "region.search_bbox latitude bounds are invalid: south=24.7, north=20.1",
        ),
    ],
)
def test_bad_bounding_boxes(
    tmp_path: Path,
    bbox: list[Any],
    message: str,
) -> None:
    path = _broken(tmp_path, lambda p: p["region"].__setitem__("search_bbox", bbox))
    with pytest.raises(ConfigError) as caught:
        load_data_config(path)
    assert str(caught.value) == message


def test_temporal_start_is_required(tmp_path: Path) -> None:
    path = _broken(tmp_path, lambda p: p["temporal"].pop("start"))
    with pytest.raises(ConfigError) as caught:
        load_data_config(path)
    assert str(caught.value) == "temporal.start is required"


def test_date_must_be_iso(tmp_path: Path) -> None:
    path = _broken(tmp_path, lambda p: p["temporal"].__setitem__("start", "01/06/2023"))
    with pytest.raises(ConfigError) as caught:
        load_data_config(path)
    assert str(caught.value) == (
        "temporal.start must be an ISO date (YYYY-MM-DD), got '01/06/2023'"
    )


@pytest.mark.parametrize(
    ("start", "end"),
    [("2023-08-31", "2023-06-01"), ("2023-06-01", "2023-06-01")],
)
def test_window_must_be_ordered_and_non_empty(
    tmp_path: Path,
    start: str,
    end: str,
) -> None:
    def mutate(payload: dict[str, Any]) -> None:
        payload["temporal"]["start"] = start
        payload["temporal"]["end"] = end

    path = _broken(tmp_path, mutate)
    with pytest.raises(ConfigError) as caught:
        load_data_config(path)
    assert str(caught.value) == (f"temporal window is not ordered: start={start} end={end}")


def test_datasets_must_not_be_empty(tmp_path: Path) -> None:
    path = _broken(tmp_path, lambda p: p.__setitem__("datasets", {}))
    with pytest.raises(ConfigError) as caught:
        load_data_config(path)
    assert str(caught.value) == "datasets must contain at least one entry"


def test_requires_auth_must_be_boolean(tmp_path: Path) -> None:
    path = _broken(
        tmp_path,
        lambda p: p["datasets"]["imerg"].__setitem__("requires_auth", "yes"),
    )
    with pytest.raises(ConfigError) as caught:
        load_data_config(path)
    assert str(caught.value) == "datasets.imerg.requires_auth must be true or false"


def test_dataset_must_be_a_mapping(tmp_path: Path) -> None:
    path = _broken(tmp_path, lambda p: p["datasets"].__setitem__("imerg", "imerg"))
    with pytest.raises(ConfigError) as caught:
        load_data_config(path)
    assert str(caught.value) == "datasets.imerg must be a mapping, got str"


def test_dataset_name_is_required(tmp_path: Path) -> None:
    path = _broken(tmp_path, lambda p: p["datasets"]["imerg"].pop("name"))
    with pytest.raises(ConfigError) as caught:
        load_data_config(path)
    assert str(caught.value) == "datasets.imerg.name is required"


@pytest.mark.parametrize(
    ("endpoint", "parameters", "message"),
    [
        (
            None,
            None,
            "dataset 'power' uses a REST API but has no endpoint and parameters in data.yaml",
        ),
        (
            "https://power.larc.nasa.gov/api/temporal/daily/point",
            None,
            "dataset 'power' uses a REST API but has no parameters in data.yaml",
        ),
    ],
)
def test_rest_api_requires_endpoint_and_parameters(
    tmp_path: Path,
    endpoint: str | None,
    parameters: dict[str, str] | None,
    message: str,
) -> None:
    def mutate(payload: dict[str, Any]) -> None:
        payload["datasets"]["power"] = {"name": "POWER", "access": "rest-api"}
        if endpoint is not None:
            payload["datasets"]["power"]["endpoint"] = endpoint
        if parameters is not None:
            payload["datasets"]["power"]["parameters"] = parameters

    path = _broken(tmp_path, mutate)
    with pytest.raises(ConfigError) as caught:
        load_data_config(path)
    assert str(caught.value) == message


def test_endpoint_must_use_https(tmp_path: Path) -> None:
    def mutate(payload: dict[str, Any]) -> None:
        payload["datasets"]["power"] = {
            "name": "POWER",
            "access": "rest-api",
            "endpoint": "http://power.larc.nasa.gov/api/temporal/daily/point",
            "parameters": {"T2M": "temperature"},
        }

    path = _broken(tmp_path, mutate)
    with pytest.raises(ConfigError) as caught:
        load_data_config(path)
    assert str(caught.value) == (
        "datasets.power.endpoint must be an https URL, "
        "got 'http://power.larc.nasa.gov/api/temporal/daily/point'"
    )


def test_optional_identifiers_may_be_absent(tmp_path: Path) -> None:
    def mutate(payload: dict[str, Any]) -> None:
        payload["datasets"]["power"] = {
            "name": "POWER",
            "access": "rest-api",
            "endpoint": "https://example.test/point",
            "parameters": {"T2M": ""},
        }

    path = _broken(tmp_path, mutate)
    loaded = load_data_config(path)
    power = loaded.dataset("power")
    assert power.short_name is None
    assert power.concept_id is None
    assert power.version is None
    assert power.requires_auth is False
    # An empty description is allowed: only the name is sent to the API.
    assert power.parameters == {"T2M": ""}


# ---------------------------------------------------------------------------
# DatasetConfig guards used by the CMR and AppEEARS code paths
# ---------------------------------------------------------------------------


def _dataset(**overrides: Any) -> DatasetConfig:
    fields: dict[str, Any] = {
        "key": "sample",
        "name": "Sample",
        "short_name": "SAMPLE",
        "concept_id": "C1-TEST",
        "version": "001",
        "provider": "TEST",
        "access": "earthaccess",
        "requires_auth": False,
    }
    fields.update(overrides)
    return DatasetConfig(**fields)


def test_cmr_guard_names_every_missing_field() -> None:
    dataset = _dataset(short_name=None, concept_id=None, version=None)
    with pytest.raises(ConfigError) as caught:
        dataset.require_cmr_identifiers()
    assert str(caught.value) == (
        "dataset 'sample' cannot be searched in CMR: "
        "short_name and version and concept_id missing from data.yaml"
    )


def test_appeears_guard_rejects_a_half_identifier() -> None:
    dataset = _dataset(short_name="MOD13Q1", version=None)
    with pytest.raises(ConfigError) as caught:
        _ = dataset.product_and_version
    assert str(caught.value) == (
        "dataset 'sample' has no short_name/version pair, so it has no AppEEARS product identifier"
    )


# ---------------------------------------------------------------------------
# Manifests: deterministic names, atomic writes, honest OK flag
# ---------------------------------------------------------------------------


def _manifest(**overrides: Any) -> SearchManifest:
    fields: dict[str, Any] = {
        "source": "cmr",
        "dataset_key": "imerg",
        "dataset_name": "GPM IMERG Final Precipitation L3",
        "generated_at": "2023-06-01T12:34:56+00:00",
        "search_parameters": {"short_name": "GPM_3IMERGDF"},
        "results": [{"granule_id": "G-1"}],
        "errors": (),
    }
    fields.update(overrides)
    return SearchManifest(**fields)


def test_manifest_filename_is_stable_and_readable() -> None:
    assert manifest_filename(_manifest()) == "cmr__imerg__20230601T123456Z.json"


def test_manifest_filename_scrubs_unsafe_characters() -> None:
    manifest = _manifest(source="AppEEARS/api", dataset_key="modis mod13q1")
    assert manifest_filename(manifest) == ("AppEEARS-api__modis-mod13q1__20230601T123456Z.json")


def test_manifest_filename_survives_an_unparseable_timestamp() -> None:
    manifest = _manifest(generated_at="not a timestamp")
    assert manifest_filename(manifest) == "cmr__imerg__not-a-timestamp.json"


def test_write_manifest_creates_directories_and_valid_json(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "manifests"
    written = write_manifest(_manifest(), target)

    assert written.parent == target
    assert written.is_file()
    payload = json.loads(written.read_text(encoding="utf-8"))
    assert payload["source"] == "cmr"
    assert payload["dataset_key"] == "imerg"
    assert payload["result_count"] == 1
    assert payload["errors"] == []
    assert payload["results"] == [{"granule_id": "G-1"}]
    # The temporary file used for the atomic replace must not survive.
    assert list(target.glob(".manifest-*.tmp")) == []


def test_write_manifest_overwrites_cleanly(tmp_path: Path) -> None:
    first = write_manifest(_manifest(), tmp_path)
    second = write_manifest(_manifest(results=[{"granule_id": "G-2"}]), tmp_path)
    assert first == second
    payload = json.loads(second.read_text(encoding="utf-8"))
    assert payload["results"] == [{"granule_id": "G-2"}]


@pytest.mark.parametrize(
    ("results", "errors", "expected"),
    [
        ([{"granule_id": "G-1"}], (), True),
        ([], (), False),
        ([{"granule_id": "G-1"}], ("CMR timed out",), False),
    ],
)
def test_manifest_ok_requires_results_and_no_errors(
    results: list[dict[str, Any]],
    errors: tuple[str, ...],
    expected: bool,
) -> None:
    assert _manifest(results=results, errors=errors).ok is expected


def test_manifest_create_stamps_utc_and_copies_inputs() -> None:
    params = {"short_name": "GPM_3IMERGDF"}
    results = [{"granule_id": "G-1"}]
    manifest = SearchManifest.create(
        source="cmr",
        dataset_key="imerg",
        dataset_name="IMERG",
        search_parameters=params,
        results=results,
    )

    assert manifest.generated_at.endswith("+00:00")
    datetime.fromisoformat(manifest.generated_at)  # parses
    assert manifest.search_parameters == params
    assert manifest.search_parameters is not params
    assert manifest.results == tuple(results)
    assert manifest.errors == ()


# ---------------------------------------------------------------------------
# Record models
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("extent", "expected"),
    [
        ((-180.0, -90.0, 180.0, 90.0), True),
        # CMR rounds global footprints inward by a fraction of a degree.
        ((-179.95, -89.95, 179.95, 89.95), True),
        ((-179.8, -90.0, 180.0, 90.0), False),
        ((68.1, 20.1, 74.5, 24.7), False),
    ],
)
def test_global_extent_tolerance(
    extent: tuple[float, float, float, float],
    expected: bool,
) -> None:
    assert SpatialExtent(*extent).is_global is expected
    assert pytest.approx(0.1) == GLOBAL_EXTENT_TOLERANCE_DEG


def _record(**overrides: Any) -> GranuleRecord:
    fields: dict[str, Any] = {
        "dataset_name": "GPM IMERG Final Precipitation L3",
        "product_short_name": "GPM_3IMERGDF",
        "collection_version": "07",
        "cmr_concept_id": "C2723754864-GES_DISC",
        "granule_id": "G2834720842-GES_DISC",
        "observation_date": "2023-06-01",
        "temporal_range": {
            "begin": "2023-06-01T00:00:00.000Z",
            "end": "2023-06-01T23:59:59.999Z",
        },
        "spatial_extent": SpatialExtent(-180.0, -90.0, 180.0, 90.0),
        "download_url": "https://example.test/granule.nc4",
        "access_metadata": {"provider_id": "GES_DISC"},
        "file_format": "NetCDF-4",
        "file_size_mb": 32.129,
        "search_status": "ok",
    }
    fields.update(overrides)
    return GranuleRecord(**fields)


def test_granule_dict_has_the_agreed_key_order() -> None:
    payload = _record().to_dict()
    assert list(payload) == [
        "dataset_name",
        "product_short_name",
        "collection_version",
        "cmr_concept_id",
        "granule_id",
        "observation_date",
        "temporal_range",
        "spatial_extent",
        "spatial_extent_is_global",
        "download_url",
        "access_metadata",
        "file_format",
        "file_size_mb",
        "search_status",
    ]
    assert payload["spatial_extent"] == {
        "west": -180.0,
        "south": -90.0,
        "east": 180.0,
        "north": 90.0,
    }
    assert payload["spatial_extent_is_global"] is True


def test_granule_dict_handles_absent_optional_fields() -> None:
    payload = _record(
        temporal_range=None,
        spatial_extent=None,
        download_url=None,
        file_size_mb=None,
    ).to_dict()
    assert payload["temporal_range"] is None
    assert payload["spatial_extent"] is None
    assert payload["spatial_extent_is_global"] is None
    assert payload["download_url"] is None
    assert payload["file_size_mb"] is None


def test_utc_now_is_second_precision_with_a_timezone() -> None:
    stamp = utc_now_iso()
    moment = datetime.fromisoformat(stamp)
    assert moment.tzinfo is not None
    assert moment.microsecond == 0
    assert moment.utcoffset().total_seconds() == 0  # type: ignore[union-attr]
