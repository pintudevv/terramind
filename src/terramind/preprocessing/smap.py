"""SMAP L4 HDF5 preparation for Phase 6C.

This module extracts SMAP soil moisture variables from HDF5 granules,
converts fill values to NaN, and prepares data on the native EASE-Grid 2.0
without reprojection (since the target grid is the native SMAP grid).
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import h5py
import numpy as np
import xarray as xr

from terramind.acquisition.config import load_data_config
from terramind.preprocessing.grid import get_target_grid

log = logging.getLogger(__name__)

# SMAP constants
FILL_VALUE = -9999.0
VALID_MIN = 0.0
VALID_MAX_SM = 0.9  # m3/m3, per metadata valid_max

# Variables to extract
SURFACE_SM_VAR = "sm_surface"
ROOTZONE_SM_VAR = "sm_rootzone"
PROFILE_SM_VAR = "sm_profile"

SURFACE_WETNESS_VAR = "sm_surface_wetness"
ROOTZONE_WETNESS_VAR = "sm_rootzone_wetness"
PROFILE_WETNESS_VAR = "sm_profile_wetness"

TARGET_VARIABLES = [
    SURFACE_SM_VAR,
    ROOTZONE_SM_VAR,
    PROFILE_SM_VAR,
    SURFACE_WETNESS_VAR,
    ROOTZONE_WETNESS_VAR,
    PROFILE_WETNESS_VAR,
]


@dataclass(frozen=True, slots=True)
class SMAPGranuleData:
    """Processed SMAP granule data on native EASE-Grid 2.0."""

    granule_id: str
    observation_date: date
    local_filename: str
    file_path: Path
    file_size_bytes: int

    # Soil moisture variables (xarray DataArrays on native grid)
    sm_surface: xr.DataArray
    sm_rootzone: xr.DataArray
    sm_profile: xr.DataArray
    sm_surface_wetness: xr.DataArray
    sm_rootzone_wetness: xr.DataArray
    sm_profile_wetness: xr.DataArray

    # Grid and metadata
    target_grid: Any  # EASEGrid2Global
    temporal_coverage: dict[str, str | None]
    metadata_summary: dict[str, Any]

    # Quality stats
    sm_surface_stats: dict[str, float | int]
    sm_rootzone_stats: dict[str, float | int]
    sm_profile_stats: dict[str, float | int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "granule_id": self.granule_id,
            "observation_date": self.observation_date.isoformat(),
            "local_filename": self.local_filename,
            "file_path": str(self.file_path),
            "file_size_bytes": self.file_size_bytes,
            "variables": {
                "sm_surface": {
                    "shape": list(self.sm_surface.shape),
                    "dtype": str(self.sm_surface.dtype),
                },
                "sm_rootzone": {
                    "shape": list(self.sm_rootzone.shape),
                    "dtype": str(self.sm_rootzone.dtype),
                },
                "sm_profile": {
                    "shape": list(self.sm_profile.shape),
                    "dtype": str(self.sm_profile.dtype),
                },
            },
            "grid": self.target_grid.to_dict()
            if hasattr(self.target_grid, "to_dict")
            else str(self.target_grid),
            "temporal_coverage": self.temporal_coverage,
            "metadata_summary": self.metadata_summary,
            "sm_surface_stats": self.sm_surface_stats,
            "sm_rootzone_stats": self.sm_rootzone_stats,
            "sm_profile_stats": self.sm_profile_stats,
        }


def extract_smap_variables(
    file_path: Path,
    target_grid: Any,  # EASEGrid2Global
) -> dict[str, xr.DataArray]:
    """Extract and clean SMAP variables from HDF5 granule.

    Returns dict of xarray DataArrays with fill values converted to NaN.
    """
    variables = {}

    with h5py.File(file_path, "r") as f:
        for var_name in TARGET_VARIABLES:
            path = f"Geophysical_Data/{var_name}"
            if path in f:
                dset = f[path]
                # Read full array (float32, shape 1624x3856)
                data = dset[:].astype(np.float32)

                # Get fill value from attributes
                fill_value = dset.attrs.get("_FillValue", FILL_VALUE)

                # Convert fill value to NaN
                data = data.astype(np.float32)
                if fill_value is not None:
                    if np.issubdtype(data.dtype, np.floating):
                        data = np.where(
                            np.isclose(data, fill_value, rtol=0, atol=1e-6), np.nan, data
                        )
                    else:
                        data = np.where(data == fill_value, np.nan, data)

                # Create xarray DataArray with proper coordinates
                # The grid is the native SMAP EASE-Grid 2.0
                # Coordinates are cell indices; we'll add projection coords later
                da = xr.DataArray(
                    data,
                    dims=("y", "x"),
                    coords={
                        "y": np.arange(data.shape[0]),
                        "x": np.arange(data.shape[1]),
                    },
                    attrs={
                        "variable": var_name,
                        "units": "m3/m3" if "sm_" in var_name else "dimensionless",
                        "fill_value": fill_value,
                        "valid_min": 0.0,
                        "valid_max": 0.9 if "sm_" in var_name else 1.0,
                        "long_name": dset.attrs.get("long_name", b"").decode()
                        if isinstance(dset.attrs.get("long_name"), bytes)
                        else dset.attrs.get("long_name", ""),
                    },
                )
                variables[var_name] = da
            else:
                log.warning(f"Variable {var_name} not found in {file_path}")

    return variables


def compute_sm_stats(data: xr.DataArray) -> dict[str, float | int]:
    """Compute statistics for a soil moisture variable."""
    valid_data = data.values[~np.isnan(data.values)]
    if len(valid_data) == 0:
        return {"count": 0, "mean": np.nan, "std": np.nan, "min": np.nan, "max": np.nan}

    return {
        "count": len(valid_data),
        "mean": float(np.mean(valid_data)),
        "std": float(np.std(valid_data)),
        "min": float(np.min(valid_data)),
        "max": float(np.max(valid_data)),
        "valid_fraction": float(len(valid_data) / data.size),
    }


def load_smap_granule(
    file_path: Path,
    target_grid: Any,  # EASEGrid2Global
) -> dict[str, Any]:
    """Load and process a single SMAP granule."""

    # Extract observation date from filename
    # Format: SMAP_L4_SM_gph_20230601T103000_Vv8010_001.h5
    import re

    match = re.search(r"_(\d{8})T", file_path.name)
    if match:
        date_str = match.group(1)
        observation_date = datetime.strptime(date_str, "%Y%m%d").date()
    else:
        observation_date = None

    # Extract variables
    variables = extract_smap_variables(file_path, None)

    # Compute statistics for all 6 variables
    stats = {}
    for var_name in TARGET_VARIABLES:
        if var_name in variables:
            stats[var_name] = compute_sm_stats(variables[var_name])

    # Extract metadata and temporal info
    with h5py.File(file_path, "r") as f:
        # Temporal coverage
        temporal = {}
        try:
            meta_extent = f["Metadata/Extent"]
            temporal["range_beginning"] = (
                meta_extent.attrs.get("rangeBeginningDateTime", b"").decode()
                if isinstance(meta_extent.attrs.get("rangeBeginningDateTime"), bytes)
                else meta_extent.attrs.get("rangeBeginningDateTime")
            )
            temporal["range_ending"] = (
                meta_extent.attrs.get("rangeEndingDateTime", b"").decode()
                if isinstance(meta_extent.attrs.get("rangeEndingDateTime"), bytes)
                else meta_extent.attrs.get("rangeEndingDateTime")
            )
        except Exception:
            temporal["range_beginning"] = None
            temporal["range_ending"] = None

        # Metadata summary
        metadata = {}
        try:
            ds_id = f["Metadata/DatasetIdentification"]
            metadata["short_name"] = (
                ds_id.attrs.get("shortName", b"").decode()
                if isinstance(ds_id.attrs.get("shortName"), bytes)
                else ds_id.attrs.get("shortName")
            )
            metadata["version_id"] = (
                ds_id.attrs.get("VersionID", b"").decode()
                if isinstance(ds_id.attrs.get("VersionID"), bytes)
                else ds_id.attrs.get("VersionID")
            )
            metadata["ecs_version"] = (
                ds_id.attrs.get("ECSVersionID", b"").decode()
                if isinstance(ds_id.attrs.get("ECSVersionID"), bytes)
                else ds_id.attrs.get("ECSVersionID")
            )
            metadata["production_date"] = (
                ds_id.attrs.get("creationDate", b"").decode()
                if isinstance(ds_id.attrs.get("creationDate"), bytes)
                else ds_id.attrs.get("creationDate")
            )
        except Exception:
            pass

    return {
        "granule_id": file_path.name,
        "observation_date": observation_date,
        "local_filename": file_path.name,
        "file_path": file_path,
        "file_size_bytes": file_path.stat().st_size,
        "variables": variables,
        "temporal_coverage": temporal,
        "metadata_summary": metadata,
        "stats": stats,
    }


def prepare_all_smap_granules(
    raw_root: Path | None = None,
    target_grid: Any | None = None,
) -> list[dict[str, Any]]:
    """Process all SMAP granules in the approved daily sample."""
    config = load_data_config()
    if raw_root is None:
        raw_root = Path(config.storage["raw"])

    if target_grid is None:
        target_grid = get_target_grid(raw_root)

    # Get approved granules list
    window = config.window
    hits = 0
    try:
        from terramind.acquisition.cmr import count_granules, extract_granule, search_granules
        from terramind.acquisition.smap import select_daily_sample

        hits = count_granules(config.dataset("smap_l4"), window, config.region.search_bbox)
        records_raw = search_granules(
            config.dataset("smap_l4"), window, config.region.search_bbox, limit=max(hits, 1)
        )
        records = [extract_granule(g, config.dataset("smap_l4")) for g in records_raw]
        selection = select_daily_sample(records, window)
    except Exception as e:
        log.warning(f"Could not load CMR selection, using file discovery: {e}")
        # Fallback: discover files directly
        smap_dir = raw_root / "smap" / "SPL4SMGP"
        granules = sorted(smap_dir.rglob("*.h5"))
        # Filter by date range
        selection_granules = []
        for g in granules:
            match = re.search(r"_(\d{8})T", g.name)
            if match:
                date_str = match.group(1)
                try:
                    obs_date = datetime.strptime(date_str, "%Y%m%d").date()
                    if date(2023, 6, 1) <= obs_date <= date(2023, 8, 31):
                        selection_granules.append(g)
                except ValueError:
                    pass
        # Use file discovery
        results = []
        for g in sorted(selection_granules):
            log.info(f"Processing SMAP granule {g.name}")
            result = load_smap_granule(g, None)
            results.append(result)
        return results

    if raw_root is None:
        raw_root = Path(config.storage["raw"])

    results = []
    for granule in selection.granules:
        file_path = (
            raw_root / "smap" / "SPL4SMGP" / granule.year / granule.month / granule.local_filename
        )
        if file_path.exists():
            log.info(f"Processing SMAP granule {granule.granule_id}")
            result = load_smap_granule(file_path, None)
            results.append(result)
        else:
            log.warning(f"File not found: {file_path}")

    return results


def write_smap_zarr(
    granules: list[dict[str, Any]],
    output_dir: Path,
    target_grid: Any,
) -> Path:
    """Write SMAP granules to Zarr format (one file per variable per date)."""
    output_dir = output_dir / "smap"
    output_dir.mkdir(parents=True, exist_ok=True)

    # Group by variable
    for var_name in TARGET_VARIABLES:
        var_dir = output_dir / var_name
        var_dir.mkdir(parents=True, exist_ok=True)

        # Create dataset with time dimension
        # For now, write each granule as a separate Zarr group
        for granule in granules:
            if var_name not in granule["variables"]:
                continue

            date_str = (
                granule["observation_date"].isoformat()
                if hasattr(granule["observation_date"], "isoformat")
                else str(granule["observation_date"])
            )
            date_str = date_str.replace("-", "")

            # Create dataset for this date
            da = granule["variables"][var_name]

            # Add time coordinate as datetime64 for Zarr compatibility
            obs_date = granule["observation_date"]
            if isinstance(obs_date, date):
                time_coord = np.datetime64(obs_date.isoformat())
            else:
                time_coord = np.datetime64(str(obs_date))
            # Create proper datetime64 array for time coordinate
            time_array = np.array([time_coord], dtype="datetime64[ns]")
            da = da.expand_dims("time")
            da.coords["time"] = ("time", time_array)

            var_dir_zarr = var_dir / f"{var_name}_{date_str}.zarr"
            da.to_zarr(var_dir_zarr, mode="w", consolidated=True)

            # Write metadata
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
                )

    # Write combined metadata
    meta_path = output_dir / "metadata.json"
    with meta_path.open("w") as f:
        json.dump(
            {
                "processed_at": datetime.now().isoformat(),
                "granules_processed": len(granules),
                "variables": TARGET_VARIABLES,
                "target_grid": target_grid.to_dict()
                if hasattr(target_grid, "to_dict")
                else str(target_grid),
                "fill_value": -9999.0,
                "soil_moisture": {
                    "variables": ["sm_surface", "sm_rootzone", "sm_profile"],
                    "valid_range": {"min": 0.0, "max": 0.9},
                    "units": "m3/m3",
                },
                "wetness": {
                    "variables": [
                        "sm_surface_wetness",
                        "sm_rootzone_wetness",
                        "sm_profile_wetness",
                    ],
                    "valid_range": {"min": 0.0, "max": 1.0},
                    "units": "dimensionless",
                },
            },
            f,
            indent=2,
        )

    return output_dir


if __name__ == "__main__":
    import logging
    import sys

    logging.basicConfig(level=logging.INFO)

    try:
        granules = prepare_all_smap_granules()
        print(f"Processed {len(granules)} SMAP granules")
        for g in granules[:3]:
            print(f"  {g['granule_id']}: vars = {list(g['variables'].keys())}")
        sys.exit(0)
    except Exception:
        logging.exception("Processing failed")
        sys.exit(1)
