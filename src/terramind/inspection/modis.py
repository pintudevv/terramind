"""MODIS GeoTIFF inspection and quality control.

This module inspects MOD13Q1 v061 GeoTIFF files acquired via AppEEARS,
extracts metadata, documents NDVI scale/offset/QA, and performs bounded
statistical sampling. It does not modify original files.
"""

from __future__ import annotations

import contextlib
import json
import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, cast

import numpy as np
import rasterio

from terramind.acquisition.config import load_data_config

log = logging.getLogger(__name__)

# MODIS-specific constants
NDVI_SCALE_FACTOR = 0.0001
NDVI_FILL_VALUE = -3000
NDVI_VALID_MIN = -2000  # -0.2 after scaling
NDVI_VALID_MAX = 10000  # 1.0 after scaling

QA_FILL_VALUE = 65535
QA_VALID_MIN = 0
QA_VALID_MAX = 65534

# Official MOD13Q1 QA bit field definitions (from MOD13 User Guide, Collection 6)
# VI Quality flags bit layout (16-bit unsigned integer):
# Bits 0-1: MODLAND QA bits (00=good, 01=other, 10=not produced, 11=not produced)
# Bits 2-5: VI usefulness (0000=best, ... 1000=not useful)
# Bit 6: Aerosol quantity (0=low, 1=high)
# Bit 7: Adjacent cloud detected (0=no, 1=yes)
# Bit 8: Atmosphere BRDF correction (0=no, 1=yes)
# Bit 9: Mixed clouds (0=no, 1=yes)
# Bits 10-11: Land/water mask
# Bit 12: Possible snow/ice (0=no, 1=yes)
# Bit 13: Possible shadow (0=no, 1=yes)
# Bit 14: Cirrus detected (0=no, 1=yes)
# Bit 15: Internal cloud algorithm flag (0=no, 1=yes)

# Type: ignore is used because the dict has mixed value types (tuple[int, int] for "bits" and dict[int, str] for "values")
QA_BIT_DEFINITIONS: dict[str, dict[str, tuple[int, int] | dict[int, str]]] = {
    "modland_qa": {
        "bits": (0, 1),
        "values": {
            0: "produced_good_quality",
            1: "produced_other_quality",
            2: "not_produced_cloud",
            3: "not_produced_other",
        },
    },
    "vi_usefulness": {
        "bits": (2, 5),
        "values": {
            0: "best_quality",
            1: "good_quality",
            2: "ok_quality",
            3: "poor_quality",
            4: "marginal_quality",
            5: "snow_ice",
            6: "cloudy",
            7: "not_useful_other",
        },
    },
    "aerosol_quantity": {
        "bits": (6, 6),
        "values": {0: "low", 1: "high"},
    },
    "adjacent_cloud": {
        "bits": (7, 7),
        "values": {0: "no", 1: "yes"},
    },
    "atmosphere_brdf": {
        "bits": (8, 8),
        "values": {0: "no_correction", 1: "correction_applied"},
    },
    "mixed_clouds": {
        "bits": (9, 9),
        "values": {0: "no", 1: "yes"},
    },
    "land_water_mask": {
        "bits": (10, 11),
        "values": {
            0: "land_desert",
            1: "land_no_desert",
            2: "inland_water",
            3: "sea_water",
        },
    },
    "possible_snow_ice": {
        "bits": (12, 12),
        "values": {0: "no", 1: "yes"},
    },
    "possible_shadow": {
        "bits": (13, 13),
        "values": {0: "no", 1: "yes"},
    },
    "cirrus_detected": {
        "bits": (14, 14),
        "values": {0: "no", 1: "yes"},
    },
    "internal_cloud_algo": {
        "bits": (15, 15),
        "values": {0: "no", 1: "yes"},
    },
}


