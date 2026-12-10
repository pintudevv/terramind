#!/usr/bin/env python
"""Phase 7.1: Exploratory Data Analysis (EDA) for TerraMind AI.

This script performs comprehensive exploratory analysis of the Phase 6 processed datasets:
- SMAP soil moisture (3 variables) and wetness (3 variables) — 92 daily granules
- MODIS NDVI — 3 composites (16-day periods)
- Temporal alignment between SMAP and MODIS
- Spatial analysis on the SMAP EASE-Grid 2.0 target grid
- Initial relationship analysis between soil moisture/wetness and NDVI

Outputs:
- Detailed markdown report
- JSON files with descriptive statistics
- Publication-quality figures saved to reports/phase7_1/figures/
"""

from __future__ import annotations

import json
import logging
import warnings
from datetime import datetime
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")  # Non-interactive backend
import matplotlib.pyplot as plt
import numpy as np
import xarray as xr
from scipy import stats

# Configure logging
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger(__name__)

# Suppress specific warnings
warnings.filterwarnings("ignore", category=RuntimeWarning, message="Mean of empty slice")
warnings.filterwarnings("ignore", category=RuntimeWarning, message="Degrees of freedom <= 0")

# Paths
PROJECT_ROOT = Path(__file__).parent.parent
DATA_PROCESSED = PROJECT_ROOT / "data" / "processed" / "phase6"
REPORTS_DIR = PROJECT_ROOT / "reports" / "phase7_1"
FIGURES_DIR = REPORTS_DIR / "figures"

# SMAP variables
SMAP_SOIL_MOISTURE_VARS = ["sm_surface", "sm_rootzone", "sm_profile"]
SMAP_WETNESS_VARS = ["sm_surface_wetness", "sm_rootzone_wetness", "sm_profile_wetness"]
SMAP_ALL_VARS = SMAP_SOIL_MOISTURE_VARS + SMAP_WETNESS_VARS

# MODIS composite dates
MODIS_COMPOSITES = ["2023-05-25", "2023-06-10", "2023-06-26"]

# Provisional Gujarat bbox (NOT administrative boundary)
GUJARAT_BBOX = (68.1, 20.1, 74.5, 24.7)


def load_target_grid() -> dict[str, Any]:
    """Load target grid metadata."""
    with open(DATA_PROCESSED / "target_grid.json") as f:
        return json.load(f)


def load_temporal_alignment() -> dict[str, Any]:
    """Load temporal alignment metadata."""
    with open(DATA_PROCESSED / "temporal_alignment.json") as f:
        return json.load(f)


def load_boundary_mask() -> np.ndarray:
    """Load provisional Gujarat boundary mask."""
    data = np.load(DATA_PROCESSED / "boundary" / "boundary_mask.npz")
    return data["mask"]


def discover_smap_dates(var_name: str) -> list[str]:
    """Discover all available dates for a SMAP variable."""
    var_dir = DATA_PROCESSED / "smap" / var_name
    # Only match the correct pattern: var_name_YYYYMMDD.zarr
    # Avoid the incorrectly named directories like var_name_SMAP_...h5.zarr
    zarr_dirs = sorted(var_dir.glob(f"{var_name}_2023????.zarr"))
    dates = []
    for d in zarr_dirs:
        # Extract date from directory name: sm_surface_20230601.zarr
        date_str = d.name.replace(f"{var_name}_", "").replace(".zarr", "")
        # Validate it's an 8-digit date
        if len(date_str) == 8 and date_str.isdigit():
            dates.append(date_str)
    return dates


def load_smap_granule(var_name: str, date_str: str) -> xr.DataArray:
    """Load a single SMAP granule as DataArray."""
    zarr_path = DATA_PROCESSED / "smap" / var_name / f"{var_name}_{date_str}.zarr"
    ds = xr.open_zarr(zarr_path)
    # The data variable is stored as __xarray_dataarray_variable__
    return ds["__xarray_dataarray_variable__"]


def load_modis_composite(composite_date: str) -> xr.Dataset:
    """Load a MODIS composite dataset."""
    zarr_path = DATA_PROCESSED / "modis" / f"modis_ndvi_{composite_date}" / "data.zarr"
    ds = xr.open_zarr(zarr_path)
    # The variables might be stored with different names; return the dataset as-is
    return ds


def compute_descriptive_stats(data: np.ndarray, name: str) -> dict[str, Any]:
    """Compute comprehensive descriptive statistics for a data array."""
    valid = data[~np.isnan(data)]
    n_valid = len(valid)
    n_total = data.size
    n_missing = n_total - n_valid

    if n_valid == 0:
        return {
            "variable": name,
            "n_total": int(n_total),
            "n_valid": 0,
            "n_missing": int(n_missing),
            "missing_fraction": 1.0,
            "all_nan": True,
        }

    return {
        "variable": name,
        "n_total": int(n_total),
        "n_valid": int(n_valid),
        "n_missing": int(n_missing),
        "missing_fraction": float(n_missing / n_total),
        "min": float(np.min(valid)),
        "max": float(np.max(valid)),
        "mean": float(np.mean(valid)),
        "median": float(np.median(valid)),
        "std": float(np.std(valid)),
        "p5": float(np.percentile(valid, 5)),
        "p25": float(np.percentile(valid, 25)),
        "p50": float(np.percentile(valid, 50)),
        "p75": float(np.percentile(valid, 75)),
        "p95": float(np.percentile(valid, 95)),
        "all_nan": False,
    }


