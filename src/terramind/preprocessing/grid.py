"""Target grid definition for Phase 6: SMAP EASE-Grid 2.0 as the analysis grid.

This module defines the native SMAP L4 SPL4SMGP grid geometry based on verified
metadata from the HDF5 granules. The grid uses the EASE-Grid 2.0 global
cylindrical equal-area projection at approximately 9 km resolution.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import h5py
import numpy as np
from rasterio.crs import CRS
from rasterio.transform import Affine

from terramind.acquisition.config import load_data_config


@dataclass(frozen=True, slots=True)
class EASEGrid2Global:
    """EASE-Grid 2.0 Global cylindrical equal-area grid definition.

    This is the native grid of SMAP L4 SPL4SMGP granules.
    """

    # Grid dimensions (verified from HDF5 metadata)
    x_size: int = 3856
    y_size: int = 1624

    # Projection parameters (from HDF5 EASE2_global_projection attributes)
    projection_name: str = "lambert_cylindrical_equal_area"
    standard_parallel: float = 30.0
    central_meridian: float = 0.0
    false_easting: float = 0.0
    false_northing: float = 0.0
    sphere_radius: float = 6371007.181  # meters, from MODIS sinusoidal sphere

    # Grid resolution (approximate, varies with latitude in cylindrical equal-area)
    nominal_resolution_m: float = 9000.0

    # X/Y coordinate arrays (cell centers in projection coordinates, meters)
    x_coords: tuple[float, ...] | None = None
    y_coords: tuple[float, ...] | None = None

    # Cell lat/lon bounds (from cell_lat/cell_lon datasets)
    lat_min: float = -85.04456
    lat_max: float = 85.04456
    lon_min: float = -180.0
    lon_max: float = 180.0

    def __post_init__(self) -> None:
        """Initialize coordinate arrays if not provided."""
        if self.x_coords is None or self.y_coords is None:
            # These will be populated from the first SMAP granule
            pass

    @property
    def crs_wkt(self) -> str:
        """PROJ WKT string for the EASE-Grid 2.0 projection."""
        return (
            f'PROJCS["EASE-Grid 2.0 Global",'
            f'GEOGCS["WGS 84",DATUM["WGS_1984",'
            f'SPHEROID["WGS 84",6378137,298.257223563]],'
            f'PRIMEM["Greenwich",0],UNIT["degree",0.0174532925199433]],'
            f'PROJECTION["Lambert_Cylindrical_Equal_Area"],'
            f'PARAMETER["latitude_of_origin",{self.standard_parallel}],'
            f'PARAMETER["central_meridian",{self.central_meridian}],'
            f'PARAMETER["false_easting",{self.false_easting}],'
            f'PARAMETER["false_northing",{self.false_northing}],'
            f'UNIT["metre",1]]'
        )

    @property
    def crs_proj4(self) -> str:
        """PROJ.4 string for the EASE-Grid 2.0 projection."""
        return (
            f"+proj=cea +lat_0={self.standard_parallel} +lon_0={self.central_meridian} "
            f"+x_0={self.false_easting} +y_0={self.false_northing} "
            f"+R={self.sphere_radius} +units=m +no_defs"
        )

    @property
    def crs(self) -> CRS:
        """Rasterio CRS object."""
        return CRS.from_wkt(self.crs_wkt)

    @property
    def transform(self) -> Affine:
        """Affine transform for the grid (upper-left origin).

        The x/y coordinate arrays from the HDF5 file represent cell centers.
        The transform maps pixel coordinates to projection coordinates.
        """
        if self.x_coords is None or self.y_coords is None:
            raise ValueError("Coordinate arrays not initialized. Call load_from_granule() first.")

        # Upper-left corner = first x_coord - half_resolution, first y_coord + half_resolution
        # Resolution is approximately constant in x, varies slightly in y
        dx = (
            self.x_coords[1] - self.x_coords[0]
            if len(self.x_coords) > 1
            else self.nominal_resolution_m
        )
        dy = (
            self.y_coords[0] - self.y_coords[1]
            if len(self.y_coords) > 1
            else self.nominal_resolution_m
        )

        self.x_coords[0] - dx / 2
        self.y_coords[0] + dy / 2

        return Affine(
            self.x_coords[1] - self.x_coords[0],  # dx
            0,
            self.x_coords[0] - dx / 2,  # ul_x
            0,
            self.y_coords[1] - self.y_coords[0],  # dy (negative for north-up)
            self.y_coords[0] + dy / 2,  # ul_y
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize to dictionary."""
        return {
            "x_size": self.x_size,
            "y_size": self.y_size,
            "projection": self.projection_name,
            "standard_parallel": self.standard_parallel,
            "central_meridian": self.central_meridian,
            "false_easting": self.false_easting,
            "false_northing": self.false_northing,
            "sphere_radius": self.sphere_radius,
            "nominal_resolution_m": self.nominal_resolution_m,
            "lat_bounds": [float(self.lat_min), float(self.lat_max)],
            "lon_bounds": [float(self.lon_min), float(self.lon_max)],
            "crs_wkt": self.crs_wkt,
            "crs_proj4": self.crs_proj4,
        }


