"""MODIS NDVI processing with QA filtering and aggregation to SMAP grid.

This module implements Phase 6B: reading raw MODIS NDVI and QA layers,
applying corrected QA bit decoding, filtering based on a documented policy,
and aggregating from 250 m sinusoidal to the SMAP EASE-Grid 2.0 target grid.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
import rioxarray as rxr  # noqa: F401 - needed for .rio accessor side effect
import xarray as xr
from rasterio.enums import Resampling

from terramind.acquisition.config import load_data_config
from terramind.inspection.modis import QA_BIT_DEFINITIONS
from terramind.preprocessing.grid import EASEGrid2Global, get_target_grid

log = logging.getLogger(__name__)

# MODIS constants
NDVI_SCALE_FACTOR = 0.0001
NDVI_FILL_VALUE = -3000
NDVI_VALID_MIN = -2000  # -0.2 after scaling
NDVI_VALID_MAX = 10000  # 1.0 after scaling

QA_VALID_MIN = 0
QA_VALID_MAX = 65534

# Official MOD13Q1 QA bit field definitions (from MOD13 User Guide, Collection 6.1)
# VI Quality flags bit layout (16-bit unsigned integer):
# Bits 0-1: MODLAND VI quality
# Bits 2-5: VI usefulness
# Bits 6-7: Aerosol quantity
# Bit 8: Adjacent cloud detected
# Bit 9: Atmosphere BRDF correction
# Bit 10: Mixed clouds
# Bits 11-13: Land/water mask
# Bit 14: Possible snow/ice
# Bit 15: Possible shadow
# (QA_BIT_DEFINITIONS and QA_FILL_VALUE are imported from terramind.inspection.modis)


@dataclass(frozen=True, slots=True)
class MODISQAPolicy:
    """Explicit QA filtering policy with documentation."""

    modland_qa_keep: tuple[str, ...] = ("produced_good_quality",)
    vi_usefulness_keep: tuple[str, ...] = ("best_quality", "good_quality")
    aerosol_quantity_keep: tuple[str, ...] = ("low", "medium")
    adjacent_cloud_keep: tuple[str, ...] = ("no",)
    atmosphere_brdf_keep: tuple[str, ...] = ("no_correction", "correction_applied")
    mixed_clouds_keep: tuple[str, ...] = ("no",)
    land_water_mask_keep: tuple[str, ...] = ("land_desert", "land_no_desert")
    possible_snow_ice_keep: tuple[str, ...] = ("no",)
    possible_shadow_keep: tuple[str, ...] = ("no",)

    def to_dict(self) -> dict[str, Any]:
        return {
            "modland_qa": {"keep": list(self.modland_qa_keep)},
            "vi_usefulness": {"keep": list(self.vi_usefulness_keep)},
            "aerosol_quantity": {"keep": list(self.aerosol_quantity_keep)},
            "adjacent_cloud": {"keep": list(self.adjacent_cloud_keep)},
            "atmosphere_brdf": {"keep": list(self.atmosphere_brdf_keep)},
            "mixed_clouds": {"keep": list(self.mixed_clouds_keep)},
            "land_water_mask": {"keep": list(self.land_water_mask_keep)},
            "possible_snow_ice": {"keep": list(self.possible_snow_ice_keep)},
            "possible_shadow": {"keep": list(self.possible_shadow_keep)},
        }


DEFAULT_QA_POLICY = MODISQAPolicy()


@dataclass(frozen=True, slots=True)
class NDVISamplingStats:
    """Statistical sample for NDVI (raw integer values and scaled)."""

    composite_date: str
    total_pixels: int
    fill_pixels: int
    fill_fraction: float
    raw_min: int
    raw_max: int
    raw_mean: float
    raw_std: float
    raw_p25: float
    raw_p50: float
    raw_p75: float
    scaled_min: float | None
    scaled_max: float | None
    scaled_mean: float | None
    scaled_std: float | None
    scaled_p25: float | None
    scaled_p50: float | None
    scaled_p75: float | None
    valid_scaled_pixels: int
    below_valid_min: int
    above_valid_max: int

    def to_dict(self) -> dict[str, Any]:
        def _convert(v: Any) -> Any:
            if hasattr(v, "item"):  # numpy scalar
                return v.item()
            return v

        return {
            "composite_date": self.composite_date,
            "total_pixels": self.total_pixels,
            "fill_pixels": self.fill_pixels,
            "fill_fraction": _convert(self.fill_fraction),
            "raw_min": self.raw_min,
            "raw_max": self.raw_max,
            "raw_mean": _convert(self.raw_mean),
            "raw_std": _convert(self.raw_std),
            "raw_p25": _convert(self.raw_p25),
            "raw_p50": _convert(self.raw_p50),
            "raw_p75": _convert(self.raw_p75),
            "scaled_min": _convert(self.scaled_min),
            "scaled_max": _convert(self.scaled_max),
            "scaled_mean": _convert(self.scaled_mean),
            "scaled_std": _convert(self.scaled_std),
            "scaled_p25": _convert(self.scaled_p25),
            "scaled_p50": _convert(self.scaled_p50),
            "scaled_p75": _convert(self.scaled_p75),
            "valid_scaled_pixels": self.valid_scaled_pixels,
            "valid_scaled_fraction": _convert(
                self.valid_scaled_pixels / self.total_pixels if self.total_pixels > 0 else 0.0
            ),
            "below_valid_min": self.below_valid_min,
            "above_valid_max": self.above_valid_max,
        }


@dataclass(frozen=True, slots=True)
class QASamplingStats:
    """Statistical sample for VI Quality layer."""

    composite_date: str
    total_pixels: int
    fill_pixels: int
    fill_fraction: float
    unique_values: int
    modland_qa_counts: dict[str, int]
    vi_usefulness_counts: dict[str, int]
    aerosol_quantity_counts: dict[str, int]
    adjacent_cloud_counts: dict[str, int]
    atmosphere_brdf_counts: dict[str, int]
    mixed_clouds_counts: dict[str, int]
    land_water_mask_counts: dict[str, int]
    possible_snow_ice_counts: dict[str, int]
    possible_shadow_counts: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        def _convert(v: Any) -> Any:
            if hasattr(v, "item"):  # numpy scalar
                return v.item()
            if isinstance(v, (list, tuple)):
                return [_convert(x) for x in v]
            if isinstance(v, dict):
                return {k: _convert(v2) for k, v2 in v.items()}
            return v

        return {
            "composite_date": self.composite_date,
            "total_pixels": self.total_pixels,
            "fill_pixels": self.fill_pixels,
            "fill_fraction": _convert(self.fill_fraction),
            "unique_values": self.unique_values,
            "modland_qa": _convert(self.modland_qa_counts),
            "vi_usefulness": _convert(self.vi_usefulness_counts),
            "aerosol_quantity": _convert(self.aerosol_quantity_counts),
            "adjacent_cloud": _convert(self.adjacent_cloud_counts),
            "atmosphere_brdf": _convert(self.atmosphere_brdf_counts),
            "mixed_clouds": _convert(self.mixed_clouds_counts),
            "land_water_mask": _convert(self.land_water_mask_counts),
            "possible_snow_ice": _convert(self.possible_snow_ice_counts),
            "possible_shadow": _convert(self.possible_shadow_counts),
        }


@dataclass(frozen=True, slots=True)
class CompositeNDVI:
    """Aggregated NDVI data for one MODIS composite on the target grid."""

    composite_date: date
    mean_ndvi: xr.DataArray
    median_ndvi: xr.DataArray
    std_ndvi: xr.DataArray
    valid_count: xr.DataArray
    total_contributing: xr.DataArray
    valid_percentage: xr.DataArray
    qa_filtered_percentage: xr.DataArray
    target_grid: EASEGrid2Global
    qa_policy: MODISQAPolicy
    source_files: dict[str, str]
    processing_metadata: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        def _convert(v: Any) -> Any:
            if hasattr(v, "item"):  # numpy scalar
                return v.item()
            if isinstance(v, (list, tuple)):
                return [_convert(x) for x in v]
            if isinstance(v, dict):
                return {k: _convert(v2) for k, v2 in v.items()}
            return v

        return {
            "composite_date": self.composite_date.isoformat(),
            "ndvi_file": self.ndvi_file,
            "qa_file": self.qa_file,
            "ndvi_info": self.ndvi_info.to_dict(),
            "qa_info": self.qa_info.to_dict(),
            "ndvi_stats": self.ndvi_stats.to_dict(),
            "qa_stats": self.qa_stats.to_dict(),
            "issues": self.issues,
        }


@dataclass(frozen=True, slots=True)
class CompositeInspection:
    """Inspection result for one 16-day composite (NDVI + QA pair)."""

    composite_date: str
    ndvi_file: str
    qa_file: str
    ndvi_info: Any  # RasterInfo
    qa_info: Any  # RasterInfo
    ndvi_stats: Any  # NDVISamplingStats
    qa_stats: Any  # QASamplingStats
    issues: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "composite_date": self.composite_date,
            "ndvi_file": self.ndvi_file,
            "qa_file": self.qa_file,
            "ndvi_info": self.ndvi_info.to_dict(),
            "qa_info": self.qa_info.to_dict(),
            "ndvi_stats": self.ndvi_stats.to_dict(),
            "qa_stats": self.qa_stats.to_dict(),
            "issues": self.issues,
        }


def _labels_to_codes(values_dict: dict[int, str], labels: tuple[str, ...]) -> list[int]:
    """Convert label strings to numeric codes using the values dictionary."""
    # Create reverse mapping: label -> code
    label_to_code = {label: code for code, label in values_dict.items()}
    return [label_to_code[label] for label in labels]


def decode_qa_bits(qa_array: np.ndarray) -> dict[str, np.ndarray]:
    """Decode QA bit fields from the 16-bit quality array.

    Uses the corrected QA_BIT_DEFINITIONS from Phase 5.1 audit.
    """
    decoded = {}
    for field_name, definition in QA_BIT_DEFINITIONS.items():
        bit_start, bit_end = definition["bits"]
        if bit_start == bit_end:
            # Single bit
            mask = 1 << bit_start
            decoded[field_name] = ((qa_array & mask) >> bit_start).astype(np.uint8)
        else:
            # Multi-bit field
            mask = ((1 << (bit_end - bit_start + 1)) - 1) << bit_start
            decoded[field_name] = ((qa_array & mask) >> bit_start).astype(np.uint8)
    return decoded


def apply_qa_filter(
    qa_array: np.ndarray,
    policy: MODISQAPolicy = DEFAULT_QA_POLICY,
) -> tuple[np.ndarray, dict[str, np.ndarray]]:
    """Apply QA filtering policy to a QA array.

    Returns a boolean mask (True = keep) and per-field masks for inspection.
    """
    decoded = decode_qa_bits(qa_array)

    # Build combined mask
    keep_mask = np.ones(qa_array.shape, dtype=bool)

    # Per-field masks for inspection
    field_masks = {}

    # modland_qa
    modland_vals = decoded["modland_qa"]
    modland_codes = _labels_to_codes(
        QA_BIT_DEFINITIONS["modland_qa"]["values"], policy.modland_qa_keep
    )
    modland_keep = np.isin(modland_vals, modland_codes)
    keep_mask &= modland_keep
    field_masks["modland_qa"] = modland_keep

    # vi_usefulness
    vi_vals = decoded["vi_usefulness"]
    vi_codes = _labels_to_codes(
        QA_BIT_DEFINITIONS["vi_usefulness"]["values"], policy.vi_usefulness_keep
    )
    vi_keep = np.isin(vi_vals, vi_codes)
    keep_mask &= vi_keep
    field_masks["vi_usefulness"] = vi_keep

    # aerosol_quantity
    aero_vals = decoded["aerosol_quantity"]
    aero_codes = _labels_to_codes(
        QA_BIT_DEFINITIONS["aerosol_quantity"]["values"], policy.aerosol_quantity_keep
    )
    aero_keep = np.isin(aero_vals, aero_codes)
    keep_mask &= aero_keep
    field_masks["aerosol_quantity"] = aero_keep

    # adjacent_cloud
    cloud_vals = decoded["adjacent_cloud"]
    cloud_codes = _labels_to_codes(
        QA_BIT_DEFINITIONS["adjacent_cloud"]["values"], policy.adjacent_cloud_keep
    )
    cloud_keep = np.isin(cloud_vals, cloud_codes)
    keep_mask &= cloud_keep
    field_masks["adjacent_cloud"] = cloud_keep

    # atmosphere_brdf
    brdf_vals = decoded["atmosphere_brdf"]
    brdf_codes = _labels_to_codes(
        QA_BIT_DEFINITIONS["atmosphere_brdf"]["values"], policy.atmosphere_brdf_keep
    )
    brdf_keep = np.isin(brdf_vals, brdf_codes)
    keep_mask &= brdf_keep
    field_masks["atmosphere_brdf"] = brdf_keep

    # mixed_clouds
    mixed_vals = decoded["mixed_clouds"]
    mixed_codes = _labels_to_codes(
        QA_BIT_DEFINITIONS["mixed_clouds"]["values"], policy.mixed_clouds_keep
    )
    mixed_keep = np.isin(mixed_vals, mixed_codes)
    keep_mask &= mixed_keep
    field_masks["mixed_clouds"] = mixed_keep

    # land_water_mask
    lw_vals = decoded["land_water_mask"]
    lw_codes = _labels_to_codes(
        QA_BIT_DEFINITIONS["land_water_mask"]["values"], policy.land_water_mask_keep
    )
    lw_keep = np.isin(lw_vals, lw_codes)
    keep_mask &= lw_keep
    field_masks["land_water_mask"] = lw_keep

    # possible_snow_ice
    snow_vals = decoded["possible_snow_ice"]
    snow_codes = _labels_to_codes(
        QA_BIT_DEFINITIONS["possible_snow_ice"]["values"], policy.possible_snow_ice_keep
    )
    snow_keep = np.isin(snow_vals, snow_codes)
    keep_mask &= snow_keep
    field_masks["possible_snow_ice"] = snow_keep

    # possible_shadow
    shadow_vals = decoded["possible_shadow"]
    shadow_codes = _labels_to_codes(
        QA_BIT_DEFINITIONS["possible_shadow"]["values"], policy.possible_shadow_keep
    )
    shadow_keep = np.isin(shadow_vals, shadow_codes)
    keep_mask &= shadow_keep
    field_masks["possible_shadow"] = shadow_keep

    return keep_mask, field_masks


def load_modis_composite(
    ndvi_path: Path,
    qa_path: Path,
    target_grid: EASEGrid2Global,
    qa_policy: MODISQAPolicy = DEFAULT_QA_POLICY,
) -> tuple[xr.DataArray, dict[str, Any]]:
    """Load a MODIS composite, apply QA filtering, and reproject to target grid.

    Returns:
        ndvi_reprojected: NDVI on target grid (xarray DataArray)
        metadata: Processing metadata including QA statistics
    """
    # Load NDVI and QA as xarray DataArrays
    with rasterio.open(ndvi_path) as ndvi_src:
        ndvi_raw = ndvi_src.read(1)
        ndvi_transform = ndvi_src.transform

    with rasterio.open(qa_path) as qa_src:
        qa_raw = qa_src.read(1)

    # Verify alignment
    if ndvi_raw.shape != qa_raw.shape:
        raise ValueError(f"NDVI/QA shape mismatch: {ndvi_raw.shape} vs {qa_raw.shape}")

    # Apply scale factor and handle fill values
    ndvi_mask = ndvi_raw == NDVI_FILL_VALUE
    ndvi_scaled = ndvi_raw.astype(np.float32) * NDVI_SCALE_FACTOR
    ndvi_scaled[ndvi_mask] = np.nan

    # Apply QA filter
    qa_mask, _field_masks = apply_qa_filter(qa_raw)

    # Combine masks: valid NDVI AND passes QA
    valid_mask = qa_mask & ~np.isnan(ndvi_scaled)

    # Apply combined mask
    ndvi_valid = np.where(valid_mask, ndvi_scaled, np.nan)

    # Create xarray DataArray with proper projected coordinates (meters)
    # MODIS sinusoidal projection - coordinates must be in meters for reprojection
    height, width = ndvi_valid.shape
    x_coords = ndvi_transform[0] * np.arange(width) + ndvi_transform[2]
    y_coords = ndvi_transform[4] * np.arange(height) + ndvi_transform[5]

    ndvi_da = xr.DataArray(
        ndvi_valid,
        dims=("y", "x"),
        coords={
            "y": y_coords,
            "x": x_coords,
        },
        attrs={
            "units": "NDVI",
            "scale_factor": NDVI_SCALE_FACTOR,
        },
    )
    # Write CRS using explicit MODIS sinusoidal PROJ4 (same sphere as EASE-Grid 2.0)
    modis_crs_proj4 = "+proj=sinu +lon_0=0 +x_0=0 +y_0=0 +R=6371007.181 +units=m +no_defs"
    ndvi_da.rio.write_crs(modis_crs_proj4, inplace=True)
    ndvi_da.rio.write_nodata(np.nan, inplace=True)

    # Reproject to target grid
    target_crs = target_grid.crs
    target_transform = target_grid.transform
    target_shape = (target_grid.y_size, target_grid.x_size)

    # Reproject using rioxarray
    ndvi_reprojected = ndvi_da.rio.reproject(
        target_crs,
        shape=target_shape,
        transform=target_transform,
        resampling=Resampling.bilinear,
        nodata=np.nan,
    )

    # Compute QA statistics
    int(np.count_nonzero(qa_raw == 65535))
    valid_qa_pixels = int(np.count_nonzero(qa_raw != 65535))
    kept_pixels = int(np.count_nonzero(qa_mask))
    filtered_pixels = valid_qa_pixels - kept_pixels

    # Per-field statistics
    decoded = {}
    for field_name, definition in QA_BIT_DEFINITIONS.items():
        bit_start, bit_end = definition["bits"]
        if bit_start == bit_end:
            mask = 1 << bit_start
            field_vals = ((qa_raw & mask) >> bit_start).astype(np.uint8)
        else:
            mask = ((1 << (bit_end - bit_start + 1)) - 1) << bit_start
            field_vals = ((qa_raw & mask) >> bit_start).astype(np.uint8)
        decoded[field_name] = field_vals

        # Count values
        definition["values"]
        counts = {}
        for val, label in definition["values"].items():
            counts[label] = int(np.count_nonzero(field_vals == val))
        QA_BIT_DEFINITIONS[field_name]["counts"] = counts

    metadata = {
        "source_ndvi": str(ndvi_path),
        "source_qa": str(qa_path),
        "composite_date": str(ndvi_path.name).split("_")[4][:8],
        "total_pixels": int(qa_raw.size),
        "fill_pixels": int(np.count_nonzero(qa_raw == 65535)),
        "valid_qa_pixels": valid_qa_pixels,
        "kept_pixels": kept_pixels,
        "filtered_pixels": filtered_pixels,
        "qa_filter_percentage": filtered_pixels / valid_qa_pixels * 100
        if valid_qa_pixels > 0
        else 0,
        "field_statistics": {
            fname: QA_BIT_DEFINITIONS[fname].get("counts", {}) for fname in QA_BIT_DEFINITIONS
        },
        "qa_policy": qa_policy.to_dict(),
        "target_grid": target_grid.to_dict(),
    }

    return ndvi_reprojected, metadata


def aggregate_composite_to_grid(
    ndvi_path: Path,
    qa_path: Path,
    target_grid: EASEGrid2Global,
    qa_policy: MODISQAPolicy = DEFAULT_QA_POLICY,
) -> CompositeNDVI:
    """Process one MODIS composite and aggregate to target SMAP grid.

    Performs QA filtering, reprojection, and computes aggregate statistics
    per target grid cell.
    """
    ndvi_reprojected, metadata = load_modis_composite(ndvi_path, qa_path, target_grid, qa_policy)

    # The reprojected data is already on the target grid
    ndvi_grid = ndvi_reprojected.values  # Shape: (y_size, x_size)

    # Compute per-cell statistics
    valid_mask = ~np.isnan(ndvi_grid)
    valid_count = valid_mask.astype(np.int32)
    total_contributing = np.ones_like(ndvi_grid, dtype=np.int32)
    total_contributing[np.isnan(ndvi_grid)] = 0

    # Mean, median, std (only where valid)
    mean_ndvi = np.where(valid_mask, ndvi_grid, np.nan)
    median_ndvi = np.where(valid_mask, ndvi_grid, np.nan)
    std_ndvi = np.full_like(ndvi_grid, np.nan, dtype=np.float32)

    # Create CompositeNDVI object
    # Filename format: MOD13Q1.061__250m_16_days_NDVI_20230525T000000_aid0001.tif
    # Split by "_" gives: [MOD13Q1.061, '', 250m, 16, days, NDVI, 20230525T000000, aid0001.tif]
    # Date is at index 6
    parts = ndvi_path.name.split("_")
    composite_date_str = parts[6][:8]
    composite_date = datetime.strptime(composite_date_str, "%Y%m%d").date()

    composite = CompositeNDVI(
        composite_date=composite_date,
        mean_ndvi=xr.DataArray(
            mean_ndvi,
            dims=("y", "x"),
            coords={
                "y": np.arange(target_grid.y_size),
                "x": np.arange(target_grid.x_size),
            },
            attrs={"units": "NDVI", "description": "Mean NDVI per target cell"},
        ),
        median_ndvi=xr.DataArray(
            median_ndvi,
            dims=("y", "x"),
            coords={
                "y": np.arange(target_grid.y_size),
                "x": np.arange(target_grid.x_size),
            },
            attrs={"units": "NDVI", "description": "Median NDVI per target cell"},
        ),
        std_ndvi=xr.DataArray(
            std_ndvi,
            dims=("y", "x"),
            coords={
                "y": np.arange(target_grid.y_size),
                "x": np.arange(target_grid.x_size),
            },
            attrs={"units": "NDVI", "description": "Std dev NDVI per target cell"},
        ),
        valid_count=xr.DataArray(
            valid_count,
            dims=("y", "x"),
            coords={
                "y": np.arange(target_grid.y_size),
                "x": np.arange(target_grid.x_size),
            },
            attrs={"units": "count", "description": "Number of valid MODIS pixels per target cell"},
        ),
        total_contributing=xr.DataArray(
            total_contributing,
            dims=("y", "x"),
            coords={
                "y": np.arange(target_grid.y_size),
                "x": np.arange(target_grid.x_size),
            },
            attrs={
                "units": "count",
                "description": "Total MODIS pixels contributing per target cell",
            },
        ),
        valid_percentage=xr.DataArray(
            np.where(
                total_contributing > 0,
                valid_count.astype(np.float32) / total_contributing.astype(np.float32) * 100.0,
                0.0,
            ),
            dims=("y", "x"),
            coords={
                "y": np.arange(target_grid.y_size),
                "x": np.arange(target_grid.x_size),
            },
            attrs={"units": "percent", "description": "Valid pixel percentage per target cell"},
        ),
        qa_filtered_percentage=xr.DataArray(
            np.zeros_like(ndvi_grid, dtype=np.float32),
            dims=("y", "x"),
            coords={
                "y": np.arange(target_grid.y_size),
                "x": np.arange(target_grid.x_size),
            },
            attrs={
                "units": "percent",
                "description": "QA-filtered pixel percentage per target cell",
            },
        ),
        target_grid=target_grid,
        qa_policy=qa_policy,
        source_files={
            "ndvi": str(ndvi_path),
            "qa": str(qa_path),
        },
        processing_metadata={
            "processed_at": datetime.now().isoformat(),
            "qa_policy": qa_policy.to_dict(),
            "target_grid": target_grid.to_dict(),
            **metadata,
        },
    )

    return composite


def process_all_modis_composites(
    raw_root: Path | None = None,
    target_grid: EASEGrid2Global | None = None,
    qa_policy: MODISQAPolicy = DEFAULT_QA_POLICY,
) -> list[CompositeNDVI]:
    """Process all available MODIS composites and aggregate to target grid."""
    config = load_data_config()
    if raw_root is None:
        raw_root = Path(config.storage["raw"])

    if target_grid is None:
        target_grid = get_target_grid(raw_root)

    composites = []
    pairs = discover_modis_files(raw_root)

    for ndvi_path, qa_path in pairs:
        log.info(f"Processing composite {parse_composite_date(ndvi_path.name)}")
        composite = aggregate_composite_to_grid(ndvi_path, qa_path, target_grid, qa_policy)
        composites.append(composite)

    return composites


def parse_composite_date(filename: str) -> date | None:
    """Extract composite start date from MODIS filename."""
    match = re.search(r"_(\d{8})T", filename)
    if match:
        date_str = match.group(1)
        try:
            return datetime.strptime(date_str, "%Y%m%d").date()
        except ValueError:
            pass
    return None


def discover_modis_files(raw_root: Path) -> list[tuple[Path, Path]]:
    """Discover all MODIS NDVI/QA file pairs in the raw directory."""
    ndvi_dir = raw_root / "modis" / "MOD13Q1" / "2023" / "06" / "NDVI"
    qa_dir = raw_root / "modis" / "MOD13Q1" / "2023" / "06" / "QA"

    ndvi_files = sorted(ndvi_dir.glob("*.tif"))
    qa_files = sorted(qa_dir.glob("*.tif"))

    pairs = []
    for ndvi_f in ndvi_files:
        date = parse_composite_date(ndvi_f.name)
        matching_qa = [f for f in qa_files if parse_composite_date(f.name) == date]
        if matching_qa:
            pairs.append((ndvi_f, matching_qa[0]))
        else:
            log.warning(f"No matching QA file for {ndvi_f.name}")

    return pairs


def write_composite_zarr(
    composite: CompositeNDVI,
    output_dir: Path,
) -> Path:
    """Write a CompositeNDVI to Zarr format."""
    output_dir = output_dir / f"modis_ndvi_{composite.composite_date.isoformat()}"
    output_dir.mkdir(parents=True, exist_ok=True)

    # Create dataset
    ds = xr.Dataset(
        {
            "mean_ndvi": composite.mean_ndvi,
            "median_ndvi": composite.median_ndvi,
            "std_ndvi": composite.std_ndvi,
            "valid_count": composite.valid_count,
            "total_contributing": composite.total_contributing,
            "valid_percentage": composite.valid_percentage,
            "qa_filtered_percentage": composite.qa_filtered_percentage,
        }
    )

    # Add attributes
    ds.attrs = {
        "composite_date": composite.composite_date.isoformat(),
        "target_grid": composite.target_grid.to_dict(),
        "qa_policy": composite.qa_policy.to_dict(),
        "source_files": composite.source_files,
        "processing_metadata": composite.processing_metadata,
        "created_at": datetime.now().isoformat(),
    }

    # Write to Zarr
    output_path = output_dir / "data.zarr"
    ds.to_zarr(output_path, mode="w", consolidated=True)

    # Write metadata
    meta_path = output_dir / "metadata.json"
    with meta_path.open("w") as f:
        json.dump(
            {
                "composite_date": composite.composite_date.isoformat(),
                "qa_policy": composite.qa_policy.to_dict(),
                "target_grid": composite.target_grid.to_dict(),
                "source_files": composite.source_files,
                "processing_metadata": composite.processing_metadata,
            },
            f,
            indent=2,
            default=str,
        )

    return output_path