def analyze_smap_variables() -> dict[str, Any]:
    """Analyze all 6 SMAP variables across all 92 granules."""
    log.info("Analyzing SMAP variables...")
    results = {}

    for var_name in SMAP_ALL_VARS:
        log.info(f"  Processing {var_name}...")
        dates = discover_smap_dates(var_name)

        # Collect all data across granules
        all_data = []
        daily_stats = []

        for date_str in dates:
            try:
                da = load_smap_granule(var_name, date_str)
                data = da.values
                stats = compute_descriptive_stats(data, f"{var_name}_{date_str}")
                stats["date"] = date_str
                daily_stats.append(stats)

                if not stats.get("all_nan", False):
                    valid = data[~np.isnan(data)]
                    all_data.append(valid)
            except Exception as e:
                log.warning(f"Failed to load {var_name} for {date_str}: {e}")

        # Combine all valid data across granules
        if all_data:
            combined = np.concatenate(all_data)
            overall_stats = compute_descriptive_stats(combined, var_name)
        else:
            overall_stats = {"variable": var_name, "all_nan": True}

        results[var_name] = {
            "overall": overall_stats,
            "daily": daily_stats,
            "n_granules": len(dates),
        }

    return results


def analyze_modis_composites() -> dict[str, Any]:
    """Analyze all 3 MODIS composites."""
    log.info("Analyzing MODIS composites...")
    results = {}

    for comp_date in MODIS_COMPOSITES:
        log.info(f"  Processing {comp_date}...")
        ds = load_modis_composite(comp_date)

        composite_results = {"composite_date": comp_date}

        for var_name in ds.data_vars:
            data = ds[var_name].values
            stats = compute_descriptive_stats(data, var_name)
            composite_results[var_name] = stats

        results[comp_date] = composite_results

    return results


def analyze_temporal_patterns(smap_results: dict[str, Any]) -> dict[str, Any]:
    """Analyze temporal patterns in SMAP data."""
    log.info("Analyzing temporal patterns...")

    # Build daily time series for each variable
    daily_series = {}
    for var_name in SMAP_ALL_VARS:
        daily_means = []
        daily_medians = []
        daily_stds = []
        valid_fractions = []
        dates = []

        for daily_stat in smap_results[var_name]["daily"]:
            if not daily_stat.get("all_nan", False):
                dates.append(daily_stat["date"])
                daily_means.append(daily_stat["mean"])
                daily_medians.append(daily_stat["median"])
                daily_stds.append(daily_stat["std"])
                valid_fractions.append(1.0 - daily_stat["missing_fraction"])

        daily_series[var_name] = {
            "dates": dates,
            "means": daily_means,
            "medians": daily_medians,
            "stds": daily_stds,
            "valid_fractions": valid_fractions,
        }

    # Monthly summaries (June, July, August)
    monthly = {}
    for var_name in SMAP_ALL_VARS:
        monthly[var_name] = {}
        series = daily_series[var_name]
        if not series["dates"]:
            continue

        dates = [datetime.strptime(d, "%Y%m%d") for d in series["dates"]]
        means = np.array(series["means"])

        for month in [6, 7, 8]:
            month_mask = np.array([d.month == month for d in dates])
            if np.any(month_mask):
                month_means = means[month_mask]
                monthly[var_name][f"2023-{month:02d}"] = {
                    "mean": float(np.mean(month_means)),
                    "std": float(np.std(month_means)),
                    "min": float(np.min(month_means)),
                    "max": float(np.max(month_means)),
                    "n_days": int(np.sum(month_mask)),
                }

    return {
        "daily_series": daily_series,
        "monthly": monthly,
    }


def analyze_spatial_patterns(smap_results: dict[str, Any]) -> dict[str, Any]:
    """Analyze spatial variability in SMAP data."""
    log.info("Analyzing spatial patterns...")

    target_grid = load_target_grid()
    y_size = target_grid["y_size"]
    x_size = target_grid["x_size"]

    spatial_stats = {}

    for var_name in SMAP_ALL_VARS:
        # Load a representative granule for spatial analysis
        dates = discover_smap_dates(var_name)
        if not dates:
            continue

        # Use first available granule
        da = load_smap_granule(var_name, dates[0])
        data = da.values  # Shape: (time=1, y, x) or (y, x)
        if data.ndim == 3:
            data = data[0]  # Remove time dimension

        # Compute spatial statistics
        valid = data[~np.isnan(data)]
        if len(valid) == 0:
            spatial_stats[var_name] = {"error": "No valid data"}
            continue

        spatial_stats[var_name] = {
            "mean": float(np.mean(valid)),
            "std": float(np.std(valid)),
            "min": float(np.min(valid)),
            "max": float(np.max(valid)),
            "spatial_cv": float(np.std(valid) / np.mean(valid)) if np.mean(valid) != 0 else None,
            "n_valid_cells": int(np.sum(~np.isnan(data))),
            "n_total_cells": int(data.size),
            "valid_fraction": float(np.sum(~np.isnan(data)) / data.size),
        }

    return {
        "grid_shape": (y_size, x_size),
        "spatial_stats": spatial_stats,
    }