@dataclass(frozen=True, slots=True)
class RasterInfo:
    """Metadata for one GeoTIFF raster."""

    file_path: str
    layer: str  # "NDVI" or "VI_Quality"
    composite_date: str  # YYYY-MM-DD from filename
    width: int
    height: int
    band_count: int
    dtype: str
    crs_wkt: str
    crs_proj4: str | None
    transform: list[float]
    pixel_size_m: tuple[float, float]
    bounds: dict[str, float]
    nodata: float | None
    scale_factor: float | None
    offset: float | None
    tags: dict[str, str]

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
            "file_path": self.file_path,
            "layer": self.layer,
            "composite_date": self.composite_date,
            "width": self.width,
            "height": self.height,
            "band_count": self.band_count,
            "dtype": self.dtype,
            "crs_wkt": self.crs_wkt,
            "crs_proj4": self.crs_proj4,
            "transform": _convert(self.transform),
            "pixel_size_m": _convert(self.pixel_size_m),
            "bounds": _convert(self.bounds),
            "nodata": _convert(self.nodata),
            "scale_factor": _convert(self.scale_factor),
            "offset": _convert(self.offset),
            "tags": self.tags,
        }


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
    cirrus_detected_counts: dict[str, int]
    internal_cloud_algo_counts: dict[str, int]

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
            "cirrus_detected": _convert(self.cirrus_detected_counts),
            "internal_cloud_algo": _convert(self.internal_cloud_algo_counts),
        }


@dataclass(frozen=True, slots=True)
class CompositeInspection:
    """Inspection result for one 16-day composite (NDVI + QA pair)."""

    composite_date: str
    ndvi_file: str
    qa_file: str
    ndvi_info: RasterInfo
    qa_info: RasterInfo
    ndvi_stats: NDVISamplingStats
    qa_stats: QASamplingStats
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


def parse_composite_date(filename: str) -> str | None:
    """Extract composite start date from MODIS filename.

    Format: MOD13Q1.061__250m_16_days_NDVI_20230525T000000_aid0001.tif
    """
    import re

    match = re.search(r"_(\d{8})T", filename)
    if match:
        date_str = match.group(1)
        try:
            return datetime.strptime(date_str, "%Y%m%d").strftime("%Y-%m-%d")
        except ValueError:
            pass
    return None


def extract_raster_info(file_path: Path, layer: str) -> RasterInfo:
    """Extract metadata from a MODIS GeoTIFF."""
    with rasterio.open(file_path) as src:
        composite_date = parse_composite_date(file_path.name) or "unknown"

        crs_proj4 = None
        if src.crs:
            with contextlib.suppress(Exception):
                crs_proj4 = src.crs.to_proj4()

        return RasterInfo(
            file_path=str(file_path),
            layer=layer,
            composite_date=composite_date,
            width=src.width,
            height=src.height,
            band_count=src.count,
            dtype=str(src.dtypes[0]) if src.dtypes else "unknown",
            crs_wkt=src.crs.to_wkt() if src.crs else "",
            crs_proj4=crs_proj4,
            transform=list(src.transform) if src.transform else [1, 0, 0, 0, 1, 0],
            pixel_size_m=(abs(src.transform.a), abs(src.transform.e)) if src.transform else (0, 0),
            bounds={
                "left": src.bounds.left,
                "bottom": src.bounds.bottom,
                "right": src.bounds.right,
                "top": src.bounds.top,
            }
            if src.bounds
            else {},
            nodata=src.nodata,
            scale_factor=src.scales[0] if src.scales else None,
            offset=src.offsets[0] if src.offsets else None,
            tags=dict(src.tags()),
        )


