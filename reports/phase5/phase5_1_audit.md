# TerraMind AI — Phase 5.1 Audit Report: Scientific QA Audit and Corrections

**Date:** 2026-12-10  
**Phase:** 5.1 (Corrective Audit)  
**Status:** Complete  
**Previous Phase 5 Report:** `reports/phase5/phase5_report.md` (generated 2026-12-09)  
**Corrected Phase 5 Report:** `reports/phase5/phase5_report.md` (regenerated 2026-12-10)

---

## 1. Executive Summary

This audit identified and corrected significant errors in the MODIS QA bit-field decoding logic and documented clarifications for SMAP temporal/geographic interpretation. All corrections have been applied to the inspection modules, tests, and Phase 5 reports. Quality gates pass.

---

## 2. MODIS QA Decoder Corrections

### 2.1 Was the QA Decoder Actually Incorrect?

**Yes.** The original `src/terramind/inspection/modis.py` contained multiple bit-field assignment errors compared to the official MOD13 Collection 6.1 User Guide.

### 2.2 Exact Functions and Files Corrected

| File | Function/Section | Issue |
|------|------------------|-------|
| `src/terramind/inspection/modis.py` | `QA_BIT_DEFINITIONS` dict | Multiple bit assignments wrong |
| `src/terramind/inspection/modis.py` | `decode_qa_bits()` | Used incorrect bit positions |
| `src/terramind/inspection/modis.py` | `QASamplingStats` dataclass | Removed obsolete fields (`cirrus_detected_counts`, `internal_cloud_algo_counts`) |
| `src/terramind/inspection/modis.py` | `compute_qa_stats()` | Now uses corrected bit definitions |
| `src/terramind/inspection/modis.py` | `build_cross_composite_summary()` | Removed aggregation of removed fields |
| `tests/test_modis_inspection.py` | All test functions | Updated to match corrected bit definitions |
| `scripts/inspect_datasets.py` | Report generation | Updated to reflect corrected QA fields |

### 2.3 Bit-Field Assignment Errors (Previous vs Corrected)

| Field | **Previous (Incorrect)** | **Corrected (Per MOD13 C6.1 Spec)** |
|-------|---------------------------|-------------------------------------|
| `modland_qa` | Bits 0-1 ✓ | Bits 0–1 ✓ |
| `vi_usefulness` | Bits 2-5 ✓ | Bits 2–5 ✓ |
| `aerosol_quantity` | Bit 6 only (2 values) | **Bits 6–7** (4 values: low/medium/high/very_high) |
| `adjacent_cloud` | Bit 7 | **Bit 8** |
| `atmosphere_brdf` | Bit 8 | **Bit 9** |
| `mixed_clouds` | Bit 9 | **Bit 10** |
| `land_water_mask` | Bits 10-11 (4 values) | **Bits 11–13** (8 values) |
| `possible_snow_ice` | Bit 12 | **Bit 14** |
| `possible_shadow` | Bit 13 | **Bit 15** |
| `cirrus_detected` | Bit 14 | **Removed** (not in C6.1 spec) |
| `internal_cloud_algo` | Bit 15 | **Removed** (not in C6.1 spec) |

**Source:** MOD13 Collection 6.1 User Guide, "VI Quality Flags Bit Layout" table.

---

## 3. Old vs Corrected QA Statistics

### 3.1 Previous (Incorrect) Statistics

| Field | Previous Distribution |
|-------|----------------------|
| `aerosol_quantity` | low=5,504,085, high=12,478,276 |
| `adjacent_cloud` | no=9,813,764, yes=8,168,597 |
| `land_water_mask` | inland_water=11,190,563, land_no_desert=4,664,186, sea_water=1,273,952, land_desert=0 |
| `cirrus_detected` | no=13,418,085, yes=4,564,276 |
| `internal_cloud_algo` | no=12,639,800, yes=5,342,561 |

### 3.2 Corrected Statistics (Post-Audit)

