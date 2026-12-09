"""Cross-dataset compatibility assessment for MODIS and SMAP.

This module compares the two datasets across spatial, temporal, and
semantic dimensions to determine their suitability for joint analysis
in later phases.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class SpatialCompatibility:
    """Spatial compatibility assessment."""

    smap_grid: dict[str, Any]
    modis_grid: dict[str, Any]
    smap_resolution_m: float
    modis_resolution_m: float
    resolution_ratio: float
    crs_match: bool
    smap_bounds: dict[str, float]
    modis_bounds: dict[str, float]
    geographic_overlap: bool
    gujarat_coverage_smap: str
    gujarat_coverage_modis: str
    notes: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "smap_grid": self.smap_grid,
            "modis_grid": self.modis_grid,
            "smap_resolution_m": self.smap_resolution_m,
            "modis_resolution_m": self.modis_resolution_m,
            "resolution_ratio": self.resolution_ratio,
            "crs_match": self.crs_match,
            "smap_bounds": self.smap_bounds,
            "modis_bounds": self.modis_bounds,
            "geographic_overlap": self.geographic_overlap,
            "gujarat_coverage_smap": self.gujarat_coverage_smap,
            "gujarat_coverage_modis": self.gujarat_coverage_modis,
            "notes": self.notes,
        }


@dataclass(frozen=True, slots=True)
class TemporalCompatibility:
    """Temporal compatibility assessment."""

    smap_temporal: dict[str, Any]
    modis_temporal: dict[str, Any]
    smap_interval_hours: int
    modis_interval_days: int
    smap_dates: list[str]
    modis_dates: list[str]
    common_date_range: dict[str, str]
    alignment_strategy: str
    notes: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "smap_temporal": self.smap_temporal,
            "modis_temporal": self.modis_temporal,
            "smap_interval_hours": self.smap_interval_hours,
            "modis_interval_days": self.modis_interval_days,
            "smap_dates": self.smap_dates,
            "modis_dates": self.modis_dates,
            "common_date_range": self.common_date_range,
            "alignment_strategy": self.alignment_strategy,
            "notes": self.notes,
        }


@dataclass(frozen=True, slots=True)
class SemanticCompatibility:
    """Semantic compatibility assessment."""

    smap_variables: dict[str, str]
    modis_variables: dict[str, str]
    common_concepts: list[str]
    drought_relevant_pairs: list[dict[str, str]]
    notes: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "smap_variables": self.smap_variables,
            "modis_variables": self.modis_variables,
            "common_concepts": self.common_concepts,
            "drought_relevant_pairs": self.drought_relevant_pairs,
            "notes": self.notes,
        }


@dataclass(frozen=True, slots=True)
class QualityCompatibility:
    """Quality and missing-data compatibility assessment."""

    smap_fill_fraction: float
    modis_fill_fraction: float
    smap_valid_fraction: float
    modis_valid_fraction: float
    smap_qa_available: bool
    modis_qa_available: bool
    qa_compatibility: str
    notes: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "smap_fill_fraction": self.smap_fill_fraction,
            "modis_fill_fraction": self.modis_fill_fraction,
            "smap_valid_fraction": self.smap_valid_fraction,
            "modis_valid_fraction": self.modis_valid_fraction,
            "smap_qa_available": self.smap_qa_available,
            "modis_qa_available": self.modis_qa_available,
            "qa_compatibility": self.qa_compatibility,
            "notes": self.notes,
        }


@dataclass(frozen=True, slots=True)
class CompatibilityAssessment:
    """Complete cross-dataset compatibility assessment."""

    spatial: SpatialCompatibility
    temporal: TemporalCompatibility
    semantic: SemanticCompatibility
    quality: QualityCompatibility
    overall: str  # "compatible", "partially_compatible", "incompatible"
    recommendations: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "spatial": self.spatial.to_dict(),
            "temporal": self.temporal.to_dict(),
            "semantic": self.semantic.to_dict(),
            "quality": self.quality.to_dict(),
            "overall": self.overall,
            "recommendations": self.recommendations,
        }


def assess_spatial_compatibility(
    smap_inventory: dict[str, Any],
    modis_inventory: dict[str, Any],
) -> SpatialCompatibility:
    """Assess spatial compatibility between SMAP and MODIS."""
    notes = []

    # SMAP grid info (from first granule)
    smap_grid = {}
    smap_bounds = {"west": -180.0, "east": 180.0, "south": -85.04456, "north": 85.04456}
    if smap_inventory.get("granules"):
        first = smap_inventory["granules"][0]
        grid = first.get("grid", {})
        smap_grid = {
            "projection": grid.get("projection"),
            "x_size": grid.get("x_size"),
            "y_size": grid.get("y_size"),
            "resolution_m": grid.get("resolution_m"),
        }
        # Lat/lon bounds from cell_lat/cell_lon
        smap_bounds = {
            "west": grid.get("cell_lon_min", -180.0),
            "east": grid.get("cell_lon_max", 180.0),
            "south": grid.get("cell_lat_min", -85.04456),
            "north": grid.get("cell_lat_max", 85.04456),
        }

    # MODIS grid info (from first composite)
    modis_grid = {}
    modis_bounds = {}
    if modis_inventory.get("composites"):
        first = modis_inventory["composites"][0]
        ndvi_info = first.get("ndvi_info", {})
        modis_grid = {
            "projection": "Sinusoidal (MODLAND)",
            "x_size": ndvi_info.get("width"),
            "y_size": ndvi_info.get("height"),
            "resolution_m": ndvi_info.get("pixel_size_m", [231.66, 231.66])[0],
        }
        bounds = ndvi_info.get("bounds", {})
        modis_bounds = {
            "left": bounds.get("left"),
            "right": bounds.get("right"),
            "bottom": bounds.get("bottom"),
            "top": bounds.get("top"),
        }

    smap_resolution = smap_grid.get("resolution_m", 9000.0)
    modis_resolution = modis_grid.get("resolution_m", 231.66)
    resolution_ratio = smap_resolution / modis_resolution

    # CRS match check
    smap_grid.get("projection", "").lower()
    crs_match = False  # EASE-Grid 2.0 cylindrical equal-area vs MODIS sinusoidal

    # Geographic overlap: SMAP is global, MODIS is subset
    geographic_overlap = True

    # Gujarat coverage
    gujarat_bbox = [68.1, 20.1, 74.5, 24.7]  # min_lon, min_lat, max_lon, max_lat
    gujarat_in_smap = (
        smap_bounds["west"] <= gujarat_bbox[0]
        and smap_bounds["east"] >= gujarat_bbox[2]
        and smap_bounds["south"] <= gujarat_bbox[1]
        and smap_bounds["north"] >= gujarat_bbox[3]
    )

    # MODIS bounds are in sinusoidal meters, need conversion for exact check
    # For now, note that MODIS was extracted with Gujarat bbox
    gujarat_coverage_smap = "full (global product)" if gujarat_in_smap else "partial"
    gujarat_coverage_modis = "subset (AppEEARS area extraction)"

    notes.append(
        "SMAP uses EASE-Grid 2.0 cylindrical equal-area (9 km); MODIS uses sinusoidal (250 m)"
    )
    notes.append(f"Resolution ratio ~{resolution_ratio:.0f}:1 (SMAP:MODIS)")
    notes.append("Different projections - reprojection required for pixel-level alignment")
    notes.append("SMAP granules are global; MODIS files are Gujarat subset")
    notes.append("Gujarat boundary masking needed for both datasets (current bbox is rectangular)")

    return SpatialCompatibility(
        smap_grid=smap_grid,
        modis_grid=modis_grid,
        smap_resolution_m=smap_resolution,
        modis_resolution_m=modis_resolution,
        resolution_ratio=resolution_ratio,
        crs_match=crs_match,
        smap_bounds=smap_bounds,
        modis_bounds=modis_bounds,
        geographic_overlap=geographic_overlap,
        gujarat_coverage_smap=gujarat_coverage_smap,
        gujarat_coverage_modis=gujarat_coverage_modis,
        notes=notes,
    )


def assess_temporal_compatibility(
    smap_inventory: dict[str, Any],
    modis_inventory: dict[str, Any],
) -> TemporalCompatibility:
    """Assess temporal compatibility between SMAP and MODIS."""
    notes = []

    # SMAP temporal
    smap_dates = []
    smap_range = {"start": None, "end": None}
    if smap_inventory.get("granules"):
        for g in smap_inventory["granules"]:
            tc = g.get("temporal_coverage", {})
            if tc.get("range_beginning"):
                smap_dates.append(tc["range_beginning"][:10])
                if smap_range["start"] is None or tc["range_beginning"][:10] < smap_range["start"]:
                    smap_range["start"] = tc["range_beginning"][:10]
                if smap_range["end"] is None or tc["range_beginning"][:10] > smap_range["end"]:
                    smap_range["end"] = tc["range_beginning"][:10]

    smap_dates = sorted(set(smap_dates))
    smap_interval_hours = 3  # 3-hourly

    # MODIS temporal
    modis_dates = []
    modis_range = {"start": None, "end": None}
    if modis_inventory.get("composites"):
        for c in modis_inventory["composites"]:
            date = c.get("composite_date")
            if date:
                modis_dates.append(date)
                if modis_range["start"] is None or date < modis_range["start"]:
                    modis_range["start"] = date
                if modis_range["end"] is None or date > modis_range["end"]:
                    modis_range["end"] = date

    modis_dates = sorted(set(modis_dates))
    modis_interval_days = 16  # 16-day composite

    # Common date range
    common_start = None
    common_end = None
    if smap_dates and modis_dates:
        common_start = max(smap_dates[0], modis_dates[0])
        common_end = min(smap_dates[-1], modis_dates[-1])

    common_range: dict[str, str] = {"start": common_start or "", "end": common_end or ""}

    # Alignment strategy
    alignment_strategy = "smap_daily_to_modis_composite"
    notes.append("SMAP: 3-hourly granules, daily sample at 09:00-12:00 UTC (one per day)")
    notes.append("MODIS: 16-day composite (NDVI average over period)")
    notes.append(
        "Observation times DO NOT match: SMAP is instantaneous 3-hour window; MODIS is 16-day average"
    )
    notes.append("Temporal alignment strategies for Phase 6:")
    notes.append("  1. Aggregate daily SMAP to 16-day composite matching MODIS dates")
    notes.append("  2. Use MODIS composite date as center, find nearest SMAP days")
    notes.append("  3. Interpolate SMAP daily to MODIS composite dates")
    notes.append("  4. Use all SMAP days within MODIS composite period and average")

    return TemporalCompatibility(
        smap_temporal={
            "interval_hours": smap_interval_hours,
            "dates": smap_dates,
            "range": smap_range,
        },
        modis_temporal={
            "interval_days": modis_interval_days,
            "dates": modis_dates,
            "range": modis_range,
        },
        smap_interval_hours=smap_interval_hours,
        modis_interval_days=modis_interval_days,
        smap_dates=smap_dates,
        modis_dates=modis_dates,
        common_date_range=common_range,
        alignment_strategy=alignment_strategy,
        notes=notes,
    )


def assess_semantic_compatibility(
    smap_inventory: dict[str, Any],
    modis_inventory: dict[str, Any],
) -> SemanticCompatibility:
    """Assess semantic (variable meaning) compatibility."""
    notes = []

    # Key SMAP variables for drought
    smap_vars = {}
    if smap_inventory.get("granules"):
        first = smap_inventory["granules"][0]
        for var_name, var_info in first.get("variables", {}).items():
            if "sm_" in var_name or "soil" in var_name.lower() or "moisture" in var_name.lower():
                smap_vars[var_name] = var_info.get("long_name", var_info.get("units", ""))

    # MODIS variables
    modis_vars = {}
    if modis_inventory.get("composites"):
        first = modis_inventory["composites"][0]
        ndvi_info = first.get("ndvi_info", {})
        first.get("qa_info", {})
        modis_vars["NDVI"] = f"NDVI (scaled by {ndvi_info.get('scale_factor', 0.0001)})"
        modis_vars["VI_Quality"] = "Quality assurance bit flags"

    # Common concepts
    common = ["vegetation condition", "soil moisture", "drought stress"]

    # Drought-relevant variable pairs
    drought_pairs = [
        {
            "smap": "sm_surface (0-5 cm soil moisture, m3/m3)",
            "modis": "NDVI (vegetation greenness, unitless -1 to 1)",
            "relationship": "SMAP measures water availability; MODIS measures vegetation response. Lag expected.",
        },
        {
            "smap": "sm_rootzone (0-100 cm soil moisture, m3/m3)",
            "modis": "NDVI",
            "relationship": "Root-zone moisture drives vegetation health over weeks to months.",
        },
        {
            "smap": "sm_profile (0 to bedrock soil moisture, m3/m3)",
            "modis": "NDVI",
            "relationship": "Total column moisture for deep-rooted vegetation.",
        },
        {
            "smap": "sm_surface_wetness (relative saturation 0-1)",
            "modis": "NDVI",
            "relationship": "Normalized soil wetness for cross-location comparison.",
        },
    ]

    notes.append("SMAP L4 is a model-assimilation product (not direct retrieval)")
    notes.append(
        "MODIS NDVI is a 16-day composite of atmospherically corrected surface reflectance"
    )
    notes.append(
        "Different physical quantities: soil moisture (m3/m3) vs vegetation index (unitless)"
    )
    notes.append("SMAP has ancillary variables (LAI, precip, ET, soil temp) useful for context")

    return SemanticCompatibility(
        smap_variables=smap_vars,
        modis_variables=modis_vars,
        common_concepts=common,
        drought_relevant_pairs=drought_pairs,
        notes=notes,
    )


def assess_quality_compatibility(
    smap_inventory: dict[str, Any],
    modis_inventory: dict[str, Any],
) -> QualityCompatibility:
    """Assess quality and missing-data compatibility."""
    notes = []

    # SMAP quality
    smap_fill = 0.0
    smap_valid = 1.0
    if smap_inventory.get("summary", {}).get("soil_moisture_summary"):
        sm = smap_inventory["summary"]["soil_moisture_summary"]
        # Average valid fraction across key variables
        valid_fractions = [
            v.get("valid_fraction_mean", 1.0)
            for v in sm.values()
            if v.get("valid_fraction_mean") is not None
        ]
        if valid_fractions:
            smap_valid = float(np.mean(valid_fractions))
    smap_fill = 1.0 - smap_valid

    # MODIS quality
    modis_fill = 0.0
    modis_valid = 1.0
    if modis_inventory.get("summary", {}).get("ndvi_summary"):
        ns = modis_inventory["summary"]["ndvi_summary"]
        modis_fill = ns.get("fill_fraction_mean", 0.0)
        modis_valid = ns.get("valid_scaled_fraction_mean", 1.0)

    smap_qa = (
        False  # SMAP L4 has no per-pixel QA in geophysical data (has DataQuality metadata group)
    )
    modis_qa = True  # MODIS has VI_Quality layer with bit flags

    qa_compat = "different_schemes"
    notes.append(
        "SMAP L4: no per-pixel QA flags in geophysical data; has dataset-level DataQuality metadata"
    )
    notes.append(
        "MODIS: per-pixel 16-bit QA layer with detailed bit flags (usefulness, clouds, aerosols, etc.)"
    )
    notes.append("QA schemes are fundamentally different; cannot be directly compared")

    return QualityCompatibility(
        smap_fill_fraction=smap_fill,
        modis_fill_fraction=modis_fill,
        smap_valid_fraction=smap_valid,
        modis_valid_fraction=modis_valid,
        smap_qa_available=smap_qa,
        modis_qa_available=modis_qa,
        qa_compatibility=qa_compat,
        notes=notes,
    )


def assess_compatibility(
    smap_inventory_path: Path,
    modis_inventory_path: Path,
) -> CompatibilityAssessment:
    """Run full compatibility assessment from inventory files."""
    with smap_inventory_path.open("r") as f:
        smap_inv = json.load(f)
    with modis_inventory_path.open("r") as f:
        modis_inv = json.load(f)

    spatial = assess_spatial_compatibility(smap_inv, modis_inv)
    temporal = assess_temporal_compatibility(smap_inv, modis_inv)
    semantic = assess_semantic_compatibility(smap_inv, modis_inv)
    quality = assess_quality_compatibility(smap_inv, modis_inv)

    # Overall assessment
    # Spatial: different projections, different resolutions -> partially compatible
    # Temporal: different intervals, no direct observation overlap -> partially compatible
    # Semantic: different physical quantities but drought-relevant -> compatible
    # Quality: different QA schemes -> partially compatible
    overall = "partially_compatible"

    recommendations = [
        "Phase 6 must reproject both datasets to a common CRS (recommend EPSG:4326 for Gujarat)",
        "Phase 6 must resample to common resolution (recommend 250 m to match MODIS, or 9 km to match SMAP)",
        "Phase 6 must implement temporal alignment: aggregate daily SMAP to 16-day MODIS composite periods",
        "Phase 6 must apply Gujarat boundary mask (not just bbox) to both datasets",
        "Phase 6 should use MODIS VI_Quality flags to mask low-quality NDVI pixels",
        "Phase 6 should document SMAP's model-assimilation nature vs MODIS's retrieval nature",
        "Consider using SMAP ancillary variables (precip, ET, LAI) as additional predictors",
        "Validate SMAP soil moisture against in-situ data if available for Gujarat",
    ]

    return CompatibilityAssessment(
        spatial=spatial,
        temporal=temporal,
        semantic=semantic,
        quality=quality,
        overall=overall,
        recommendations=recommendations,
    )


def write_assessment_markdown(assessment: CompatibilityAssessment, output_path: Path) -> None:
    """Write the compatibility assessment as Markdown."""
    lines = [
        "# Cross-Dataset Compatibility Assessment: MODIS NDVI vs SMAP L4",
        "",
        f"**Generated:** {datetime.now().isoformat()}",
        f"**Overall Assessment:** {assessment.overall.upper()}",
        "",
        "## Executive Summary",
        "",
        "SMAP L4 (9 km, 3-hourly, model-assimilation soil moisture) and MODIS MOD13Q1 v061 (250 m, 16-day composite NDVI) "
        "are **partially compatible** for joint drought analysis. Key challenges: different projections, different "
        "spatial resolutions, different temporal sampling, and fundamentally different physical quantities. "
        "However, both cover Gujarat during the 2023 monsoon season and measure complementary aspects of the "
        "soil-vegetation-atmosphere system.",
        "",
        "## Spatial Compatibility",
        "",
        f"- **SMAP grid:** {assessment.spatial.smap_grid.get('projection', 'EASE-Grid 2.0')} ({assessment.spatial.smap_resolution_m:.0f} m)",
        f"- **MODIS grid:** {assessment.spatial.modis_grid.get('projection', 'Sinusoidal')} ({assessment.spatial.modis_resolution_m:.1f} m)",
        f"- **Resolution ratio:** {assessment.spatial.resolution_ratio:.0f}:1 (SMAP:MODIS)",
        f"- **CRS match:** {assessment.spatial.crs_match}",
        f"- **Geographic overlap:** {assessment.spatial.geographic_overlap}",
        f"- **Gujarat coverage (SMAP):** {assessment.spatial.gujarat_coverage_smap}",
        f"- **Gujarat coverage (MODIS):** {assessment.spatial.gujarat_coverage_modis}",
        "",
        "### Notes",
        *[f"- {note}" for note in assessment.spatial.notes],
        "",
        "## Temporal Compatibility",
        "",
        f"- **SMAP interval:** {assessment.temporal.smap_interval_hours} hours (daily sample at 09:00-12:00 UTC)",
        f"- **MODIS interval:** {assessment.temporal.modis_interval_days} days (16-day composite)",
        f"- **SMAP dates:** {len(assessment.temporal.smap_dates)} days ({assessment.temporal.smap_dates[0] if assessment.temporal.smap_dates else 'N/A'} to {assessment.temporal.smap_dates[-1] if assessment.temporal.smap_dates else 'N/A'})",
        f"- **MODIS dates:** {len(assessment.temporal.modis_dates)} composites ({assessment.temporal.modis_dates[0] if assessment.temporal.modis_dates else 'N/A'} to {assessment.temporal.modis_dates[-1] if assessment.temporal.modis_dates else 'N/A'})",
        f"- **Common date range:** {assessment.temporal.common_date_range.get('start')} to {assessment.temporal.common_date_range.get('end')}",
        "",
        "### Alignment Strategy for Phase 6",
        f"- Recommended: {assessment.temporal.alignment_strategy}",
        "",
        "### Notes",
        *[f"- {note}" for note in assessment.temporal.notes],
        "",
        "## Semantic Compatibility",
        "",
        "### SMAP Variables (drought-relevant)",
        *[f"- **{k}**: {v}" for k, v in list(assessment.semantic.smap_variables.items())[:10]],
        f"- ... and {max(0, len(assessment.semantic.smap_variables) - 10)} more",
        "",
        "### MODIS Variables",
        *[f"- **{k}**: {v}" for k, v in assessment.semantic.modis_variables.items()],
        "",
        "### Drought-Relevant Variable Pairs",
        *[
            f"- **SMAP {pair['smap']}** ↔ **MODIS {pair['modis']}**: {pair['relationship']}"
            for pair in assessment.semantic.drought_relevant_pairs
        ],
        "",
        "### Notes",
        *[f"- {note}" for note in assessment.semantic.notes],
        "",
        "## Quality & Missing Data Compatibility",
        "",
        f"- **SMAP fill fraction:** {assessment.quality.smap_fill_fraction:.1%}",
        f"- **MODIS fill fraction:** {assessment.quality.modis_fill_fraction:.1%}",
        f"- **SMAP valid fraction (soil moisture):** {assessment.quality.smap_valid_fraction:.1%}",
        f"- **MODIS valid fraction (NDVI):** {assessment.quality.modis_valid_fraction:.1%}",
        f"- **SMAP per-pixel QA:** {assessment.quality.smap_qa_available}",
        f"- **MODIS per-pixel QA:** {assessment.quality.modis_qa_available}",
        f"- **QA compatibility:** {assessment.quality.qa_compatibility}",
        "",
        "### Notes",
        *[f"- {note}" for note in assessment.quality.notes],
        "",
        "## Recommendations for Phase 6",
        *[f"{i}. {rec}" for i, rec in enumerate(assessment.recommendations, 1)],
    ]
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines), encoding="utf-8")


def write_assessment_json(assessment: CompatibilityAssessment, output_path: Path) -> None:
    """Write the compatibility assessment as JSON."""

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
        "assessment_metadata": {
            "assessment_date": datetime.now().isoformat(),
            "phase": "Phase 5",
            "overall": assessment.overall,
        },
        "spatial": assessment.spatial.to_dict(),
        "temporal": assessment.temporal.to_dict(),
        "semantic": assessment.semantic.to_dict(),
        "quality": assessment.quality.to_dict(),
        "recommendations": assessment.recommendations,
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, ensure_ascii=False, cls=NumpyEncoder)


if __name__ == "__main__":
    import sys

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )

    smap_path = Path("reports/phase5/smap_inventory.json")
    modis_path = Path("reports/phase5/modis_inventory.json")

    if not smap_path.exists() or not modis_path.exists():
        log.error("Inventory files not found. Run SMAP and MODIS inspections first.")
        sys.exit(1)

    try:
        assessment = assess_compatibility(smap_path, modis_path)
        write_assessment_markdown(assessment, Path("reports/phase5/compatibility_assessment.md"))
        write_assessment_json(assessment, Path("reports/phase5/compatibility_assessment.json"))
        print("Compatibility assessment written to reports/phase5/")
        sys.exit(0)
    except Exception:
        log.exception("Compatibility assessment failed")
        sys.exit(1)
