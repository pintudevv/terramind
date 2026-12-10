"""Temporal alignment for Phase 6D.

This module handles the temporal alignment between MODIS 16-day composites
and SMAP daily granules, establishing the overlap intervals and computing
temporal aggregations.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

from terramind.acquisition.config import load_data_config
from terramind.acquisition.smap import select_daily_sample

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class MODISCompositePeriod:
    """Temporal period represented by a MODIS 16-day composite."""

    composite_date: date  # Start date of composite period
    start_date: date
    end_date: date  # Inclusive end date (16-day period)
    ndvi_file: str | None = None
    qa_file: str | None = None

    @property
    def duration_days(self) -> int:
        return (self.end_date - self.start_date).days + 1


@dataclass(frozen=True, slots=True)
class SMAPDailyObservation:
    """Single SMAP daily observation (one granule per day)."""

    observation_date: date
    granule_id: str
    file_path: str
    temporal_begin_utc: str | None = None
    temporal_end_utc: str | None = None

    @property
    def datetime_utc(self) -> datetime | None:
        """Parse the observation datetime from temporal_begin_utc."""
        if self.temporal_begin_utc:
            try:
                return datetime.fromisoformat(self.temporal_begin_utc.replace("Z", "+00:00"))
            except Exception:
                pass
        return None


@dataclass(frozen=True, slots=True)
class TemporalOverlap:
    """Temporal overlap between a MODIS composite and SMAP daily observations."""

    composite: Any  # MODISCompositePeriod
    smap_dates: list[date]
    smap_granules: list[str]
    overlap_days: int
    missing_smap_days: list[date]

    @property
    def coverage_fraction(self) -> float:
        """Fraction of composite period covered by SMAP observations."""
        if self.composite.duration_days == 0:
            return 0.0
        return self.overlap_days / self.composite.duration_days


@dataclass(frozen=True, slots=True)
class TemporalAggregation:
    """Temporal aggregation of SMAP data over a MODIS composite period."""

    composite_date: date
    composite_start: date
    composite_end: date
    smap_dates_used: list[date]
    smap_granules_used: list[str]
    missing_dates: list[date]
    aggregation_method: str  # "mean", "median"
    smap_surface_mean: float | None = None
    smap_surface_median: float | None = None
    smap_surface_std: float | None = None
    smap_rootzone_mean: float | None = None
    smap_rootzone_median: float | None = None
    smap_rootzone_std: float | None = None
    valid_smap_days: int = 0
    total_composite_days: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "composite_date": self.composite_date.isoformat(),
            "composite_start": self.composite_start.isoformat(),
            "composite_end": self.composite_end.isoformat(),
            "smap_dates_used": [d.isoformat() for d in self.smap_dates_used],
            "smap_granules_used": self.smap_granules_used,
            "missing_dates": [d.isoformat() for d in self.missing_dates],
            "aggregation_method": self.aggregation_method,
            "smap_surface_mean": self.smap_surface_mean,
            "smap_surface_median": self.smap_surface_median,
            "smap_surface_std": self.smap_surface_std,
            "smap_rootzone_mean": self.smap_rootzone_mean,
            "smap_rootzone_median": self.smap_rootzone_median,
            "smap_rootzone_std": self.smap_rootzone_std,
            "valid_smap_days": self.valid_smap_days,
            "total_composite_days": self.total_composite_days,
        }


def get_modis_composite_periods(raw_root: Path | None = None) -> list[Any]:
    """Get MODIS composite periods from available files.

    Returns list of MODISCompositePeriod objects.
    """
    from terramind.preprocessing.modis import discover_modis_files, parse_composite_date

    config = load_data_config()
    if raw_root is None:
        raw_root = Path(config.storage["raw"])

    pairs = discover_modis_files(raw_root)
    periods = []

    for ndvi_path, qa_path in pairs:
        composite_date = parse_composite_date(ndvi_path.name)
        if composite_date:
            # 16-day composite: start date is composite_date, end is start + 15 days
            start_date = composite_date
            end_date = composite_date + timedelta(days=15)
            periods.append(
                {
                    "composite_date": composite_date,
                    "start_date": start_date,
                    "end_date": end_date,
                    "ndvi_file": str(ndvi_path),
                    "qa_file": str(qa_path),
                }
            )

    return sorted(periods, key=lambda p: p["composite_date"])


def get_smap_daily_observations(
    raw_root: Path | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> list[dict[str, Any]]:
    """Get SMAP daily observations from the approved daily sample.

    Returns list of dicts with observation_date, granule_id, file_path, etc.
    """
    config = load_data_config()
    if raw_root is None:
        raw_root = Path(config.storage["raw"])

    window = config.window
    if start_date:
        window = window.__class__(start=start_date, end=window.end)
    if end_date:
        window = window.__class__(start=window.start, end=end_date)

    from terramind.acquisition.cmr import count_granules, extract_granule, search_granules

    hits = count_granules(config.dataset("smap_l4"), window, config.region.search_bbox)
    records_raw = search_granules(
        config.dataset("smap_l4"), window, config.region.search_bbox, limit=max(hits, 1)
    )
    records = [extract_granule(g, config.dataset("smap_l4")) for g in records_raw]
    selection = select_daily_sample(records, window)

    raw_root_path = Path(config.storage["raw"]) if raw_root is None else raw_root

    observations = []
    for granule in selection.granules:
        file_path = (
            raw_root_path
            / "smap"
            / "SPL4SMGP"
            / granule.year
            / granule.month
            / granule.local_filename
        )
        if file_path.exists():
            # Parse temporal metadata from HDF5
            temporal_begin = None
            temporal_end = None
            try:
                import h5py

                with h5py.File(file_path, "r") as f:
                    meta_extent = f["Metadata/Extent"]
                    tb = meta_extent.attrs.get("rangeBeginningDateTime")
                    te = meta_extent.attrs.get("rangeEndingDateTime")
                    if tb:
                        temporal_begin = tb.decode() if isinstance(tb, bytes) else tb
                    if te:
                        temporal_end = te.decode() if isinstance(te, bytes) else te
            except Exception:
                temporal_begin = None
                temporal_end = None

            observations.append(
                {
                    "observation_date": date.fromisoformat(granule.observation_date),
                    "granule_id": granule.granule_id,
                    "file_path": str(file_path),
                    "temporal_begin_utc": temporal_begin,
                    "temporal_end_utc": temporal_end,
                }
            )
        else:
            log.warning(f"SMAP file not found: {file_path}")

    return sorted(observations, key=lambda o: o["observation_date"])


def compute_temporal_overlaps(
    modis_periods: list[dict[str, Any]],
    smap_observations: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Compute temporal overlaps between MODIS composites and SMAP daily observations."""
    overlaps = []

    for period in modis_periods:
        composite_start = period["start_date"]
        composite_end = period["end_date"]

        # Find SMAP observations within this composite period
        smap_in_period = [
            obs
            for obs in smap_observations
            if composite_start <= obs["observation_date"] <= composite_end
        ]

        smap_dates = [obs["observation_date"] for obs in smap_in_period]
        smap_granules = [obs["granule_id"] for obs in smap_in_period]

        # Find missing days in the composite period
        all_dates = [
            composite_start + timedelta(days=i)
            for i in range((composite_end - composite_start).days + 1)
        ]
        missing_dates = [d for d in all_dates if d not in smap_dates]

        overlaps.append(
            {
                "composite_date": period["composite_date"].isoformat(),
                "composite_start": composite_start.isoformat(),
                "composite_end": composite_end.isoformat(),
                "composite_duration_days": period["duration_days"]
                if "duration_days" in period
                else (period["end_date"] - period["start_date"]).days + 1,
                "smap_dates": [d.isoformat() for d in smap_dates],
                "smap_granules": smap_granules,
                "overlap_days": len(smap_dates),
                "missing_smap_days": [d.isoformat() for d in missing_dates],
                "coverage_fraction": len(smap_dates) / ((composite_end - composite_start).days + 1),
            }
        )

    return overlaps