def compute_ndvi_stats(file_path: Path, composite_date: str) -> NDVISamplingStats:
    """Compute bounded statistics for NDVI layer."""
    with rasterio.open(file_path) as src:
        # Read full array (3886x2209 = ~8.5M pixels, int16 = ~17MB)
        data = src.read(1)

    total_pixels = int(data.size)
    fill_mask = data == NDVI_FILL_VALUE
    fill_pixels = int(np.count_nonzero(fill_mask))

    valid_data = data[~fill_mask]
    valid_count = len(valid_data)

    if valid_count == 0:
        return NDVISamplingStats(
            composite_date=composite_date,
            total_pixels=total_pixels,
            fill_pixels=fill_pixels,
            fill_fraction=1.0,
            raw_min=0,
            raw_max=0,
            raw_mean=0.0,
            raw_std=0.0,
            raw_p25=0.0,
            raw_p50=0.0,
            raw_p75=0.0,
            scaled_min=None,
            scaled_max=None,
            scaled_mean=None,
            scaled_std=None,
            scaled_p25=None,
            scaled_p50=None,
            scaled_p75=None,
            valid_scaled_pixels=0,
            below_valid_min=0,
            above_valid_max=0,
        )

    raw_min = int(np.min(valid_data))
    raw_max = int(np.max(valid_data))
    raw_mean = float(np.mean(valid_data))
    raw_std = float(np.std(valid_data))
    raw_p25, raw_p50, raw_p75 = np.percentile(valid_data, [25, 50, 75])

    # Scaled values (physical NDVI)
    scaled_data = valid_data.astype(np.float32) * NDVI_SCALE_FACTOR
    scaled_min = float(np.min(scaled_data))
    scaled_max = float(np.max(scaled_data))
    scaled_mean = float(np.mean(scaled_data))
    scaled_std = float(np.std(scaled_data))
    scaled_p25, scaled_p50, scaled_p75 = np.percentile(scaled_data, [25, 50, 75])

    # Count within valid physical range [-0.2, 1.0]
    valid_scaled_mask = (scaled_data >= NDVI_VALID_MIN * NDVI_SCALE_FACTOR) & (
        scaled_data <= NDVI_VALID_MAX * NDVI_SCALE_FACTOR
    )
    valid_scaled_pixels = int(np.count_nonzero(valid_scaled_mask))
    below_valid = int(np.count_nonzero(scaled_data < NDVI_VALID_MIN * NDVI_SCALE_FACTOR))
    above_valid = int(np.count_nonzero(scaled_data > NDVI_VALID_MAX * NDVI_SCALE_FACTOR))

    return NDVISamplingStats(
        composite_date=composite_date,
        total_pixels=total_pixels,
        fill_pixels=fill_pixels,
        fill_fraction=fill_pixels / total_pixels,
        raw_min=raw_min,
        raw_max=raw_max,
        raw_mean=raw_mean,
        raw_std=raw_std,
        raw_p25=float(raw_p25),
        raw_p50=float(raw_p50),
        raw_p75=float(raw_p75),
        scaled_min=scaled_min,
        scaled_max=scaled_max,
        scaled_mean=scaled_mean,
        scaled_std=scaled_std,
        scaled_p25=float(scaled_p25),
        scaled_p50=float(scaled_p50),
        scaled_p75=float(scaled_p75),
        valid_scaled_pixels=valid_scaled_pixels,
        below_valid_min=below_valid,
        above_valid_max=above_valid,
    )


