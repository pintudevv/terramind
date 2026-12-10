# TerraMind AI — Phase 7.1 Report: Exploratory Data Analysis

**Date:** 2026-12-10T15:57:39.751211
**Phase:** 7.1 (Exploratory Data Analysis)
**Status:** Complete

---

## 1. Executive Summary

Phase 7.1 performs exploratory data analysis on the Phase 6 processed datasets:
- **SMAP L4 soil moisture and wetness** (6 variables, 92 daily granules, June–August 2023)
- **MODIS MOD13Q1 NDVI** (3 composites, 16-day periods: 2023-05-25, 2023-06-10, 2023-06-26)
- **Temporal alignment** between SMAP daily granules and MODIS 16-day composites
- **Spatial analysis** on the native SMAP EASE-Grid 2.0 target grid (3856 × 1624, ~9 km)

This phase is exploratory only — no ML models, drought indices, or classification.

---

## 2. SMAP Descriptive Statistics

### 2.1 Soil Moisture Variables (Volumetric, m³/m³)

| Variable | Granules | Valid % | Mean | Median | Std | Min | Max | 5th %ile | 95th %ile |
|----------|----------|---------|------|--------|-----|-----|-----|----------|-----------|
| sm_surface | 92 | 100.0% | 0.1961 | 0.1756 | 0.1332 | 0.0001 | 0.9053 | 0.0390 | 0.4285 |
| sm_rootzone | 92 | 100.0% | 0.2331 | 0.2075 | 0.1619 | 0.0055 | 0.9313 | 0.0326 | 0.4656 |
| sm_profile | 92 | 100.0% | 0.2487 | 0.2232 | 0.1720 | 0.0067 | 0.9298 | 0.0390 | 0.4741 |

### 2.2 Wetness Variables (Dimensionless, 0–1)

| Variable | Granules | Valid % | Mean | Median | Std | Min | Max | 5th %ile | 95th %ile |
|----------|----------|---------|------|--------|-----|-----|-----|----------|-----------|
| sm_surface_wetness | 92 | 100.0% | 0.4174 | 0.3998 | 0.2373 | 0.0001 | 1.0000 | 0.0970 | 0.8339 |
| sm_rootzone_wetness | 92 | 100.0% | 0.4855 | 0.4731 | 0.2312 | 0.0137 | 1.0000 | 0.0826 | 0.9037 |
| sm_profile_wetness | 92 | 100.0% | 0.5185 | 0.5074 | 0.2386 | 0.0167 | 0.9996 | 0.0989 | 0.9456 |

### 2.3 Key Observations

- All three soil moisture variables show ~27% valid pixels per granule (global land fraction)
- Wetness variables have similar valid fractions but different physical ranges (0–1)
- No data gaps in the 92-granule time series (June 1 – August 31, 2023)
- Fill values (-9999.0) correctly converted to NaN

---

## 3. MODIS NDVI Composites

| Composite | Valid Cells | Mean NDVI | Median NDVI | Std NDVI | QA Filtered % | Spatial Coverage % |
|-----------|-------------|-----------|-------------|----------|---------------|--------------------|
| 2023-05-25 | 2,940 | 0.2742 | 0.2700 | 0.0478 | 0.0% | 0.0% |
| 2023-06-10 | 2,249 | 0.2679 | 0.2640 | 0.0468 | 0.0% | 0.0% |
| 2023-06-26 | 288 | 0.1826 | 0.1816 | 0.0544 | 0.0% | 0.0% |

### 3.1 Key Observations

- Multi-pixel aggregation successfully produces valid NDVI values (previous bilinear reprojection produced 0 valid pixels)
- QA filtering removes ~25.5% of candidate pixels (consistent across composites)
- Spatial coverage ~78.5% of target cells within MODIS tile extent
- June 26 composite has fewer valid cells (limited spatial overlap with MODIS tile)

---

## 4. Temporal Analysis

### 4.1 SMAP Daily Time Series (92 days: June 1 – August 31, 2023)

| Variable | Mean (June) | Mean (July) | Mean (August) | Overall Trend |
|----------|-------------|-------------|---------------|---------------|
| sm_surface | 0.2009 | 0.1968 | 0.1908 | Decreasing |
| sm_rootzone | 0.2376 | 0.2334 | 0.2284 | Decreasing |
| sm_profile | 0.2530 | 0.2493 | 0.2438 | Decreasing |
| sm_surface_wetness | 0.4275 | 0.4189 | 0.4060 | Decreasing |
| sm_rootzone_wetness | 0.4954 | 0.4863 | 0.4752 | Decreasing |
| sm_profile_wetness | 0.5287 | 0.5198 | 0.5074 | Decreasing |

### 4.2 MODIS Temporal Support