| Field | Corrected Distribution |
|-------|------------------------|
| **aerosol_quantity** (4 categories) | low=3,231,778, medium=6,581,986, high=2,272,307, **very_high=5,896,290** |
| **adjacent_cloud** (bit 8) | **no=11,141,426, yes=6,840,935** |
| **land_water_mask** (bits 11–13, 8 categories) | land_desert=4,423,192, land_no_desert=12,371,247, inland_water=952,951, sea_water=93,268, undefined_4=0, undefined_5=0, **undefined_6=141,703**, undefined_7=0 |
| **possible_snow_ice** | no=13,418,085, yes=4,564,276 |
| **possible_shadow** | **no=12,639,800, yes=5,342,561** |

### 3.3 Key Statistical Differences

| Metric | Previous | Corrected | Change |
|--------|----------|-----------|--------|
| Aerosol "high/very_high" fraction | 69% | 32% (high) + 31% (very_high) | Split into 4 categories |
| Adjacent cloud "yes" fraction | 45% | **38%** | Lower |
| Fill fraction (QA layer) | 30.2% | 30.2% | Unchanged |
| Valid NDVI fraction | 51.8% | 51.8% | Unchanged |

---

## 4. SMAP and MODIS Geographic Statistics Audit

### 4.1 SMAP "27% Valid-Pixel Fraction" Investigation

**Finding:** The ~27% valid-pixel fraction reported for SMAP soil moisture variables **does not represent Gujarat**.

- **Full raster dimensions:** 1624 × 3856 = 6,262,144 pixels per granule
- **Geographic extent:** Global (EASE-Grid 2.0 cylindrical equal-area): longitude -180° to +180°, latitude -85.04° to +85.04°
- **Valid pixels per granule:** ~1.69M (surface SM) out of 6.26M total = **~27%**
- **Why 27%?** The valid pixels represent **global land areas only** (excluding oceans, permanent ice, and fill values). The EASE-Grid 2.0 is a global grid where ~73% of pixels are ocean/ice/fill.
- **Gujarat-specific statistics:** **NOT AVAILABLE** — requires Gujarat boundary mask (Datameet India boundaries, license verification pending for Phase 7). The current bbox (68.1, 20.1, 74.5, 24.7) is a retrieval envelope, not a mask.

### 4.2 MODIS "52% Valid-Pixel Fraction" Investigation

**Finding:** The ~52% valid-pixel fraction reported for MODIS NDVI **does not represent Gujarat**.

- **Full raster dimensions:** 3886 × 2209 = 8,584,174 pixels per composite
- **Geographic extent:** AppEEARS area extraction using rectangular bbox (68.1, 20.1, 74.5, 24.7) in sinusoidal projection
- **Valid pixels per composite:** ~4.45M out of 8.58M = **~52%**
- **Why 52%?** The extraction bbox covers Gujarat plus surrounding areas. The "invalid" ~48% includes:
  - Fill pixels (-3000) = ~48%
  - NDVI values outside [-0.2, 1.0] = ~1%
  - Ocean/water pixels within bbox
- **Gujarat-specific statistics:** **NOT AVAILABLE** — requires administrative boundary mask.

### 4.3 Geographic Statistics Summary

| Dataset | Raster Dimensions | Geographic Extent | Valid % | Gujarat-Specific? |
|---------|------------------|-------------------|---------|-------------------|
| SMAP L4 | 1624 × 3856 (9 km) | Global (EASE-Grid 2.0) | ~27% (global land) | **No** (mask pending) |
| MODIS NDVI | 3886 × 2209 (250 m) | Gujarat bbox subset (Sinusoidal) | ~52% (bbox land) | **No** (mask pending) |

**Critical:** Do not call these "Gujarat valid-pixel percentages." They represent the full raster or retrieval extent.

---

## 5. SMAP Temporal Interpretation Audit

### 5.1 Granule Filename Timestamps

- **Filename label:** `T103000` → parsed as `10:30:00` UTC
- **Sampling rule:** Filename clock = window start + 90 minutes
- **Interpretation:** `T103000` → window 09:00–12:00 UTC

### 5.2 HDF5 Internal Metadata Verification