def load_ease_grid_from_granule(granule_path: Path) -> EASEGrid2Global:
    """Load EASE-Grid 2.0 definition from a SMAP HDF5 granule.

    Reads the projection metadata, coordinate arrays, and cell lat/lon bounds
    directly from the HDF5 file.
    """
    with h5py.File(granule_path, "r") as f:
        # Projection attributes
        proj_attrs = dict(f["EASE2_global_projection"].attrs)
        projection = (
            proj_attrs.get("grid_mapping_name", b"unknown").decode()
            if isinstance(proj_attrs.get("grid_mapping_name"), bytes)
            else proj_attrs.get("grid_mapping_name", "unknown")
        )
        standard_parallel = float(proj_attrs.get("standard_parallel", 30.0))
        lon_central = float(proj_attrs.get("longitude_of_central_meridian", 0.0))
        false_easting = float(proj_attrs.get("false_easting", 0.0))
        false_northing = float(proj_attrs.get("false_northing", 0.0))

        # Grid dimensions from Metadata
        y_size = 1624
        x_size = 3856
        try:
            meta_grid = f["Metadata/GridSpatialRepresentation"]
            if "Latitude" in meta_grid:
                y_size = int(meta_grid["Latitude"].attrs.get("dimensionSize", 1624))
            if "Longitude" in meta_grid:
                x_size = int(meta_grid["Longitude"].attrs.get("dimensionSize", 3856))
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

        # X/Y coordinate arrays (cell centers in projection meters)
        x_coords = y_coords = None
        try:
            x_coords = tuple(f["x"][:].tolist())
            y_coords = tuple(f["y"][:].tolist())
        except Exception:
            pass

    return EASEGrid2Global(
        x_size=x_size,
        y_size=y_size,
        projection_name=projection,
        standard_parallel=standard_parallel,
        central_meridian=lon_central,
        false_easting=false_easting,
        false_northing=false_northing,
        x_coords=x_coords,
        y_coords=y_coords,
        lat_min=cell_lat_min or -85.04456,
        lat_max=cell_lat_max or 85.04456,
        lon_min=cell_lon_min or -180.0,
        lon_max=cell_lon_max or 180.0,
    )


def get_target_grid(raw_root: Path | None = None) -> EASEGrid2Global:
    """Get the target EASE-Grid 2.0 grid from the first available SMAP granule."""
    config = load_data_config()
    if raw_root is None:
        raw_root = Path(config.storage["raw"])

    # Find first SMAP granule
    smap_dir = raw_root / "smap" / "SPL4SMGP"
    if not smap_dir.exists():
        raise FileNotFoundError(f"SMAP directory not found: {smap_dir}")

    granules = list(smap_dir.rglob("*.h5"))
    if not granules:
        raise FileNotFoundError("No SMAP granules found")

    # Use the first granule (June 1st) to define the grid
    first_granule = sorted(granules)[0]
    return load_ease_grid_from_granule(first_granule)


if __name__ == "__main__":
    import logging
    import sys

    logging.basicConfig(level=logging.INFO)

    try:
        grid = get_target_grid()
        print("Target Grid (EASE-Grid 2.0 Global):")
        print(f"  Dimensions: {grid.x_size} x {grid.y_size}")
        print(f"  Projection: {grid.projection_name}")
        print(f"  Standard parallel: {grid.standard_parallel}°")
        print(f"  Central meridian: {grid.central_meridian}°")
        print(f"  Nominal resolution: {grid.nominal_resolution_m} m")
        print(f"  Lat bounds: [{grid.lat_min:.4f}, {grid.lat_max:.4f}]")
        print(f"  Lon bounds: [{grid.lon_min:.4f}, {grid.lon_max:.4f}]")
        print(f"  CRS: {grid.crs_proj4}")
        if grid.x_coords:
            print(
                f"  X coords: {len(grid.x_coords)} points, range [{grid.x_coords[0]:.1f}, {grid.x_coords[-1]:.1f}] m"
            )
        if grid.y_coords:
            print(
                f"  Y coords: {len(grid.y_coords)} points, range [{grid.y_coords[0]:.1f}, {grid.y_coords[-1]:.1f}] m"
            )
        sys.exit(0)
    except Exception:
        logging.exception("Failed to load target grid")
        sys.exit(1)