def aggregate_smap_over_composite(
    smap_granules_data: list[dict[str, Any]],
    composite_period: dict[str, Any],
    aggregation_method: str = "mean",
) -> dict[str, Any]:
    """Aggregate SMAP soil moisture data over a MODIS composite period.

    Args:
        smap_granules_data: List of SMAP granule data dicts with variables
        composite_period: MODIS composite period dict
        aggregation_method: "mean" or "median"

    Returns:
        Dict with aggregated statistics
    """
    start_val = composite_period["start_date"]
    end_val = composite_period["end_date"]
    composite_start = start_val if isinstance(start_val, date) else date.fromisoformat(start_val)
    composite_end = end_val if isinstance(end_val, date) else date.fromisoformat(end_val)

    # Filter granules within composite period
    period_granules = [
        g
        for g in smap_granules_data
        if composite_start
        <= (
            g["observation_date"]
            if isinstance(g["observation_date"], date)
            else date.fromisoformat(g["observation_date"])
        )
        <= composite_end
    ]

    if not period_granules:
        return {
            "composite_date": composite_period["composite_date"].isoformat(),
            "valid_smap_days": 0,
            "total_composite_days": (composite_end - composite_start).days + 1,
            "missing_all": True,
        }

    # Extract soil moisture values for each granule
    surface_values = []
    rootzone_values = []
    dates_used = []
    granules_used = []

    for g in period_granules:
        if "variables" in g:
            vars_dict = g["variables"]
            for var_name in ["sm_surface", "sm_rootzone"]:
                if var_name in vars_dict:
                    data = vars_dict[var_name].values
                    valid = data[~np.isnan(data)]
                    if len(valid) > 0:
                        if var_name == "sm_surface":
                            surface_values.extend(valid.flatten())
                        elif var_name == "sm_rootzone":
                            rootzone_values.extend(valid.flatten())
            dates_used.append(g["observation_date"])
            granules_used.append(g["granule_id"])

    # Compute aggregates
    def compute_stats(values_list: list) -> dict[str, float | None]:
        if not values_list:
            return {"mean": None, "median": None, "std": None, "count": 0}
        all_vals = np.array(values_list)
        return {
            "mean": float(np.mean(all_vals)) if len(all_vals) > 0 else None,
            "median": float(np.median(all_vals)) if len(all_vals) > 0 else None,
            "std": float(np.std(all_vals)) if len(all_vals) > 0 else None,
            "count": len(all_vals),
        }

    surface_stats = (
        compute_stats(surface_values)
        if surface_values
        else {"mean": None, "median": None, "std": None, "count": 0}
    )
    rootzone_stats = (
        compute_stats(rootzone_values)
        if rootzone_values
        else {"mean": None, "median": None, "std": None, "count": 0}
    )

    # Find missing dates
    all_dates = [
        composite_start + timedelta(days=i)
        for i in range((composite_end - composite_start).days + 1)
    ]
    missing_dates = [d for d in all_dates if d not in dates_used]

    return {
        "composite_date": composite_period["composite_date"].isoformat(),
        "composite_start": composite_start.isoformat(),
        "composite_end": composite_end.isoformat(),
        "smap_dates_used": [d.isoformat() for d in dates_used],
        "smap_granules_used": granules_used,
        "missing_dates": [d.isoformat() for d in missing_dates],
        "aggregation_method": "mean",
        "smap_surface_mean": surface_stats["mean"],
        "smap_surface_median": surface_stats["median"],
        "smap_surface_std": surface_stats["std"],
        "smap_rootzone_mean": rootzone_stats["mean"],
        "smap_rootzone_median": rootzone_stats["median"],
        "smap_rootzone_std": rootzone_stats["std"],
        "valid_smap_days": len(dates_used),
        "total_composite_days": len(dates_used) + len(missing_dates),
    }