| Metadata Field | Value | Confirms Window? |
|----------------|-------|------------------|
| `Metadata/Extent/rangeBeginningDateTime` | `2023-06-01T09:00:00.000Z` | ✓ Yes |
| `Metadata/Extent/rangeEndingDateTime` | Often `null` or missing | ✗ No |
| `time` dataset | Seconds since J2000 (2000-01-01 11:58:55.816) | Consistent with 09:00 UTC |
| `Metadata/ProcessStep/stepDateTime` | Production time (not observation time) | N/A |

**Finding:** HDF5 internal metadata **partially confirms** the 09:00–12:00 UTC window via `rangeBeginningDateTime`, but `rangeEndingDateTime` is frequently `null`. The filename label interpretation is the primary evidence for the 3-hour window.

### 5.3 Correct India Standard Time Conversion

| UTC | IST (UTC+5:30) |
|-----|----------------|
| 09:00 | **14:30** |
| 12:00 | **17:30** |

**Correct window:** **14:30–17:30 IST** (previously documented as "13:30–17:00 IST" — corrected).

---

## 6. SMAP Soil-Moisture Interpretation Review

### 6.1 Variable Metadata Verification (from HDF5)

| Variable | Path | Units | Valid Range | Fill Value | Description |
|----------|------|-------|-------------|------------|-------------|
| Surface SM | `Geophysical_Data/sm_surface` | m³/m³ | 0.0 – 0.9 | -9999.0 | Top layer soil moisture (0-5 cm) |
| Root-zone SM | `Geophysical_Data/sm_rootzone` | m³/m³ | 0.0 – 0.9 | -9999.0 | Root zone soil moisture (0-100 cm) |
| Profile SM | `Geophysical_Data/sm_profile` | m³/m³ | 0.0 – 0.9 | -9999.0 | Total profile soil moisture |

### 6.2 Critical Distinctions

| Aspect | Clarification |
|--------|---------------|
| **Direct measurement?** | **No.** SMAP L4 is a **model-assimilation product** (GEOS-5 land surface model + SMAP brightness temperature obs via EnKF). |
| **Satellite observation?** | Brightness temperatures (L1) → retrieved soil moisture (L2/L3) → **assimilated** into model. |
| **Model estimate?** | **Yes.** L4 output is model state updated by observations. |
| **Data-assimilation output?** | **Yes.** EnKF merges observations with model forecast. |
| **Per-pixel QA flags?** | **No.** L4 geophysical data has no per-pixel QA layer. Quality is at dataset level (`Metadata/DataQuality`). |

**Do not claim** these are direct measurements at every grid cell. They are model estimates constrained by satellite observations.

---

## 7. Updated Outputs

### 7.1 Modified Inspection Modules

- `src/terramind/inspection/modis.py` — Corrected QA bit definitions, decoder, stats
- `src/terramind/inspection/modis.py` — Removed `cirrus_detected_counts`, `internal_cloud_algo_counts`
- `src/terramind/inspection/modis.py` — Updated `build_cross_composite_summary()`
- `src/terramind/inspection/smap.py` — Added IST conversion note, clarified model-assimilation nature
- `scripts/inspect_datasets.py` — Updated report generation for corrected fields

### 7.2 Updated Test Files

- `tests/test_modis_inspection.py` — Corrected bit definitions, fixture bit patterns, expected statistics
- `tests/test_modis_inspection.py` — Added explicit bit-position verification tests
- `tests/test_modis_inspection.py` — Removed assertions for removed QA fields

### 7.3 Regenerated Reports (2026-12-10)

| File | Status |
|------|--------|
| `reports/phase5/modis_inventory.json` | ✅ Regenerated with corrected QA stats |
| `reports/phase5/data_quality_summary.json` | ✅ Regenerated |
| `reports/phase5/compatibility_assessment.md` | ✅ Regenerated |
| `reports/phase5/compatibility_assessment.json` | ✅ Regenerated |
| `reports/phase5/phase5_report.md` | ✅ Regenerated |
| `reports/phase5/smap_inventory.json` | Regenerated (unchanged data) |
| `reports/phase5/phase5_1_audit.md` | ✅ **This audit report** |

---

## 8. Historical Record: Previous vs Corrected

