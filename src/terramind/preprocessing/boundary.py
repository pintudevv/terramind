"""Gujarat boundary handling for Phase 6E.

This module provides a boundary-mask interface that can accept a verified
Gujarat polygon when available. Until the Datameet India administrative
boundaries license is verified, it provides a provisional bbox-based
mask clearly labelled as a retrieval envelope, not a state boundary.
"""

from __future__ import annotations

import json
import logging
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
from shapely.geometry import box, mapping
from shapely.ops import transform

from terramind.acquisition.config import load_data_config
from terramind.preprocessing.grid import get_target_grid

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class BoundaryMask:
    """Boundary mask for clipping analysis to a geographic region."""

    # The geometry used for masking
    geometry: Any  # shapely geometry
    geometry_type: str  # "bbox", "state_boundary", "custom"
    source: str  # Description of source
    licence_verified: bool
    licence_source: str | None = None

    # Grid alignment info
    target_grid: Any = None  # EASEGrid2Global
    mask_array: np.ndarray | None = None  # Boolean mask on target grid

    # Metadata
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self):
        if self.mask_array is not None and self.target_grid is not None:
            expected_shape = (self.target_grid.y_size, self.target_grid.x_size)
            if self.mask_array.shape != expected_shape:
                warnings.warn(
                    f"Mask shape {self.mask_array.shape} != target grid shape {expected_shape}",
                    stacklevel=2,
                )

    def to_dict(self) -> dict[str, Any]:
        return {
            "geometry_type": self.geometry_type,
            "source": self.source,
            "licence_verified": self.licence_verified,
            "licence_source": self.licence_source,
            "metadata": self.metadata,
            "mask_shape": self.mask_array.shape if self.mask_array is not None else None,
            "mask_true_pixels": int(np.count_nonzero(self.mask_array))
            if self.mask_array is not None
            else None,
        }


def create_bbox_mask(
    target_grid: Any,
    bbox: tuple[float, float, float, float] | None = None,
) -> BoundaryMask:
    """Create a provisional bounding box mask.

    This is NOT the Gujarat state boundary - it's the rectangular
    search envelope used for data retrieval.
    """
    config = load_data_config()
    if bbox is None:
        bbox = config.region.search_bbox  # (68.1, 20.1, 74.5, 24.7)

    min_lon, min_lat, max_lon, max_lat = bbox

    # Create shapely box in WGS84
    geom = box(min_lon, min_lat, max_lon, max_lat)

    # Transform to target grid CRS if needed
    if target_grid is not None:
        from pyproj import Transformer

        transformer = Transformer.from_crs("EPSG:4326", target_grid.crs, always_xy=True)
        geom = transform(transformer.transform, geom)

    # Create mask on target grid
    if (
        target_grid is not None
        and target_grid.x_coords is not None
        and target_grid.y_coords is not None
    ):
        # Create coordinate grids
        x_coords = np.array(target_grid.x_coords)
        y_coords = np.array(target_grid.y_coords)

        # Create meshgrid of cell centers in target CRS
        x_grid, y_grid = np.meshgrid(x_coords, y_coords)

        # Transform cell centers to WGS84 for point-in-polygon test
        from pyproj import Transformer

        transformer = Transformer.from_crs(target_grid.crs, "EPSG:4326", always_xy=True)
        lon_grid, lat_grid = transformer.transform(x_grid, y_grid)

        # Point-in-polygon test
        mask = np.zeros((target_grid.y_size, target_grid.x_size), dtype=bool)
        for i in range(target_grid.y_size):
            for j in range(target_grid.x_size):
                point_lon = lon_grid[i, j]
                point_lat = lat_grid[i, j]
                if min_lon <= point_lon <= max_lon and min_lat <= point_lat <= max_lat:
                    mask[i, j] = True
    else:
        # Fallback: create mask based on grid indices
        mask = (
            np.ones((target_grid.y_size, target_grid.x_size), dtype=bool) if target_grid else None
        )

    return BoundaryMask(
        geometry=geom,
        geometry_type="bbox",
        source=f"Retrieval bounding box {bbox} (NOT Gujarat state boundary)",
        licence_verified=False,
        licence_source="configs/data.yaml region.search_bbox",
        target_grid=target_grid,
        mask_array=mask,
        metadata={
            "bbox": bbox,
            "warning": "This is a rectangular retrieval envelope, NOT the Gujarat state boundary. "
            "Do not use for final analysis without verified Gujarat boundary.",
        },
    )