def compute_all_temporal_alignments(
    raw_root: Path | None = None,
) -> dict[str, Any]:
    """Compute all temporal alignments and aggregations."""
    config = load_data_config()
    if raw_root is None:
        raw_root = Path(config.storage["raw"])

    # Get MODIS composite periods
    modis_periods = get_modis_composite_periods(raw_root)
    log.info(f"Found {len(modis_periods)} MODIS composites")

    # Get SMAP daily observations (full range)
    smap_observations = get_smap_daily_observations(raw_root)
    log.info(f"Found {len(smap_observations)} SMAP daily observations")

    # Load full SMAP granules data
    from terramind.preprocessing.smap import prepare_all_smap_granules

    smap_granules_data = prepare_all_smap_granules()

    # Compute overlaps
    overlaps = compute_temporal_overlaps(modis_periods, smap_observations)
    log.info(f"Computed {len(overlaps)} temporal overlaps")

    # Aggregate SMAP over each composite
    aggregations = []
    for period in modis_periods:
        agg = aggregate_smap_over_composite(smap_granules_data, period, "mean")
        aggregations.append(agg)

    # Build summary
    summary = {
        "modis_composites": len(modis_periods),
        "smap_observations": len(smap_observations),
        "overlaps_computed": len(overlaps),
        "aggregations_computed": len(aggregations),
        "modis_composite_dates": [p["composite_date"].isoformat() for p in modis_periods],
        "smap_date_range": {
            "start": smap_observations[0]["observation_date"].isoformat()
            if smap_observations
            else None,
            "end": smap_observations[-1]["observation_date"].isoformat()
            if smap_observations
            else None,
        },
        "temporal_overlaps": overlaps,
        "temporal_aggregations": aggregations,
        "coverage_summary": {
            "total_composite_days": sum(p["duration_days"] for p in modis_periods)
            if "duration_days" in modis_periods[0]
            else sum((p["end_date"] - p["start_date"]).days + 1 for p in modis_periods),
            "total_smap_days_available": len(smap_observations),
            "average_coverage_fraction": np.mean([o["coverage_fraction"] for o in overlaps])
            if overlaps
            else 0,
        },
    }

    return summary


def write_temporal_alignment_json(
    alignment: dict[str, Any],
    output_path: Path,
) -> None:
    """Write temporal alignment results to JSON."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as f:
        json.dump(alignment, f, indent=2, ensure_ascii=False, default=str)


if __name__ == "__main__":
    import logging
    import sys

    logging.basicConfig(level=logging.INFO)

    try:
        alignment = compute_all_temporal_alignments()
        write_temporal_alignment_json(alignment, Path("reports/phase6/temporal_alignment.json"))
        print("Temporal alignment completed successfully")
        print(f"MODIS composites: {alignment['modis_composites']}")
        print(f"SMAP observations: {alignment['smap_observations']}")
        print(f"Overlaps: {alignment['overlaps_computed']}")
        print(f"Average coverage: {alignment['coverage_summary']['average_coverage_fraction']:.1%}")
        sys.exit(0)
    except Exception:
        logging.exception("Temporal alignment failed")
        sys.exit(1)
