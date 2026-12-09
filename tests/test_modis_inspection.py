"""Tests for MODIS GeoTIFF inspection module."""

from __future__ import annotations

import tempfile
from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from terramind.inspection.modis import (
    NDVI_FILL_VALUE,
    NDVI_SCALE_FACTOR,
    QA_BIT_DEFINITIONS,
    QA_FILL_VALUE,
    CompositeInspection,
    NDVISamplingStats,
    QASamplingStats,
    RasterInfo,
    compute_ndvi_stats,
    compute_qa_stats,
    decode_qa_bits,
    extract_raster_info,
    inspect_composite,
    parse_composite_date,
)


@pytest.fixture
def sample_modis_ndvi() -> Path:
    """Create a sample MODIS NDVI GeoTIFF for testing."""
    with tempfile.NamedTemporaryFile(
        suffix="_NDVI_20230610T000000_aid0001.tif", delete=False
    ) as tmp:
        path = Path(tmp.name)

    # MODIS-like sinusoidal grid
    width, height = 100, 100
    transform = from_origin(6879498.87, 2746749.44, 231.656, 231.656)
    crs = rasterio.crs.CRS.from_wkt(
        'PROJCS["Sinusoidal",GEOGCS["WGS 84",DATUM["WGS_1984",'
        'SPHEROID["WGS 84",6371007.181,0]],PRIMEM["Greenwich",0],'
        'UNIT["degree",0.0174532925199433]],PROJECTION["Sinusoidal"],'
        'PARAMETER["longitude_of_center",0],PARAMETER["false_easting",0],'
        'PARAMETER["false_northing",0],UNIT["metre",1]]'
    )

    # Generate test data: mostly valid NDVI, some fill
    data = np.random.randint(2000, 8000, (height, width), dtype=np.int16)
    data[0, 0] = NDVI_FILL_VALUE
    data[10, 10] = NDVI_FILL_VALUE
    data[20, 20] = -500  # Below valid range (scaled: -0.05)
    data[30, 30] = 11000  # Above valid range (scaled: 1.1)

    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=width,
        height=height,
        count=1,
        dtype=np.int16,
        crs=crs,
        transform=transform,
        nodata=NDVI_FILL_VALUE,
    ) as dst:
        dst.write(data, 1)
        dst.scales = [NDVI_SCALE_FACTOR]
        dst.offsets = [0.0]
        dst.update_tags(
            add_offset="0.0",
            scale_factor=str(NDVI_SCALE_FACTOR),
            units="NDVI",
        )

    yield path
    path.unlink(missing_ok=True)


@pytest.fixture
def sample_modis_qa() -> Path:
    """Create a sample MODIS QA GeoTIFF for testing."""
    with tempfile.NamedTemporaryFile(
        suffix="_VI_Quality_20230610T000000_aid0001.tif", delete=False
    ) as tmp:
        path = Path(tmp.name)

    width, height = 100, 100
    transform = from_origin(6879498.87, 2746749.44, 231.656, 231.656)
    crs = rasterio.crs.CRS.from_wkt(
        'PROJCS["Sinusoidal",GEOGCS["WGS 84",DATUM["WGS_1984",'
        'SPHEROID["WGS 84",6371007.181,0]],PRIMEM["Greenwich",0],'
        'UNIT["degree",0.0174532925199433]],PROJECTION["Sinusoidal"],'
        'PARAMETER["longitude_of_center",0],PARAMETER["false_easting",0],'
        'PARAMETER["false_northing",0],UNIT["metre",1]]'
    )

    # Generate QA values with known bit patterns
    data = np.zeros((height, width), dtype=np.uint16)
    # Good quality: modland=0, usefulness=0, aerosol=0, cloud=0, etc.
    data[:] = 0b0000000000000000  # All good
    # Some with clouds (bit 7 = adjacent_cloud)
    data[10:20, 10:20] = 1 << 7  # 128 = adjacent_cloud=1
    # Some with high aerosol (bit 6 = aerosol_quantity)
    data[30:40, 30:40] = 1 << 6  # 64 = aerosol=1
    # Some fill
    data[0, 0] = QA_FILL_VALUE
    data[5, 5] = QA_FILL_VALUE

    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=width,
        height=height,
        count=1,
        dtype=np.uint16,
        crs=crs,
        transform=transform,
        nodata=QA_FILL_VALUE,
    ) as dst:
        dst.write(data, 1)
        dst.scales = [1.0]
        dst.offsets = [0.0]
        dst.update_tags(
            add_offset="0",
            scale_factor="1",
            units="NA",
        )

    yield path
    path.unlink(missing_ok=True)


