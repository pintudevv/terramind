# Cross-Dataset Compatibility Assessment: MODIS NDVI vs SMAP L4

**Generated:** 2026-12-10T09:33:54.782496
**Overall Assessment:** PARTIALLY_COMPATIBLE

## Executive Summary

SMAP L4 (9 km, 3-hourly, model-assimilation soil moisture) and MODIS MOD13Q1 v061 (250 m, 16-day composite NDVI) are **partially compatible** for joint drought analysis. Key challenges: different projections, different spatial resolutions, different temporal sampling, and fundamentally different physical quantities. However, both cover Gujarat during the 2023 monsoon season and measure complementary aspects of the soil-vegetation-atmosphere system.

## Spatial Compatibility

- **SMAP grid:** lambert_cylindrical_equal_area (9000 m)
- **MODIS grid:** Sinusoidal (MODLAND) (231.7 m)
- **Resolution ratio:** 39:1 (SMAP:MODIS)
- **CRS match:** False
- **Geographic overlap:** True
- **Gujarat coverage (SMAP):** full (global product)
- **Gujarat coverage (MODIS):** subset (AppEEARS area extraction)

### Notes
- SMAP uses EASE-Grid 2.0 cylindrical equal-area (9 km); MODIS uses sinusoidal (250 m)
- Resolution ratio ~39:1 (SMAP:MODIS)
- Different projections - reprojection required for pixel-level alignment
- SMAP granules are global; MODIS files are Gujarat subset
- Gujarat boundary masking needed for both datasets (current bbox is rectangular)

## Temporal Compatibility

- **SMAP interval:** 3 hours (daily sample at 09:00-12:00 UTC)
- **MODIS interval:** 16 days (16-day composite)
- **SMAP dates:** 92 days (2023-06-01 to 2023-08-31)
- **MODIS dates:** 3 composites (2023-05-25 to 2023-06-26)
- **Common date range:** 2023-06-01 to 2023-06-26

### Alignment Strategy for Phase 6
- Recommended: smap_daily_to_modis_composite

### Notes
- SMAP: 3-hourly granules, daily sample at 09:00-12:00 UTC (one per day)
- MODIS: 16-day composite (NDVI average over period)
- Observation times DO NOT match: SMAP is instantaneous 3-hour window; MODIS is 16-day average
- Temporal alignment strategies for Phase 6:
-   1. Aggregate daily SMAP to 16-day composite matching MODIS dates
-   2. Use MODIS composite date as center, find nearest SMAP days
-   3. Interpolate SMAP daily to MODIS composite dates
-   4. Use all SMAP days within MODIS composite period and average

## Semantic Compatibility

### SMAP Variables (drought-relevant)
- **Geophysical_Data/sm_profile**: Total profile soil moisture (0 cm to model bedrock depth)
- **Geophysical_Data/sm_profile_pctl**: Total profile soil moisture (0 cm to model bedrock depth; percentile units)
- **Geophysical_Data/sm_profile_wetness**: Total profile soil wetness (0 cm to model bedrock depth; wetness units). Soil wetness units (dimensionless) vary between 0 and 1, indicating relative saturation between completely dry conditions and completely saturated conditions, respectively.  See also Appendix E in the PSD.
- **Geophysical_Data/sm_rootzone**: Root zone soil moisture (0-100 cm)
- **Geophysical_Data/sm_rootzone_pctl**: Root zone soil moisture (0-100 cm; percentile units)
- **Geophysical_Data/sm_rootzone_wetness**: Root zone soil wetness (0-100 cm; wetness units). Soil wetness units (dimensionless) vary between 0 and 1, indicating relative saturation between completely dry conditions and completely saturated conditions, respectively.  See also Appendix E in the PSD.
- **Geophysical_Data/sm_surface**: Top layer soil moisture (0-5 cm)
- **Geophysical_Data/sm_surface_wetness**: Top layer soil wetness (0-5 cm; wetness units). Soil wetness units (dimensionless) vary between 0 and 1, indicating relative saturation between completely dry conditions and completely saturated conditions, respectively.  See also Appendix E in the PSD.
- **Geophysical_Data/soil_temp_layer1**: Soil temperature in layer 1 of soil heat diffusion model
- **Geophysical_Data/soil_temp_layer2**: Soil temperature in layer 2 of soil heat diffusion model
- ... and 5 more

### MODIS Variables
- **NDVI**: NDVI (scaled by 0.0001)
- **VI_Quality**: Quality assurance bit flags

### Drought-Relevant Variable Pairs
- **SMAP sm_surface (0-5 cm soil moisture, m3/m3)** ↔ **MODIS NDVI (vegetation greenness, unitless -1 to 1)**: SMAP measures water availability; MODIS measures vegetation response. Lag expected.
- **SMAP sm_rootzone (0-100 cm soil moisture, m3/m3)** ↔ **MODIS NDVI**: Root-zone moisture drives vegetation health over weeks to months.
- **SMAP sm_profile (0 to bedrock soil moisture, m3/m3)** ↔ **MODIS NDVI**: Total column moisture for deep-rooted vegetation.
- **SMAP sm_surface_wetness (relative saturation 0-1)** ↔ **MODIS NDVI**: Normalized soil wetness for cross-location comparison.

### Notes
- SMAP L4 is a model-assimilation product (not direct retrieval)
- MODIS NDVI is a 16-day composite of atmospherically corrected surface reflectance
- Different physical quantities: soil moisture (m3/m3) vs vegetation index (unitless)
- SMAP has ancillary variables (LAI, precip, ET, soil temp) useful for context

## Quality & Missing Data Compatibility

- **SMAP fill fraction:** 73.1%
- **MODIS fill fraction:** 48.2%
- **SMAP valid fraction (soil moisture):** 26.9%
- **MODIS valid fraction (NDVI):** 51.8%
- **SMAP per-pixel QA:** False
- **MODIS per-pixel QA:** True
- **QA compatibility:** different_schemes

### Notes
- SMAP L4: no per-pixel QA flags in geophysical data; has dataset-level DataQuality metadata
- MODIS: per-pixel 16-bit QA layer with detailed bit flags (usefulness, clouds, aerosols, etc.)
- QA schemes are fundamentally different; cannot be directly compared

## Recommendations for Phase 6
1. Phase 6 must reproject both datasets to a common CRS (recommend EPSG:4326 for Gujarat)
2. Phase 6 must resample to common resolution (recommend 250 m to match MODIS, or 9 km to match SMAP)
3. Phase 6 must implement temporal alignment: aggregate daily SMAP to 16-day MODIS composite periods
4. Phase 6 must apply Gujarat boundary mask (not just bbox) to both datasets
5. Phase 6 should use MODIS VI_Quality flags to mask low-quality NDVI pixels
6. Phase 6 should document SMAP's model-assimilation nature vs MODIS's retrieval nature
7. Consider using SMAP ancillary variables (precip, ET, LAI) as additional predictors
8. Validate SMAP soil moisture against in-situ data if available for Gujarat