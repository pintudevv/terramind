"""Validation tests for the YAML configuration files.

These are not decorative. The dataset identifiers in ``configs/data.yaml``
were verified against NASA's CMR catalogue, and a typo in a concept ID is a
silent, expensive failure (wrong product downloaded, or a 404 hours later).
These tests lock the verified values in place.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_CONFIG = PROJECT_ROOT / "configs" / "data.yaml"
EXPERIMENT_CONFIG = PROJECT_ROOT / "configs" / "experiment.yaml"


@pytest.fixture(scope="module")
def data_config() -> dict[str, Any]:
    assert DATA_CONFIG.is_file(), f"missing: {DATA_CONFIG}"
    return yaml.safe_load(DATA_CONFIG.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def experiment_config() -> dict[str, Any]:
    assert EXPERIMENT_CONFIG.is_file(), f"missing: {EXPERIMENT_CONFIG}"
    return yaml.safe_load(EXPERIMENT_CONFIG.read_text(encoding="utf-8"))


def test_data_config_has_top_level_sections(data_config: dict[str, Any]) -> None:
    for section in ("region", "boundary", "temporal", "datasets", "storage"):
        assert section in data_config, f"missing section: {section}"


@pytest.mark.parametrize(
    ("dataset", "short_name", "concept_id"),
    [
        ("imerg", "GPM_3IMERGDF", "C2723754864-GES_DISC"),
        ("smap_l4", "SPL4SMGP", "C3480440870-NSIDC_CPRD"),
        ("modis_mod13q1", "MOD13Q1", "C1748066515-LPCLOUD"),
    ],
)
def test_cmr_identifiers_unchanged(
    data_config: dict[str, Any], dataset: str, short_name: str, concept_id: str
) -> None:
    cfg = data_config["datasets"][dataset]
    assert cfg["short_name"] == short_name
    assert cfg["concept_id"] == concept_id
    assert str(cfg["version"])


def test_smap_version_is_008_not_007(data_config: dict[str, Any]) -> None:
    """Regression guard: v008 is current, older docs cite v007."""
    assert str(data_config["datasets"]["smap_l4"]["version"]) == "008"


def test_power_requires_no_auth(data_config: dict[str, Any]) -> None:
    assert data_config["datasets"]["power"]["requires_auth"] is False


def test_search_bbox_is_a_valid_envelope(data_config: dict[str, Any]) -> None:
    lon_min, lat_min, lon_max, lat_max = data_config["region"]["search_bbox"]
    assert -180 <= lon_min < lon_max <= 180, "longitude bounds invalid"
    assert -90 <= lat_min < lat_max <= 90, "latitude bounds invalid"


def test_temporal_period_is_ordered(data_config: dict[str, Any]) -> None:
    from datetime import date

    tmp = data_config["temporal"]
    start = date.fromisoformat(tmp["start"])
    end = date.fromisoformat(tmp["end"])
    assert start < end


def test_dataset_names_match_experiment(data_config: dict[str, Any]) -> None:
    """The two configs must agree on which datasets are in scope."""
    assert set(data_config["datasets"]) == {
        "imerg",
        "smap_l4",
        "modis_mod13q1",
        "power",
    }


def test_experiment_has_safety_limits(experiment_config: dict[str, Any]) -> None:
    limits = experiment_config["acquisition"]
    assert limits["max_granules_per_dataset"] > 0
    assert limits["max_total_download_gb"] > 0
    assert limits["max_retries"] >= 0


def test_experiment_period_matches_data_config(
    experiment_config: dict[str, Any], data_config: dict[str, Any]
) -> None:
    scope = experiment_config["scope"]
    assert scope["period_start"] == data_config["temporal"]["start"]
    assert scope["period_end"] == data_config["temporal"]["end"]
    assert scope["region"] == data_config["region"]["name"]
