# Proposal: one SMAP L4 observation per day, Gujarat, 2023-06-01 → 2023-08-31

**Status: proposal only. No SMAP granule has been downloaded.**
No SMAP bytes exist anywhere under `data/`. Every number below comes from a
read-only CMR metadata query plus one authenticated `HTTP HEAD`; the evidence
file is `data/interim/manifests/smap_cadence_probe__20261118.json`.

---

## 1. Why this product

`SPL4SMGP` (SMAP Level-4 Soil Moisture, version 008) is the gap-free,
model-plus-assimilation companion to SMAP's direct soil-moisture retrievals.

- **Provider:** NSIDC DAAC, cloud collection `C3480440870-NSIDC_CPRD`.
- **Cadence:** 3-hourly, 8 granules per UTC day.
- **Coverage:** global, so Gujarat's bounding box
  `(68.1, 20.1, 74.5, 24.7)` is fully inside **every** granule.
- **Grid:** 9 km EASE-Grid 2.0 — coarser than MODIS 250 m by a factor of ~36 in
  linear terms.
- **Content:** surface and root-zone soil moisture plus the surface
  meteorology that drives it (temperature, humidity, wind, radiation,
  vegetation fraction). Exact SDS names will be read from the first local file
  on open; they are not asserted here because no file has been inspected.

**Role in TerraMind:** root-zone soil moisture is the *hydrologic stress*
variable that NDVI alone cannot distinguish from a dozen other causes of a
greenness drop. It is a covariate, not a label. It is also **not an independent
sensor**: L4_SM is a land-surface model constrained by SMAP brightness
temperatures, so it carries MERRA-2 lineage in its meteorology — the same
caveat already documented for the POWER reanalysis fields.

---

## 2. Measured cadence (query, not assumption)

Query: `short_name=SPL4SMGP`, `version=008`, bbox `68.1,20.1,74.5,24.7`,
`temporal=2023-06-01T00:00:00Z,2023-08-31T23:59:59Z`.

| Measurement | Value |
| --- | --- |
| CMR hits | **737** |
| Granules actually retrieved | **737** (complete, no paging truncation) |
| UTC days touched | 93 |
| Granules per day (keyed by window start) | **exactly 8**, except one day with 1 |
| Size range | 141.525 – 146.604 MB |
| Mean size | 144.012 MB (151,007,499 B) |
| Total, all 737 granules | 111,292,526,981 B = **103.649 GiB** |

The 93rd day is `2023-05-31`, which contributes a single granule whose window
is `21:00–00:00 UTC` and therefore overlaps `2023-06-01T00:00Z`. It is a
boundary artefact of the query window, not a missing or extra day.

A query for a single calendar day returns **9** granules for the same reason:
the previous evening's `21:00–00:00` window overlaps the day's first instant.
Grouping by *window start* gives the true cadence of 8.

### 2023-06-15, the full day, as a worked example

| Window (UTC) | Filename label | Size (MB) |
| --- | --- | --- |
| 00:00 – 03:00 | `013000` | 143.189 |
| 03:00 – 06:00 | `043000` | 144.948 |
| 06:00 – 09:00 | `073000` | 143.782 |
| **09:00 – 12:00** | **`103000`** | **146.039** |
| 12:00 – 15:00 | `133000` | 144.775 |
| 15:00 – 18:00 | `163000` | 143.962 |
| 18:00 – 21:00 | `193000` | 142.265 |
| 21:00 – 24:00 | `223000` | 144.200 |

**The label clock is window start + 90 minutes**, i.e. the centre of the
3-hour window. This is the rule that makes "one observation per day" mechanical
and auditable rather than a judgement call.

---

## 3. The sampling rule

> For each UTC day in the period, keep the single granule whose filename label
> is `T103000` — the granule whose averaging window is `09:00–12:00 UTC`.

Why this is safe and reproducible:

1. It is a **filename rule**, so it needs no internal file inspection and no
   ordering heuristics.
2. It yields **exactly 92 granules**, one for each day from 2023-06-01 to
   2023-08-31 inclusive (30 + 31 + 31 days). Verified: 92 days carry a
   `103000Z` label.
3. The `2023-05-31` granule is the only day without one, which confirms the
   rule ignores the boundary artefact automatically.

Label census across the period (a flat histogram is the proof that no day is
missing a window):

```
013000Z 92   043000Z 92   073000Z 92   103000Z 92
133000Z 92   163000Z 92   193000Z 92   223000Z 93
```

### Volume

| | Granules | Bytes | GiB |
| --- | --- | --- | --- |
| Every granule in the window | 737 | 111,292,526,981 | 103.649 |
| **One per day (`103000`)** | **92** | **14,027,180,252** | **13.064** |
| Saving | 645 fewer | 97,265,346,729 | **90.585** |

Mean per selected granule: **152,469,351 B = 145.4 MiB**. A live authenticated
`HEAD` on `SMAP_L4_SM_gph_20230615T103000_Vv8010_001.h5` returned
`200 OK`, `Content-Length: 153,036,220` (145.95 MiB), served from
`d3h5e2j7riftk6.cloudfront.net` after redirect — so the estimate is based on a
real object, not only on catalogue metadata. Nothing was downloaded.