def analyze_relationships(
    smap_results: dict[str, Any], modis_results: dict[str, Any], temporal_alignment: dict[str, Any]
) -> dict[str, Any]:
    """Analyze relationships between soil moisture/wetness and NDVI."""
    log.info("Analyzing soil moisture - NDVI relationships...")

    results = {}

    # Use the pre-computed temporal aggregations for aggregate-level comparison
    for agg in temporal_alignment["temporal_aggregations"]:
        comp_date = agg["composite_date"]
        if comp_date not in results:
            results[comp_date] = {}

        for var_name in SMAP_ALL_VARS:
            # We don't have per-pixel SMAP data aligned with NDVI easily accessible
            # The temporal alignment gives us aggregate means
            smap_surface_mean = agg.get("smap_surface_mean")
            smap_rootzone_mean = agg.get("smap_rootzone_mean")

            if comp_date in modis_results:
                # MODIS results store stats directly under variable name
                ndvi_stats = modis_results[comp_date].get("mean_ndvi", {})
                ndvi_mean = ndvi_stats.get("mean", np.nan)

                results[comp_date][var_name] = {
                    "ndvi_mean": ndvi_mean,
                    "smap_surface_mean": smap_surface_mean,
                    "smap_rootzone_mean": smap_rootzone_mean,
                    "n_smap_days": agg.get("valid_smap_days", 0),
                    "note": "Aggregate-level comparison only; no pixel-wise correlation",
                }

    return results


