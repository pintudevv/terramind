# TerraMind AI - Phase 5 Report: Dataset Inspection & Quality Control

**Generated:** 2026-12-09T23:42:02.034871
**Phase 5 Inspection Date:** 2026-12-09T23:42:01.125606

## 1. Overview

This report documents the scientific inspection and quality control of two NASA Earth observation 
datasets acquired in Phases 3 and 4:

- **SMAP L4 (SPL4SMGP v008)**: 92 daily granules (2023-06-01 to 2023-08-31) at 09:00-12:00 UTC, 
9 km EASE-Grid 2.0, model-assimilation soil moisture
- **MODIS MOD13Q1 v061**: 3 NDVI/VI_Quality composite pairs (2023-05-25, 2023-06-10, 2023-06-26), 
250 m sinusoidal grid, 16-day vegetation index composite

Both datasets cover a rectangular search envelope around Gujarat, India (68.1°E–74.5°E, 20.1°N–24.7°N).

## 2. SMAP L4 Inventory Summary

- **Granules inspected:** 92 / 92
- **Product:** SPL4SMGP v008
- **Total variables discovered:** 0
- **Grid:** EASE-Grid 2.0 cylindrical equal-area, 1624 × 3856, ~9 km resolution
- **Projection:** Lambert cylindrical equal-area (standard parallel 30°N, central meridian 0°)
- **Coverage:** Global (includes Gujarat fully)

### Key Soil Moisture Variables

| Variable | Path | Description | Units | Valid Range | Fill Value |
|----------|------|-------------|-------|-------------|------------|
| **Surface SM** | `Geophysical_Data/sm_surface` | Top layer soil moisture (0-5 cm) | m³/m³ | 0.0 – 0.9 | -9999.0 |
| **Root-zone SM** | `Geophysical_Data/sm_rootzone` | Root zone soil moisture (0-100 cm) | m³/m³ | 0.0 – 0.9 | -9999.0 |
| **Profile SM** | `Geophysical_Data/sm_profile` | Total profile soil moisture (0 to bedrock) | m³/m³ | 0.0 – 0.9 | -9999.0 |
| Surface Wetness | `Geophysical_Data/sm_surface_wetness` | Relative saturation (0-5 cm) | dimensionless | 0.0 – 1.0 | -9999.0 |
| Root-zone Wetness | `Geophysical_Data/sm_rootzone_wetness` | Relative saturation (0-100 cm) | dimensionless | 0.0 – 1.0 | -9999.0 |
| Profile Wetness | `Geophysical_Data/sm_profile_wetness` | Relative saturation (full profile) | dimensionless | 0.0 – 1.0 | -9999.0 |

### Ancillary Variables Relevant to Drought

| Variable | Description | Units |
|----------|-------------|-------|
| `leaf_area_index` | Vegetation leaf area index | m²/m² |
| `mwrtm_vegopacity` | Microwave vegetation opacity | 1 |
| `precipitation_total_surface_flux` | Total surface precipitation | kg/m²/s |
| `soil_temp_layer1` | Soil temperature (top layer) | K |
| `land_fraction_wilting` | Fractional wilting area | dimensionless |
| `land_evapotranspiration_flux` | Evapotranspiration | kg/m²/s |
| `net_downward_shortwave_flux` | Downward shortwave radiation | W/m² |
| `surface_pressure` | Surface pressure | Pa |

### Soil Moisture Quality Summary

| Metric | Surface SM | Root-zone SM | Profile SM |
|--------|------------|--------------|------------|
| Valid fraction (mean) | 26.9% | 26.9% | 26.9% |

### Common Issues (SMAP)


## 3. MODIS MOD13Q1 v061 Inventory Summary

- **Composites inspected:** 3
- **Product:** MOD13Q1 v061
- **Composite dates:** 2023-05-25, 2023-06-10, 2023-06-26
- **Grid:** MODIS sinusoidal (MODLAND), 3886 × 2209, ~231.66 m resolution
- **Projection:** Sinusoidal (EPSG: not assigned, custom sphere R=6371007.181 m)
- **Coverage:** Gujarat subset (AppEEARS area extraction)

### NDVI Variables

| Variable | Path | Raw Type | Scale Factor | Fill Value | Valid Range (scaled) |
|----------|------|----------|--------------|------------|---------------------|
| NDVI | Band 1 | int16 | 0.0001 | -3000 | -0.2 to 1.0 |
| VI Quality | Band 1 | uint16 | 1.0 | 65535 | 0-65534 (bit flags) |

### NDVI Quality Summary

| Metric | Value |
|--------|-------|
| Mean of scaled means | 0.2631 |
| Fill fraction (mean) | 48.2% |
| Valid scaled fraction (mean) | 51.8% |

### VI Quality Bit Field Summary (aggregated across 3 composites)

| Field | Description | Key Counts |
|-------|-------------|------------|
| modland_qa | Modland Qa | produced_good_quality=6408926, not_produced_other=4645204, not_produced_cloud=4402408 |
| vi_usefulness | Vi Usefulness | good_quality=5364492, poor_quality=2474264, ok_quality=2261920 |
| aerosol_quantity | Aerosol Quantity | high=12478276, low=5504085 |
| adjacent_cloud | Adjacent Cloud | no=9813764, yes=8168597 |
| atmosphere_brdf | Atmosphere Brdf | no_correction=11141426, correction_applied=6840935 |
| mixed_clouds | Mixed Clouds | no=13418085, yes=4564276 |
| land_water_mask | Land Water Mask | inland_water=11190563, land_no_desert=4664186, sea_water=1273952 |
| possible_snow_ice | Possible Snow Ice | no=16794439, yes=1187922 |
| possible_shadow | Possible Shadow | no=17840658, yes=141703 |
| cirrus_detected | Cirrus Detected | no=13418085, yes=4564276 |
| internal_cloud_algo | Internal Cloud Algo | no=12639800, yes=5342561 |

