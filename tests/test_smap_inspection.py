"""Tests for SMAP HDF5 inspection module."""

from __future__ import annotations

import tempfile
from pathlib import Path

import h5py
import numpy as np
import pytest

from terramind.inspection.smap import (
    PROFILE_SM_VAR,
    ROOTZONE_SM_VAR,
    SURFACE_SM_VAR,
    GridInfo,
    compute_sampling_stats,
    discover_variables,
    extract_grid_info,
    extract_metadata_summary,
    extract_temporal_info,
    inspect_granule,
)


@pytest.fixture
def sample_hdf5_file() -> Path:
    """Create a minimal SMAP-like HDF5 file for testing."""
    with tempfile.NamedTemporaryFile(suffix=".h5", delete=False) as tmp:
        path = Path(tmp.name)

    with h5py.File(path, "w") as f:
        # Projection
        proj = f.create_dataset("EASE2_global_projection", shape=(1,), dtype="S1")
        proj.attrs["grid_mapping_name"] = "lambert_cylindrical_equal_area"
        proj.attrs["longitude_of_central_meridian"] = 0.0
        proj.attrs["standard_parallel"] = 30.0
        proj.attrs["false_easting"] = 0.0
        proj.attrs["false_northing"] = 0.0

        # Geophysical data group
        geo = f.create_group("Geophysical_Data")

        # Surface soil moisture
        sm_surf = geo.create_dataset("sm_surface", shape=(100, 200), dtype="float32")
        sm_surf.attrs["_FillValue"] = -9999.0
        sm_surf.attrs["valid_min"] = 0.0
        sm_surf.attrs["valid_max"] = 0.9
        sm_surf.attrs["units"] = "m3 m-3"
        sm_surf.attrs["long_name"] = "Top layer soil moisture (0-5 cm)"
        sm_surf.attrs["grid_mapping"] = "EASE2_global_projection"
        sm_surf.attrs["coordinates"] = "/cell_lat /cell_lon"
        # Fill with test data: mostly valid, some fill
        data = np.random.uniform(0.1, 0.4, (100, 200)).astype(np.float32)
        data[0, 0] = -9999.0  # fill value
        data[10, 10] = -9999.0
        sm_surf[:] = data

        # Root zone soil moisture
        sm_root = geo.create_dataset("sm_rootzone", shape=(100, 200), dtype="float32")
        sm_root.attrs["_FillValue"] = -9999.0
        sm_root.attrs["valid_min"] = 0.0
        sm_root.attrs["valid_max"] = 0.9
        sm_root.attrs["units"] = "m3 m-3"
        sm_root.attrs["long_name"] = "Root zone soil moisture (0-100 cm)"
        sm_root.attrs["grid_mapping"] = "EASE2_global_projection"
        sm_root.attrs["coordinates"] = "/cell_lat /cell_lon"
        sm_root[:] = np.random.uniform(0.15, 0.35, (100, 200)).astype(np.float32)

        # Profile soil moisture
        sm_prof = geo.create_dataset("sm_profile", shape=(100, 200), dtype="float32")
        sm_prof.attrs["_FillValue"] = -9999.0
        sm_prof.attrs["valid_min"] = 0.0
        sm_prof.attrs["valid_max"] = 0.9
        sm_prof.attrs["units"] = "m3 m-3"
        sm_prof.attrs["long_name"] = "Total profile soil moisture"
        sm_prof.attrs["grid_mapping"] = "EASE2_global_projection"
        sm_prof.attrs["coordinates"] = "/cell_lat /cell_lon"
        sm_prof[:] = np.random.uniform(0.2, 0.4, (100, 200)).astype(np.float32)

        # Ancillary: leaf_area_index
        lai = geo.create_dataset("leaf_area_index", shape=(100, 200), dtype="float32")
        lai.attrs["_FillValue"] = -9999.0
        lai.attrs["valid_min"] = 0.0
        lai.attrs["valid_max"] = 10.0
        lai.attrs["units"] = "m2 m-2"
        lai.attrs["long_name"] = "Vegetation leaf area index"
        lai[:] = np.random.uniform(0.5, 3.0, (100, 200)).astype(np.float32)

        # Grid coordinates
        cell_lat = f.create_dataset("cell_lat", shape=(100, 200), dtype="float32")
        cell_lat[:] = np.linspace(20, 25, 100).reshape(-1, 1) + np.zeros(200)
        cell_lat.attrs["_FillValue"] = -9999.0
        cell_lat.attrs["units"] = "degrees"

        cell_lon = f.create_dataset("cell_lon", shape=(100, 200), dtype="float32")
        cell_lon[:] = np.linspace(70, 75, 200).reshape(1, -1) + np.zeros((100, 1))
        cell_lon.attrs["_FillValue"] = -9999.0
        cell_lon.attrs["units"] = "degrees"

        x = f.create_dataset("x", shape=(200,), dtype="float64")
        x[:] = np.linspace(0, 100000, 200)
        x.attrs["CLASS"] = "DIMENSION_SCALE"
        x.attrs["NAME"] = "x"
        x.attrs["axis"] = "X"
        x.attrs["units"] = "m"

        y = f.create_dataset("y", shape=(100,), dtype="float64")
        y[:] = np.linspace(0, 100000, 100)
        y.attrs["CLASS"] = "DIMENSION_SCALE"
        y.attrs["NAME"] = "y"
        y.attrs["axis"] = "Y"
        y.attrs["units"] = "m"

        time = f.create_dataset("time", shape=(1,), dtype="float64")
        time[:] = [7.3e8]
        time.attrs["units"] = "seconds since 2000-01-01 11:58:55.816"

        # Metadata groups
        meta = f.create_group("Metadata")
        extent = meta.create_group("Extent")
        extent.attrs["rangeBeginningDateTime"] = "2023-06-15T09:00:00.000Z"
        extent.attrs["rangeEndingDateTime"] = "2023-06-15T12:00:00.000Z"

        dsid = meta.create_group("DatasetIdentification")
        dsid.attrs["shortName"] = "SPL4SMGP"
        dsid.attrs["VersionID"] = "Vv8010"
        dsid.attrs["ECSVersionID"] = "008"
        dsid.attrs["CompositeReleaseID"] = "Vv80100014"
        dsid.attrs["UUID"] = "TEST-UUID"
        dsid.attrs["creationDate"] = "2023-06-15T20:00:00.000Z"

        crid = meta.create_group("CRID")
        crid_root = crid.create_group("Root")
        crid_root.attrs["L4_SM_SWVersionID"] = "v18.1.0"
        crid_root.attrs["VersionID"] = "Vv8010"

        grid_meta = meta.create_group("GridSpatialRepresentation")
        lat_meta = grid_meta.create_group("Latitude")
        lat_meta.attrs["dimensionSize"] = 100
        lon_meta = grid_meta.create_group("Longitude")
        lon_meta.attrs["dimensionSize"] = 200

    yield path
    path.unlink(missing_ok=True)