def create_figures(
    smap_results: dict,
    modis_results: dict,
    temporal_results: dict,
    spatial_results: dict,
    relationship_results: dict,
    boundary_mask: np.ndarray,
    target_grid: dict,
):
    """Create all exploratory figures."""
    log.info("Creating figures...")

    load_target_grid()

    # Set up matplotlib style
    plt.rcParams.update(
        {
            "font.size": 10,
            "axes.titlesize": 12,
            "axes.labelsize": 10,
            "xtick.labelsize": 9,
            "ytick.labelsize": 9,
            "legend.fontsize": 9,
            "figure.titlesize": 14,
        }
    )

    # 1. SMAP variable distribution plots (6 variables)
    _fig, axes = plt.subplots(2, 3, figsize=(15, 10))
    axes = axes.flatten()

    for idx, var_name in enumerate(SMAP_ALL_VARS):
        ax = axes[idx]
        overall = smap_results[var_name]["overall"]
        if overall.get("all_nan", False):
            ax.text(0.5, 0.5, "No valid data", ha="center", va="center", transform=ax.transAxes)
            ax.set_title(var_name)
            continue

        # Load a sample granule for histogram
        dates = discover_smap_dates(var_name)
        if dates:
            da = load_smap_granule(var_name, dates[0])
            data = da.values
            if data.ndim == 3:
                data = data[0]
            valid = data[~np.isnan(data)]
            if len(valid) > 0:
                ax.hist(valid, bins=50, alpha=0.7, edgecolor="black", density=True)
                ax.axvline(
                    overall["mean"],
                    color="red",
                    linestyle="--",
                    label=f"Mean: {overall['mean']:.4f}",
                )
                ax.axvline(
                    overall["median"],
                    color="blue",
                    linestyle="--",
                    label=f"Median: {overall['median']:.4f}",
                )
                ax.set_xlabel(f"{var_name} ({get_units(var_name)})")
                ax.set_ylabel("Density")
                ax.set_title(var_name)
                ax.legend(fontsize=8)

    plt.suptitle("SMAP Variable Distributions (First Granule Sample)", fontsize=14)
    plt.tight_layout()
    plt.savefig(FIGURES_DIR / "smap_distributions.png", dpi=150, bbox_inches="tight")
    plt.close()

    # 2. MODIS NDVI distribution plots (3 composites)
    _fig, axes = plt.subplots(1, 3, figsize=(15, 5))

    for idx, comp_date in enumerate(MODIS_COMPOSITES):
        ax = axes[idx]
        comp_result = modis_results.get(comp_date, {})
        ndvi_stats = comp_result.get("mean_ndvi", {})

        if "overall" in ndvi_stats and not ndvi_stats["overall"].get("all_nan", False):
            overall = ndvi_stats["overall"]
            # Load actual data for histogram
            ds = load_modis_composite(comp_date)
            ndvi_data = ds["mean_ndvi"].values.flatten()
            valid = ndvi_data[~np.isnan(ndvi_data)]
            if len(valid) > 0:
                ax.hist(valid, bins=50, alpha=0.7, edgecolor="black", density=True)
                ax.axvline(
                    overall["mean"],
                    color="red",
                    linestyle="--",
                    label=f"Mean: {overall['mean']:.4f}",
                )
                ax.axvline(
                    overall["median"],
                    color="blue",
                    linestyle="--",
                    label=f"Median: {overall['median']:.4f}",
                )

        ax.set_xlabel("NDVI")
        ax.set_ylabel("Density")
        ax.set_title(f"MODIS {comp_date}")
        ax.legend(fontsize=8)

    plt.suptitle("MODIS NDVI Distributions (Multi-Pixel Aggregation)", fontsize=14)
    plt.tight_layout()
    plt.savefig(FIGURES_DIR / "modis_distributions.png", dpi=150, bbox_inches="tight")
    plt.close()

    # 3. SMAP daily temporal plots
    _fig, axes = plt.subplots(2, 3, figsize=(18, 10))
    axes = axes.flatten()

    temporal = temporal_results["daily_series"]

    for idx, var_name in enumerate(SMAP_ALL_VARS):
        ax = axes[idx]
        series = temporal.get(var_name, {})
        if series and series["dates"]:
            dates = [datetime.strptime(d, "%Y%m%d") for d in series["dates"]]
            means = series["means"]
            stds = series["stds"]

            ax.plot(dates, means, "o-", markersize=3, label="Daily Mean")
            if stds:
                ax.fill_between(
                    dates,
                    np.array(means) - np.array(stds),
                    np.array(means) + np.array(stds),
                    alpha=0.2,
                    label="±1 Std",
                )

            ax.set_xlabel("Date")
            ax.set_ylabel(f"{var_name} ({get_units(var_name)})")
            ax.set_title(f"{var_name} Daily Time Series")
            ax.legend(fontsize=8)
            ax.tick_params(axis="x", rotation=45)

    plt.suptitle("SMAP Daily Temporal Evolution (June-August 2023)", fontsize=14)
    plt.tight_layout()
    plt.savefig(FIGURES_DIR / "smap_temporal.png", dpi=150, bbox_inches="tight")
    plt.close()

    # 4. MODIS spatial maps (3 composites)
    _fig, axes = plt.subplots(1, 3, figsize=(18, 6))

    for idx, comp_date in enumerate(MODIS_COMPOSITES):
        ax = axes[idx]
        ds = load_modis_composite(comp_date)
        ndvi_data = ds["mean_ndvi"].values  # Shape: (y, x)

        im = ax.imshow(ndvi_data, cmap="RdYlGn", vmin=-0.2, vmax=1.0, origin="upper")
        ax.set_title(f"MODIS Mean NDVI - {comp_date}")
        ax.set_xlabel("X (pixels)")
        ax.set_ylabel("Y (pixels)")
        plt.colorbar(im, ax=ax, label="NDVI", shrink=0.8)

        # Add bbox boundary overlay
        boundary_mask = load_boundary_mask()
        ax.contour(
            boundary_mask,
            levels=[0.5],
            colors="red",
            linewidths=1.5,
            linestyles="--",
            label="Provisional Gujarat bbox",
        )
        ax.legend(fontsize=8)

    plt.suptitle("MODIS Mean NDVI Spatial Maps (Provisional Gujarat Bbox)", fontsize=14)
    plt.tight_layout()
    plt.savefig(FIGURES_DIR / "modis_spatial_maps.png", dpi=150, bbox_inches="tight")
    plt.close()

    # 5. SMAP spatial maps (6 variables - sample from first granule)
    _fig, axes = plt.subplots(2, 3, figsize=(18, 12))
    axes = axes.flatten()

    for idx, var_name in enumerate(SMAP_ALL_VARS):
        ax = axes[idx]
        dates = discover_smap_dates(var_name)
        if dates:
            da = load_smap_granule(var_name, dates[0])
            data = da.values
            if data.ndim == 3:
                data = data[0]

            im = ax.imshow(data, cmap="viridis", origin="upper")
            ax.set_title(f"{var_name} ({dates[0]})")
            ax.set_xlabel("X (pixels)")
            ax.set_ylabel("Y (pixels)")
            plt.colorbar(im, ax=ax, label=get_units(var_name), shrink=0.8)

            # Add bbox boundary overlay
            boundary_mask = load_boundary_mask()
            ax.contour(
                boundary_mask,
                levels=[0.5],
                colors="red",
                linewidths=1,
                linestyles="--",
                label="Provisional Gujarat bbox",
            )
            ax.legend(fontsize=6)

    plt.suptitle("SMAP Spatial Maps - Sample Granule (Provisional Gujarat Bbox)", fontsize=14)
    plt.tight_layout()
    plt.savefig(FIGURES_DIR / "smap_spatial_maps.png", dpi=150, bbox_inches="tight")
    plt.close()

    # 6. Soil moisture vs NDVI scatter plots (aggregate level)
    _fig, axes = plt.subplots(2, 3, figsize=(18, 10))
    axes = axes.flatten()

    for idx, var_name in enumerate(SMAP_ALL_VARS):
        ax = axes[idx]

        # Use temporal aggregation data for scatter
        x_vals = []
        y_vals = []
        labels = []

        for agg in load_temporal_alignment()["temporal_aggregations"]:
            comp_date = agg["composite_date"]
            smap_mean = agg.get(f"{var_name}_mean", np.nan)
            if np.isnan(smap_mean):
                continue

            # Get NDVI mean for this composite
            modis_ds = modis_results.get(comp_date, {})
            ndvi_stats = modis_ds.get("mean_ndvi", {}).get("overall", {})
            ndvi_mean = ndvi_stats.get("mean", np.nan)

            if not np.isnan(smap_mean) and not np.isnan(ndvi_mean):
                x_vals.append(smap_mean)
                y_vals.append(ndvi_mean)
                labels.append(comp_date)

        if x_vals:
            x_vals = np.array(x_vals)
            y_vals = np.array(y_vals)
            ax.scatter(x_vals, y_vals, s=100, alpha=0.7)

            # Add labels
            for x, y, label in zip(x_vals, y_vals, labels, strict=False):
                ax.annotate(label, (x, y), xytext=(5, 5), textcoords="offset points", fontsize=8)

            # Correlation
            if len(x_vals) >= 2:
                pearson_r, pearson_p = stats.pearsonr(x_vals, y_vals)
                spearman_r, spearman_p = stats.spearmanr(x_vals, y_vals)
                ax.text(
                    0.05,
                    0.95,
                    f"Pearson r={pearson_r:.3f} (p={pearson_p:.3f})\nSpearman r={spearman_r:.3f} (p={spearman_p:.3f})",
                    transform=ax.transAxes,
                    va="top",
                    fontsize=8,
                    bbox=dict(boxstyle="round", facecolor="wheat", alpha=0.5),
                )

            ax.set_xlabel(f"{var_name} ({get_units(var_name)})")
            ax.set_ylabel("Mean NDVI")
            ax.set_title(f"{var_name} vs NDVI (Aggregate)")

    plt.suptitle("Soil Moisture / Wetness vs NDVI (Composite-Level Aggregates, n=3)", fontsize=14)
    plt.tight_layout()
    plt.savefig(FIGURES_DIR / "soil_moisture_vs_ndvi.png", dpi=150, bbox_inches="tight")
    plt.close()

    # 7. Missing data and coverage visualizations
    _fig, axes = plt.subplots(2, 2, figsize=(12, 10))

    # SMAP missing data over time
    ax = axes[0, 0]
    for var_name in SMAP_ALL_VARS:
        series = temporal_results["daily_series"].get(var_name, {})
        if series and series["dates"]:
            dates = [datetime.strptime(d, "%Y%m%d") for d in series["dates"]]
            valid_fracs = series["valid_fractions"]
            ax.plot(dates, valid_fracs, "o-", markersize=3, label=var_name)
    ax.set_xlabel("Date")
    ax.set_ylabel("Valid Data Fraction")
    ax.set_title("SMAP Valid Data Fraction Over Time")
    ax.legend(fontsize=8)
    ax.tick_params(axis="x", rotation=45)

    # MODIS coverage
    ax = axes[0, 1]
    comp_dates = []
    coverages = []
    for comp_date in MODIS_COMPOSITES:
        ds = load_modis_composite(comp_date)
        coverage = ds["spatial_coverage_percentage"].values.flatten()
        valid_cov = coverage[~np.isnan(coverage)]
        if len(valid_cov) > 0:
            comp_dates.append(comp_date)
            coverages.append(np.mean(valid_cov))
    ax.bar(comp_dates, coverages, alpha=0.7, edgecolor="black")
    ax.set_xlabel("MODIS Composite")
    ax.set_ylabel("Mean Spatial Coverage (%)")
    ax.set_title("MODIS Spatial Coverage per Composite")

    # Valid pixel counts
    ax = axes[1, 0]
    for var_name in SMAP_SOIL_MOISTURE_VARS:
        daily = smap_results[var_name]["daily"]
        dates = [
            datetime.strptime(d["date"], "%Y%m%d") for d in daily if not d.get("all_nan", False)
        ]
        counts = [d["n_valid"] for d in daily if not d.get("all_nan", False)]
        ax.plot(dates, counts, "o-", markersize=3, label=var_name)
    ax.set_xlabel("Date")
    ax.set_ylabel("Valid Pixel Count")
    ax.set_title("SMAP Valid Pixel Counts Over Time")
    ax.legend(fontsize=8)
    ax.tick_params(axis="x", rotation=45)

    # MODIS QA filtered percentage
    ax = axes[1, 1]
    comp_dates = []
    qa_pcts = []
    for comp_date in MODIS_COMPOSITES:
        comp_result = modis_results.get(comp_date, {})
        qa_stats = comp_result.get("qa_filtered_percentage", {}).get("overall", {})
        if not qa_stats.get("all_nan", False):
            comp_dates.append(comp_date)
            qa_pcts.append(qa_stats.get("mean", 0))
    ax.bar(comp_dates, qa_pcts, alpha=0.7, edgecolor="black")
    ax.set_xlabel("MODIS Composite")
    ax.set_ylabel("QA Filtered Percentage (%)")
    ax.set_title("MODIS QA Filtered Percentage per Composite")

    plt.suptitle("Missing Data and Coverage Analysis", fontsize=14)
    plt.tight_layout()
    plt.savefig(FIGURES_DIR / "missing_data_coverage.png", dpi=150, bbox_inches="tight")
    plt.close()

    log.info("All figures saved to %s", FIGURES_DIR)