def test_parse_composite_date() -> None:
    assert (
        parse_composite_date("MOD13Q1.061__250m_16_days_NDVI_20230525T000000_aid0001.tif")
        == "2023-05-25"
    )
    assert (
        parse_composite_date("MOD13Q1.061__250m_16_days_NDVI_20230610T000000_aid0001.tif")
        == "2023-06-10"
    )
    assert (
        parse_composite_date("MOD13Q1.061__250m_16_days_VI_Quality_20230626T000000_aid0001.tif")
        == "2023-06-26"
    )
    assert parse_composite_date("invalid_name.tif") is None


def test_extract_raster_info(sample_modis_ndvi: Path) -> None:
    info = extract_raster_info(sample_modis_ndvi, "NDVI")

    assert info.layer == "NDVI"
    assert info.composite_date == "2023-06-10"
    assert info.width == 100
    assert info.height == 100
    assert info.band_count == 1
    assert info.dtype == "int16"
    assert "Sinusoidal" in info.crs_wkt
    assert info.nodata == NDVI_FILL_VALUE
    assert info.scale_factor == NDVI_SCALE_FACTOR
    assert info.offset == 0.0
    assert info.tags.get("units") == "NDVI"
    assert info.pixel_size_m[0] == pytest.approx(231.656, rel=1e-3)


def test_compute_ndvi_stats(sample_modis_ndvi: Path) -> None:
    stats = compute_ndvi_stats(sample_modis_ndvi, "2023-06-10")

    assert stats.composite_date == "2023-06-10"
    assert stats.total_pixels == 10000
    assert stats.fill_pixels == 2
    assert stats.fill_fraction == 0.0002
    assert stats.valid_scaled_pixels > 0
    # Raw values should be in int16 range
    assert stats.raw_min >= -32768
    assert stats.raw_max <= 32767
    # Scaled values should be in physical NDVI range
    assert stats.scaled_min is not None
    assert stats.scaled_max is not None
    # Valid range is [-0.2, 1.0] (raw: -2000 to 10000)
    # Test data has -500 (scaled -0.05, within range) and 11000 (scaled 1.1, above max)
    assert stats.below_valid_min == 0  # -500 -> -0.05 is within [-0.2, 1.0]
    assert stats.above_valid_max >= 1  # 11000 -> 1.1 is above 1.0


def test_decode_qa_bits() -> None:
    # Test array with known bit patterns using explicit bit shifts
    qa_array = np.array(
        [
            0,  # All good
            1 << 7,  # adjacent_cloud=1 (bit 7)
            1 << 6,  # aerosol=1 (bit 6)
            1 << 8,  # atmosphere_brdf=1 (bit 8)
            1 << 9,  # mixed_clouds=1 (bit 9)
            (1 << 10) | (1 << 11),  # land_water_mask=3 (bits 10-11)
            1 << 12,  # possible_snow_ice=1 (bit 12)
            1 << 13,  # possible_shadow=1 (bit 13)
            1 << 14,  # cirrus=1 (bit 14)
            1 << 15,  # internal_cloud=1 (bit 15)
        ],
        dtype=np.uint16,
    )

    decoded = decode_qa_bits(qa_array)

    # Check each field
    assert "modland_qa" in decoded
    assert "vi_usefulness" in decoded
    assert "aerosol_quantity" in decoded
    assert "adjacent_cloud" in decoded
    assert "atmosphere_brdf" in decoded
    assert "mixed_clouds" in decoded
    assert "land_water_mask" in decoded
    assert "possible_snow_ice" in decoded
    assert "possible_shadow" in decoded
    assert "cirrus_detected" in decoded
    assert "internal_cloud_algo" in decoded

    # Verify specific values (index matches array position)
    assert decoded["adjacent_cloud"][1] == 1  # Second pixel has cloud (bit 7)
    assert decoded["aerosol_quantity"][2] == 1  # Third pixel has high aerosol (bit 6)
    assert decoded["atmosphere_brdf"][3] == 1
    assert decoded["mixed_clouds"][4] == 1
    assert decoded["land_water_mask"][5] == 3  # bits 10-11 = 0b11 = 3
    assert decoded["possible_snow_ice"][6] == 1
    assert decoded["possible_shadow"][7] == 1
    assert decoded["cirrus_detected"][8] == 1
    assert decoded["internal_cloud_algo"][9] == 1