def decode_qa_bits(qa_array: np.ndarray) -> dict[str, np.ndarray]:
    """Decode QA bit fields from the 16-bit quality array.

    Returns dict of field_name -> decoded values array.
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


def compute_qa_stats(file_path: Path, composite_date: str) -> QASamplingStats:
    """Compute bounded statistics for VI Quality layer."""
    with rasterio.open(file_path) as src:
        data = src.read(1)

    total_pixels = int(data.size)
    fill_mask = data == QA_FILL_VALUE
    fill_pixels = int(np.count_nonzero(fill_mask))

    valid_data = data[~fill_mask]
    valid_count = len(valid_data)
    unique_values = len(np.unique(valid_data)) if valid_count > 0 else 0

    if valid_count == 0:
        empty_counts: dict[str, dict[str, int]] = {k: {} for k in QA_BIT_DEFINITIONS}
        return QASamplingStats(
            composite_date=composite_date,
            total_pixels=total_pixels,
            fill_pixels=fill_pixels,
            fill_fraction=1.0,
            unique_values=0,
            **empty_counts,
        )

    # Decode bit fields
    decoded = decode_qa_bits(valid_data)

    # Count values for each field
    field_counts = {}
    for field_name, definition in QA_BIT_DEFINITIONS.items():
        values = decoded[field_name]
        counts = {}
        values_dict = cast(dict[int, str], definition["values"])
        for val, label in values_dict.items():
            counts[label] = int(np.count_nonzero(values == val))
        field_counts[field_name] = counts

    return QASamplingStats(
        composite_date=composite_date,
        total_pixels=total_pixels,
        fill_pixels=fill_pixels,
        fill_fraction=fill_pixels / total_pixels,
        unique_values=unique_values,
        modland_qa_counts=field_counts.get("modland_qa", {}),
        vi_usefulness_counts=field_counts.get("vi_usefulness", {}),
        aerosol_quantity_counts=field_counts.get("aerosol_quantity", {}),
        adjacent_cloud_counts=field_counts.get("adjacent_cloud", {}),
        atmosphere_brdf_counts=field_counts.get("atmosphere_brdf", {}),
        mixed_clouds_counts=field_counts.get("mixed_clouds", {}),
        land_water_mask_counts=field_counts.get("land_water_mask", {}),
        possible_snow_ice_counts=field_counts.get("possible_snow_ice", {}),
        possible_shadow_counts=field_counts.get("possible_shadow", {}),
        cirrus_detected_counts=field_counts.get("cirrus_detected", {}),
        internal_cloud_algo_counts=field_counts.get("internal_cloud_algo", {}),
    )


def inspect_composite(ndvi_path: Path, qa_path: Path) -> CompositeInspection:
    """Inspect one 16-day composite (NDVI + QA pair)."""
    issues = []
    composite_date = parse_composite_date(ndvi_path.name) or "unknown"

    # Extract raster info
    ndvi_info = extract_raster_info(ndvi_path, "NDVI")
    qa_info = extract_raster_info(qa_path, "VI_Quality")

    # Verify consistency
    if ndvi_info.width != qa_info.width or ndvi_info.height != qa_info.height:
        issues.append(
            f"NDVI/QA dimension mismatch: NDVI {ndvi_info.width}x{ndvi_info.height} vs QA {qa_info.width}x{qa_info.height}"
        )
    if ndvi_info.transform != qa_info.transform:
        issues.append("NDVI/QA transform mismatch")
    if ndvi_info.crs_wkt != qa_info.crs_wkt:
        issues.append("NDVI/QA CRS mismatch")

    # Compute statistics
    ndvi_stats = compute_ndvi_stats(ndvi_path, composite_date)
    qa_stats = compute_qa_stats(qa_path, composite_date)

    return CompositeInspection(
        composite_date=composite_date,
        ndvi_file=str(ndvi_path),
        qa_file=str(qa_path),
        ndvi_info=ndvi_info,
        qa_info=qa_info,
        ndvi_stats=ndvi_stats,
        qa_stats=qa_stats,
        issues=issues,
    )


def discover_modis_files(raw_root: Path) -> list[tuple[Path, Path]]:
    """Discover all MODIS NDVI/QA file pairs in the raw directory.

    Returns list of (ndvi_path, qa_path) tuples sorted by date.
    """
    ndvi_dir = raw_root / "modis" / "MOD13Q1" / "2023" / "06" / "NDVI"
    qa_dir = raw_root / "modis" / "MOD13Q1" / "2023" / "06" / "QA"

    ndvi_files = sorted(ndvi_dir.glob("*.tif"))
    qa_files = sorted(qa_dir.glob("*.tif"))

    # Match by date in filename
    pairs = []
    for ndvi_f in ndvi_files:
        date = parse_composite_date(ndvi_f.name)
        matching_qa = [f for f in qa_files if parse_composite_date(f.name) == date]
        if matching_qa:
            pairs.append((ndvi_f, matching_qa[0]))
        else:
            log.warning(f"No matching QA file for {ndvi_f.name}")

    return pairs


def inspect_all_composites(
    raw_root: Path | None = None,
) -> tuple[list[CompositeInspection], dict[str, Any]]:
    """Inspect all MODIS composites in the raw directory."""
    config = load_data_config()
    if raw_root is None:
        raw_root = Path(config.storage["raw"])

    pairs = discover_modis_files(raw_root)
    if not pairs:
        log.warning("No MODIS files found")
        return [], {"composites_inspected": 0}

    inspections = []
    for ndvi_f, qa_f in pairs:
        log.info(f"Inspecting composite {parse_composite_date(ndvi_f.name)}")
        inspection = inspect_composite(ndvi_f, qa_f)
        inspections.append(inspection)

    summary = build_cross_composite_summary(inspections)
    return inspections, summary


def build_cross_composite_summary(inspections: list[CompositeInspection]) -> dict[str, Any]:
    """Build a summary across all inspected composites."""
    if not inspections:
        return {"composites_inspected": 0}

    # Raster consistency
    widths = set(ins.ndvi_info.width for ins in inspections)
    heights = set(ins.ndvi_info.height for ins in inspections)
    transforms = set(tuple(ins.ndvi_info.transform) for ins in inspections)
    crs = set(ins.ndvi_info.crs_wkt for ins in inspections)

    # NDVI stats aggregation
    all_scaled_means = [
        ins.ndvi_stats.scaled_mean for ins in inspections if ins.ndvi_stats.scaled_mean is not None
    ]
    all_fill_fractions = [ins.ndvi_stats.fill_fraction for ins in inspections]
    all_valid_fractions = [
        ins.ndvi_stats.valid_scaled_pixels / ins.ndvi_stats.total_pixels for ins in inspections
    ]

    # QA stats aggregation
    total_qa_pixels = sum(ins.qa_stats.total_pixels for ins in inspections)
    total_qa_fill = sum(ins.qa_stats.fill_pixels for ins in inspections)

    # QA bit field aggregation
    qa_field_totals: defaultdict[str, defaultdict[str, int]] = defaultdict(lambda: defaultdict(int))
    for ins in inspections:
        for field_name, counts in [
            ("modland_qa", ins.qa_stats.modland_qa_counts),
            ("vi_usefulness", ins.qa_stats.vi_usefulness_counts),
            ("aerosol_quantity", ins.qa_stats.aerosol_quantity_counts),
            ("adjacent_cloud", ins.qa_stats.adjacent_cloud_counts),
            ("atmosphere_brdf", ins.qa_stats.atmosphere_brdf_counts),
            ("mixed_clouds", ins.qa_stats.mixed_clouds_counts),
            ("land_water_mask", ins.qa_stats.land_water_mask_counts),
            ("possible_snow_ice", ins.qa_stats.possible_snow_ice_counts),
            ("possible_shadow", ins.qa_stats.possible_shadow_counts),
            ("cirrus_detected", ins.qa_stats.cirrus_detected_counts),
            ("internal_cloud_algo", ins.qa_stats.internal_cloud_algo_counts),
        ]:
            for label, count in counts.items():
                qa_field_totals[field_name][label] += count

    # Composite dates
    composite_dates = sorted([ins.composite_date for ins in inspections])

    return {
        "composites_inspected": len(inspections),
        "composite_dates": composite_dates,
        "raster_consistency": {
            "all_same_width": len(widths) == 1,
            "widths": list(widths),
            "all_same_height": len(heights) == 1,
            "heights": list(heights),
            "all_same_transform": len(transforms) == 1,
            "all_same_crs": len(crs) == 1,
        },
        "ndvi_summary": {
            "mean_of_scaled_means": float(np.mean(all_scaled_means)) if all_scaled_means else None,
            "fill_fraction_mean": float(np.mean(all_fill_fractions))
            if all_fill_fractions
            else None,
            "valid_scaled_fraction_mean": float(np.mean(all_valid_fractions))
            if all_valid_fractions
            else None,
        },
        "qa_summary": {
            "total_pixels": total_qa_pixels,
            "total_fill_pixels": total_qa_fill,
            "fill_fraction": total_qa_fill / total_qa_pixels if total_qa_pixels > 0 else 0,
            "bit_field_totals": {k: dict(v) for k, v in qa_field_totals.items()},
        },
        "common_issues": _collect_common_issues(inspections),
    }


def _collect_common_issues(inspections: list[CompositeInspection]) -> dict[str, int]:
    """Collect and count common issues across composites."""
    issue_counts: defaultdict[str, int] = defaultdict(int)
    for ins in inspections:
        for issue in ins.issues:
            issue_counts[issue] += 1
    return dict(issue_counts)


def write_inventory_json(
    inspections: list[CompositeInspection],
    summary: dict[str, Any],
    output_path: Path,
) -> None:
    """Write the complete MODIS inventory to JSON."""

    class NumpyEncoder(json.JSONEncoder):
        def default(self, obj):
            if hasattr(obj, "item"):  # numpy scalar
                return obj.item()
            if isinstance(obj, (np.ndarray,)):
                return obj.tolist()
            if isinstance(obj, bytes):
                return obj.decode("utf-8", errors="replace")
            return super().default(obj)

    output = {
        "inspection_metadata": {
            "inspection_date": datetime.now().isoformat(),
            "phase": "Phase 5",
            "product": "MOD13Q1",
            "version": "061",
            "composites_inspected": len(inspections),
        },
        "summary": summary,
        "composites": [ins.to_dict() for ins in inspections],
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, ensure_ascii=False, cls=NumpyEncoder)


if __name__ == "__main__":
    import sys

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )

    try:
        inspections, summary = inspect_all_composites()
        write_inventory_json(inspections, summary, Path("reports/phase5/modis_inventory.json"))
        print(
            f"Inspected {len(inspections)} composites. Report written to reports/phase5/modis_inventory.json"
        )
        sys.exit(0)
    except Exception:
        log.exception("Inspection failed")
        sys.exit(1)