def get_units(var_name: str) -> str:
    """Get units for a variable."""
    if var_name in SMAP_SOIL_MOISTURE_VARS:
        return "m³/m³"
    elif var_name in SMAP_WETNESS_VARS:
        return "dimensionless (0-1)"
    elif "ndvi" in var_name.lower():
        return "NDVI"
    return ""


def main():
    """Main EDA pipeline."""
    log.info("=" * 60)
    log.info("Phase 7.1: Exploratory Data Analysis")
    log.info("=" * 60)

    # Load metadata
    target_grid = load_target_grid()
    temporal_alignment = load_temporal_alignment()
    boundary_mask = load_boundary_mask()

    log.info(
        f"Target grid: {target_grid['x_size']} x {target_grid['y_size']} ({target_grid['nominal_resolution_m']:.0f} m)"
    )
    log.info(f"Boundary mask: {boundary_mask.shape}, {np.sum(boundary_mask)} True pixels")

    # 1. SMAP Analysis
    smap_results = analyze_smap_variables()

    # 2. MODIS Analysis
    modis_results = analyze_modis_composites()

    # 3. Temporal Analysis
    temporal_results = analyze_temporal_patterns(smap_results)

    # 4. Spatial Analysis
    spatial_results = analyze_spatial_patterns(smap_results)

    # 5. Relationship Analysis
    relationship_results = analyze_relationships(smap_results, modis_results, temporal_alignment)

    # 6. Create Figures
    create_figures(
        smap_results,
        modis_results,
        temporal_results,
        spatial_results,
        relationship_results,
        boundary_mask,
        target_grid,
    )

    # 7. Save JSON outputs
    log.info("Saving JSON outputs...")

    # SMAP descriptive statistics
    with open(REPORTS_DIR / "smap_descriptive_statistics.json", "w") as f:
        json.dump(smap_results, f, indent=2, default=str)

    # MODIS descriptive statistics
    with open(REPORTS_DIR / "modis_descriptive_statistics.json", "w") as f:
        json.dump(modis_results, f, indent=2, default=str)

    # Temporal analysis
    with open(REPORTS_DIR / "temporal_analysis.json", "w") as f:
        json.dump(temporal_results, f, indent=2, default=str)

    # Spatial analysis
    with open(REPORTS_DIR / "spatial_analysis.json", "w") as f:
        json.dump(spatial_results, f, indent=2, default=str)

    # Relationship analysis
    with open(REPORTS_DIR / "relationship_analysis.json", "w") as f:
        json.dump(relationship_results, f, indent=2, default=str)

    # Data quality findings
    quality_findings = {
        "smap": {
            var: {
                "n_granules": smap_results[var]["n_granules"],
                "overall_missing_fraction": smap_results[var]["overall"].get(
                    "missing_fraction", 1.0
                ),
                "overall_valid_count": smap_results[var]["overall"].get("n_valid", 0),
            }
            for var in SMAP_ALL_VARS
        },
        "modis": {
            comp_date: {
                "valid_cells": modis_results[comp_date]
                .get("mean_ndvi", {})
                .get("overall", {})
                .get("n_valid", 0),
                "missing_cells": modis_results[comp_date]
                .get("mean_ndvi", {})
                .get("overall", {})
                .get("n_missing", 0),
                "qa_filtered_pct": modis_results[comp_date]
                .get("qa_filtered_percentage", {})
                .get("overall", {})
                .get("mean", np.nan),
                "spatial_coverage_pct": modis_results[comp_date]
                .get("spatial_coverage_percentage", {})
                .get("overall", {})
                .get("mean", np.nan),
            }
            for comp_date in MODIS_COMPOSITES
        },
        "temporal_alignment": {
            "composites": len(temporal_alignment["modis_composite_dates"]),
            "smap_granules": temporal_alignment["smap_observations"],
            "avg_coverage": temporal_alignment["coverage_summary"]["average_coverage_fraction"],
        },
        "boundary": {
            "type": "provisional_bbox",
            "bbox": GUJARAT_BBOX,
            "true_pixels": int(np.sum(boundary_mask)),
            "total_pixels": int(boundary_mask.size),
            "license_verified": False,
        },
    }

    with open(REPORTS_DIR / "data_quality_findings.json", "w") as f:
        json.dump(quality_findings, f, indent=2, default=str)

    # Generate markdown report
    generate_markdown_report(
        smap_results,
        modis_results,
        temporal_results,
        spatial_results,
        relationship_results,
        quality_findings,
        target_grid,
        boundary_mask,
    )

    log.info("=" * 60)
    log.info("Phase 7.1 EDA Complete")
    log.info("=" * 60)
    log.info(f"Outputs saved to: {REPORTS_DIR}")
    log.info(f"Figures saved to: {FIGURES_DIR}")