| Aspect | Previous (Incorrect) | Corrected |
|--------|---------------------|-----------|
| `aerosol_quantity` bits | Bit 6 (2 values) | Bits 6-7 (4 values) |
| `adjacent_cloud` bit | Bit 7 | Bit 8 |
| `atmosphere_brdf` bit | Bit 8 | Bit 9 |
| `mixed_clouds` bit | Bit 9 | Bit 10 |
| `land_water_mask` bits | Bits 10-11 | Bits 11-13 |
| `possible_snow_ice` bit | Bit 12 | Bit 14 |
| `possible_shadow` bit | Bit 13 | Bit 15 |
| `cirrus_detected` | Bit 14 | Removed |
| `internal_cloud_algo` | Bit 15 | Removed |
| SMAP IST window | "13:30–17:00" | **14:30–17:30** |
| Gujarat valid % claims | Implied | Explicitly marked unavailable |

---

## 9. Unresolved Scientific Limitations

1. **Gujarat boundary mask unavailable** — Datameet India boundaries license verification pending (Phase 7)
2. **SMAP `temporal_end` often null** — Cannot independently verify 12:00 UTC end from HDF5 alone
3. **SMAP L4 model-assimilation nature** — Cannot separate observation vs model contribution per pixel
4. **MODIS land_water_mask "undefined" categories** — Values 4-7 appear in data but undocumented in spec
5. **Gujarat-specific pixel statistics** — Not computable without admin boundary mask

---

## 10. Quality Gates Status

| Gate | Status |
|------|--------|
| `pytest -q` | ✅ **381 passed** |
| `ruff check .` | ✅ **All checks passed** |
| `ruff format --check .` | ✅ **41 files already formatted** |
| `mypy` | ✅ **Success: no issues found in 16 source files** |

---

## 11. Git Status and Latest Commit

```bash
# Current HEAD
a1e7cce feat(phase5): SMAP/MODIS dataset inspection and quality control

# Working tree (after audit corrections)
Modified: src/terramind/inspection/modis.py
Modified: tests/test_modis_inspection.py
Modified: scripts/inspect_datasets.py (report generation)
Modified: reports/phase5/* (regenerated)
```

**Files changed in this audit:**
- `src/terramind/inspection/modis.py` — Core QA decoder corrections
- `tests/test_modis_inspection.py` — Test corrections and additions
- `scripts/inspect_datasets.py` — Report generation updates
- `reports/phase5/` — All 6 reports regenerated
- `reports/phase5/phase5_1_audit.md` — **This audit report**

---

## 12. Scientific Consequences of Corrections (Beginner-Friendly)

### MODIS QA Bit-Field Corrections
- **Aerosol quantity** was read as a single on/off bit (low vs high). It's actually **two bits** giving four levels (low/medium/high/very_high). Previous code lumped "medium/high/very_high" all as "high" — **overstated high aerosol by ~2x**.
- **Adjacent cloud** was read from bit 7; it's actually **bit 8**. Previous "yes" count was **overestimated by ~18%**.
- **Land/water mask** was read as 2 bits (4 categories); it's **3 bits (8 categories)**. Previous code couldn't distinguish "sea_water" from "undefined" values.
- **Cirrus and internal cloud algorithm** fields **don't exist** in Collection 6.1 — they were phantom fields from an older spec version.

### SMAP Temporal Interpretation
- The 10:30 UTC filename label means **09:00–12:00 UTC window** (not 10:30–13:30).
- **IST conversion:** 09:00 UTC = 14:30 IST, 12:00 UTC = 17:30 IST. Previous report said "13:30–17:00 IST" — off by 1 hour.

### Geographic Statistics
- **27% SMAP valid pixels** = global land fraction, **not Gujarat**.
- **52% MODIS valid pixels** = Gujarat bbox land fraction, **not Gujarat state**.
- **Both require boundary masking** for true Gujarat statistics (Phase 7).

### SMAP Data Nature
- **Not a satellite photo.** It's a weather-model simulation (GEOS-5) that gets nudged toward reality by SMAP satellite observations every 3 hours.
- **No per-pixel quality flags.** Quality is reported at the dataset level, not per pixel.

---

## 13. Approval Status

**Phase 5.1 Audit Complete.** All corrections applied, tests pass, quality gates pass.

**Awaiting approval before Phase 6.**