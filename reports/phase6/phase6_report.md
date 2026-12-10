# TerraMind AI - Phase 6 Report: Geospatial Preprocessing and Temporal Alignment

**Generated:** 2026-12-10T14:34:02.996221
**Phase 6 Processing Date:** 2026-12-10T14:33:48.588111

## 1. Overview

Phase 6 implements geospatial preprocessing and temporal alignment for the TerraMind AI platform.
It transforms raw MODIS NDVI and SMAP soil moisture data into analysis-ready datasets
on a common target grid (SMAP native EASE-Grid 2.0) with temporal alignment and quality filtering.

## 2. Target Grid Definition (Phase 6A)

- **Grid:** EASE-Grid 2.0
- **Dimensions:** 3856 x 1624
- **Projection:** EASE-Grid 2.0 Global cylindrical equal-area
- **Nominal Resolution:** ~9 km
- **Standard Parallel:** 30Â°N
- **Central Meridian:** 0Â°
- **CRS:** +proj=cea +lat_0=30.0 +lon_0=0.0 +x_0=0.0 +y_0=0.0 +R=6371007.181 +units=m +no_defs
- **Grid Origin:** Native SMAP L4 SPL4SMGP granule geometry

## 3. MODIS NDVI Processing (Phase 6B)

- **Composites Processed:** 3
- **QA Policy:** Corrected bit definitions per MOD13 Collection 6.1 User Guide
- **Aggregation:** 250 m sinusoidal -> 9 km EASE-Grid 2.0 (bilinear resampling)

### QA Filtering Policy (Documented)

| Field | Kept Values | Description |
|-------|-------------|-------------|
| modland_qa | produced_good_quality |  |
| vi_usefulness | best_quality, good_quality |  |
| aerosol_quantity | low, medium |  |
| adjacent_cloud | no |  |
| atmosphere_brdf | no_correction, correction_applied |  |
| mixed_clouds | no |  |
| land_water_mask | land_desert, land_no_desert |  |
| possible_snow_ice | no |  |
| possible_shadow | no |  |

### MODIS Composites

| Composite Date | Valid NDVI Pixels | Mean NDVI | Median NDVI | Std NDVI | QA Filtered % | Spatial Coverage % |
|----------------|-------------------|-----------|-------------|----------|---------------|--------------------|
| 2023-05-25 | 3,217,704 | 0.2742 | 0.2700 | 0.0478 | 0.0% | 0.0% |
| 2023-06-10 | 1,697,258 | 0.2679 | 0.2640 | 0.0468 | 0.0% | 0.0% |
| 2023-06-26 | 36,161 | 0.1826 | 0.1816 | 0.0544 | 0.0% | 0.0% |

## 4. SMAP Soil Moisture and Wetness Preparation (Phase 6C)

- **Granules Processed:** 92
- **Variables Extracted:** sm_surface, sm_rootzone, sm_profile, sm_surface_wetness, sm_rootzone_wetness, sm_profile_wetness
- **Fill Value Handling:** -9999.0 -> NaN
- **Units:** m3/m3 (soil moisture), dimensionless (wetness)
- **Valid Range:** 0.0 - 0.9 m3/m3 (soil moisture), 0.0 - 1.0 (wetness)
- **Grid:** Native EASE-Grid 2.0 (no reprojection needed)

### SMAP Granules Summary