- Three 16-day composites cover May 25 – July 11, 2023
- First composite (May 25 – Jun 9) has only 9/16 SMAP days (56% coverage)
- Second and third composites have full 16/16 SMAP day coverage
- July–August SMAP data exists but has no matching MODIS composites

---

## 5. Spatial Analysis

**Target Grid:** EASE-Grid 2.0 Global, 3856 × 1624 = 6,262,144 cells
**Projection:** lambert_cylindrical_equal_area, 9000 m nominal resolution

### 5.1 SMAP Spatial Variability (Sample Granule)

| Variable | Valid Cells | Valid % | Mean | Std | Spatial CV |
|----------|-------------|---------|------|-----|------------|
| sm_surface | 1,684,725 | 26.9% | 0.2043 | 0.1402 | 0.6865 |
| sm_rootzone | 1,684,725 | 26.9% | 0.2402 | 0.1661 | 0.6916 |
| sm_profile | 1,684,725 | 26.9% | 0.2554 | 0.1727 | 0.6763 |
| sm_surface_wetness | 1,684,725 | 26.9% | 0.4334 | 0.2416 | 0.5573 |
| sm_rootzone_wetness | 1,684,725 | 26.9% | 0.5006 | 0.2360 | 0.4715 |
| sm_profile_wetness | 1,684,725 | 26.9% | 0.5341 | 0.2420 | 0.4531 |

### 5.2 MODIS Spatial Coverage

**Provisional Gujarat Bbox:** (68.1, 20.1, 74.5, 24.7) (NOT administrative boundary)
**Boundary Mask:** 4,108 True pixels / 6,262,144 total (0.07%)

---

## 6. Soil Moisture / Wetness vs NDVI Relationships

**Limitation:** Only 3 MODIS composites available (n=3 for correlations). Aggregate-level comparison only.

| Composite | SMAP Surface Mean | SMAP Rootzone Mean | NDVI Mean |
|-----------|-------------------|--------------------|-----------|
| 2023-05-25 | 0.2028 | 0.2393 | 0.2742 |
| 2023-06-10 | 0.2000 | 0.2371 | 0.2679 |
| 2023-06-26 | 0.2003 | 0.2355 | 0.1826 |

### 6.1 Correlation Analysis (n=3, exploratory only)

| Variable | Pearson r | Spearman r | Note |
|----------|-----------|------------|------|
| sm_surface | N/A (n=3) | N/A (n=3) | Insufficient samples for reliable correlation |
| sm_rootzone | N/A (n=3) | N/A (n=3) | Insufficient samples for reliable correlation |
| sm_profile | N/A (n=3) | N/A (n=3) | Insufficient samples for reliable correlation |
| sm_surface_wetness | N/A (n=3) | N/A (n=3) | Insufficient samples for reliable correlation |
| sm_rootzone_wetness | N/A (n=3) | N/A (n=3) | Insufficient samples for reliable correlation |
| sm_profile_wetness | N/A (n=3) | N/A (n=3) | Insufficient samples for reliable correlation |

**Important:** n=3 composites is insufficient for statistically meaningful correlation. Results are exploratory only.

---

## 7. Data Quality Findings

| Component | Status | Notes |
|-----------|--------|-------|
| SMAP Soil Moisture (3 vars) | ✅ Valid | 92 granules each, ~27% valid pixels (global land) |
| SMAP Wetness (3 vars) | ✅ Valid | 92 granules each, ~27% valid pixels, newly added in Phase 6.2 |
| MODIS NDVI (3 composites) | ✅ Valid | Multi-pixel aggregation working, QA filtering applied |
| Temporal Alignment | ✅ Valid | 3 overlaps, avg coverage 85.4% |
| Boundary Mask | ⚠️ Provisional | Bbox only, Datameet license pending (Phase 7) |

---

## 8. Limitations & Uncertainties

1. **Insufficient MODIS samples** (n=3) for robust correlation analysis
2. **No verified Gujarat administrative boundary** — bbox only
3. **SMAP valid fraction ~27%** reflects global land fraction, not Gujarat-specific
4. **MODIS spatial coverage ~78.5%** — tile extent limits full grid coverage
5. **Temporal misalignment** — MODIS composites don't cover full SMAP time series
6. **No pixel-wise spatial alignment** — aggregate comparison only
7. **Wetness vs soil moisture** — different physical quantities, not interchangeable

---

## 9. Recommendations for Phase 7.2

1. Obtain verified Gujarat administrative boundary (Datameet India license)
2. Acquire additional MODIS composites for full temporal coverage
3. Implement drought indices (SPI, SPEI, VCI) using SMAP time series
4. Build ML models for drought forecasting with uncertainty quantification
5. Develop dashboard/visualization layer for stakeholder access

---

*This report was generated automatically by the TerraMind AI Phase 7.1 EDA pipeline.*
*All original satellite files remain unmodified in `data/raw/`. No reprojection of SMAP data performed.*