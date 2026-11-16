# TerraMind AI

Multi-source Earth intelligence platform for detecting and forecasting **agricultural drought
stress**, explaining the drivers behind each prediction, and quantifying forecast uncertainty.

Status: **Milestone 01 - Phase 0 (repository and environment foundation)**. No data has been
acquired and no models exist yet.

---

## 1. Motivation

Agricultural drought is not simply "not enough rain". It is a coupled soil-moisture, vegetation
and evaporative-demand phenomenon that develops over weeks and is visible in different sensors at
different times. Single-source indices (rainfall alone, or NDVI alone) misclassify events: a dry
spell with healthy vegetation looks harmless, and a green crop under heat stress looks fine in
NDVI until yield is already lost.

Satellite constellations are **heterogeneous by design** - different agencies, different orbits,
different grids, different latency. The scientific question is therefore not "can we get data" but
"can these particular observations be combined in a defensible way".

## 2. Research question

> Can GPM IMERG precipitation, SMAP L4 soil moisture, MODIS MOD13Q1 vegetation indices and NASA
> POWER meteorology be acquired and harmonised over Gujarat at a common analysis scale, such that
> a fused drought-stress signal is distinguishable from sensor artefacts and seasonal baseline?

Milestone 01 answers the **feasibility** half of that question. It does not attempt to answer the
modelling half.

Research priorities, in order:

1. **Multimodal data fusion** - how to combine sources on incompatible grids without fabricating
   information.
2. **Explainable AI** - attributing predictions to physical drivers.
3. **Uncertainty-aware forecasting** - communicating reliability, not just point estimates.

## 3. Data sources

All identifiers verified against NASA's Common Metadata Repository (CMR) on 2026-11-16.

| # | Dataset | Short name | Concept ID | Native resolution | Grid | Auth |
|---|---------|-----------|------------|-------------------|------|------|
| 1 | GPM IMERG Final Precipitation L3 | `GPM_3IMERGDF` | `C2723754864-GES_DISC` | 0.1° daily | WGS84 geographic | Yes |
| 2 | SMAP L4 Soil Moisture v008 | `SPL4SMGP` | `C3480440870-NSIDC_CPRD` | 9 km, 3-hourly | EASE-Grid 2.0 equal-area | Yes |
| 3 | MODIS MOD13Q1 Vegetation Indices v061 | `MOD13Q1` | `C1748066515-LPCLOUD` | 250 m, 16-day | MODIS sinusoidal | Yes |
| 4 | NASA POWER meteorology | - | REST API | point / native grid | n/a | **No** |

Important qualifications:

- **POWER is not raw satellite data.** It is model/reanalysis output (MERRA-2 lineage) with
  parameter-dependent corrections. It is used as meteorological context, not as an independent
  observation.
- **SMAP L4 is a model-assimilation product.** It is not a direct retrieval, and each granule
  covers the whole globe, so it cannot be downloaded "for Gujarat only".
- **MOD13Q1 ships as HDF4**, which the pip-coordinated GDAL wheels cannot read. This project
  acquires it through **NASA AppEEARS** area samples (GeoTIFF + QA layers) instead.
- Full per-dataset detail, units, scale factors and caveats: [`configs/data.yaml`](configs/data.yaml).

## 4. Architecture

```
terramind/
├── configs/            # Declarative configuration, no logic
│   ├── data.yaml       # Dataset catalogue, grids, identifiers, sources
│   └── experiment.yaml # Scope, safety limits, logging, paths
├── data/
│   ├── raw/            # Untouched, as-downloaded granules
│   ├── interim/        # Intermediate + manifests
│   ├── processed/      # Analysis-ready products
│   └── external/       # Third-party boundaries / reference layers
├── docs/               # Data catalogue, methodology, limitations
├── logs/               # Runtime logs (git-ignored)
├── notebooks/          # Inspection and quality notebooks
├── scripts/            # Thin, runnable entry points over src/
├── src/terramind/      # Library code (the actual product)
├── tests/              # pytest suite
├── .env.example        # Credential template (never the real .env)
├── .gitignore
└── pyproject.toml
```

Stage separation is enforced deliberately. Data acquisition, validation, geospatial preprocessing,
feature engineering and modelling live in separate modules and are never merged into one script,
because each stage has a different failure mode and a different reproducibility requirement.