| Date | Granule ID | Surface SM Valid % | Rootzone SM Valid % | Surface Wetness Valid % |
|------|------------|-------------------|---------------------|------------------------|
| 2023-06-01 | SMAP_L4_SM_gph_20230601T103000_Vv8010_001.h5 | 26.9% | 26.9% | 26.9% |
| 2023-06-02 | SMAP_L4_SM_gph_20230602T103000_Vv8010_001.h5 | 26.9% | 26.9% | 26.9% |
| 2023-06-03 | SMAP_L4_SM_gph_20230603T103000_Vv8010_001.h5 | 26.9% | 26.9% | 26.9% |
| 2023-06-04 | SMAP_L4_SM_gph_20230604T103000_Vv8010_001.h5 | 26.9% | 26.9% | 26.9% |
| 2023-06-05 | SMAP_L4_SM_gph_20230605T103000_Vv8010_001.h5 | 26.9% | 26.9% | 26.9% |
| 2023-06-06 | SMAP_L4_SM_gph_20230606T103000_Vv8010_001.h5 | 26.9% | 26.9% | 26.9% |
| 2023-06-07 | SMAP_L4_SM_gph_20230607T103000_Vv8010_001.h5 | 26.9% | 26.9% | 26.9% |
| 2023-06-08 | SMAP_L4_SM_gph_20230608T103000_Vv8010_001.h5 | 26.9% | 26.9% | 26.9% |
| 2023-06-09 | SMAP_L4_SM_gph_20230609T103000_Vv8010_001.h5 | 26.9% | 26.9% | 26.9% |
| 2023-06-10 | SMAP_L4_SM_gph_20230610T103000_Vv8010_001.h5 | 26.9% | 26.9% | 26.9% |
| ... | ... (82 more) | ... | ... | ... |

## 5. Temporal Alignment (Phase 6D)

- **MODIS Composites:** 3
- **SMAP Observations:** 92
- **Temporal Overlaps:** 3
- **Average Coverage:** 85.4%

### MODIS Composite Periods and SMAP Overlap

| Composite | Period | SMAP Days | Coverage | Missing SMAP Days |
|-----------|--------|-----------|----------|-------------------|
| 2023-05-25 | 2023-05-25 â€“ 2023-06-09 | 9 | 56.2% | 7 |
| 2023-06-10 | 2023-06-10 â€“ 2023-06-25 | 16 | 100.0% | 0 |
| 2023-06-26 | 2023-06-26 â€“ 2023-07-11 | 16 | 100.0% | 0 |

## 6. Gujarat Boundary Handling (Phase 6E)

- **Boundary Type:** bbox
- **Source:** Retrieval bounding box (68.1, 20.1, 74.5, 24.7) (NOT Gujarat state boundary)
- **License Verified:** False
- **Warning:** This is a rectangular retrieval envelope, NOT the Gujarat state boundary. Do not use for final analysis without verified Gujarat boundary.

> **Important:** The current boundary is a provisional rectangular retrieval envelope 
> `(68.1, 20.1, 74.5, 24.7)`, NOT the verified Gujarat state boundary. 
> The Datameet India administrative boundaries license is pending verification (Phase 7).

## 7. Output Files

| Path | Description |
|------|-------------|
| `data/processed/phase6/target_grid.json` | Target grid definition |
| `data/processed/phase6/modis/ndvi_*/data.zarr` | MODIS NDVI composites (mean, median, std, counts, QA%, coverage) |
| `data/processed/phase6/smap/<variable>_<date>.zarr` | SMAP soil moisture & wetness per granule (6 variables) |
| `data/processed/phase6/temporal_alignment.json` | Temporal alignment and aggregations |
| `data/processed/phase6/boundary/boundary_mask.npz` | Provisional Gujarat boundary mask |
| `reports/phase6/phase6_report.md` | **This report** |
| `reports/phase6/phase6_summary.json` | Machine-readable summary |

## 8. Validation Results

| Component | Exists | Valid |
|-----------|--------|-------|
| target_grid | âœ… | âœ… |
| modis | âœ… | âŒ |
| smap | âœ… | âœ… |
| temporal | âœ… | âœ… |
| boundary | âœ… | âœ… |

## 9. Scientific Decisions Summary

*This report was generated automatically by the TerraMind AI Phase 6 preprocessing pipeline.*
*All original satellite files remain unmodified in `data/raw/`. No reprojection of SMAP data performed.*