Practical consequences: 13.06 GiB is a ~87% reduction in bytes and an ~8×
reduction in requests. Expect roughly 45 minutes on a 5 MB/s link, or about
4 hours on a 1 MB/s link. Allocate ~15 GiB free plus headroom for `.part`
temporary files during streaming verification.

---

## 4. File naming, and one trap

```
SMAP_L4_SM_gph_YYYYMMDDT103000_Vv80NN_001.h5
```

Real examples from the query:

- first: `SMAP_L4_SM_gph_20230601T103000_Vv8010_001.h5`
- last:  `SMAP_L4_SM_gph_20230831T103000_Vv8012_001.h5_u9loH5HD`

Two details that will break a naive downloader:

1. **The processing version changes mid-period**: `Vv8010` early,
   `Vv8012` later. Per-file provenance must record the version actually
   downloaded; it cannot be assumed constant across 2023.
2. **Some names carry a trailing suffix** (`_u9loH5HD`) after `.h5`. A download
   loop must therefore key on `YYYYMMDD` + `103000`, never on an exact
   filename string, and must not assume the local name equals the remote name.

URL shape (one granule, one file):

```
https://data.nsidc.earthdatacloud.nasa.gov/nsidc-cumulus-prod-protected/
SMAP/SPL4SMGP/008/2023/06/15/SMAP_L4_SM_gph_20230615T103000_Vv8010_001.h5
```

Host is the **cloud** DAAC (`NSIDC_CPRD`). The legacy
`n5eil01u.ecs.nsidc.org` host must not be used.

---

## 5. Scientific interpretation warning

`10:30` here is **10:30 UTC**, and UTC is not solar time over Gujarat
(longitude 68.1–74.5 E, i.e. UTC + 4.5 to +5.0 h).

- The `103000` window `09:00–12:00 UTC` is **~13:30–17:00 local solar time** —
  afternoon.
- Terra MODIS's ~10:30 overpass is **10:30 local solar time**, which is roughly
  **05:30–06:00 UTC** over Gujarat — inside the `043000` window
  (`03:00–06:00 UTC`), not the `103000` one.

This does not invalidate the choice, for three reasons: L4_SM values are
**3-hour averages of a model state**, not an instantaneous overpass snapshot;
root-zone soil moisture evolves over days, so a few hours of offset is small
against a multi-day drought signal; and NDVI is a 16-day composite with no
diurnal meaning at all.

But the choice should be **explicit rather than accidental**. Recommended:
keep `103000` for continuity with the approved specification and record the
offset in the manifest. If the intent was specifically to bracket the Terra
late-morning overpass, the correct label is `043000`. This is a one-line change
and should be decided before any download begins.

---

## 6. Limitations to carry into the report

- **Model output, not a retrieval.** L4_SM is a land-surface model driven by
  assimilated SMAP brightness temperatures. It is smooth and gap-free precisely
  because gaps are filled by the model; it cannot be used to claim "SMAP
  observed X".
- **Scale mismatch.** 9 km grid vs MODIS 250 m pixels — a 36:1 linear ratio.
  Any later join is an area-weighted aggregation of NDVI to the coarse cell,
  never the reverse.
- **Depth mismatch.** SMAP senses the top ~5 cm; L4 root-zone is a model
  construct, deeper and slower.
- **3-hourly averaging** removes diurnal extremes by construction.
- **Version drift** within the period (`Vv8010` → `Vv8012`).
- **CMR inventory is not constant.** The 2026-11-17 discovery run recorded
  **741** hits for this identical query; the 2026-11-18 probe recorded **737**.
  The 737 figure is internally exact (92 days × 8 + 1 boundary granule = 737),
  which suggests the earlier 741 included four granules since withdrawn from
  the active inventory. The live count must be re-read at download time and
  written into the manifest rather than carried over from this document.
- **Disk and time cost are real** even at one granule per day: ~13 GiB and
  hours of wall clock on a slow link.

---

## 7. What is *not* proposed here

- No download of any SMAP granule.
- No spatial subsetting of the 9 km grid to Gujarat (each granule is global;
  subsetting is a volume optimisation for a later phase, and it changes nothing
  about coverage).
- No temporal aggregation, no resampling, no NDVI–soil-moisture join, no ML.
- No change to the already-acquired and verified MODIS pilot.

---

## 8. Decision requested

Approve one of:

1. **`103000` (09:00–12:00 UTC), 92 granules, ~13.06 GiB** — as specified;
   document the local-solar offset.
2. **`043000` (03:00–06:00 UTC), 92 granules, ~13.06 GiB** — brackets the
   Terra ~10:30 local-solar overpass.

Either way the download is 92 files, ~146 MB each, named
`SMAP_L4_SM_gph_YYYYMMDDT103000_*.h5`, sourced from `NSIDC_CPRD`, with the live
CMR count and per-file processing version written to a manifest before the
first byte is fetched.