### Common Issues (MODIS)


## 4. Cross-Dataset Compatibility Assessment

**Overall:** PARTIALLY_COMPATIBLE

### Spatial

- **SMAP:** lambert_cylindrical_equal_area at 9000 m
- **MODIS:** Sinusoidal (MODLAND) at 231.7 m
- **Resolution ratio:** 39:1 (SMAP:MODIS)
- **CRS match:** False
- **Geographic overlap:** True
- **Gujarat coverage (SMAP):** full (global product)
- **Gujarat coverage (MODIS):** subset (AppEEARS area extraction)

### Temporal

- **SMAP:** 3 hours (daily sample, 92 days)
- **MODIS:** 16 days (16-day composite, 3 periods)
- **Common date range:** 2023-06-01 to 2023-06-26
- **Alignment strategy:** smap_daily_to_modis_composite

### Semantic

- **SMAP measures:** Soil moisture (m³/m³) - water volume per soil volume
- **MODIS measures:** NDVI (unitless) - vegetation greenness from surface reflectance
- **Relationship:** SMAP = water availability (cause); MODIS = vegetation response (effect, lagged)
- **SMAP is model-assimilation** (GEOS-5 + SMAP obs); MODIS is retrieval (surface reflectance)

### Quality

- **SMAP fill fraction:** 73.1%
- **MODIS fill fraction:** 48.2%
- **SMAP valid fraction:** 26.9%
- **MODIS valid fraction:** 51.8%
- **SMAP per-pixel QA:** False
- **MODIS per-pixel QA:** True

## 5. Key Scientific Limitations

1. **SMAP L4 is NOT a direct retrieval** - it is a land data assimilation product merging GEOS-5 model 
forecasts with SMAP brightness temperature observations. The soil moisture values are model-estimated 
with observational constraints, not pure measurements.

2. **Temporal mismatch** - SMAP provides instantaneous 3-hourly snapshots (we selected 09:00-12:00 UTC). 
MODIS provides 16-day composites averaging over the period. Observation times DO NOT coincide.

3. **Spatial mismatch** - SMAP is 9 km (coarse); MODIS is 250 m (fine). ~38:1 resolution ratio. 
Different projections (EASE-Grid 2.0 vs Sinusoidal) require reprojection.

4. **Gujarat boundary** - Both datasets use a rectangular bbox (68.1, 20.1, 74.5, 24.7) for retrieval. 
Actual Gujarat administrative boundary masking is required in Phase 6/7.

5. **Different physical quantities** - Soil moisture (m³/m³) vs NDVI (unitless). 
Cannot be directly compared without physical/statistical modeling.

6. **No per-pixel QA in SMAP L4 geophysical data** - Quality is at dataset level (DataQuality metadata group). 
MODIS has detailed per-pixel 16-bit QA flags.

7. **Missing SMAP temporal_end in metadata** - Many granules have `temporal_end: null` in CMR/HDF5. 
Verified via filename label (103000 = 09:00-12:00 UTC) and temporal_begin.

## 6. Phase 6 Requirements

Based on this assessment, Phase 6 (preprocessing & alignment) must:

1. **Reproject both datasets to common CRS** (recommend EPSG:4326 WGS84 for Gujarat)
2. **Resample to common resolution** (recommend 250 m to preserve MODIS detail, or 9 km for SMAP-native)
3. **Apply Gujarat administrative boundary mask** (Datameet India boundaries, license pending)
4. **Temporal alignment**: Aggregate daily SMAP to 16-day MODIS composite periods (mean/median)
5. **Apply MODIS QA masking**: Use VI_Quality bit flags to exclude low-quality NDVI pixels
6. **Document SMAP model-assimilation nature** in all downstream analyses
7. **Generate aligned analysis-ready datasets** (Zarr/Parquet) for ML/statistical modeling

## 7. Files Generated

| File | Description |
|------|-------------|
| `reports/phase5/smap_inventory.json` | Complete SMAP granule inspection (structure, variables, stats) |
| `reports/phase5/modis_inventory.json` | Complete MODIS composite inspection (metadata, NDVI, QA) |
| `reports/phase5/data_quality_summary.json` | Combined quality metrics |
| `reports/phase5/compatibility_assessment.md` | Human-readable compatibility assessment |
| `reports/phase5/compatibility_assessment.json` | Machine-readable compatibility assessment |
| `reports/phase5/phase5_report.md` | **This report** |

## 8. Software Versions & Reproducibility

- **Python:** 3.12.13
- **h5py:** 3.16.0
- **rasterio:** 1.5.2
- **numpy:** 2.5.5
- **SMAP acquisition manifest:** `data/interim/manifests/acquire__smap_spl4smgp__20261119T063311Z.json`
- **MODIS acquisition manifest:** `data/interim/manifests/acquire__modis_mod13q1__20261118T032452Z.json`

---

*This report was generated automatically by the TerraMind AI Phase 5 inspection pipeline.*
*All original satellite files remain unmodified in `data/raw/`. No reprojection, resampling, 
or masking was performed.*