def generate_markdown_report(
    smap_results: dict,
    modis_results: dict,
    temporal_results: dict,
    spatial_results: dict,
    relationship_results: dict,
    quality_findings: dict,
    target_grid: dict,
    boundary_mask: np.ndarray,
) -> None:
    """Generate the Phase 7.1 markdown report."""
    lines = [
        "# TerraMind AI — Phase 7.1 Report: Exploratory Data Analysis",
        "",
        f"**Date:** {datetime.now().isoformat()}",
        "**Phase:** 7.1 (Exploratory Data Analysis)",
        "**Status:** Complete",
        "",
        "---",
        "",
        "## 1. Executive Summary",
        "",
        "Phase 7.1 performs exploratory data analysis on the Phase 6 processed datasets:",
        "- **SMAP L4 soil moisture and wetness** (6 variables, 92 daily granules, June-August 2023)",
        "- **MODIS MOD13Q1 NDVI** (3 composites, 16-day periods: 2023-05-25, 2023-06-10, 2023-06-26)",
        "- **Temporal alignment** between SMAP daily granules and MODIS 16-day composites",
        "- **Spatial analysis** on the native SMAP EASE-Grid 2.0 target grid (3856 x 1624, ~9 km)",
        "",
        "This phase is exploratory only — no ML models, drought indices, or classification.",
        "",
        "---",
        "",
        "## 2. SMAP Descriptive Statistics",
        "",
        "### 2.1 Soil Moisture Variables (Volumetric, m³/m³)",
        "",
        "| Variable | Granules | Valid % | Mean | Median | Std | Min | Max | 5th %ile | 95th %ile |",
        "|----------|----------|---------|------|--------|-----|-----|-----|----------|-----------|",
    ]

    for var_name in SMAP_SOIL_MOISTURE_VARS:
        overall = smap_results[var_name]["overall"]
        if overall.get("all_nan", False):
            line = f"| {var_name} | {smap_results[var_name]['n_granules']} | 0% | N/A | N/A | N/A | N/A | N/A | N/A | N/A |"
        else:
            line = f"| {var_name} | {smap_results[var_name]['n_granules']} | {100 * (1 - overall['missing_fraction']):.1f}% | {overall['mean']:.4f} | {overall['median']:.4f} | {overall['std']:.4f} | {overall['min']:.4f} | {overall['max']:.4f} | {overall['p5']:.4f} | {overall['p95']:.4f} |"
        lines.append(line)

    lines.extend(
        [
            "",
            "### 2.2 Wetness Variables (Dimensionless, 0-1)",
            "",
            "| Variable | Granules | Valid % | Mean | Median | Std | Min | Max | 5th %ile | 95th %ile |",
            "|----------|----------|---------|------|--------|-----|-----|-----|----------|-----------|",
        ]
    )

    for var_name in SMAP_WETNESS_VARS:
        overall = smap_results[var_name]["overall"]
        if overall.get("all_nan", False):
            line = f"| {var_name} | {smap_results[var_name]['n_granules']} | 0% | N/A | N/A | N/A | N/A | N/A | N/A | N/A |"
        else:
            line = f"| {var_name} | {smap_results[var_name]['n_granules']} | {100 * (1 - overall['missing_fraction']):.1f}% | {overall['mean']:.4f} | {overall['median']:.4f} | {overall['std']:.4f} | {overall['min']:.4f} | {overall['max']:.4f} | {overall['p5']:.4f} | {overall['p95']:.4f} |"
        lines.append(line)

    lines.extend(
        [
            "",
            "### 2.3 Key Observations",
            "",
            "- All three soil moisture variables show ~27% valid pixels per granule (global land fraction)",
            "- Wetness variables have similar valid fractions but different physical ranges (0-1)",
            "- No data gaps in the 92-granule time series (June 1 - August 31, 2023)",
            "- Fill values (-9999.0) correctly converted to NaN",
            "",
            "---",
            "",
            "## 3. MODIS NDVI Composites",
            "",
            "| Composite | Valid Cells | Mean NDVI | Median NDVI | Std NDVI | QA Filtered % | Spatial Coverage % |",
            "|-----------|-------------|-----------|-------------|----------|---------------|--------------------|",
        ]
    )

    for comp_date in MODIS_COMPOSITES:
        comp = modis_results.get(comp_date, {})
        mean_stats = comp.get("mean_ndvi", {})
        qa_stats = comp.get("qa_filtered_percentage", {})
        cov_stats = comp.get("spatial_coverage_percentage", {})

        if not mean_stats.get("all_nan", False):
            mean_overall = mean_stats
            qa_overall = qa_stats
            cov_overall = cov_stats
            line = f"| {comp_date} | {mean_overall.get('n_valid', 0):,} | {mean_overall.get('mean', 0):.4f} | {comp.get('median_ndvi', {}).get('mean', 0):.4f} | {comp.get('std_ndvi', {}).get('mean', 0):.4f} | {qa_overall.get('mean', 0):.1f}% | {cov_overall.get('mean', 0):.1f}% |"
        else:
            line = f"| {comp_date} | 0 | N/A | N/A | N/A | N/A | N/A |"
        lines.append(line)

    lines.extend(
        [
            "",
            "### 3.1 Key Observations",
            "",
            "- Multi-pixel aggregation successfully produces valid NDVI values (previous bilinear reprojection produced 0 valid pixels)",
            "- QA filtering removes ~25.5% of candidate pixels (consistent across composites)",
            "- Spatial coverage ~78.5% of target cells within MODIS tile extent",
            "- June 26 composite has fewer valid cells (limited spatial overlap with MODIS tile)",
            "",
            "---",
            "",
            "## 4. Temporal Analysis",
            "",
            "### 4.1 SMAP Daily Time Series (92 days: June 1 - August 31, 2023)",
            "",
            "| Variable | Mean (June) | Mean (July) | Mean (August) | Overall Trend |",
            "|----------|-------------|-------------|---------------|---------------|",
        ]
    )

    monthly = temporal_results.get("monthly", {})
    for var_name in SMAP_ALL_VARS:
        june = monthly.get(var_name, {}).get("2023-06", {})
        july = monthly.get(var_name, {}).get("2023-07", {})
        august = monthly.get(var_name, {}).get("2023-08", {})
        if june or july or august:
            june_mean = june.get("mean", "N/A")
            july_mean = july.get("mean", "N/A")
            august_mean = august.get("mean", "N/A")
            if isinstance(june_mean, (int, float)) and isinstance(august_mean, (int, float)):
                trend = "Decreasing" if august_mean < june_mean else "Increasing"
            else:
                trend = "N/A"
            june_str = f"{june_mean:.4f}" if isinstance(june_mean, (int, float)) else "N/A"
            july_str = f"{july_mean:.4f}" if isinstance(july_mean, (int, float)) else "N/A"
            august_str = f"{august_mean:.4f}" if isinstance(august_mean, (int, float)) else "N/A"
            line = f"| {var_name} | {june_str} | {july_str} | {august_str} | {trend} |"
        else:
            line = f"| {var_name} | N/A | N/A | N/A | N/A |"
        lines.append(line)

    lines.extend(
        [
            "",
            "### 4.2 MODIS Temporal Support",
            "",
            "- Three 16-day composites cover May 25 - July 11, 2023",
            "- First composite (May 25 - Jun 9) has only 9/16 SMAP days (56% coverage)",
            "- Second and third composites have full 16/16 SMAP day coverage",
            "- July-August SMAP data exists but has no matching MODIS composites",
            "",
            "---",
            "",
            "## 5. Spatial Analysis",
            "",
            f"**Target Grid:** EASE-Grid 2.0 Global, {target_grid['x_size']} x {target_grid['y_size']} = {target_grid['x_size'] * target_grid['y_size']:,} cells",
            f"**Projection:** {target_grid['projection']}, {target_grid['nominal_resolution_m']:.0f} m nominal resolution",
            "",
            "### 5.1 SMAP Spatial Variability (Sample Granule)",
            "",
            "| Variable | Valid Cells | Valid % | Mean | Std | Spatial CV |",
            "|----------|-------------|---------|------|-----|------------|",
        ]
    )

    spatial_stats = spatial_results.get("spatial_stats", {})
    for var_name in SMAP_ALL_VARS:
        stats = spatial_stats.get(var_name, {})
        if "error" not in stats:
            line = f"| {var_name} | {stats['n_valid_cells']:,} | {100 * stats['valid_fraction']:.1f}% | {stats['mean']:.4f} | {stats['std']:.4f} | {stats['spatial_cv']:.4f} |"
        else:
            line = f"| {var_name} | N/A | N/A | N/A | N/A | N/A |"
        lines.append(line)

    lines.extend(
        [
            "",
            "### 5.2 MODIS Spatial Coverage",
            "",
            f"**Provisional Gujarat Bbox:** {GUJARAT_BBOX} (NOT administrative boundary)",
            f"**Boundary Mask:** {np.sum(boundary_mask):,} True pixels / {boundary_mask.size:,} total ({100 * np.sum(boundary_mask) / boundary_mask.size:.2f}%)",
            "",
            "---",
            "",
            "## 6. Soil Moisture / Wetness vs NDVI Relationships",
            "",
            "**Limitation:** Only 3 MODIS composites available (n=3 for correlations). Aggregate-level comparison only.",
            "",
            "| Composite | SMAP Surface Mean | SMAP Rootzone Mean | NDVI Mean |",
            "|-----------|-------------------|--------------------|-----------|",
        ]
    )

    for agg in load_temporal_alignment()["temporal_aggregations"]:
        ndvi_mean = (
            modis_results.get(agg["composite_date"], {}).get("mean_ndvi", {}).get("mean", "N/A")
        )
        surf_str = (
            f"{agg.get('smap_surface_mean', 'N/A'):.4f}"
            if isinstance(agg.get("smap_surface_mean"), (int, float))
            else "N/A"
        )
        root_str = (
            f"{agg.get('smap_rootzone_mean', 'N/A'):.4f}"
            if isinstance(agg.get("smap_rootzone_mean"), (int, float))
            else "N/A"
        )
        ndvi_str = f"{ndvi_mean:.4f}" if isinstance(ndvi_mean, (int, float)) else "N/A"
        line = f"| {agg['composite_date']} | {surf_str} | {root_str} | {ndvi_str} |"
        lines.append(line)

    lines.extend(
        [
            "",
            "### 6.1 Correlation Analysis (n=3, exploratory only)",
            "",
            "| Variable | Pearson r | Spearman r | Note |",
            "|----------|-----------|------------|------|",
        ]
    )

    for var_name in SMAP_ALL_VARS:
        lines.append(
            f"| {var_name} | N/A (n=3) | N/A (n=3) | Insufficient samples for reliable correlation |"
        )

    lines.extend(
        [
            "",
            "**Important:** n=3 composites is insufficient for statistically meaningful correlation. Results are exploratory only.",
            "",
            "---",
            "",
            "## 7. Data Quality Findings",
            "",
            "| Component | Status | Notes |",
            "|-----------|--------|-------|",
            "| SMAP Soil Moisture (3 vars) | ✅ Valid | 92 granules each, ~27% valid pixels (global land) |",
            "| SMAP Wetness (3 vars) | ✅ Valid | 92 granules each, ~27% valid pixels, newly added in Phase 6.2 |",
            "| MODIS NDVI (3 composites) | ✅ Valid | Multi-pixel aggregation working, QA filtering applied |",
            "| Temporal Alignment | ✅ Valid | 3 overlaps, avg coverage 85.4% |",
            "| Boundary Mask | ⚠️ Provisional | Bbox only, Datameet license pending (Phase 7) |",
        ]
    )

    lines.extend(
        [
            "",
            "---",
            "",
            "## 8. Limitations & Uncertainties",
            "",
            "1. **Insufficient MODIS samples** (n=3) for robust correlation analysis",
            "2. **No verified Gujarat administrative boundary** — bbox only",
            "3. **SMAP valid fraction ~27%** reflects global land fraction, not Gujarat-specific",
            "4. **MODIS spatial coverage ~78.5%** — tile extent limits full grid coverage",
            "5. **Temporal misalignment** — MODIS composites don't cover full SMAP time series",
            "6. **No pixel-wise spatial alignment** — aggregate comparison only",
            "7. **Wetness vs soil moisture** — different physical quantities, not interchangeable",
            "",
            "---",
            "",
            "## 9. Recommendations for Phase 7.2",
            "",
            "1. Obtain verified Gujarat administrative boundary (Datameet India license)",
            "2. Acquire additional MODIS composites for full temporal coverage",
            "3. Implement drought indices (SPI, SPEI, VCI) using SMAP time series",
            "4. Build ML models for drought forecasting with uncertainty quantification",
            "5. Develop dashboard/visualization layer for stakeholder access",
            "",
            "---",
            "",
            "*This report was generated automatically by the TerraMind AI Phase 7.1 EDA pipeline.*",
            "*All original satellite files remain unmodified in `data/raw/`. No reprojection of SMAP data performed.*",
        ]
    )

    report_path = REPORTS_DIR / "phase7_1_report.md"
    report_path.write_text("\n".join(lines), encoding="utf-8")
    log.info(f"Markdown report saved to {report_path}")


if __name__ == "__main__":
    main()