def load_verified_boundary(
    boundary_path: Path,
    target_grid: Any,
    source: str = "verified_boundary",
    licence_verified: bool = True,
    licence_source: str | None = None,
) -> BoundaryMask:
    """Load a verified administrative boundary from a GeoJSON/Shapefile.

    This should be used when the Datameet India administrative boundaries
    license has been verified (Phase 7).
    """
    if not boundary_path.exists():
        raise FileNotFoundError(f"Boundary file not found: {boundary_path}")

    # Load geometry
    gdf = gpd.read_file(boundary_path)

    # Assume Gujarat state boundary - filter if multiple features
    if len(gdf) > 1:
        # Try to find Gujarat
        gujarat = gdf[gdf.apply(lambda row: "gujarat" in str(row).lower(), axis=1)]
        if len(gujarat) == 1:
            geom = gujarat.geometry.iloc[0]
        else:
            # Take first geometry with warning
            log.warning(f"Multiple features in boundary file, using first. Features: {len(gdf)}")
            geom = gdf.geometry.iloc[0]
    else:
        geom = gdf.geometry.iloc[0]

    # Ensure it's a single geometry
    if geom.geom_type == "MultiPolygon":
        # Combine or take the largest
        geom = max(geom.geoms, key=lambda p: p.area)

    # Transform to target grid CRS
    from pyproj import Transformer

    transformer = Transformer.from_crs("EPSG:4326", target_grid.crs, always_xy=True)
    geom_projected = transform(transformer.transform, geom)

    # Create mask on target grid
    x_coords = np.array(target_grid.x_coords)
    y_coords = np.array(target_grid.y_coords)
    x_grid, y_grid = np.meshgrid(x_coords, y_coords)

    mask = np.zeros((target_grid.y_size, target_grid.x_size), dtype=bool)
    for i in range(target_grid.y_size):
        for j in range(target_grid.x_size):
            from shapely.geometry import Point

            point = Point(x_grid[i, j], y_grid[i, j])
            if geom_projected.contains(point):
                mask[i, j] = True

    return BoundaryMask(
        geometry=geom,
        geometry_type="state_boundary",
        source=source,
        licence_verified=licence_verified,
        licence_source=licence_source,
        target_grid=target_grid,
        mask_array=mask,
        metadata={
            "note": "Verified Gujarat administrative boundary"
            if licence_verified
            else "Unverified boundary - use with caution",
        },
    )


def create_provisional_gujarat_mask(target_grid: Any) -> BoundaryMask:
    """Create the provisional Gujarat mask using the retrieval bbox.

    This is explicitly marked as provisional and NOT the state boundary.
    """
    config = load_data_config()
    bbox = config.region.search_bbox

    # Issue a prominent warning
    warning_msg = (
        "PROVISIONAL BOUNDARY: Using rectangular retrieval envelope "
        f"{bbox} as Gujarat mask. This is NOT the Gujarat state boundary. "
        "The Datameet India administrative boundaries license is pending verification. "
        "Do not use for final analysis without verified boundary."
    )
    warnings.warn(warning_msg, UserWarning, stacklevel=2)
    log.warning(warning_msg)

    return create_bbox_mask(target_grid, bbox)


def apply_boundary_mask(
    data: np.ndarray,
    mask: BoundaryMask,
    fill_value: float = np.nan,
) -> np.ndarray:
    """Apply boundary mask to data array.

    Pixels outside the boundary are set to fill_value.
    """
    if mask.mask_array is None:
        raise ValueError("Boundary mask has no mask array")

    if data.shape != mask.mask_array.shape:
        raise ValueError(f"Data shape {data.shape} != mask shape {mask.mask_array.shape}")

    result = data.copy()
    result[~mask.mask_array] = fill_value
    return result


def write_boundary_mask_json(
    mask: BoundaryMask,
    output_path: Path,
) -> None:
    """Write boundary mask metadata to JSON."""
    output_path.parent.mkdir(parents=True, exist_ok=True)

    # Write metadata only (not the full mask array)
    meta = mask.to_dict()
    if mask.geometry is not None:
        meta["geometry_wkt"] = mask.geometry.wkt
        meta["geometry_geojson"] = mapping(mask.geometry)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2, default=str)


def write_boundary_mask_npz(
    mask: BoundaryMask,
    output_path: Path,
) -> None:
    """Write boundary mask array to NPZ format."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if mask.mask_array is not None:
        np.savez_compressed(
            output_path,
            mask=mask.mask_array,
            geometry_type=mask.geometry_type,
            source=mask.source,
            licence_verified=mask.licence_verified,
        )


def load_boundary_mask_npz(path: Path) -> BoundaryMask:
    """Load boundary mask from NPZ."""
    data = np.load(path)
    return BoundaryMask(
        geometry=None,  # Geometry not stored in NPZ
        geometry_type=str(data["geometry_type"]),
        source=str(data["source"]),
        licence_verified=bool(data["licence_verified"]),
        mask_array=data["mask"],
    )


if __name__ == "__main__":
    import logging
    import sys

    logging.basicConfig(level=logging.INFO)

    try:
        grid = get_target_grid()
        mask = create_provisional_gujarat_mask(grid)
        print("Provisional Gujarat mask created:")
        print(f"  Geometry type: {mask.geometry_type}")
        print(f"  Source: {mask.source}")
        print(f"  Licence verified: {mask.licence_verified}")
        print(f"  Mask shape: {mask.mask_array.shape if mask.mask_array is not None else 'None'}")
        print(f"  True pixels: {mask.to_dict().get('mask_true_pixels')}")

        # Write metadata
        write_boundary_mask_json(mask, Path("reports/phase6/boundary_mask.json"))
        write_boundary_mask_npz(mask, Path("data/processed/phase6/boundary_mask.npz"))

        sys.exit(0)
    except Exception:
        logging.exception("Boundary mask creation failed")
        sys.exit(1)