## 5. Installation

Requires Windows (developed on Windows 10/11 + PowerShell 5.1), `git`, and
[`uv`](https://docs.astral.sh/uv/).

```powershell
git clone https://github.com/pintudevv/terramind.git
cd terramind

# Isolated Python 3.12 environment (uv-managed CPython, not Anaconda base)
uv venv --python 3.12 --managed-python .venv

# Install the package + development tools
uv sync --group dev
```

Verify:

```powershell
.\.venv\Scripts\python.exe --version   # Python 3.12.x
.\.venv\Scripts\python.exe -m pytest   # tests pass
```

## 6. Configuration and credentials

Nothing is hardcoded. Dataset identifiers, temporal scope and safety limits live in `configs/`.

NASA Earthdata credentials belong in a local `.env` file, created from the template:

```powershell
Copy-Item .env.example .env
```

`.env` is git-ignored. Credentials are never committed, never logged, and never pasted into
issues or chat. `earthaccess` may alternatively store credentials in `~/.netrc`; that file is
also git-ignored.

Acquisition is bounded by `configs/experiment.yaml` - `max_granules_per_dataset` and
`max_total_download_gb` must be raised explicitly before anything large can be fetched.

## 7. Reproducibility

- Python version pinned via `pyproject.toml` (`>=3.12,<3.13`) and resolved by `uv`.
- Dependencies declared in `pyproject.toml`; the resolved lockfile is committed.
- Dataset versions recorded in `configs/data.yaml` and, for every acquired file, in a manifest.
- Raw files are stored unmodified; all transformations happen downstream and are re-runnable.
- Configuration tests assert that CMR identifiers have not silently drifted.

## 8. Implementation status

| Phase | Scope | State |
|-------|-------|-------|
| 0 | Repository + isolated environment + config + tests | **Complete** |
| 1 | NASA Earthdata authentication | Not started |
| 2 | Acquisition framework + NASA POWER end-to-end | Not started |
| 3 | IMERG / SMAP / MOD13Q1 discovery + manifests | Not started |
| 4 | Bounded download + integrity checks | Not started |
| 5 | Per-format dataset inspection reports | Not started |
| 6 | Data quality audit | Not started |
| 7 | Gujarat clipping + grid alignment study | Not started |
| 8 | Documentation and reproducibility close-out | Not started |

## 9. Limitations

- **No ground truth.** Drought *indicators* (rainfall deficit, soil-moisture deficit, vegetation
  anomaly) are not independent labels. This project does not claim yield prediction, because no
  independent agricultural yield dataset is part of scope.
- **Resolution asymmetry.** 250 m vegetation, 9 km soil moisture and 11 km precipitation cannot be
  reconciled without loss. Resampling coarse fields to a fine grid invents no information; the
  analysis scale is bounded by the coarsest informative source.
- **Latency.** IMERG *Final* trails real time by roughly 3.5 months. Any operational claim must
  state which IMERG run is in use.
- **POWER provenance.** Reanalysis is a model of the atmosphere, not a measurement of it.
- **Single region.** Gujarat only; monsoon-season behaviour is not representative of
  semi-arid or winter-crop systems elsewhere.
- **Novelty is not claimed.** No literature review has been performed yet; none of the methods
  here are asserted to be new.

## 10. Licence and data redistribution

Project code licence: undecided, to be set before any public release.

Downloaded NASA data is **not** redistributed through this repository. Each product carries its
own terms:

- GPM IMERG - NASA open data policy, GES DISC citation required.
- SMAP L4 - NASA NSIDC DAAC terms; citation and DOI required.
- MODIS MOD13Q1 - LP DAAC; DOI `10.5067/MODIS/MOD13Q1.061`.
- NASA POWER - open, attribution requested.

Redistribution terms must be checked per product before any derived dataset is published.

## 11. References

- GPM IMERG: <https://gpm.nasa.gov/data/imerg>
- SMAP L4 SPL4SMGP: <https://nsidc.org/data/spl4smgp>
- MOD13Q1 v061: <https://doi.org/10.5067/MODIS/MOD13Q1.061>
- NASA POWER: <https://power.larc.nasa.gov/>
- earthaccess: <https://earthaccess.readthedocs.io/>
- NASA CMR: <https://cmr.earthdata.nasa.gov/>