def test_compute_qa_stats(sample_modis_qa: Path) -> None:
    stats = compute_qa_stats(sample_modis_qa, "2023-06-10")

    assert stats.composite_date == "2023-06-10"
    assert stats.total_pixels == 10000
    assert stats.fill_pixels == 2
    assert stats.fill_fraction == 0.0002
    assert stats.unique_values > 0

    # Check modland_qa: all valid pixels should be 0 (produced_good_quality)
    assert stats.modland_qa_counts.get("produced_good_quality", 0) == 9998
    # Check adjacent_cloud: 100 pixels with cloud
    assert stats.adjacent_cloud_counts.get("yes", 0) == 100
    assert stats.adjacent_cloud_counts.get("no", 0) == 9898
    # Check aerosol: 100 pixels with high aerosol
    assert stats.aerosol_quantity_counts.get("high", 0) == 100
    assert stats.aerosol_quantity_counts.get("low", 0) == 9898


def test_inspect_composite(sample_modis_ndvi: Path, sample_modis_qa: Path) -> None:
    inspection = inspect_composite(sample_modis_ndvi, sample_modis_qa)

    assert inspection.composite_date == "2023-06-10"
    assert inspection.ndvi_file == str(sample_modis_ndvi)
    assert inspection.qa_file == str(sample_modis_qa)
    assert isinstance(inspection.ndvi_info, RasterInfo)
    assert isinstance(inspection.qa_info, RasterInfo)
    assert isinstance(inspection.ndvi_stats, NDVISamplingStats)
    assert isinstance(inspection.qa_stats, QASamplingStats)
    assert len(inspection.issues) == 0  # Should be consistent


def test_inspect_composite_mismatch(sample_modis_ndvi: Path) -> None:
    """Test inspection with mismatched NDVI/QA files."""
    # Create a QA file with different dimensions
    with tempfile.NamedTemporaryFile(
        suffix="_VI_Quality_20230610T000000_aid0001.tif", delete=False
    ) as tmp:
        qa_path = Path(tmp.name)

    width, height = 50, 50  # Different size
    transform = from_origin(6879498.87, 2746749.44, 231.656, 231.656)
    crs = rasterio.crs.CRS.from_wkt(
        'PROJCS["Sinusoidal",GEOGCS["WGS 84",DATUM["WGS_1984",'
        'SPHEROID["WGS 84",6371007.181,0]],PRIMEM["Greenwich",0],'
        'UNIT["degree",0.0174532925199433]],PROJECTION["Sinusoidal"],'
        'PARAMETER["longitude_of_center",0],PARAMETER["false_easting",0],'
        'PARAMETER["false_northing",0],UNIT["metre",1]]'
    )

    data = np.zeros((height, width), dtype=np.uint16)

    with rasterio.open(
        qa_path,
        "w",
        driver="GTiff",
        width=width,
        height=height,
        count=1,
        dtype=np.uint16,
        crs=crs,
        transform=transform,
        nodata=QA_FILL_VALUE,
    ) as dst:
        dst.write(data, 1)

    try:
        inspection = inspect_composite(sample_modis_ndvi, qa_path)
        assert len(inspection.issues) > 0
        assert any("dimension mismatch" in issue.lower() for issue in inspection.issues)
    finally:
        qa_path.unlink(missing_ok=True)


