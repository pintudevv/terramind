"""Tests for cross-dataset compatibility assessment."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from terramind.inspection.compatibility import (
    CompatibilityAssessment,
    QualityCompatibility,
    SemanticCompatibility,
    SpatialCompatibility,
    TemporalCompatibility,
    assess_compatibility,
    assess_quality_compatibility,
    assess_semantic_compatibility,
    assess_spatial_compatibility,
    assess_temporal_compatibility,
    write_assessment_json,
    write_assessment_markdown,
)


@pytest.fixture
def sample_smap_inventory() -> dict:
    """Create a sample SMAP inventory for testing."""
    from datetime import date, timedelta

    granules = []
    start_date = date(2023, 6, 1)
    for i in range(92):
        d = start_date + timedelta(days=i)
        granules.append(
            {
                "granule_id": f"SMAP_L4_SM_gph_{d.strftime('%Y%m%d')}T103000_Vv8010_001.h5",
                "grid": {
                    "projection": "lambert_cylindrical_equal_area",
                    "x_size": 3856,
                    "y_size": 1624,
                    "resolution_m": 9000.0,
                    "cell_lat_min": -85.04456,
                    "cell_lat_max": 85.04456,
                    "cell_lon_min": -180.0,
                    "cell_lon_max": 180.0,
                },
                "temporal_coverage": {
                    "range_beginning": f"{d.isoformat()}T09:00:00.000Z",
                    "range_ending": f"{d.isoformat()}T12:00:00.000Z",
                },
                "variables": {
                    "Geophysical_Data/sm_surface": {
                        "long_name": "Top layer soil moisture",
                        "units": "m3 m-3",
                    },
                    "Geophysical_Data/sm_rootzone": {
                        "long_name": "Root zone soil moisture",
                        "units": "m3 m-3",
                    },
                    "Geophysical_Data/sm_profile": {
                        "long_name": "Total profile soil moisture",
                        "units": "m3 m-3",
                    },
                    "Geophysical_Data/leaf_area_index": {"long_name": "LAI", "units": "m2 m-2"},
                },
                "sampling_stats": {
                    "sm_surface": {"valid_fraction_mean": 0.95},
                    "sm_rootzone": {"valid_fraction_mean": 0.96},
                    "sm_profile": {"valid_fraction_mean": 0.94},
                },
            }
        )

    return {
        "inspection_metadata": {
            "granules_inspected": 92,
            "total_variables_discovered": 45,
        },
        "granules": granules,
        "summary": {
            "soil_moisture_summary": {
                "sm_surface": {"valid_fraction_mean": 0.95},
                "sm_rootzone": {"valid_fraction_mean": 0.96},
                "sm_profile": {"valid_fraction_mean": 0.94},
            },
            "common_issues": {},
        },
    }


@pytest.fixture
def sample_modis_inventory() -> dict:
    """Create a sample MODIS inventory for testing."""
    return {
        "inspection_metadata": {
            "composites_inspected": 3,
        },
        "composites": [
            {
                "composite_date": "2023-05-25",
                "ndvi_info": {
                    "width": 3886,
                    "height": 2209,
                    "transform": [231.656, 0, 6879498.87, 0, -231.656, 2746749.44],
                    "crs_wkt": 'PROJCS["Sinusoidal",...]',
                    "pixel_size_m": [231.656, 231.656],
                    "bounds": {
                        "left": 6879498.87,
                        "bottom": 2235020.54,
                        "right": 7779715.48,
                        "top": 2746749.44,
                    },
                },
                "qa_info": {
                    "width": 3886,
                    "height": 2209,
                    "transform": [231.656, 0, 6879498.87, 0, -231.656, 2746749.44],
                    "crs_wkt": 'PROJCS["Sinusoidal",...]',
                },
                "ndvi_stats": {
                    "fill_fraction": 0.02,
                    "scaled_mean": 0.45,
                    "valid_scaled_pixels": 8500000,
                    "total_pixels": 8600000,
                },
                "qa_stats": {
                    "fill_pixels": 100,
                    "total_pixels": 8600000,
                    "bit_field_totals": {
                        "modland_qa": {"produced_good_quality": 8500000},
                        "vi_usefulness": {"best_quality": 8500000},
                    },
                },
            },
            {
                "composite_date": "2023-06-10",
                "ndvi_info": {
                    "width": 3886,
                    "height": 2209,
                    "transform": [231.656, 0, 6879498.87, 0, -231.656, 2746749.44],
                    "crs_wkt": 'PROJCS["Sinusoidal",...]',
                    "pixel_size_m": [231.656, 231.656],
                    "bounds": {
                        "left": 6879498.87,
                        "bottom": 2235020.54,
                        "right": 7779715.48,
                        "top": 2746749.44,
                    },
                },
                "qa_info": {
                    "width": 3886,
                    "height": 2209,
                    "transform": [231.656, 0, 6879498.87, 0, -231.656, 2746749.44],
                    "crs_wkt": 'PROJCS["Sinusoidal",...]',
                },
                "ndvi_stats": {
                    "fill_fraction": 0.03,
                    "scaled_mean": 0.42,
                    "valid_scaled_pixels": 8400000,
                    "total_pixels": 8600000,
                },
                "qa_stats": {
                    "fill_pixels": 200,
                    "total_pixels": 8600000,
                    "bit_field_totals": {
                        "modland_qa": {"produced_good_quality": 8400000},
                        "vi_usefulness": {"best_quality": 8400000},
                    },
                },
            },
            {
                "composite_date": "2023-06-26",
                "ndvi_info": {
                    "width": 3886,
                    "height": 2209,
                    "transform": [231.656, 0, 6879498.87, 0, -231.656, 2746749.44],
                    "crs_wkt": 'PROJCS["Sinusoidal",...]',
                    "pixel_size_m": [231.656, 231.656],
                    "bounds": {
                        "left": 6879498.87,
                        "bottom": 2235020.54,
                        "right": 7779715.48,
                        "top": 2746749.44,
                    },
                },
                "qa_info": {
                    "width": 3886,
                    "height": 2209,
                    "transform": [231.656, 0, 6879498.87, 0, -231.656, 2746749.44],
                    "crs_wkt": 'PROJCS["Sinusoidal",...]',
                },
                "ndvi_stats": {
                    "fill_fraction": 0.01,
                    "scaled_mean": 0.38,
                    "valid_scaled_pixels": 8550000,
                    "total_pixels": 8600000,
                },
                "qa_stats": {
                    "fill_pixels": 50,
                    "total_pixels": 8600000,
                    "bit_field_totals": {
                        "modland_qa": {"produced_good_quality": 8550000},
                        "vi_usefulness": {"best_quality": 8550000},
                    },
                },
            },
        ],
        "summary": {
            "composite_dates": ["2023-05-25", "2023-06-10", "2023-06-26"],
            "ndvi_summary": {
                "mean_of_scaled_means": 0.4167,
                "fill_fraction_mean": 0.02,
                "valid_scaled_fraction_mean": 0.98,
            },
            "qa_summary": {
                "total_pixels": 25800000,
                "total_fill_pixels": 350,
                "fill_fraction": 0.0000136,
                "bit_field_totals": {
                    "modland_qa": {"produced_good_quality": 25450000},
                    "vi_usefulness": {"best_quality": 25450000},
                },
            },
            "common_issues": {},
        },
    }


@pytest.fixture
def inventory_files(sample_smap_inventory, sample_modis_inventory) -> tuple[Path, Path]:
    """Create temporary inventory files."""
    with tempfile.NamedTemporaryFile(mode="w", suffix="_smap.json", delete=False) as smap_f:
        json.dump(sample_smap_inventory, smap_f)
        smap_path = Path(smap_f.name)

    with tempfile.NamedTemporaryFile(mode="w", suffix="_modis.json", delete=False) as modis_f:
        json.dump(sample_modis_inventory, modis_f)
        modis_path = Path(modis_f.name)

    yield smap_path, modis_path

    smap_path.unlink(missing_ok=True)
    modis_path.unlink(missing_ok=True)


def test_assess_spatial_compatibility(sample_smap_inventory, sample_modis_inventory) -> None:
    result = assess_spatial_compatibility(sample_smap_inventory, sample_modis_inventory)

    assert isinstance(result, SpatialCompatibility)
    assert result.smap_resolution_m == 9000.0
    assert result.modis_resolution_m == 231.656
    assert result.resolution_ratio == pytest.approx(38.84, rel=0.01)
    assert result.crs_match is False
    assert result.geographic_overlap is True
    assert (
        "global" in result.gujarat_coverage_smap.lower()
        or "full" in result.gujarat_coverage_smap.lower()
    )
    assert "subset" in result.gujarat_coverage_modis.lower()
    assert len(result.notes) > 0


def test_assess_temporal_compatibility(sample_smap_inventory, sample_modis_inventory) -> None:
    result = assess_temporal_compatibility(sample_smap_inventory, sample_modis_inventory)

    assert isinstance(result, TemporalCompatibility)
    assert result.smap_interval_hours == 3
    assert result.modis_interval_days == 16
    assert len(result.smap_dates) == 92
    assert len(result.modis_dates) == 3
    assert result.common_date_range["start"] == "2023-06-01"
    assert result.common_date_range["end"] == "2023-06-26"
    assert result.alignment_strategy == "smap_daily_to_modis_composite"
    assert len(result.notes) > 0


def test_assess_semantic_compatibility(sample_smap_inventory, sample_modis_inventory) -> None:
    result = assess_semantic_compatibility(sample_smap_inventory, sample_modis_inventory)

    assert isinstance(result, SemanticCompatibility)
    assert len(result.smap_variables) > 0
    assert "NDVI" in result.modis_variables
    assert "VI_Quality" in result.modis_variables
    assert len(result.common_concepts) > 0
    assert len(result.drought_relevant_pairs) > 0
    # Check first pair structure
    pair = result.drought_relevant_pairs[0]
    assert "smap" in pair
    assert "modis" in pair
    assert "relationship" in pair
    assert len(result.notes) > 0


def test_assess_quality_compatibility(sample_smap_inventory, sample_modis_inventory) -> None:
    result = assess_quality_compatibility(sample_smap_inventory, sample_modis_inventory)

    assert isinstance(result, QualityCompatibility)
    assert 0 <= result.smap_fill_fraction <= 1
    assert 0 <= result.modis_fill_fraction <= 1
    assert 0 <= result.smap_valid_fraction <= 1
    assert 0 <= result.modis_valid_fraction <= 1
    assert result.smap_qa_available is False
    assert result.modis_qa_available is True
    assert result.qa_compatibility == "different_schemes"
    assert len(result.notes) > 0


def test_assess_compatibility(inventory_files) -> None:
    smap_path, modis_path = inventory_files
    result = assess_compatibility(smap_path, modis_path)

    assert isinstance(result, CompatibilityAssessment)
    assert result.overall == "partially_compatible"
    assert len(result.recommendations) > 0
    assert isinstance(result.spatial, SpatialCompatibility)
    assert isinstance(result.temporal, TemporalCompatibility)
    assert isinstance(result.semantic, SemanticCompatibility)
    assert isinstance(result.quality, QualityCompatibility)


def test_write_assessment_markdown(inventory_files) -> None:
    smap_path, modis_path = inventory_files
    assessment = assess_compatibility(smap_path, modis_path)

    with tempfile.NamedTemporaryFile(mode="w", suffix=".md", delete=False) as f:
        output_path = Path(f.name)

    try:
        write_assessment_markdown(assessment, output_path)
        content = output_path.read_text()
        assert "# Cross-Dataset Compatibility Assessment" in content
        assert "partially_compatible" in content.lower()
        assert "Spatial Compatibility" in content
        assert "Temporal Compatibility" in content
        assert "Semantic Compatibility" in content
        assert "Quality" in content
        assert "Recommendations for Phase 6" in content
    finally:
        output_path.unlink(missing_ok=True)


def test_write_assessment_json(inventory_files) -> None:
    smap_path, modis_path = inventory_files
    assessment = assess_compatibility(smap_path, modis_path)

    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        output_path = Path(f.name)

    try:
        write_assessment_json(assessment, output_path)
        with output_path.open() as f:
            data = json.load(f)
        assert "assessment_metadata" in data
        assert "spatial" in data
        assert "temporal" in data
        assert "semantic" in data
        assert "quality" in data
        assert "recommendations" in data
        assert data["assessment_metadata"]["overall"] == "partially_compatible"
    finally:
        output_path.unlink(missing_ok=True)


def test_serialization() -> None:
    """Test that dataclasses serialize to dict correctly."""
    spatial = SpatialCompatibility(
        smap_grid={"projection": "EASE-Grid 2.0"},
        modis_grid={"projection": "Sinusoidal"},
        smap_resolution_m=9000.0,
        modis_resolution_m=231.66,
        resolution_ratio=38.84,
        crs_match=False,
        smap_bounds={"west": -180, "east": 180},
        modis_bounds={"left": 0, "right": 1000000},
        geographic_overlap=True,
        gujarat_coverage_smap="full",
        gujarat_coverage_modis="subset",
        notes=["note1", "note2"],
    )
    d = spatial.to_dict()
    assert d["smap_resolution_m"] == 9000.0
    assert d["crs_match"] is False

    temporal = TemporalCompatibility(
        smap_temporal={"interval_hours": 3},
        modis_temporal={"interval_days": 16},
        smap_interval_hours=3,
        modis_interval_days=16,
        smap_dates=["2023-06-01"],
        modis_dates=["2023-05-25"],
        common_date_range={"start": "2023-06-01", "end": "2023-06-26"},
        alignment_strategy="test",
        notes=["note1"],
    )
    d = temporal.to_dict()
    assert d["smap_interval_hours"] == 3
    assert d["modis_interval_days"] == 16

    semantic = SemanticCompatibility(
        smap_variables={"sm_surface": "surface soil moisture"},
        modis_variables={"NDVI": "vegetation index"},
        common_concepts=["drought"],
        drought_relevant_pairs=[{"smap": "sm", "modis": "ndvi", "relationship": "cause-effect"}],
        notes=["note1"],
    )
    d = semantic.to_dict()
    assert "drought_relevant_pairs" in d

    quality = QualityCompatibility(
        smap_fill_fraction=0.05,
        modis_fill_fraction=0.02,
        smap_valid_fraction=0.95,
        modis_valid_fraction=0.98,
        smap_qa_available=False,
        modis_qa_available=True,
        qa_compatibility="different_schemes",
        notes=["note1"],
    )
    d = quality.to_dict()
    assert d["smap_fill_fraction"] == 0.05


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