def test_discover_variables(sample_hdf5_file: Path) -> None:
    with h5py.File(sample_hdf5_file, "r") as f:
        variables = discover_variables(f)

    assert "Geophysical_Data/sm_surface" in variables
    assert "Geophysical_Data/sm_rootzone" in variables
    assert "Geophysical_Data/sm_profile" in variables
    assert "Geophysical_Data/leaf_area_index" in variables

    sm_surf = variables["Geophysical_Data/sm_surface"]
    assert sm_surf.shape == (100, 200)
    assert sm_surf.dtype == "float32"
    assert sm_surf.fill_value == -9999.0
    assert sm_surf.valid_min == 0.0
    assert sm_surf.valid_max == 0.9
    assert sm_surf.units == "m3 m-3"
    assert "Top layer soil moisture" in sm_surf.long_name


def test_extract_grid_info(sample_hdf5_file: Path) -> None:
    with h5py.File(sample_hdf5_file, "r") as f:
        grid = extract_grid_info(f)

    assert grid.projection == "lambert_cylindrical_equal_area"
    assert grid.x_size == 200
    assert grid.y_size == 100
    assert grid.resolution_m == 9000.0
    assert grid.cell_lat_min is not None
    assert grid.cell_lat_max is not None
    assert grid.cell_lon_min is not None
    assert grid.cell_lon_max is not None
    assert grid.x_coords is not None
    assert grid.y_coords is not None
    assert len(grid.x_coords) == 200
    assert len(grid.y_coords) == 100


