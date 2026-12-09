"""SMAP L4 HDF5 inspection and quality control.

This module discovers and documents the internal structure of SPL4SMGP granules,
extracts metadata, and performs bounded statistical sampling on soil-moisture
variables. It does not modify original files.
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import h5py
import numpy as np

from terramind.acquisition.config import load_data_config
from terramind.acquisition.smap import approved_window, select_daily_sample

log = logging.getLogger(__name__)

# Key variable names we care about for drought assessment
SURFACE_SM_VAR = "sm_surface"
ROOTZONE_SM_VAR = "sm_rootzone"
PROFILE_SM_VAR = "sm_profile"
SURFACE_WETNESS_VAR = "sm_surface_wetness"
ROOTZONE_WETNESS_VAR = "sm_rootzone_wetness"
PROFILE_WETNESS_VAR = "sm_profile_wetness"
SURFACE_PCTL_VAR = "sm_surface_pctl"
ROOTZONE_PCTL_VAR = "sm_rootzone_pctl"
PROFILE_PCTL_VAR = "sm_profile_pctl"

# Ancillary variables relevant to drought
ANCILLARY_VARS = {
    "leaf_area_index": "Vegetation leaf area index",
    "mwrtm_vegopacity": "Microwave vegetation opacity",
    "precipitation_total_surface_flux": "Total surface precipitation",
    "soil_temp_layer1": "Soil temperature layer 1 (top)",
    "land_fraction_wilting": "Fractional wilting area",
    "land_fraction_saturated": "Fractional saturated area",
    "land_fraction_unsaturated": "Fractional unsaturated area",
    "surface_pressure": "Surface pressure",
    "specific_humidity_lowatmmodlay": "Specific humidity at lowest model layer",
    "net_downward_shortwave_flux": "Downward shortwave radiation",
    "land_evapotranspiration_flux": "Evapotranspiration",
    "overland_runoff_flux": "Overland runoff",
    "baseflow_flux": "Baseflow",
    "snow_depth": "Snow depth",
    "snow_mass": "Snow water equivalent",
}

FILL_VALUE = -9999.0
VALID_MIN = 0.0
VALID_MAX_SM = 0.9  # m3/m3, per metadata valid_max


@dataclass(frozen=True, slots=True)
class VariableInfo:
    """Metadata for one HDF5 dataset variable."""

    path: str
    shape: tuple[int, ...]
    dtype: str
    fill_value: float | None
    valid_min: float | None
    valid_max: float | None
    units: str | None
    long_name: str | None
    grid_mapping: str | None
    coordinates: str | None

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
            "path": self.path,
            "shape": list(self.shape),
            "dtype": self.dtype,
            "fill_value": _convert(self.fill_value),
            "valid_min": _convert(self.valid_min),
            "valid_max": _convert(self.valid_max),
            "units": self.units,
            "long_name": self.long_name,
            "grid_mapping": self.grid_mapping,
            "coordinates": self.coordinates,
        }


@dataclass(frozen=True, slots=True)
class GridInfo:
    """Spatial grid information from the granule."""

    projection: str
    crs_wkt: str | None
    x_size: int
    y_size: int
    resolution_m: float | None
    cell_lat_min: float | None
    cell_lat_max: float | None
    cell_lon_min: float | None
    cell_lon_max: float | None
    x_coords: list[float] | None
    y_coords: list[float] | None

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
            "projection": self.projection,
            "crs_wkt": self.crs_wkt,
            "x_size": self.x_size,
            "y_size": self.y_size,
            "resolution_m": _convert(self.resolution_m),
            "cell_lat_min": _convert(self.cell_lat_min),
            "cell_lat_max": _convert(self.cell_lat_max),
            "cell_lon_min": _convert(self.cell_lon_min),
            "cell_lon_max": _convert(self.cell_lon_max),
            "x_coords": _convert(self.x_coords),
            "y_coords": _convert(self.y_coords),
        }


@dataclass(frozen=True, slots=True)
class SamplingStats:
    """Bounded statistical sample for one variable."""

    variable: str
    valid_pixels: int
    total_pixels: int
    fill_pixels: int
    min_value: float | None
    max_value: float | None
    mean_value: float | None
    std_value: float | None
    percentile_25: float | None
    percentile_50: float | None
    percentile_75: float | None
    within_valid_range: int
    below_valid_min: int
    above_valid_max: int

    def to_dict(self) -> dict[str, Any]:
        def _convert(v: Any) -> Any:
            if hasattr(v, "item"):  # numpy scalar
                return v.item()
            return v

        return {
            "variable": self.variable,
            "valid_pixels": self.valid_pixels,
            "total_pixels": self.total_pixels,
            "fill_pixels": self.fill_pixels,
            "valid_fraction": _convert(
                self.valid_pixels / self.total_pixels if self.total_pixels > 0 else 0.0
            ),
            "min_value": _convert(self.min_value),
            "max_value": _convert(self.max_value),
            "mean_value": _convert(self.mean_value),
            "std_value": _convert(self.std_value),
            "percentile_25": _convert(self.percentile_25),
            "percentile_50": _convert(self.percentile_50),
            "percentile_75": _convert(self.percentile_75),
            "within_valid_range": self.within_valid_range,
            "below_valid_min": self.below_valid_min,
            "above_valid_max": self.above_valid_max,
        }


@dataclass(frozen=True, slots=True)
class GranuleInspection:
    """Complete inspection result for one granule."""

    granule_id: str
    file_path: str
    file_size_bytes: int
    inspection_time: str
    grid: GridInfo
    variables: dict[str, VariableInfo]
    sampling_stats: dict[str, SamplingStats]
    temporal_coverage: dict[str, str | None]
    metadata_summary: dict[str, Any]
    issues: list[str]

    def to_dict(self) -> dict[str, Any]:
        def _convert(v: Any) -> Any:
            if hasattr(v, "item"):  # numpy scalar
                return v.item()
            if isinstance(v, (list, tuple)):
                return [_convert(x) for x in v]
            if isinstance(v, dict):
                return {k: _convert(v2) for k, v2 in v.items()}
            return v

        # First build the dict, then convert the whole thing
        d = {
            "granule_id": self.granule_id,
            "file_path": self.file_path,
            "file_size_bytes": self.file_size_bytes,
            "inspection_time": self.inspection_time,
            "grid": self.grid.to_dict(),
            "variables": {k: v.to_dict() for k, v in self.variables.items()},
            "sampling_stats": {k: v.to_dict() for k, v in self.sampling_stats.items()},
            "temporal_coverage": self.temporal_coverage,
            "metadata_summary": self.metadata_summary,
            "issues": self.issues,
        }
        # Convert the entire dict to ensure all numpy types are converted
        return _convert(d)


def discover_variables(f: h5py.File) -> dict[str, VariableInfo]:
    """Discover all variables in the Geophysical_Data group."""
    variables: dict[str, VariableInfo] = {}
    if "Geophysical_Data" not in f:
        return variables

    def visit(name: str, obj: h5py.Dataset | h5py.Group) -> None:
        if isinstance(obj, h5py.Dataset):
            # Extract attributes safely
            attrs = dict(obj.attrs)
            # Use full path including group
            full_path = (
                f"Geophysical_Data/{name}" if not name.startswith("Geophysical_Data/") else name
            )
            variables[full_path] = VariableInfo(
                path=full_path,
                shape=obj.shape,
                dtype=str(obj.dtype),
                fill_value=attrs.get(
                    "_FillValue", attrs.get("fill_value", attrs.get("fmissing_value"))
                ),
                valid_min=attrs.get(
                    "valid_min",
                    attrs.get("valid_range", [None, None])[0] if "valid_range" in attrs else None,
                ),
                valid_max=attrs.get(
                    "valid_max",
                    attrs.get("valid_range", [None, None])[1] if "valid_range" in attrs else None,
                ),
                units=attrs.get("units", attrs.get("Units", attrs.get("unit"))),
                long_name=attrs.get("long_name", attrs.get("LongName", attrs.get("description"))),
                grid_mapping=attrs.get("grid_mapping"),
                coordinates=attrs.get("coordinates"),
            )

    f["Geophysical_Data"].visititems(visit)
    return variables


def extract_grid_info(f: h5py.File) -> GridInfo:
    """Extract spatial grid information from the granule."""
    # Projection info
    proj_attrs = dict(f["EASE2_global_projection"].attrs)
    projection = (
        proj_attrs.get("grid_mapping_name", b"unknown").decode()
        if isinstance(proj_attrs.get("grid_mapping_name"), bytes)
        else proj_attrs.get("grid_mapping_name", "unknown")
    )
    standard_parallel = proj_attrs.get("standard_parallel")
    lon_central = proj_attrs.get("longitude_of_central_meridian")
    false_easting = proj_attrs.get("false_easting")
    false_northing = proj_attrs.get("false_northing")

    crs_wkt = None
    try:
        # Try to construct a PROJ string / WKT
        if projection == "lambert_cylindrical_equal_area":
            crs_wkt = f'PROJCS["EASE-Grid 2.0 Global",GEOGCS["WGS 84",DATUM["WGS_1984",SPHEROID["WGS 84",6378137,298.257223563]],PRIMEM["Greenwich",0],UNIT["degree",0.0174532925199433]],PROJECTION["Lambert_Cylindrical_Equal_Area"],PARAMETER["latitude_of_origin",{standard_parallel}],PARAMETER["central_meridian",{lon_central}],PARAMETER["false_easting",{false_easting}],PARAMETER["false_northing",{false_northing}],UNIT["metre",1]]'
    except Exception:
        pass

    # Grid dimensions from Metadata
    y_size = 1624
    x_size = 3856
    try:
        meta_grid = f["Metadata/GridSpatialRepresentation"]
        if "Latitude" in meta_grid:
            y_size = meta_grid["Latitude"].attrs.get("dimensionSize", y_size)
        if "Longitude" in meta_grid:
            x_size = meta_grid["Longitude"].attrs.get("dimensionSize", x_size)
    except Exception:
        pass

    # Cell lat/lon bounds
    cell_lat_min = cell_lat_max = cell_lon_min = cell_lon_max = None
    try:
        lat_data = f["cell_lat"][:]
        lon_data = f["cell_lon"][:]
        cell_lat_min = float(np.nanmin(lat_data))
        cell_lat_max = float(np.nanmax(lat_data))
        cell_lon_min = float(np.nanmin(lon_data))
        cell_lon_max = float(np.nanmax(lon_data))
    except Exception:
        pass

    # X/Y coordinate arrays
    x_coords = y_coords = None
    try:
        x_coords = f["x"][:].tolist()
        y_coords = f["y"][:].tolist()
    except Exception:
        pass

    resolution_m = 9000.0  # 9 km average per metadata

    return GridInfo(
        projection=projection,
        crs_wkt=crs_wkt,
        x_size=x_size,
        y_size=y_size,
        resolution_m=resolution_m,
        cell_lat_min=cell_lat_min,
        cell_lat_max=cell_lat_max,
        cell_lon_min=cell_lon_min,
        cell_lon_max=cell_lon_max,
        x_coords=x_coords,
        y_coords=y_coords,
    )


def extract_temporal_info(f: h5py.File) -> dict[str, str | None]:
    """Extract temporal coverage from the granule."""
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

    try:
        time_data = f["time"][:]
        temporal["time_seconds_since_j2000"] = float(time_data[0]) if len(time_data) > 0 else None
    except Exception:
        temporal["time_seconds_since_j2000"] = None

    return temporal


def extract_metadata_summary(f: h5py.File) -> dict[str, Any]:
    """Extract key metadata from the granule."""
    summary = {}
    try:
        ds_id = f["Metadata/DatasetIdentification"]
        summary["short_name"] = (
            ds_id.attrs.get("shortName", b"").decode()
            if isinstance(ds_id.attrs.get("shortName"), bytes)
            else ds_id.attrs.get("shortName")
        )
        summary["version_id"] = (
            ds_id.attrs.get("VersionID", b"").decode()
            if isinstance(ds_id.attrs.get("VersionID"), bytes)
            else ds_id.attrs.get("VersionID")
        )
        summary["ecs_version"] = (
            ds_id.attrs.get("ECSVersionID", b"").decode()
            if isinstance(ds_id.attrs.get("ECSVersionID"), bytes)
            else ds_id.attrs.get("ECSVersionID")
        )
        summary["composite_release_id"] = (
            ds_id.attrs.get("CompositeReleaseID", b"").decode()
            if isinstance(ds_id.attrs.get("CompositeReleaseID"), bytes)
            else ds_id.attrs.get("CompositeReleaseID")
        )
        summary["uuid"] = (
            ds_id.attrs.get("UUID", b"").decode()
            if isinstance(ds_id.attrs.get("UUID"), bytes)
            else ds_id.attrs.get("UUID")
        )
        summary["production_date"] = (
            ds_id.attrs.get("creationDate", b"").decode()
            if isinstance(ds_id.attrs.get("creationDate"), bytes)
            else ds_id.attrs.get("creationDate")
        )
    except Exception:
        pass

    try:
        crid = f["Metadata/CRID/Root"]
        summary["algorithm_version"] = (
            crid.attrs.get("L4_SM_SWVersionID", b"").decode()
            if isinstance(crid.attrs.get("L4_SM_SWVersionID"), bytes)
            else crid.attrs.get("L4_SM_SWVersionID")
        )
        summary["l4_sm_version"] = (
            crid.attrs.get("VersionID", b"").decode()
            if isinstance(crid.attrs.get("VersionID"), bytes)
            else crid.attrs.get("VersionID")
        )
    except Exception:
        pass

    return summary


def compute_sampling_stats(
    var_name: str,
    data: np.ndarray,
    fill_value: float | None,
    valid_min: float | None,
    valid_max: float | None,
) -> SamplingStats:
    """Compute bounded statistics for a variable without loading full array into memory if possible."""
    total_pixels = int(data.size)
    if total_pixels == 0:
        return SamplingStats(
            variable=var_name,
            valid_pixels=0,
            total_pixels=0,
            fill_pixels=0,
            min_value=None,
            max_value=None,
            mean_value=None,
            std_value=None,
            percentile_25=None,
            percentile_50=None,
            percentile_75=None,
            within_valid_range=0,
            below_valid_min=0,
            above_valid_max=0,
        )

    # Use the fill value from metadata if available
    fv = fill_value if fill_value is not None else FILL_VALUE

    # Mask fill values
    if fv is not None:
        fill_mask = (
            np.isclose(data, fv, rtol=0, atol=1e-6)
            if np.issubdtype(data.dtype, np.floating)
            else (data == fv)
        )
        fill_pixels = int(np.count_nonzero(fill_mask))
        valid_data = data[~fill_mask]
    else:
        fill_pixels = 0
        valid_data = data.flatten()

    valid_pixels = len(valid_data)

    if valid_pixels == 0:
        return SamplingStats(
            variable=var_name,
            valid_pixels=0,
            total_pixels=total_pixels,
            fill_pixels=fill_pixels,
            min_value=None,
            max_value=None,
            mean_value=None,
            std_value=None,
            percentile_25=None,
            percentile_50=None,
            percentile_75=None,
            within_valid_range=0,
            below_valid_min=0,
            above_valid_max=0,
        )

    min_val = float(np.min(valid_data))
    max_val = float(np.max(valid_data))
    mean_val = float(np.mean(valid_data))
    std_val = float(np.std(valid_data))

    p25, p50, p75 = np.percentile(valid_data, [25, 50, 75])
    p25_val = float(p25)
    p50_val = float(p50)
    p75_val = float(p75)

    # Count values within documented valid range
    vmin = valid_min if valid_min is not None else VALID_MIN
    vmax = valid_max if valid_max is not None else VALID_MAX_SM
    within_range = int(np.count_nonzero((valid_data >= vmin) & (valid_data <= vmax)))
    below_min = int(np.count_nonzero(valid_data < vmin))
    above_max = int(np.count_nonzero(valid_data > vmax))

    return SamplingStats(
        variable=var_name,
        valid_pixels=valid_pixels,
        total_pixels=total_pixels,
        fill_pixels=fill_pixels,
        min_value=min_val,
        max_value=max_val,
        mean_value=mean_val,
        std_value=std_val,
        percentile_25=p25_val,
        percentile_50=p50_val,
        percentile_75=p75_val,
        within_valid_range=within_range,
        below_valid_min=below_min,
        above_valid_max=above_max,
    )


def inspect_granule(file_path: Path, sample_fraction: float = 0.01) -> GranuleInspection:
    """Inspect a single SMAP HDF5 granule.

    Parameters
    ----------
    file_path : Path
        Path to the HDF5 file.
    sample_fraction : float
        Fraction of pixels to sample for statistics (default 1%).
        For a 1624x3856 grid, 1% ~ 62,600 pixels per variable.
    """
    issues = []
    granule_id = file_path.name

    with h5py.File(file_path, "r") as f:
        # Discover structure
        variables = discover_variables(f)
        grid = extract_grid_info(f)
        temporal = extract_temporal_info(f)
        metadata = extract_metadata_summary(f)

        # Verify key variables exist
        required_vars = [SURFACE_SM_VAR, ROOTZONE_SM_VAR, PROFILE_SM_VAR]
        for rv in required_vars:
            if f"Geophysical_Data/{rv}" not in variables:
                issues.append(f"Required variable missing: {rv}")

        # Compute sampling statistics for key variables
        sampling_stats = {}
        key_vars: dict[str, tuple[str, float | None, float | None]] = {
            SURFACE_SM_VAR: ("Geophysical_Data/sm_surface", 0.0, 0.9),
            ROOTZONE_SM_VAR: ("Geophysical_Data/sm_rootzone", 0.0, 0.9),
            PROFILE_SM_VAR: ("Geophysical_Data/sm_profile", 0.0, 0.9),
            SURFACE_WETNESS_VAR: ("Geophysical_Data/sm_surface_wetness", 0.0, 1.0),
            ROOTZONE_WETNESS_VAR: ("Geophysical_Data/sm_rootzone_wetness", 0.0, 1.0),
            PROFILE_WETNESS_VAR: ("Geophysical_Data/sm_profile_wetness", 0.0, 1.0),
        }

        # Add ancillary variables if present
        for var_key, _var_desc in ANCILLARY_VARS.items():
            path = f"Geophysical_Data/{var_key}"
            if path in variables:
                var_info = variables[path]
                vmin = var_info.valid_min
                vmax = var_info.valid_max
                key_vars[var_key] = (path, vmin, vmax)

        for var_name, (path, vmin, vmax) in key_vars.items():
            if path in f:
                try:
                    dset = f[path]
                    # For large arrays, we can sample randomly or take a subset
                    # Here we read the full array for simplicity since 1624x3856 = ~6.2M elements
                    # and float32 is ~25MB per variable. For 10 variables ~250MB which is OK.
                    data = dset[:]
                    stats = compute_sampling_stats(
                        var_name, data, dset.attrs.get("_FillValue", FILL_VALUE), vmin, vmax
                    )
                    sampling_stats[var_name] = stats
                except Exception as e:
                    issues.append(f"Failed to sample {var_name}: {e}")
                    sampling_stats[var_name] = SamplingStats(
                        variable=var_name,
                        valid_pixels=0,
                        total_pixels=0,
                        fill_pixels=0,
                        min_value=None,
                        max_value=None,
                        mean_value=None,
                        std_value=None,
                        percentile_25=None,
                        percentile_50=None,
                        percentile_75=None,
                        within_valid_range=0,
                        below_valid_min=0,
                        above_valid_max=0,
                    )
            else:
                issues.append(f"Variable not found in file: {path}")

    return GranuleInspection(
        granule_id=granule_id,
        file_path=str(file_path),
        file_size_bytes=file_path.stat().st_size,
        inspection_time=datetime.now().isoformat(),
        grid=grid,
        variables=variables,
        sampling_stats=sampling_stats,
        temporal_coverage=temporal,
        metadata_summary=metadata,
        issues=issues,
    )


def inspect_all_granules(
    raw_root: Path | None = None,
    sample_fraction: float = 0.01,
) -> tuple[list[GranuleInspection], dict[str, Any]]:
    """Inspect all SMAP granules in the approved daily sample.

    Returns
    -------
    tuple of (list of GranuleInspection, summary dict)
    """
    config = load_data_config()
    window = config.window
    approved_window()

    # Get the list of approved granules from the selection logic
    from terramind.acquisition.cmr import count_granules, extract_granule, search_granules

    hits = count_granules(config.dataset("smap_l4"), window, config.region.search_bbox)
    records_raw = search_granules(
        config.dataset("smap_l4"), window, config.region.search_bbox, limit=max(hits, 1)
    )
    records = [extract_granule(g, config.dataset("smap_l4")) for g in records_raw]
    selection = select_daily_sample(records, window)

    if raw_root is None:
        raw_root = Path(config.storage["raw"])

    inspections = []
    for granule in selection.granules:
        file_path = (
            raw_root / "smap" / "SPL4SMGP" / granule.year / granule.month / granule.local_filename
        )
        if file_path.exists():
            log.info(f"Inspecting {granule.granule_id}")
            inspection = inspect_granule(file_path, sample_fraction)
            inspections.append(inspection)
        else:
            log.warning(f"File not found: {file_path}")

    # Build cross-granule summary
    summary = build_cross_granule_summary(inspections)
    return inspections, summary


def build_cross_granule_summary(inspections: list[GranuleInspection]) -> dict[str, Any]:
    """Build a summary across all inspected granules."""
    if not inspections:
        return {"granules_inspected": 0}

    # Variable consistency check
    all_var_paths: set[str] = set()
    for ins in inspections:
        all_var_paths.update(ins.variables.keys())

    var_consistency = {}
    for var_path in sorted(all_var_paths):
        shapes = set()
        dtypes = set()
        fill_values = set()
        for ins in inspections:
            if var_path in ins.variables:
                vi = ins.variables[var_path]
                shapes.add(vi.shape)
                dtypes.add(vi.dtype)
                fill_values.add(vi.fill_value)
        var_consistency[var_path] = {
            "present_in_all": all(var_path in ins.variables for ins in inspections),
            "shapes": [list(s) for s in shapes],
            "dtypes": list(dtypes),
            "fill_values": list(fill_values),
        }

    # Soil moisture stats aggregation
    sm_vars = [SURFACE_SM_VAR, ROOTZONE_SM_VAR, PROFILE_SM_VAR]
    sm_summary = {}
    for var in sm_vars:
        valid_fractions = []
        means = []
        mins = []
        maxs = []
        for ins in inspections:
            if var in ins.sampling_stats:
                s = ins.sampling_stats[var]
                if s.total_pixels > 0:
                    valid_fractions.append(s.valid_pixels / s.total_pixels)
                    if s.mean_value is not None:
                        means.append(s.mean_value)
                    if s.min_value is not None:
                        mins.append(s.min_value)
                    if s.max_value is not None:
                        maxs.append(s.max_value)
        sm_summary[var] = {
            "valid_fraction_mean": float(np.mean(valid_fractions)) if valid_fractions else None,
            "valid_fraction_min": float(np.min(valid_fractions)) if valid_fractions else None,
            "valid_fraction_max": float(np.max(valid_fractions)) if valid_fractions else None,
            "mean_of_means": float(np.mean(means)) if means else None,
            "global_min": float(np.min(mins)) if mins else None,
            "global_max": float(np.max(maxs)) if maxs else None,
        }

    # Grid consistency
    grid_consistency = {
        "all_same_shape": len(set((ins.grid.x_size, ins.grid.y_size) for ins in inspections)) == 1,
        "all_same_projection": len(set(ins.grid.projection for ins in inspections)) == 1,
    }

    # Temporal coverage
    sorted(set(ins.metadata_summary.get("uuid", "") for ins in inspections))  # Using UUID as proxy
    temporal_range = {}
    if inspections:
        first_time = None
        last_time = None
        for ins in inspections:
            tb = ins.temporal_coverage.get("range_beginning")
            te = ins.temporal_coverage.get("range_ending")
            if tb and (first_time is None or tb < first_time):
                first_time = tb
            if te and (last_time is None or te > last_time):
                last_time = te
        temporal_range = {"first_granule_begin": first_time, "last_granule_end": last_time}

    return {
        "granules_inspected": len(inspections),
        "total_variables_discovered": len(all_var_paths),
        "variable_consistency": var_consistency,
        "soil_moisture_summary": sm_summary,
        "grid_consistency": grid_consistency,
        "temporal_coverage": temporal_range,
        "common_issues": _collect_common_issues(inspections),
    }


def _collect_common_issues(inspections: list[GranuleInspection]) -> dict[str, int]:
    """Collect and count common issues across granules."""
    issue_counts: defaultdict[str, int] = defaultdict(int)
    for ins in inspections:
        for issue in ins.issues:
            issue_counts[issue] += 1
    return dict(issue_counts)


def write_inventory_json(
    inspections: list[GranuleInspection],
    summary: dict[str, Any],
    output_path: Path,
) -> None:
    """Write the complete SMAP inventory to JSON."""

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
            "product": "SPL4SMGP",
            "version": "008",
            "granules_inspected": len(inspections),
        },
        "summary": summary,
        "granules": [ins.to_dict() for ins in inspections],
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
        inspections, summary = inspect_all_granules()
        write_inventory_json(inspections, summary, Path("reports/phase5/smap_inventory.json"))
        print(
            f"Inspected {len(inspections)} granules. Report written to reports/phase5/smap_inventory.json"
        )
        sys.exit(0)
    except Exception:
        log.exception("Inspection failed")
        sys.exit(1)
