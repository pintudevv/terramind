#!/usr/bin/env python
"""Discover NASA datasets for Gujarat, India - metadata only, nothing downloaded.

What this script does, in order
-------------------------------
For each requested dataset it asks the relevant NASA service *what exists*, and
writes the answer to a JSON manifest under ``data/interim/manifests/``:

* **IMERG** and **SMAP L4** - NASA CMR is asked how many granules match the
  Gujarat bounding box and the 2023 monsoon window, then a small sample is
  listed. Only metadata is read; not one granule byte is transferred.
* **MODIS MOD13Q1** - NASA AppEEARS's public catalogue is asked whether the
  product exists, which layers it exposes, and how those layers are scaled.
  No login, no extraction task is submitted.
* **NASA POWER** - one daily point series at the region centre, plus a few
  availability probes, so the report can state units, provenance and the
  earliest usable date instead of guessing them.

Why every number is quoted from the API
---------------------------------------
A discovery report is only useful if it can be trusted later. Counts come from
CMR's ``CMR-Hits`` header, sizes from UMM-G, units from POWER's own response,
and layer scaling from AppEEARS's metadata. Nothing is estimated silently.

Exit codes
----------
0   every requested dataset was discovered and its manifest written.
1   at least one dataset failed; the failure is printed and recorded.

Run with the project virtual environment, from the repository root::

    .\\.venv\\Scripts\\python.exe scripts\\discover_datasets.py
    .\\.venv\\Scripts\\python.exe scripts\\discover_datasets.py --dataset imerg
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from terramind.acquisition.appeears import (
    fetch_layers,
    fetch_products,
    find_product,
    probe_task_auth,
    summarise_layers,
)
from terramind.acquisition.auth import authenticate, load_env_file
from terramind.acquisition.cmr import (
    count_granules,
    extract_granule,
    search_granules,
    summarise,
)
from terramind.acquisition.config import (
    ConfigError,
    DataConfig,
    DatasetConfig,
    load_data_config,
)
from terramind.acquisition.errors import DiscoveryError
from terramind.acquisition.manifest import write_manifest
from terramind.acquisition.models import GranuleRecord, SearchManifest
from terramind.acquisition.power import (
    fetch_daily_point,
    probe_availability,
)

#: Datasets reached through NASA CMR (granule counts and sample listing).
CMR_DATASETS: tuple[str, ...] = ("imerg", "smap_l4")

#: The MODIS product acquired through AppEEARS rather than raw HDF4.
APPEARS_DATASET: str = "modis_mod13q1"

#: Candidate start dates used to bracket POWER's temporal coverage.
#: 1980 is rejected (data starts 1981), 1981 exposes only part of the parameter
#: set, and 1984 adds the solar product - each fact is recorded, not assumed.
POWER_PROBE_DATES: tuple[date, ...] = (date(1980, 1, 1), date(1981, 1, 1), date(1984, 1, 1))

RULE = "=" * 72


@dataclass(slots=True)
class Outcome:
    """Result of discovering one dataset, for the final summary."""

    key: str
    manifest_path: Path | None
    error: str | None = None


def _section(index: int, total: int, title: str) -> None:
    print()
    print(f"[{index}/{total}] {title}")


def _human_mb(megabytes: float) -> str:
    """Render a size in the unit a person would use for it."""
    if megabytes >= 1024.0:
        return f"{megabytes / 1024.0:.2f} GB"
    return f"{megabytes:.1f} MB"


def _describe_record(record: GranuleRecord) -> list[str]:
    size = _human_mb(record.file_size_mb) if record.file_size_mb is not None else "size unknown"
    lines = [
        f"    - {record.granule_id}",
        f"      date: {record.observation_date or 'unknown'}"
        f"   size: {size}"
        f"   format: {record.file_format}",
    ]
    if record.spatial_extent is not None and record.spatial_extent.is_global:
        lines.append("      footprint: global (this product does not tile by region)")
    if record.download_url:
        lines.append(f"      URL: {record.download_url}")
    if record.search_status != "ok":
        lines.append("      status: INCOMPLETE - CMR did not report every metadata field")
    return lines


def _discover_cmr_dataset(
    key: str,
    config: DataConfig,
    *,
    limit: int,
    timeout: float,
    output_dir: Path | None,
) -> tuple[Path, list[str]]:
    """Count and sample one CMR dataset, then build its manifest."""
    dataset = config.dataset(key)
    short_name, version, concept_id = dataset.require_cmr_identifiers()
    bbox = config.region.bounding_box
    window = config.window

    # The count and the sample use the same filter, so they cannot disagree.
    total_hits = count_granules(dataset, window, bbox, timeout=timeout)
    granules = search_granules(dataset, window, bbox, limit=limit)
    records = [extract_granule(granule, dataset) for granule in granules]
    summary = summarise(records)

    lines = [
        f"  Product : {dataset.name}",
        f"  CMR IDs : short_name={short_name}  version={version}  concept_id={concept_id}",
        f"  Query   : {window.start} .. {window.end}  bbox={bbox}",
        "  Mode    : metadata only - no granule bytes are requested",
        "",
        f"  Granules matching this query in CMR: {total_hits}",
        f"  Granules sampled in this run        : {len(records)} (limit {limit})",
    ]

    if records:
        lines.append("")
        lines.append("  Sample:")
        for record in records:
            lines.extend(_describe_record(record))
        lines.append("")
        lines.append(
            f"  Sampled size: {_human_mb(summary['total_size_mb'])}   formats: {summary['formats']}"
        )
        if summary["incomplete_count"]:
            lines.append(
                f"  Incomplete records: {summary['incomplete_count']}"
                " (metadata gaps are recorded, never filled in)"
            )
        if total_hits > len(records) and summary["total_size_mb"] > 0:
            average = summary["total_size_mb"] / len(records)
            lines.append(
                "  Rough full-window estimate:"
                f" {_human_mb(average * total_hits)}"
                " (average sample size x CMR count)"
            )
        if summary["global_extent_count"] == len(records):
            lines.append(
                "  Note: every sampled granule is global, so the bounding box does"
                " not reduce the count. That is the product's design, not a bug."
            )
    else:
        lines.append("  No granules were returned for this query.")

    manifest = SearchManifest.create(
        source="cmr",
        dataset_key=key,
        dataset_name=dataset.name,
        search_parameters={
            "short_name": short_name,
            "version": version,
            "concept_id": concept_id,
            "provider": dataset.provider,
            "temporal": window.cmr_temporal(),
            "bounding_box": list(bbox),
            "limit": limit,
            "cmr_hits": total_hits,
        },
        results=[record.to_dict() for record in records],
    )
    path = write_manifest(manifest, output_dir)
    lines.append("")
    lines.append(f"  Manifest: {path}")
    return path, lines


def _discover_power(
    config: DataConfig,
    *,
    timeout: float,
    output_dir: Path | None,
) -> tuple[Path, list[str]]:
    """Fetch one POWER daily series plus temporal-coverage probes."""
    dataset = config.dataset("power")
    parameters = list(dataset.parameters)
    longitude, latitude = config.region.centre
    window = config.window

    series = fetch_daily_point(
        latitude,
        longitude,
        window.start,
        window.end,
        parameters,
        timeout=timeout,
    )
    probes = probe_availability(
        latitude,
        longitude,
        parameters,
        POWER_PROBE_DATES,
        timeout=timeout,
    )

    lines = [
        f"  Product : {dataset.name}",
        "  Mode    : daily point series (POWER is a point API, not a grid)",
        f"  Point   : latitude {latitude:.3f}, longitude {longitude:.3f}",
        f"  Window  : {window.start} .. {window.end}",
        "",
    ]

    for name in parameters:
        units = series.units.get(name, "")
        longname = series.parameter_meta.get(name, {}).get("longname", "")
        real_days = series.non_fill_count(name)
        first = series.days[0].day.isoformat() if series.days else "n/a"
        last = series.days[-1].day.isoformat() if series.days else "n/a"
        first_value = series.value(name, series.days[0].day) if series.days else None
        detail = f"  {name:<18} units={units!r:<14} days with data: {real_days}/{len(series.days)}"
        if first_value is not None:
            detail += f"   first ({first}): {first_value}"
        lines.append(detail)
        if longname:
            lines.append(f"                     {longname}")
        lines.append(f"                     span: {first} .. {last}")

    lines.append("")
    lines.append(f"  Provenance: {series.provenance}")
    lines.append("  POWER is model/reanalysis context, not an independent satellite sensor.")
    lines.append("")
    lines.append("  Temporal availability probes (each asks for one short span):")
    for probe in probes:
        if probe.accepted:
            available = ", ".join(probe.available_parameters) or "none"
            missing = ", ".join(probe.missing_parameters)
            line = f"    {probe.requested_start}: HTTP 200 - available: {available}"
            if missing:
                line += f"   missing: {missing}"
        else:
            line = f"    {probe.requested_start}: HTTP {probe.http_status} - {probe.message}"
        lines.append(line)

    probe_results: list[Mapping[str, object]] = [
        {"record_type": "availability_probe", **probe.to_dict()} for probe in probes
    ]
    manifest = SearchManifest.create(
        source="power",
        dataset_key=dataset.key,
        dataset_name=dataset.name,
        search_parameters={
            "endpoint": dataset.endpoint,
            "community": series.community,
            "latitude": latitude,
            "longitude": longitude,
            "start": window.start.isoformat(),
            "end": window.end.isoformat(),
            "parameters": parameters,
            "probe_dates": [item.isoformat() for item in POWER_PROBE_DATES],
        },
        results=[{"record_type": "daily_series", **series.to_dict()}, *probe_results],
    )
    path = write_manifest(manifest, output_dir)
    lines.append("")
    lines.append(f"  Manifest: {path}")
    return path, lines


def _find_layer(
    layers: Mapping[str, object],
    suffix: str,
) -> object | None:
    """Find one layer by name suffix, e.g. ``NDVI`` or ``VI_Quality``."""
    for name, layer in layers.items():
        if name.endswith(suffix):
            return layer
    return None


def _discover_appeears(
    config: DataConfig,
    *,
    timeout: float,
    output_dir: Path | None,
) -> tuple[Path, list[str]]:
    """Look up the MODIS product in AppEEARS without logging in."""
    dataset = config.dataset(APPEARS_DATASET)
    product_and_version = dataset.product_and_version

    products = fetch_products(timeout=timeout)
    product = find_product(products, product_and_version)
    layers = fetch_layers(product_and_version, timeout=timeout)
    task_probe = probe_task_auth(timeout=timeout)
    layer_summary = summarise_layers(layers)

    lines = [
        f"  Product : {dataset.name}",
        f"  Key     : {product_and_version}  (SHORT_NAME.VERSION, the AppEEARS identifier)",
        "  Mode    : public catalogue + layer metadata - no login, no task submitted",
        "",
        f"  Catalogue entries returned: {len(products)}",
    ]

    if product is None:
        lines.append(f"  {product_and_version} is NOT present in the catalogue.")
    else:
        lines.extend(
            [
                "  Catalogue entry:",
                f"    platform          : {product.platform}",
                f"    raster / grid     : {product.raster_type}",
                f"    resolution        : {product.resolution}",
                f"    temporal step     : {product.temporal_granularity}",
                f"    available         : {product.available}",
                f"    temporal coverage : {product.temporal_extent_start} .. {product.temporal_extent_end}",
                f"    CMR concept       : {product.collection_concept_id} ({product.provider_id})",
            ]
        )

    lines.extend(
        [
            "",
            f"  Layers exposed: {layer_summary['layer_count']}"
            f" ({layer_summary['data_layer_count']} data,"
            f" {layer_summary['quality_layer_count']} quality)",
            f"    data    : {', '.join(layer_summary['data_layers'])}",
            f"    quality : {', '.join(layer_summary['quality_layers'])}",
        ]
    )

    ndvi = _find_layer(layers, "NDVI")
    if ndvi is not None:
        # Layer objects expose the scaling contract the analysis phase needs.
        lines.extend(
            [
                "",
                "  NDVI layer scaling (as AppEEARS reports it):",
                f"    output type  : {getattr(ndvi, 'output_type', '')}"
                f"   source type: {getattr(ndvi, 'source_type', '')}",
                f"    scale factor : {getattr(ndvi, 'scale_factor', None)}"
                f"   add offset: {getattr(ndvi, 'add_offset', None)}",
                f"    fill / valid : fill={getattr(ndvi, 'fill_value', None)}"
                f"   range={getattr(ndvi, 'valid_min', None)}"
                f" .. {getattr(ndvi, 'valid_max', None)}",
                f"    units        : {getattr(ndvi, 'units', '') or 'not stated'}",
                f"    QA layers    : {', '.join(getattr(ndvi, 'quality_layers', ())) or 'none'}",
            ]
        )

    lines.extend(
        [
            "",
            "  Task endpoint authentication evidence:",
            f"    GET {task_probe.to_dict()['endpoint']} -> HTTP {task_probe.http_status}"
            f" (protected: {task_probe.protected})",
        ]
    )
    if task_probe.message:
        lines.append(f"    message: {task_probe.message}")

    result_entry: dict[str, object] = (
        product.to_dict()
        if product is not None
        else {"product_and_version": product_and_version, "found": False}
    )
    result_entry["layers"] = [layer.to_dict() for layer in layers.values()]
    result_entry["layer_summary"] = dict(layer_summary)
    result_entry["task_auth_probe"] = task_probe.to_dict()

    manifest = SearchManifest.create(
        source="appeears",
        dataset_key=dataset.key,
        dataset_name=dataset.name,
        search_parameters={
            "product_and_version": product_and_version,
            "catalogue_entries": len(products),
            "catalogue_endpoint": "https://appeears.earthdatacloud.nasa.gov/api/product",
            "layers_endpoint": (
                f"https://appeears.earthdatacloud.nasa.gov/api/product/{product_and_version}"
            ),
            "task_probe_endpoint": "https://appeears.earthdatacloud.nasa.gov/api/task",
        },
        results=[result_entry],
        # A missing product is a finding worth recording, not a crash.
        errors=[] if product is not None else [f"{product_and_version} not in catalogue"],
    )
    path = write_manifest(manifest, output_dir)
    lines.append("")
    lines.append(f"  Manifest: {path}")
    return path, lines


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Discover NASA datasets for the TerraMind Gujarat study (metadata only).",
    )
    parser.add_argument(
        "--dataset",
        action="append",
        dest="datasets",
        metavar="KEY",
        help=(
            "dataset key from configs/data.yaml; repeatable. "
            "Default: imerg, smap_l4, modis_mod13q1, power"
        ),
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=5,
        help="granules to sample per CMR dataset, default 5",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="manifest directory, default data/interim/manifests",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=60.0,
        help="per-request timeout in seconds, default 60",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.limit < 1:
        print("--limit must be at least 1", file=sys.stderr)
        return 2

    load_env_file()
    try:
        config = load_data_config()
    except ConfigError as exc:
        print(f"Cannot read configs/data.yaml: {exc}", file=sys.stderr)
        return 1

    requested: list[str] = args.datasets or [
        *CMR_DATASETS,
        APPEARS_DATASET,
        "power",
    ]

    print(RULE)
    print("TerraMind AI - Phase 2 dataset discovery (metadata only, no downloads)")
    print(RULE)
    print(f"Region : {config.region.name}, {config.region.country}")
    print(f"bbox   : {config.region.bounding_box} (WGS84 search envelope, not the state border)")
    print(f"Window : {config.window.start} .. {config.window.end}")
    print(f"Limit  : {args.limit} granule(s) per CMR dataset")
    print(f"Output : {args.output_dir or 'data/interim/manifests'}")
    print(f"Datasets requested: {', '.join(requested)}")

    auth = authenticate()
    print(f"Credentials: {auth}")

    outcomes: list[Outcome] = []
    total = len(requested)
    for index, key in enumerate(requested, start=1):
        try:
            dataset: DatasetConfig = config.dataset(key)
        except ConfigError as exc:
            print(f"\n[{index}/{total}] {key}\n  SKIPPED: {exc}")
            outcomes.append(Outcome(key, None, str(exc)))
            continue

        _section(index, total, f"{dataset.name} ({key})")
        try:
            if key in CMR_DATASETS:
                manifest_path, lines = _discover_cmr_dataset(
                    key,
                    config,
                    limit=args.limit,
                    timeout=args.timeout,
                    output_dir=args.output_dir,
                )
            elif key == "power":
                manifest_path, lines = _discover_power(
                    config,
                    timeout=args.timeout,
                    output_dir=args.output_dir,
                )
            elif key == APPEARS_DATASET:
                manifest_path, lines = _discover_appeears(
                    config,
                    timeout=args.timeout,
                    output_dir=args.output_dir,
                )
            else:
                raise DiscoveryError(
                    f"dataset '{key}' has access='{dataset.access}', which this "
                    "discovery script does not implement"
                )
        except (DiscoveryError, ConfigError, OSError) as exc:
            # One source failing must not hide the results of the others.
            print(f"  FAILED: {exc}")
            failed = SearchManifest.create(
                source="discovery",
                dataset_key=key,
                dataset_name=dataset.name,
                search_parameters={"dataset": key},
                results=[],
                errors=[str(exc)],
            )
            try:
                failed_path = write_manifest(failed, args.output_dir)
                print(f"  Failure recorded in: {failed_path}")
            except OSError as write_exc:
                failed_path = None
                print(f"  Could not write the failure manifest: {write_exc}")
            outcomes.append(Outcome(key, failed_path, str(exc)))
            continue

        for line in lines:
            print(line)

        outcomes.append(Outcome(key, manifest_path))

    print()
    print(RULE)
    print("Summary")
    print(RULE)
    failures = 0
    for outcome in outcomes:
        if outcome.error:
            failures += 1
            print(f"  FAIL  {outcome.key}: {outcome.error}")
        else:
            print(f"  OK    {outcome.key} -> {outcome.manifest_path}")

    print()
    if failures:
        print(f"{failures} of {len(outcomes)} dataset(s) failed. See the messages above.")
        return 1
    print("All requested datasets were discovered. Nothing was downloaded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
