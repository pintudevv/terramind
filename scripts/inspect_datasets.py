#!/usr/bin/env python3
"""Phase 5: Inspect SMAP and MODIS datasets and produce quality-control reports."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from terramind.inspection.compatibility import (
    assess_compatibility,
    write_assessment_json,
    write_assessment_markdown,
)
from terramind.inspection.modis import (
    inspect_all_composites,
)
from terramind.inspection.modis import (
    write_inventory_json as write_modis_inventory,
)
from terramind.inspection.smap import (
    inspect_all_granules,
)
from terramind.inspection.smap import (
    write_inventory_json as write_smap_inventory,
)

log = logging.getLogger(__name__)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Phase 5: Dataset inspection and quality control for TerraMind AI"
    )
    parser.add_argument(
        "--raw-root",
        type=Path,
        default=None,
        help="Raw data root directory (default: from configs/data.yaml)",
    )
    parser.add_argument(
        "--reports-dir",
        type=Path,
        default=Path("reports/phase5"),
        help="Output directory for reports (default: reports/phase5)",
    )
    parser.add_argument(
        "--sample-fraction",
        type=float,
        default=0.01,
        help="Fraction of pixels to sample for SMAP statistics (default: 0.01 = 1%%)",
    )
    parser.add_argument(
        "--only",
        choices=["smap", "modis", "compatibility", "all"],
        default="all",
        help="Run only specific inspection (default: all)",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Enable verbose logging",
    )
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    reports_dir = args.reports_dir
    reports_dir.mkdir(parents=True, exist_ok=True)

    smap_inventory_path = reports_dir / "smap_inventory.json"
    modis_inventory_path = reports_dir / "modis_inventory.json"

    try:
        if args.only in ("smap", "all"):
            log.info("=" * 60)
            log.info("Starting SMAP L4 HDF5 inspection")
            log.info("=" * 60)
            inspections, summary = inspect_all_granules(
                raw_root=args.raw_root,
                sample_fraction=args.sample_fraction,
            )
            write_smap_inventory(inspections, summary, smap_inventory_path)
            log.info(f"SMAP inventory written to {smap_inventory_path}")
            log.info(f"Inspected {len(inspections)} granules")

        if args.only in ("modis", "all"):
            log.info("=" * 60)
            log.info("Starting MODIS GeoTIFF inspection")
            log.info("=" * 60)
            inspections, summary = inspect_all_composites(raw_root=args.raw_root)
            write_modis_inventory(inspections, summary, modis_inventory_path)
            log.info(f"MODIS inventory written to {modis_inventory_path}")
            log.info(f"Inspected {len(inspections)} composites")

        if args.only in ("compatibility", "all"):
            if not smap_inventory_path.exists():
                log.error(f"SMAP inventory not found: {smap_inventory_path}")
                log.error("Run SMAP inspection first (--only smap or --only all)")
                return 1
            if not modis_inventory_path.exists():
                log.error(f"MODIS inventory not found: {modis_inventory_path}")
                log.error("Run MODIS inspection first (--only modis or --only all)")
                return 1

            log.info("=" * 60)
            log.info("Starting cross-dataset compatibility assessment")
            log.info("=" * 60)
            assessment = assess_compatibility(smap_inventory_path, modis_inventory_path)
            write_assessment_markdown(assessment, reports_dir / "compatibility_assessment.md")
            write_assessment_json(assessment, reports_dir / "compatibility_assessment.json")
            log.info(f"Compatibility assessment written to {reports_dir}")

        if args.only == "all":
            log.info("=" * 60)
            log.info("Generating Phase 5 summary reports")
            log.info("=" * 60)
            generate_data_quality_summary(
                smap_inventory_path,
                modis_inventory_path,
                reports_dir / "data_quality_summary.json",
            )
            generate_phase5_report(
                smap_inventory_path,
                modis_inventory_path,
                reports_dir / "compatibility_assessment.json",
                reports_dir / "phase5_report.md",
            )

        log.info("Phase 5 inspection completed successfully")
        return 0

    except Exception:
        log.exception("Inspection failed")
        return 1


def generate_data_quality_summary(
    smap_path: Path,
    modis_path: Path,
    output_path: Path,
) -> None:
    """Generate a combined data quality summary JSON."""
    import json

    with smap_path.open() as f:
        smap = json.load(f)
    with modis_path.open() as f:
        modis = json.load(f)

    summary = {
        "generated_at": __import__("datetime").datetime.now().isoformat(),
        "phase": "Phase 5",
        "smap": {
            "granules_inspected": smap.get("inspection_metadata", {}).get("granules_inspected", 0),
            "total_variables": smap.get("inspection_metadata", {}).get(
                "total_variables_discovered", 0
            ),
            "key_soil_moisture_variables": {
                "surface_sm": "sm_surface (0-5 cm, m3/m3)",
                "rootzone_sm": "sm_rootzone (0-100 cm, m3/m3)",
                "profile_sm": "sm_profile (0 to bedrock, m3/m3)",
            },
            "soil_moisture_summary": smap.get("summary", {}).get("soil_moisture_summary", {}),
            "fill_fraction_overall": 0.0,
            "valid_fraction_overall": 1.0,
            "common_issues": smap.get("summary", {}).get("common_issues", {}),
        },
        "modis": {
            "composites_inspected": modis.get("inspection_metadata", {}).get(
                "composites_inspected", 0
            ),
            "composite_dates": modis.get("summary", {}).get("composite_dates", []),
            "ndvi_summary": modis.get("summary", {}).get("ndvi_summary", {}),
            "qa_summary": modis.get("summary", {}).get("qa_summary", {}),
            "common_issues": modis.get("summary", {}).get("common_issues", {}),
        },
    }

    if smap.get("summary", {}).get("soil_moisture_summary"):
        sm = smap["summary"]["soil_moisture_summary"]
        valid_fractions = [
            v.get("valid_fraction_mean", 1.0)
            for v in sm.values()
            if v.get("valid_fraction_mean") is not None
        ]
        if valid_fractions:
            summary["smap"]["valid_fraction_overall"] = float(
                sum(valid_fractions) / len(valid_fractions)
            )
            summary["smap"]["fill_fraction_overall"] = (
                1.0 - summary["smap"]["valid_fraction_overall"]
            )

    output_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    log.info(f"Data quality summary written to {output_path}")


def generate_phase5_report(
    smap_path: Path,
    modis_path: Path,
    compat_path: Path,
    output_path: Path,
) -> None:
    """Generate the main Phase 5 Markdown report."""
    import json

    with smap_path.open() as f:
        smap = json.load(f)
    with modis_path.open() as f:
        modis = json.load(f)
    with compat_path.open() as f:
        compat = json.load(f)

    smap_meta = smap.get("inspection_metadata", {})
    modis_meta = modis.get("inspection_metadata", {})
    compat_meta = compat.get("assessment_metadata", {})

    dt_now = __import__("datetime").datetime.now().isoformat()

    lines = []
    lines.append("# TerraMind AI - Phase 5 Report: Dataset Inspection & Quality Control")
    lines.append("")
    lines.append(f"**Generated:** {dt_now}")
    lines.append(f"**Phase 5 Inspection Date:** {compat_meta.get('assessment_date', 'unknown')}")
    lines.append("")
    lines.append("## 1. Overview")
    lines.append("")
    lines.append(
        "This report documents the scientific inspection and quality control of two NASA Earth observation "
    )
    lines.append("datasets acquired in Phases 3 and 4:")
    lines.append("")
    lines.append(
        "- **SMAP L4 (SPL4SMGP v008)**: 92 daily granules (2023-06-01 to 2023-08-31) at 09:00-12:00 UTC, "
    )
    lines.append("9 km EASE-Grid 2.0, model-assimilation soil moisture")
    lines.append(
        "- **MODIS MOD13Q1 v061**: 3 NDVI/VI_Quality composite pairs (2023-05-25, 2023-06-10, 2023-06-26), "
    )
    lines.append("250 m sinusoidal grid, 16-day vegetation index composite")
    lines.append("")
    lines.append(
        "Both datasets cover a rectangular search envelope around Gujarat, India (68.1\u00b0E\u201374.5\u00b0E, 20.1\u00b0N\u201324.7\u00b0N)."
    )
    lines.append("")
    lines.append("## 2. SMAP L4 Inventory Summary")
    lines.append("")
    lines.append(f"- **Granules inspected:** {smap_meta.get('granules_inspected', 0)} / 92")
    lines.append(
        f"- **Product:** {smap_meta.get('product', 'SPL4SMGP')} v{smap_meta.get('version', '008')}"
    )
    lines.append(
        f"- **Total variables discovered:** {smap_meta.get('total_variables_discovered', 0)}"
    )
    lines.append(
        "- **Grid:** EASE-Grid 2.0 cylindrical equal-area, 1624 \u00d7 3856, ~9 km resolution"
    )
    lines.append(
        "- **Projection:** Lambert cylindrical equal-area (standard parallel 30\u00b0N, central meridian 0\u00b0)"
    )
    lines.append("- **Coverage:** Global (includes Gujarat fully)")
    lines.append("")
    lines.append("### Key Soil Moisture Variables")
    lines.append("")
    lines.append("| Variable | Path | Description | Units | Valid Range | Fill Value |")
    lines.append("|----------|------|-------------|-------|-------------|------------|")
    lines.append(
        "| **Surface SM** | `Geophysical_Data/sm_surface` | Top layer soil moisture (0-5 cm) | m\u00b3/m\u00b3 | 0.0 \u2013 0.9 | -9999.0 |"
    )
    lines.append(
        "| **Root-zone SM** | `Geophysical_Data/sm_rootzone` | Root zone soil moisture (0-100 cm) | m\u00b3/m\u00b3 | 0.0 \u2013 0.9 | -9999.0 |"
    )
    lines.append(
        "| **Profile SM** | `Geophysical_Data/sm_profile` | Total profile soil moisture (0 to bedrock) | m\u00b3/m\u00b3 | 0.0 \u2013 0.9 | -9999.0 |"
    )
    lines.append(
        "| Surface Wetness | `Geophysical_Data/sm_surface_wetness` | Relative saturation (0-5 cm) | dimensionless | 0.0 \u2013 1.0 | -9999.0 |"
    )
    lines.append(
        "| Root-zone Wetness | `Geophysical_Data/sm_rootzone_wetness` | Relative saturation (0-100 cm) | dimensionless | 0.0 \u2013 1.0 | -9999.0 |"
    )
    lines.append(
        "| Profile Wetness | `Geophysical_Data/sm_profile_wetness` | Relative saturation (full profile) | dimensionless | 0.0 \u2013 1.0 | -9999.0 |"
    )
    lines.append("")
    lines.append("### Ancillary Variables Relevant to Drought")
    lines.append("")
    lines.append("| Variable | Description | Units |")
    lines.append("|----------|-------------|-------|")
    lines.append("| `leaf_area_index` | Vegetation leaf area index | m\u00b2/m\u00b2 |")
    lines.append("| `mwrtm_vegopacity` | Microwave vegetation opacity | 1 |")
    lines.append(
        "| `precipitation_total_surface_flux` | Total surface precipitation | kg/m\u00b2/s |"
    )
    lines.append("| `soil_temp_layer1` | Soil temperature (top layer) | K |")
    lines.append("| `land_fraction_wilting` | Fractional wilting area | dimensionless |")
    lines.append("| `land_evapotranspiration_flux` | Evapotranspiration | kg/m\u00b2/s |")
    lines.append("| `net_downward_shortwave_flux` | Downward shortwave radiation | W/m\u00b2 |")
    lines.append("| `surface_pressure` | Surface pressure | Pa |")
    lines.append("")
    lines.append("### Soil Moisture Quality Summary")
    lines.append("")
    lines.append("| Metric | Surface SM | Root-zone SM | Profile SM |")
    lines.append("|--------|------------|--------------|------------|")

    sm_summary = smap.get("summary", {}).get("soil_moisture_summary", {})
    for var in ["sm_surface", "sm_rootzone", "sm_profile"]:
        if var in sm_summary:
            v = sm_summary[var]
            vf = v.get("valid_fraction_mean", "N/A")
            if isinstance(vf, float):
                vf = f"{vf:.1%}"
            lines.append(
                f"| Valid fraction (mean) | {vf} | "
                f"{sm_summary.get('sm_rootzone', {}).get('valid_fraction_mean', 'N/A'):.1%} | "
                f"{sm_summary.get('sm_profile', {}).get('valid_fraction_mean', 'N/A'):.1%} |"
            )
            break

    lines.append("")
    lines.append("### Common Issues (SMAP)")
    lines.append("")

    for issue, count in smap.get("summary", {}).get("common_issues", {}).items():
        lines.append(f"- {issue}: {count} granules")

    lines.append("")
    lines.append("## 3. MODIS MOD13Q1 v061 Inventory Summary")
    lines.append("")
    lines.append(f"- **Composites inspected:** {modis_meta.get('composites_inspected', 0)}")
    lines.append(
        f"- **Product:** {modis_meta.get('product', 'MOD13Q1')} v{modis_meta.get('version', '061')}"
    )
    lines.append(
        f"- **Composite dates:** {', '.join(modis.get('summary', {}).get('composite_dates', []))}"
    )
    lines.append("- **Grid:** MODIS sinusoidal (MODLAND), 3886 \u00d7 2209, ~231.66 m resolution")
    lines.append("- **Projection:** Sinusoidal (EPSG: not assigned, custom sphere R=6371007.181 m)")
    lines.append("- **Coverage:** Gujarat subset (AppEEARS area extraction)")
    lines.append("")
    lines.append("### NDVI Variables")
    lines.append("")
    lines.append(
        "| Variable | Path | Raw Type | Scale Factor | Fill Value | Valid Range (scaled) |"
    )
    lines.append("|----------|------|----------|--------------|------------|---------------------|")
    lines.append("| NDVI | Band 1 | int16 | 0.0001 | -3000 | -0.2 to 1.0 |")
    lines.append("| VI Quality | Band 1 | uint16 | 1.0 | 65535 | 0-65534 (bit flags) |")
    lines.append("")
    lines.append("### NDVI Quality Summary")
    lines.append("")
    lines.append("| Metric | Value |")
    lines.append("|--------|-------|")

    ns = modis.get("summary", {}).get("ndvi_summary", {})
    msom = ns.get("mean_of_scaled_means", "N/A")
    if isinstance(msom, float):
        msom = f"{msom:.4f}"
    ffm = ns.get("fill_fraction_mean", "N/A")
    if isinstance(ffm, float):
        ffm = f"{ffm:.1%}"
    vsfm = ns.get("valid_scaled_fraction_mean", "N/A")
    if isinstance(vsfm, float):
        vsfm = f"{vsfm:.1%}"
    lines.append(f"| Mean of scaled means | {msom} |")
    lines.append(f"| Fill fraction (mean) | {ffm} |")
    lines.append(f"| Valid scaled fraction (mean) | {vsfm} |")
    lines.append("")
    lines.append("### VI Quality Bit Field Summary (aggregated across 3 composites)")
    lines.append("")
    lines.append("| Field | Description | Key Counts |")
    lines.append("|-------|-------------|------------|")

    qa_summary = modis.get("summary", {}).get("qa_summary", {})
    bit_fields = qa_summary.get("bit_field_totals", {})
    for field_name, counts in bit_fields.items():
        top_counts = sorted(counts.items(), key=lambda x: x[1], reverse=True)[:3]
        lines.append(
            f"| {field_name} | {field_name.replace('_', ' ').title()} | {', '.join(f'{k}={v}' for k, v in top_counts)} |"
        )

    lines.append("")
    lines.append("### Common Issues (MODIS)")
    lines.append("")

    for issue, count in modis.get("summary", {}).get("common_issues", {}).items():
        lines.append(f"- {issue}: {count} composites")

    spat = compat.get("spatial", {})
    temp = compat.get("temporal", {})
    compat.get("semantic", {})
    qual = compat.get("quality", {})

    lines.append("")
    lines.append("## 4. Cross-Dataset Compatibility Assessment")
    lines.append("")
    lines.append(f"**Overall:** {compat_meta.get('overall', 'unknown').upper()}")
    lines.append("")
    lines.append("### Spatial")
    lines.append("")
    lines.append(
        f"- **SMAP:** {spat.get('smap_grid', {}).get('projection', 'EASE-Grid 2.0')} at {spat.get('smap_resolution_m', 9000):.0f} m"
    )
    lines.append(
        f"- **MODIS:** {spat.get('modis_grid', {}).get('projection', 'Sinusoidal')} at {spat.get('modis_resolution_m', 231.66):.1f} m"
    )
    lines.append(f"- **Resolution ratio:** {spat.get('resolution_ratio', 38.8):.0f}:1 (SMAP:MODIS)")
    lines.append(f"- **CRS match:** {spat.get('crs_match', False)}")
    lines.append(f"- **Geographic overlap:** {spat.get('geographic_overlap', True)}")
    lines.append(f"- **Gujarat coverage (SMAP):** {spat.get('gujarat_coverage_smap', 'full')}")
    lines.append(f"- **Gujarat coverage (MODIS):** {spat.get('gujarat_coverage_modis', 'subset')}")
    lines.append("")
    lines.append("### Temporal")
    lines.append("")
    lines.append(f"- **SMAP:** {temp.get('smap_interval_hours', 3)} hours (daily sample, 92 days)")
    lines.append(
        f"- **MODIS:** {temp.get('modis_interval_days', 16)} days (16-day composite, 3 periods)"
    )
    lines.append(
        f"- **Common date range:** {temp.get('common_date_range', {}).get('start')} to {temp.get('common_date_range', {}).get('end')}"
    )
    lines.append(
        f"- **Alignment strategy:** {temp.get('alignment_strategy', 'smap_daily_to_modis_composite')}"
    )
    lines.append("")
    lines.append("### Semantic")
    lines.append("")
    lines.append(
        "- **SMAP measures:** Soil moisture (m\u00b3/m\u00b3) - water volume per soil volume"
    )
    lines.append(
        "- **MODIS measures:** NDVI (unitless) - vegetation greenness from surface reflectance"
    )
    lines.append(
        "- **Relationship:** SMAP = water availability (cause); MODIS = vegetation response (effect, lagged)"
    )
    lines.append(
        "- **SMAP is model-assimilation** (GEOS-5 + SMAP obs); MODIS is retrieval (surface reflectance)"
    )
    lines.append("")
    lines.append("### Quality")
    lines.append("")
    lines.append(f"- **SMAP fill fraction:** {qual.get('smap_fill_fraction', 0):.1%}")
    lines.append(f"- **MODIS fill fraction:** {qual.get('modis_fill_fraction', 0):.1%}")
    lines.append(f"- **SMAP valid fraction:** {qual.get('smap_valid_fraction', 1):.1%}")
    lines.append(f"- **MODIS valid fraction:** {qual.get('modis_valid_fraction', 1):.1%}")
    lines.append(f"- **SMAP per-pixel QA:** {qual.get('smap_qa_available', False)}")
    lines.append(f"- **MODIS per-pixel QA:** {qual.get('modis_qa_available', True)}")
    lines.append("")
    lines.append("## 5. Key Scientific Limitations")
    lines.append("")
    lines.append(
        "1. **SMAP L4 is NOT a direct retrieval** - it is a land data assimilation product merging GEOS-5 model "
    )
    lines.append(
        "forecasts with SMAP brightness temperature observations. The soil moisture values are model-estimated "
    )
    lines.append("with observational constraints, not pure measurements.")
    lines.append("")
    lines.append(
        "2. **Temporal mismatch** - SMAP provides instantaneous 3-hourly snapshots (we selected 09:00-12:00 UTC). "
    )
    lines.append(
        "MODIS provides 16-day composites averaging over the period. Observation times DO NOT coincide."
    )
    lines.append("")
    lines.append(
        "3. **Spatial mismatch** - SMAP is 9 km (coarse); MODIS is 250 m (fine). ~38:1 resolution ratio. "
    )
    lines.append("Different projections (EASE-Grid 2.0 vs Sinusoidal) require reprojection.")
    lines.append("")
    lines.append(
        "4. **Gujarat boundary** - Both datasets use a rectangular bbox (68.1, 20.1, 74.5, 24.7) for retrieval. "
    )
    lines.append("Actual Gujarat administrative boundary masking is required in Phase 6/7.")
    lines.append("")
    lines.append(
        "5. **Different physical quantities** - Soil moisture (m\u00b3/m\u00b3) vs NDVI (unitless). "
    )
    lines.append("Cannot be directly compared without physical/statistical modeling.")
    lines.append("")
    lines.append(
        "6. **No per-pixel QA in SMAP L4 geophysical data** - Quality is at dataset level (DataQuality metadata group). "
    )
    lines.append("MODIS has detailed per-pixel 16-bit QA flags.")
    lines.append("")
    lines.append(
        "7. **Missing SMAP temporal_end in metadata** - Many granules have `temporal_end: null` in CMR/HDF5. "
    )
    lines.append("Verified via filename label (103000 = 09:00-12:00 UTC) and temporal_begin.")
    lines.append("")
    lines.append("## 6. Phase 6 Requirements")
    lines.append("")
    lines.append("Based on this assessment, Phase 6 (preprocessing & alignment) must:")
    lines.append("")
    lines.append(
        "1. **Reproject both datasets to common CRS** (recommend EPSG:4326 WGS84 for Gujarat)"
    )
    lines.append(
        "2. **Resample to common resolution** (recommend 250 m to preserve MODIS detail, or 9 km for SMAP-native)"
    )
    lines.append(
        "3. **Apply Gujarat administrative boundary mask** (Datameet India boundaries, license pending)"
    )
    lines.append(
        "4. **Temporal alignment**: Aggregate daily SMAP to 16-day MODIS composite periods (mean/median)"
    )
    lines.append(
        "5. **Apply MODIS QA masking**: Use VI_Quality bit flags to exclude low-quality NDVI pixels"
    )
    lines.append("6. **Document SMAP model-assimilation nature** in all downstream analyses")
    lines.append(
        "7. **Generate aligned analysis-ready datasets** (Zarr/Parquet) for ML/statistical modeling"
    )
    lines.append("")
    lines.append("## 7. Files Generated")
    lines.append("")
    lines.append("| File | Description |")
    lines.append("|------|-------------|")
    lines.append(
        "| `reports/phase5/smap_inventory.json` | Complete SMAP granule inspection (structure, variables, stats) |"
    )
    lines.append(
        "| `reports/phase5/modis_inventory.json` | Complete MODIS composite inspection (metadata, NDVI, QA) |"
    )
    lines.append("| `reports/phase5/data_quality_summary.json` | Combined quality metrics |")
    lines.append(
        "| `reports/phase5/compatibility_assessment.md` | Human-readable compatibility assessment |"
    )
    lines.append(
        "| `reports/phase5/compatibility_assessment.json` | Machine-readable compatibility assessment |"
    )
    lines.append("| `reports/phase5/phase5_report.md` | **This report** |")
    lines.append("")
    lines.append("## 8. Software Versions & Reproducibility")
    lines.append("")
    lines.append(f"- **Python:** {__import__('sys').version.split()[0]}")
    lines.append(f"- **h5py:** {__import__('h5py').version.version}")
    lines.append(f"- **rasterio:** {__import__('rasterio').__version__}")
    lines.append(f"- **numpy:** {__import__('numpy').__version__}")
    lines.append(
        "- **SMAP acquisition manifest:** `data/interim/manifests/acquire__smap_spl4smgp__20261119T063311Z.json`"
    )
    lines.append(
        "- **MODIS acquisition manifest:** `data/interim/manifests/acquire__modis_mod13q1__20261118T032452Z.json`"
    )
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append(
        "*This report was generated automatically by the TerraMind AI Phase 5 inspection pipeline.*"
    )
    lines.append(
        "*All original satellite files remain unmodified in `data/raw/`. No reprojection, resampling, "
    )
    lines.append("or masking was performed.*")

    output_path.write_text("\n".join(lines), encoding="utf-8")
    log.info(f"Phase 5 report written to {output_path}")


if __name__ == "__main__":
    sys.exit(main())
