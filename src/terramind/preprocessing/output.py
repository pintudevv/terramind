"""Analysis-ready output generation for Phase 6F.

This module combines processed MODIS NDVI, SMAP soil moisture, temporal
alignment, and boundary masks into analysis-ready Zarr datasets.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import xarray as xr

from terramind.acquisition.config import load_data_config
from terramind.preprocessing.boundary import (
    create_provisional_gujarat_mask,
    write_boundary_mask_json,
    write_boundary_mask_npz,
)
from terramind.preprocessing.grid import get_target_grid
from terramind.preprocessing.modis import (
    DEFAULT_QA_POLICY,
)
from terramind.preprocessing.modis_aggregation import (
    process_all_modis_composites,
)
from terramind.preprocessing.modis_aggregation import (
    write_composite_zarr as write_modis_composite_zarr,
)
from terramind.preprocessing.smap import prepare_all_smap_granules
from terramind.preprocessing.temporal import compute_all_temporal_alignments

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Phase6Output:
    """Complete Phase 6 analysis-ready output."""

    target_grid: Any  # EASEGrid2Global
    modis_composites: list[Any]  # CompositeNDVI
    smap_granules: list[dict[str, Any]]
    temporal_alignment: dict[str, Any]
    boundary_mask: Any  # BoundaryMask
    qa_policy: Any  # MODISQAPolicy
    processing_metadata: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_grid": self.target_grid.to_dict()
            if hasattr(self.target_grid, "to_dict")
            else str(self.target_grid),
            "modis_composites": [c.composite_date.isoformat() for c in self.modis_composites],
            "smap_granules": len(self.smap_granules),
            "temporal_alignment_summary": {
                "modis_composites": self.temporal_alignment.get("modis_composites", 0),
                "smap_observations": self.temporal_alignment.get("smap_observations", 0),
                "overlaps": self.temporal_alignment.get("overlaps_computed", 0),
            },
            "boundary_mask": self.boundary_mask.to_dict()
            if hasattr(self.boundary_mask, "to_dict")
            else str(self.boundary_mask),
            "qa_policy": self.qa_policy.to_dict()
            if hasattr(self.qa_policy, "to_dict")
            else str(self.qa_policy),
            "processing_metadata": self.processing_metadata,
        }


def create_analysis_ready_dataset(
    raw_root: Path | None = None,
    output_dir: Path | None = None,
    qa_policy: Any = None,  # MODISQAPolicy
) -> Phase6Output:
    """Create the complete analysis-ready Phase 6 dataset.

    This is the main Phase 6 entry point that orchestrates:
    1. Target grid definition (EASE-Grid 2.0)
    2. MODIS NDVI processing with QA filtering and aggregation
    3. SMAP soil moisture preparation
    4. Temporal alignment
    5. Boundary mask
    5. Zarr output generation
    """
    config = load_data_config()
    if raw_root is None:
        raw_root = Path(config.storage["raw"])

    if output_dir is None:
        output_dir = Path(config.storage["processed"]) / "phase6"

    if qa_policy is None:
        qa_policy = DEFAULT_QA_POLICY

    output_dir.mkdir(parents=True, exist_ok=True)

    processing_metadata = {
        "phase": "Phase 6",
        "started_at": datetime.now().isoformat(),
        "raw_root": str(raw_root),
        "output_dir": str(output_dir),
    }

    # 1. Target Grid (Phase 6A)
    log.info("Phase 6A: Defining target grid (EASE-Grid 2.0)")
    target_grid = get_target_grid(raw_root)

    # Save grid definition
    grid_path = output_dir / "target_grid.json"
    grid_path.parent.mkdir(parents=True, exist_ok=True)
    with grid_path.open("w") as f:
        json.dump(target_grid.to_dict(), f, indent=2)

    # 2. MODIS Processing (Phase 6B) - Multi-pixel aggregation
    log.info("Phase 6B: Processing MODIS NDVI with QA filtering and multi-pixel aggregation")
    modis_composites = process_all_modis_composites(
        raw_root=raw_root,
        target_grid=target_grid,
        qa_policy=qa_policy,
    )

    # Write MODIS composites to Zarr using new aggregation format
    modis_dir = output_dir / "modis"
    modis_dir.mkdir(parents=True, exist_ok=True)

    for composite in modis_composites:
        write_modis_composite_zarr(composite, modis_dir)

    log.info(f"Processed {len(modis_composites)} MODIS composites with multi-pixel aggregation")

    # 3. SMAP Processing (Phase 6C) - Including wetness variables
    log.info("Phase 6C: Preparing SMAP soil moisture and wetness data")
    smap_granules = prepare_all_smap_granules(raw_root=raw_root)

    # Write SMAP data to Zarr - all 6 variables (3 soil moisture + 3 wetness)
    smap_dir = output_dir / "smap"
    smap_dir.mkdir(parents=True, exist_ok=True)

    # All 6 variables from TARGET_VARIABLES in smap.py
    smap_variables = [
        "sm_surface",
        "sm_rootzone",
        "sm_profile",
        "sm_surface_wetness",
        "sm_rootzone_wetness",
        "sm_profile_wetness",
    ]

    for granule in smap_granules:
        date_str = (
            granule["observation_date"].isoformat()
            if hasattr(granule["observation_date"], "isoformat")
            else str(granule["observation_date"])
        )
        date_str = date_str.replace("-", "")

        for var_name in smap_variables:
            if var_name in granule["variables"]:
                da = granule["variables"][var_name]
                da = da.expand_dims("time")
                # Use datetime64[ns] for Zarr compatibility
                obs_date = granule["observation_date"]
                time_str = obs_date.isoformat() if hasattr(obs_date, "isoformat") else str(obs_date)
                da.coords["time"] = (
                    "time",
                    np.array([np.datetime64(time_str)], dtype="datetime64[ns]"),
                )

                var_dir = output_dir / "smap" / var_name
                var_dir.mkdir(parents=True, exist_ok=True)

                zarr_path = var_dir / f"{var_name}_{date_str}.zarr"
                da.to_zarr(zarr_path, mode="w", consolidated=True)

                # Metadata
                meta_path = var_dir / f"{var_name}_{date_str}.json"
                with meta_path.open("w") as f:
                    json.dump(
                        {
                            "variable": var_name,
                            "date": date_str,
                            "granule_id": granule["granule_id"],
                            "file_path": str(granule["file_path"]),
                            "stats": granule["stats"].get(var_name, {}),
                            "temporal_coverage": granule["temporal_coverage"],
                            "metadata_summary": granule["metadata_summary"],
                        },
                        f,
                        indent=2,
                        default=str,
                    )

    log.info(
        f"Processed {len(smap_granules)} SMAP granules with {len(smap_variables)} variables each"
    )

    # 4. Temporal Alignment (Phase 6D)
    log.info("Phase 6D: Computing temporal alignment")
    temporal_alignment = compute_all_temporal_alignments(raw_root=raw_root)

    temporal_path = output_dir / "temporal_alignment.json"
    with temporal_path.open("w") as f:
        json.dump(temporal_alignment, f, indent=2, default=str)

    # 5. Boundary Mask (Phase 6E)
    log.info("Phase 6E: Creating boundary mask")
    target_grid_obj = get_target_grid(raw_root)
    boundary_mask = create_provisional_gujarat_mask(target_grid_obj)

    # Save boundary mask
    boundary_dir = output_dir / "boundary"
    boundary_dir.mkdir(parents=True, exist_ok=True)

    write_boundary_mask_json(boundary_mask, boundary_dir / "boundary_mask.json")
    write_boundary_mask_npz(boundary_mask, boundary_dir / "boundary_mask.npz")

    # 5. Final Output Assembly
    log.info("Assembling final Phase 6 output")

    processing_metadata["completed_at"] = datetime.now().isoformat()
    processing_metadata["components"] = {
        "target_grid": "EASE-Grid 2.0 Global (9 km)",
        "modis_composites_processed": len(modis_composites),
        "smap_granules_processed": len(smap_granules),
        "temporal_overlaps_computed": True,
        "boundary_mask": "provisional_bbox",
    }

    output = Phase6Output(
        target_grid=target_grid,
        modis_composites=modis_composites,
        smap_granules=smap_granules,
        temporal_alignment=temporal_alignment,
        boundary_mask=boundary_mask,
        qa_policy=qa_policy,
        processing_metadata=processing_metadata,
    )

    # Write final summary
    summary_path = output_dir / "phase6_summary.json"
    with summary_path.open("w") as f:
        json.dump(output.to_dict(), f, indent=2, default=str)

    log.info(f"Phase 6 complete. Output in {output_dir}")
    return output


def validate_phase6_output(output_dir: Path) -> dict[str, Any]:
    """Validate Phase 6 output by reopening and checking."""
    validation = {
        "target_grid": {"exists": False, "valid": False},
        "modis": {"exists": False, "composites": 0, "valid": False},
        "smap": {"exists": False, "granules": 0, "valid": False},
        "temporal": {"exists": False, "valid": False},
        "boundary": {"exists": False, "valid": False},
    }

    # Check target grid
    grid_path = output_dir / "target_grid.json"
    if grid_path.exists():
        validation["target_grid"]["exists"] = True
        try:
            with grid_path.open() as f:
                grid_data = json.load(f)
            validation["target_grid"]["valid"] = "x_size" in grid_data and "y_size" in grid_data
        except Exception:
            pass

    # Check MODIS
    modis_dir = output_dir / "modis"
    if modis_dir.exists():
        validation["modis"]["exists"] = True
        composites = list(modis_dir.glob("modis_ndvi_*"))
        validation["modis"]["composites"] = len(composites)
        if composites:
            # Check first composite for all required variables
            comp_zarr = composites[0] / "data.zarr"
            if comp_zarr.exists():
                try:
                    ds = xr.open_zarr(comp_zarr)
                    required_vars = [
                        "mean_ndvi",
                        "median_ndvi",
                        "std_ndvi",
                        "valid_count",
                        "qa_filtered_count",
                        "qa_filtered_percentage",
                        "spatial_coverage_percentage",
                    ]
                    validation["modis"]["valid"] = all(v in ds.data_vars for v in required_vars)
                except Exception:
                    pass

    # Check SMAP
    smap_dir = output_dir / "smap"
    if smap_dir.exists():
        validation["smap"]["exists"] = True
        var_dirs = list(smap_dir.glob("*"))
        validation["smap"]["granules"] = len(list(smap_dir.rglob("*.zarr")))
        if var_dirs:
            try:
                sample_zarr = next(iter(smap_dir.rglob("*.zarr")))
                ds = xr.open_zarr(sample_zarr)
                validation["smap"]["valid"] = "time" in ds.dims
                # Check for all 6 variables across variable directories
                expected_vars = {
                    "sm_surface",
                    "sm_rootzone",
                    "sm_profile",
                    "sm_surface_wetness",
                    "sm_rootzone_wetness",
                    "sm_profile_wetness",
                }
                found_vars = set(d.name for d in var_dirs if d.is_dir())
                validation["smap"]["variables_found"] = list(found_vars)
                validation["smap"]["all_variables_present"] = expected_vars.issubset(found_vars)
            except Exception:
                pass

    # Check temporal
    temporal_path = output_dir / "temporal_alignment.json"
    if temporal_path.exists():
        validation["temporal"]["exists"] = True
        try:
            with temporal_path.open() as f:
                data = json.load(f)
            validation["temporal"]["valid"] = "temporal_overlaps" in data
        except Exception:
            pass

    # Check boundary
    boundary_dir = output_dir / "boundary"
    if boundary_dir.exists():
        validation["boundary"]["exists"] = True
        mask_npz = boundary_dir / "boundary_mask.npz"
        if mask_npz.exists():
            validation["boundary"]["valid"] = True

    return validation


def generate_phase6_report(
    output: Phase6Output,
    validation: dict[str, Any],
    output_path: Path,
) -> None:
    """Generate the Phase 6 Markdown report."""
    lines = [
        "# TerraMind AI - Phase 6 Report: Geospatial Preprocessing and Temporal Alignment",
        "",
        f"**Generated:** {datetime.now().isoformat()}",
        f"**Phase 6 Processing Date:** {output.processing_metadata.get('completed_at', 'unknown')}",
        "",
        "## 1. Overview",
        "",
        "Phase 6 implements geospatial preprocessing and temporal alignment for the TerraMind AI platform.",
        "It transforms raw MODIS NDVI and SMAP soil moisture data into analysis-ready datasets",
        "on a common target grid (SMAP native EASE-Grid 2.0) with temporal alignment and quality filtering.",
        "",
        "## 2. Target Grid Definition (Phase 6A)",
        "",
        f"- **Grid:** {output.target_grid.projection if hasattr(output.target_grid, 'projection') else 'EASE-Grid 2.0'}",
        f"- **Dimensions:** {output.target_grid.x_size} x {output.target_grid.y_size}"
        if hasattr(output.target_grid, "x_size")
        else f"- **Grid:** {output.target_grid}",
        "- **Projection:** EASE-Grid 2.0 Global cylindrical equal-area",
        "- **Nominal Resolution:** ~9 km",
        "- **Standard Parallel:** 30Â°N",
        "- **Central Meridian:** 0Â°",
        f"- **CRS:** {output.target_grid.crs_proj4 if hasattr(output.target_grid, 'crs_proj4') else 'EASE-Grid 2.0'}",
        "- **Grid Origin:** Native SMAP L4 SPL4SMGP granule geometry",
        "",
        "## 3. MODIS NDVI Processing (Phase 6B)",
        "",
        f"- **Composites Processed:** {len(output.modis_composites)}",
        "- **QA Policy:** Corrected bit definitions per MOD13 Collection 6.1 User Guide",
        "- **Aggregation:** 250 m sinusoidal -> 9 km EASE-Grid 2.0 (bilinear resampling)",
        "",
        "### QA Filtering Policy (Documented)",
        "",
        "| Field | Kept Values | Description |",
        "|-------|-------------|-------------|",
    ]

    # Add QA policy table
    qa_policy = output.qa_policy
    if hasattr(qa_policy, "to_dict"):
        policy_dict = qa_policy.to_dict()
        for field, policy in policy_dict.items():
            lines.append(
                f"| {field} | {', '.join(policy.get('keep', []))} | {policy.get('description', '')} |"
            )

    lines.extend(
        [
            "",
            "### MODIS Composites",
            "",
            "| Composite Date | Valid NDVI Pixels | Mean NDVI | Median NDVI | Std NDVI | QA Filtered % | Spatial Coverage % |",
            "|----------------|-------------------|-----------|-------------|----------|---------------|--------------------|",
        ]
    )

    for c in output.modis_composites:
        valid_px = int(c.valid_count.sum().item()) if hasattr(c.valid_count, "sum") else 0
        mean_ndvi = float(c.mean_ndvi.mean().item()) if hasattr(c.mean_ndvi, "mean") else 0
        median_ndvi = float(c.median_ndvi.mean().item()) if hasattr(c.median_ndvi, "mean") else 0
        std_ndvi = float(c.std_ndvi.mean().item()) if hasattr(c.std_ndvi, "mean") else 0
        qa_pct = (
            float(c.qa_filtered_percentage.mean().item())
            if hasattr(c.qa_filtered_percentage, "mean")
            else 0
        )
        coverage_pct = (
            float(c.spatial_coverage_percentage.mean().item())
            if hasattr(c.spatial_coverage_percentage, "mean")
            else 0
        )
        lines.append(
            f"| {c.composite_date.isoformat()} | {valid_px:,} | {mean_ndvi:.4f} | {median_ndvi:.4f} | {std_ndvi:.4f} | {qa_pct:.1f}% | {coverage_pct:.1f}% |"
        )

    lines.extend(
        [
            "",
            "## 4. SMAP Soil Moisture and Wetness Preparation (Phase 6C)",
            "",
            f"- **Granules Processed:** {len(output.smap_granules)}",
            f"- **Variables Extracted:** {', '.join(['sm_surface', 'sm_rootzone', 'sm_profile', 'sm_surface_wetness', 'sm_rootzone_wetness', 'sm_profile_wetness'])}",
            "- **Fill Value Handling:** -9999.0 -> NaN",
            "- **Units:** m3/m3 (soil moisture), dimensionless (wetness)",
            "- **Valid Range:** 0.0 - 0.9 m3/m3 (soil moisture), 0.0 - 1.0 (wetness)",
            "- **Grid:** Native EASE-Grid 2.0 (no reprojection needed)",
            "",
            "### SMAP Granules Summary",
            "",
            "| Date | Granule ID | Surface SM Valid % | Rootzone SM Valid % | Surface Wetness Valid % |",
            "|------|------------|-------------------|---------------------|------------------------|",
        ]
    )

    for g in output.smap_granules[:10]:  # Show first 10
        stats = g.get("stats", {})
        surf = stats.get("sm_surface", {})
        root = stats.get("sm_rootzone", {})
        surf_wet = stats.get("sm_surface_wetness", {})
        surf_pct = f"{surf.get('valid_fraction', 0) * 100:.1f}%" if surf else "N/A"
        root_pct = f"{root.get('valid_fraction', 0) * 100:.1f}%" if root else "N/A"
        surf_wet_pct = f"{surf_wet.get('valid_fraction', 0) * 100:.1f}%" if surf_wet else "N/A"
        date_str = (
            g["observation_date"].isoformat()
            if hasattr(g["observation_date"], "isoformat")
            else str(g["observation_date"])
        )
        lines.append(
            f"| {date_str} | {g['granule_id']} | {surf_pct} | {root_pct} | {surf_wet_pct} |"
        )

    if len(output.smap_granules) > 10:
        lines.append(f"| ... | ... ({len(output.smap_granules) - 10} more) | ... | ... | ... |")

    lines.extend(
        [
            "",
            "## 5. Temporal Alignment (Phase 6D)",
            "",
            f"- **MODIS Composites:** {output.temporal_alignment.get('modis_composites', 0)}",
            f"- **SMAP Observations:** {output.temporal_alignment.get('smap_observations', 0)}",
            f"- **Temporal Overlaps:** {output.temporal_alignment.get('overlaps_computed', 0)}",
            f"- **Average Coverage:** {output.temporal_alignment.get('coverage_summary', {}).get('average_coverage_fraction', 0):.1%}",
            "",
            "### MODIS Composite Periods and SMAP Overlap",
            "",
            "| Composite | Period | SMAP Days | Coverage | Missing SMAP Days |",
            "|-----------|--------|-----------|----------|-------------------|",
        ]
    )

    for overlap in output.temporal_alignment.get("temporal_overlaps", []):
        lines.append(
            f"| {overlap.get('composite_date', 'N/A')} | "
            f"{overlap.get('composite_start', 'N/A')} â€“ {overlap.get('composite_end', 'N/A')} | "
            f"{overlap.get('overlap_days', 0)} | "
            f"{overlap.get('coverage_fraction', 0):.1%} | "
            f"{len(overlap.get('missing_smap_days', []))} |"
        )

    lines.extend(
        [
            "",
            "## 6. Gujarat Boundary Handling (Phase 6E)",
            "",
            f"- **Boundary Type:** {output.boundary_mask.geometry_type if hasattr(output.boundary_mask, 'geometry_type') else 'Unknown'}",
            f"- **Source:** {output.boundary_mask.source if hasattr(output.boundary_mask, 'source') else 'Unknown'}",
            f"- **License Verified:** {output.boundary_mask.licence_verified if hasattr(output.boundary_mask, 'licence_verified') else 'False'}",
            f"- **Warning:** {output.boundary_mask.metadata.get('warning', 'No warning recorded') if hasattr(output.boundary_mask, 'metadata') else 'N/A'}",
            "",
            "> **Important:** The current boundary is a provisional rectangular retrieval envelope ",
            "> `(68.1, 20.1, 74.5, 24.7)`, NOT the verified Gujarat state boundary. ",
            "> The Datameet India administrative boundaries license is pending verification (Phase 7).",
            "",
            "## 7. Output Files",
            "",
            "| Path | Description |",
            "|------|-------------|",
            "| `data/processed/phase6/target_grid.json` | Target grid definition |",
            "| `data/processed/phase6/modis/ndvi_*/data.zarr` | MODIS NDVI composites (mean, median, std, counts, QA%, coverage) |",
            "| `data/processed/phase6/smap/<variable>_<date>.zarr` | SMAP soil moisture & wetness per granule (6 variables) |",
            "| `data/processed/phase6/temporal_alignment.json` | Temporal alignment and aggregations |",
            "| `data/processed/phase6/boundary/boundary_mask.npz` | Provisional Gujarat boundary mask |",
            "| `reports/phase6/phase6_report.md` | **This report** |",
            "| `reports/phase6/phase6_summary.json` | Machine-readable summary |",
            "",
            "## 8. Validation Results",
            "",
            "| Component | Exists | Valid |",
            "|-----------|--------|-------|",
        ]
    )

    for comp, result in validation.items():
        status = "âœ…" if result.get("exists") else "âŒ"
        valid_status = "âœ…" if result.get("valid") else "âŒ"
        lines.append(f"| {comp} | {status} | {valid_status} |")

    lines.extend(
        [
            "",
            "## 9. Scientific Decisions Summary",
            "",
            "*This report was generated automatically by the TerraMind AI Phase 6 preprocessing pipeline.*",
            "*All original satellite files remain unmodified in `data/raw/`. No reprojection of SMAP data performed.*",
        ]
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    import logging
    import sys

    logging.basicConfig(level=logging.INFO)

    try:
        raw_root = Path("data/raw")
        output_dir = Path("data/processed/phase6")

        output = create_analysis_ready_dataset(raw_root, output_dir)

        # Validate
        validation = validate_phase6_output(output_dir)

        # Generate report
        generate_phase6_report(output, validation, Path("reports/phase6/phase6_report.md"))

        print("Phase 6 complete!")
        print(f"Output: {output_dir}")
        print(f"Validation: {validation}")
        sys.exit(0)
    except Exception:
        logging.exception("Phase 6 failed")
        sys.exit(1)