def test_qa_bit_definitions_completeness() -> None:
    """Verify all expected QA bit fields are defined."""
    expected_fields = {
        "modland_qa",
        "vi_usefulness",
        "aerosol_quantity",
        "adjacent_cloud",
        "atmosphere_brdf",
        "mixed_clouds",
        "land_water_mask",
        "possible_snow_ice",
        "possible_shadow",
        "cirrus_detected",
        "internal_cloud_algo",
    }
    assert set(QA_BIT_DEFINITIONS.keys()) == expected_fields

    # Verify bit ranges don't overlap and cover 0-15
    used_bits = set()
    for _field, defn in QA_BIT_DEFINITIONS.items():
        start, end = defn["bits"]
        for b in range(start, end + 1):
            assert b not in used_bits, f"Bit {b} used by multiple fields"
            used_bits.add(b)
    assert used_bits == set(range(16)), f"Bits {set(range(16)) - used_bits} not covered"


def test_serialization() -> None:
    """Test that dataclasses serialize to dict correctly."""
    # RasterInfo
    ri = RasterInfo(
        file_path="/test/path.tif",
        layer="NDVI",
        composite_date="2023-06-10",
        width=100,
        height=100,
        band_count=1,
        dtype="int16",
        crs_wkt="PROJCS[...]",
        crs_proj4="+proj=sinu",
        transform=[1, 0, 0, 0, 1, 0],
        pixel_size_m=(231.66, 231.66),
        bounds={"left": 0, "bottom": 0, "right": 100, "top": 100},
        nodata=-3000,
        scale_factor=0.0001,
        offset=0.0,
        tags={},
    )
    d = ri.to_dict()
    assert d["layer"] == "NDVI"
    assert d["width"] == 100

    # NDVISamplingStats
    ns = NDVISamplingStats(
        composite_date="2023-06-10",
        total_pixels=10000,
        fill_pixels=100,
        fill_fraction=0.01,
        raw_min=1000,
        raw_max=8000,
        raw_mean=4500.0,
        raw_std=1000.0,
        raw_p25=3500.0,
        raw_p50=4500.0,
        raw_p75=5500.0,
        scaled_min=0.1,
        scaled_max=0.8,
        scaled_mean=0.45,
        scaled_std=0.1,
        scaled_p25=0.35,
        scaled_p50=0.45,
        scaled_p75=0.55,
        valid_scaled_pixels=9900,
        below_valid_min=50,
        above_valid_max=50,
    )
    d = ns.to_dict()
    assert d["composite_date"] == "2023-06-10"
    assert d["valid_scaled_fraction"] == 0.99

    # QASamplingStats
    qs = QASamplingStats(
        composite_date="2023-06-10",
        total_pixels=10000,
        fill_pixels=100,
        fill_fraction=0.01,
        unique_values=50,
        modland_qa_counts={"produced_good_quality": 9900},
        vi_usefulness_counts={"best_quality": 9900},
        aerosol_quantity_counts={"low": 9900},
        adjacent_cloud_counts={"no": 9900},
        atmosphere_brdf_counts={"no_correction": 9900},
        mixed_clouds_counts={"no": 9900},
        land_water_mask_counts={"land_no_desert": 9900},
        possible_snow_ice_counts={"no": 9900},
        possible_shadow_counts={"no": 9900},
        cirrus_detected_counts={"no": 9900},
        internal_cloud_algo_counts={"no": 9900},
    )
    d = qs.to_dict()
    assert d["composite_date"] == "2023-06-10"
    assert d["modland_qa"]["produced_good_quality"] == 9900

    # CompositeInspection
    ci = CompositeInspection(
        composite_date="2023-06-10",
        ndvi_file="/ndvi.tif",
        qa_file="/qa.tif",
        ndvi_info=ri,
        qa_info=ri,
        ndvi_stats=ns,
        qa_stats=qs,
        issues=[],
    )
    d = ci.to_dict()
    assert d["composite_date"] == "2023-06-10"
    assert "ndvi_info" in d
    assert "qa_info" in d


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