def test_extract_temporal_info(sample_hdf5_file: Path) -> None:
    with h5py.File(sample_hdf5_file, "r") as f:
        temporal = extract_temporal_info(f)

    assert temporal["range_beginning"] == "2023-06-15T09:00:00.000Z"
    assert temporal["range_ending"] == "2023-06-15T12:00:00.000Z"
    assert temporal["time_seconds_since_j2000"] == 7.3e8


def test_extract_metadata_summary(sample_hdf5_file: Path) -> None:
    with h5py.File(sample_hdf5_file, "r") as f:
        meta = extract_metadata_summary(f)

    assert meta["short_name"] == "SPL4SMGP"
    assert meta["version_id"] == "Vv8010"
    assert meta["ecs_version"] == "008"
    assert meta["composite_release_id"] == "Vv80100014"
    assert meta["uuid"] == "TEST-UUID"
    assert meta["algorithm_version"] == "v18.1.0"
    assert meta["l4_sm_version"] == "Vv8010"


def test_compute_sampling_stats() -> None:
    # Test with normal data
    data = np.array([0.1, 0.2, 0.3, 0.4, 0.5], dtype=np.float32)
    stats = compute_sampling_stats(
        "test_var", data, fill_value=-9999.0, valid_min=0.0, valid_max=0.9
    )

    assert stats.variable == "test_var"
    assert stats.total_pixels == 5
    assert stats.fill_pixels == 0
    assert stats.valid_pixels == 5
    assert abs(stats.min_value - 0.1) < 1e-6
    assert abs(stats.max_value - 0.5) < 1e-6
    assert abs(stats.mean_value - 0.3) < 1e-6
    assert stats.within_valid_range == 5
    assert stats.below_valid_min == 0
    assert stats.above_valid_max == 0

    # Test with fill values
    data_with_fill = np.array([0.1, -9999.0, 0.3, -9999.0, 0.5], dtype=np.float32)
    stats = compute_sampling_stats(
        "test_var", data_with_fill, fill_value=-9999.0, valid_min=0.0, valid_max=0.9
    )

    assert stats.total_pixels == 5
    assert stats.fill_pixels == 2
    assert stats.valid_pixels == 3

    # Test with values outside valid range
    data_out_of_range = np.array([-0.1, 0.2, 0.3, 1.0, 0.5], dtype=np.float32)
    stats = compute_sampling_stats(
        "test_var", data_out_of_range, fill_value=-9999.0, valid_min=0.0, valid_max=0.9
    )

    assert stats.below_valid_min == 1
    assert stats.above_valid_max == 1
    assert stats.within_valid_range == 3


def test_inspect_granule(sample_hdf5_file: Path) -> None:
    inspection = inspect_granule(sample_hdf5_file)

    assert inspection.granule_id == sample_hdf5_file.name
    assert inspection.file_size_bytes > 0
    assert isinstance(inspection.grid, GridInfo)
    assert len(inspection.variables) >= 4
    assert SURFACE_SM_VAR in inspection.sampling_stats
    assert ROOTZONE_SM_VAR in inspection.sampling_stats
    assert PROFILE_SM_VAR in inspection.sampling_stats
    assert "leaf_area_index" in inspection.sampling_stats
    assert inspection.temporal_coverage["range_beginning"] == "2023-06-15T09:00:00.000Z"
    assert inspection.metadata_summary["short_name"] == "SPL4SMGP"


def test_granule_inspection_serialization(sample_hdf5_file: Path) -> None:
    inspection = inspect_granule(sample_hdf5_file)
    d = inspection.to_dict()

    assert d["granule_id"] == sample_hdf5_file.name
    assert "grid" in d
    assert "variables" in d
    assert "sampling_stats" in d
    assert "temporal_coverage" in d
    assert "metadata_summary" in d
    assert "issues" in d


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
