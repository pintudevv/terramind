"""Acquire the first real TerraMind AI satellite sample: MODIS MOD13Q1.061.

Scope
-----
Exactly one AppEEARS *area* extraction over Gujarat for June 2023, two layers
(NDVI and its quality band), GeoTIFF, native projection. Nothing else: no
resampling, no reprojection, no scaling, no temporal aggregation, no scientific
interpretation. Those are separate, reviewed decisions.

Why an extraction task instead of a raw download
------------------------------------------------
MOD13Q1 ships as sinusoidal HDF4 tiles. AppEEARS subsets a tile to the
requested polygon on NASA's side and returns one GeoTIFF per layer and
composite period. That is the smallest artefact that still carries the
product's own stored values, and it avoids hand-rolling sinusoidal
reprojection with a pip-installed GDAL.

Order of operations, and why it matters
---------------------------------------
1. ``--dry-run`` prints the exact request body and stops *before* any
   credential is read, so the request can be reviewed for free.
2. The layer catalogue is read anonymously to confirm that both layer names
   and their scaling metadata exist before a task is submitted.
3. Login, submit, poll, list the bundle, download, check SHA-256, read the
   raster metadata, write the acquisition manifest.

Raw files are append-only
-------------------------
An existing file is hashed against the bundle and reused when the hash matches;
the run fails when it does not. Nothing under ``data/raw`` is ever overwritten,
because the raw directory is evidence of what NASA actually returned.

What this script deliberately does not claim
--------------------------------------------
The search bounding box is a rectangle around Gujarat, not the state border, so
pixels outside the state are present in these rasters. And a successful run
proves the *files* are intact and readable - it says nothing yet about whether
the NDVI values are climatologically sensible.

Exit codes
----------
0   both requested layers were downloaded (or already present) and verified.
1   anything failed; the failure is printed and recorded in a manifest.
2   bad command-line arguments.

Run with the project virtual environment, from the repository root::

    .\\.venv\\Scripts\\python.exe scripts\\acquire_modis_pilot.py --dry-run
    .\\.venv\\Scripts\\python.exe scripts\\acquire_modis_pilot.py
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import rasterio
from rasterio.errors import RasterioError

from terramind.acquisition.appeears import fetch_layers
from terramind.acquisition.appeears_task import (
    AreaRequest,
    AuthToken,
    BundleFile,
    download_bundle_file,
    list_bundle,
    login,
    select_layer_files,
    sha256_file,
    submit_task,
    wait_for_task,
)
from terramind.acquisition.auth import (
    PASSWORD_ENV_VAR,
    USERNAME_ENV_VAR,
    AuthError,
    load_env_file,
)
from terramind.acquisition.config import ConfigError, DataConfig, load_data_config
from terramind.acquisition.errors import AppEEARSDownloadError, AppEEARSError
from terramind.acquisition.manifest import write_json_atomic

#: The AppEEARS identifier: SHORT_NAME.VERSION. ``.062`` is not in the
#: catalogue, so the version is part of the request, not a default.
PRODUCT: str = "MOD13Q1.061"

#: Exactly the two approved layers. The underscore prefix is part of the name
#: AppEEARS publishes; the bundle drops it from filenames.
NDVI_LAYER: str = "_250m_16_days_NDVI"
QA_LAYER: str = "_250m_16_days_VI_Quality"
LAYERS: tuple[str, ...] = (NDVI_LAYER, QA_LAYER)

#: Layer name -> the directory that keeps NDVI and QA apart on disk.
LAYER_DIRS: dict[str, str] = {NDVI_LAYER: "NDVI", QA_LAYER: "QA"}

#: The pilot window is June 2023. Deliberately a literal, not
#: ``configs/data.yaml``'s three-month ``temporal`` block: the pilot is one
#: month, and inheriting the config value would silently widen the request.
PILOT_START: date = date(2023, 6, 1)
PILOT_END: date = date(2023, 6, 30)

DEFAULT_TASK_NAME: str = "terramind_modis_pilot_2023_06"

RULE: str = "=" * 72


@dataclass(slots=True)
class FileRecord:
    """One bundle file, where it landed, and what it turned out to be."""

    layer: str
    local_path: Path
    size_bytes: int
    sha256: str
    reused: bool
    bundle: BundleFile
    raster: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "layer": self.layer,
            "local_path": self.local_path.as_posix(),
            "file_name": self.bundle.file_name,
            "file_id": self.bundle.file_id,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "sha256_matches_bundle": (
                None
                if self.bundle.sha256 is None
                else self.sha256.lower() == self.bundle.sha256.lower()
            ),
            "reused_existing_file": self.reused,
            "raster": self.raster,
        }


def _now() -> str:
    """Current UTC instant as ISO-8601, second resolution."""
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _stamp(moment: str) -> str:
    """Compact timestamp for filenames: ``20231117T101500Z``."""
    return datetime.fromisoformat(moment).strftime("%Y%m%dT%H%M%SZ")


def _human_bytes(count: int | float) -> str:
    """Render a byte count in the unit a person would use for it."""
    megabytes = float(count) / (1024.0 * 1024.0)
    if megabytes >= 1024.0:
        return f"{megabytes / 1024.0:.2f} GB"
    return f"{megabytes:.2f} MB"


def _raster_metadata(path: Path) -> dict[str, Any]:
    """Read (never modify) the GeoTIFF's own georeferencing and value metadata.

    Values are recorded exactly as stored. In particular ``scales`` and
    ``offsets`` are reported as the file carries them: AppEEARS may leave the
    GeoTIFF's scale tag at the default ``1.0`` even though the catalogue says
    ``0.0001``, and silently rewriting that difference would destroy the very
    evidence this field exists to preserve.
    """
    with rasterio.open(path) as source:
        transform = source.transform
        crs = source.crs
        bounds = source.bounds
        return {
            "driver": source.driver,
            "width": source.width,
            "height": source.height,
            "band_count": source.count,
            "dtypes": list(source.dtypes),
            "crs_proj_string": crs.to_string() if crs is not None else None,
            "crs_epsg": crs.to_epsg() if crs is not None else None,
            "crs_is_geographic": bool(crs.is_geographic) if crs is not None else None,
            "transform": [
                transform.a,
                transform.b,
                transform.c,
                transform.d,
                transform.e,
                transform.f,
            ],
            "pixel_size": [abs(transform.a), abs(transform.e)],
            "bounds": {
                "left": bounds.left,
                "bottom": bounds.bottom,
                "right": bounds.right,
                "top": bounds.top,
                "units": "degrees" if crs is not None and crs.is_geographic else "projected",
            },
            "nodata": list(source.nodatavals),
            "scales": list(source.scales),
            "offsets": list(source.offsets),
            "descriptions": list(source.descriptions),
            "tags": dict(source.tags()),
        }


def _build_request(config: DataConfig, task_name: str) -> AreaRequest:
    """Assemble the one approved request, programmatically.

    The polygon is generated from the configured bounding box by
    :class:`AreaRequest`, so the corner order and the closing vertex cannot be
    mistyped.
    """
    return AreaRequest(
        task_name=task_name,
        product=PRODUCT,
        layers=LAYERS,
        start=PILOT_START,
        end=PILOT_END,
        bbox=tuple(config.region.bounding_box),
        projection="native",
        output_format="geotiff",
    )


def _check_layer_metadata(timeout: float) -> tuple[dict[str, Any], list[str]]:
    """Confirm both layers exist and record their declared scaling.

    This is an anonymous catalogue read. Doing it before the task is submitted
    means a typo in a layer name fails in seconds instead of after a queue wait
    and an almost-empty bundle.
    """
    layers = fetch_layers(PRODUCT, timeout=timeout)
    record: dict[str, Any] = {}
    lines: list[str] = []

    for name in LAYERS:
        layer = layers.get(name)
        if layer is None:
            raise AppEEARSError(
                f"{PRODUCT} does not publish a layer named {name}; "
                f"available layers: {sorted(layers)}"
            )
        record[name] = layer.to_dict()
        lines.extend(
            [
                f"    {name}",
                f"      output type {layer.output_type} (stored as {layer.source_type})",
                f"      scale factor {layer.scale_factor}   add offset {layer.add_offset}",
                f"      fill value {layer.fill_value}"
                f"   valid range {layer.valid_min} .. {layer.valid_max}",
                f"      quality band: {layer.is_quality}",
            ]
        )
    return record, lines


def _download_layer_files(
    grouped: dict[str, list[BundleFile]],
    *,
    task_id: str,
    token: AuthToken,
    output_root: Path,
    timeout: float,
) -> tuple[list[FileRecord], list[str]]:
    """Fetch every file of every requested layer into its own directory."""
    records: list[FileRecord] = []
    lines: list[str] = []

    for layer in LAYERS:
        entries = grouped[layer]
        layer_dir = output_root / "modis" / "MOD13Q1" / "2023" / "06" / LAYER_DIRS[layer]
        lines.append(f"    {layer} -> {layer_dir.as_posix()}  ({len(entries)} file(s))")

        for entry in entries:
            # AppEEARS prefixes every bundle entry with a folder and uses a
            # double underscore (e.g. "MOD13Q1.061_2023137_to_2023181/
            # MOD13Q1.061__250m_16_days_NDVI_20230610T000000_aid0001.tif").
            # Only the leaf name belongs on disk; the prefix is recorded in the
            # manifest instead of becoming a stray directory.
            destination = layer_dir / Path(entry.file_name).name
            reused = destination.exists()

            if reused:
                actual = sha256_file(destination)
                if entry.sha256 is not None and actual.lower() != entry.sha256.lower():
                    raise AppEEARSDownloadError(
                        f"{destination} already exists but does not match the bundle hash; "
                        "refusing to overwrite a raw file - move it aside and rerun"
                    )
                lines.append(f"      present already, hash verified: {destination.name}")
            else:
                download_bundle_file(
                    task_id,
                    entry,
                    destination,
                    token,
                    timeout=max(timeout, 300.0),
                )
                actual = sha256_file(destination)
                lines.append(
                    f"      downloaded {destination.name}"
                    f"  {_human_bytes(destination.stat().st_size)}"
                )

            metadata = _raster_metadata(destination)
            records.append(
                FileRecord(
                    layer=layer,
                    local_path=destination,
                    size_bytes=destination.stat().st_size,
                    sha256=actual,
                    reused=reused,
                    bundle=entry,
                    raster=metadata,
                )
            )

    return records, lines


def _describe_raster(record: FileRecord) -> list[str]:
    """Human-readable one-file summary for the console."""
    raster = record.raster
    pixel = raster["pixel_size"]
    bounds = raster["bounds"]
    return [
        f"    - {record.local_path.name}",
        f"      {raster['width']} x {raster['height']} px, {raster['band_count']} band(s)"
        f"  dtype {', '.join(raster['dtypes'])}",
        f"      CRS  {raster['crs_proj_string']} (EPSG {raster['crs_epsg']})",
        f"      pixel size {pixel[0]:.4f} x {pixel[1]:.4f} {bounds['units']}",
        f"      bounds left={bounds['left']:.3f} bottom={bounds['bottom']:.3f}"
        f" right={bounds['right']:.3f} top={bounds['top']:.3f} {bounds['units']}",
        f"      nodata {raster['nodata']}  scale {raster['scales']}  offset {raster['offsets']}",
    ]


def _manifest_path(directory: Path, generated_at: str) -> Path:
    return directory / f"acquire__modis_mod13q1__{_stamp(generated_at)}.json"


def _write_failure_manifest(
    directory: Path,
    *,
    stage: str,
    error: str,
    request: AreaRequest,
    task_id: str | None,
    generated_at: str,
) -> Path | None:
    """Record a failed run so the attempt is not silently lost."""
    payload = {
        "manifest_type": "acquisition",
        "status": "failed",
        "source": "appeears",
        "product": PRODUCT,
        "dataset_key": "modis_mod13q1",
        "stage": stage,
        "task_id": task_id,
        "error": error,
        "requested_layers": list(LAYERS),
        "date_range": {
            "start": request.start.isoformat(),
            "end": request.end.isoformat(),
            "request_format": "MM-DD-YYYY (converted from the ISO dates above)",
        },
        "bounding_box": list(request.bbox),
        "request": request.to_payload(),
        "generated_at": generated_at,
    }
    try:
        return write_json_atomic(payload, _manifest_path(directory, generated_at))
    except OSError as exc:
        print(f"  Could not write the failure manifest: {exc}", file=sys.stderr)
        return None


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Submit one MODIS MOD13Q1.061 extraction task for June 2023 over the "
            "configured region and download its NDVI and quality GeoTIFFs."
        )
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print the exact AppEEARS request body and exit without reading credentials",
    )
    parser.add_argument(
        "--output-root",
        type=Path,
        default=None,
        help="raw data root, default storage.raw from configs/data.yaml",
    )
    parser.add_argument(
        "--manifest-dir",
        type=Path,
        default=None,
        help="manifest directory, default storage.manifests from configs/data.yaml",
    )
    parser.add_argument(
        "--task-name",
        default=DEFAULT_TASK_NAME,
        help=f"AppEEARS task name, default {DEFAULT_TASK_NAME}",
    )
    parser.add_argument(
        "--task-id",
        default=None,
        metavar="ID",
        help=(
            "resume an existing AppEEARS task: skip submission, poll the given task "
            "and download its bundle (useful after a task already finished)"
        ),
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=60.0,
        help="per-request timeout in seconds, default 60",
    )
    parser.add_argument(
        "--task-timeout",
        type=float,
        default=1800.0,
        help="total polling budget in seconds, default 1800",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=15.0,
        help="seconds between status polls, default 15",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.timeout <= 0:
        print("--timeout must be positive", file=sys.stderr)
        return 2
    if args.task_timeout <= 0:
        print("--task-timeout must be positive", file=sys.stderr)
        return 2
    if args.poll_interval <= 0:
        print("--poll-interval must be positive", file=sys.stderr)
        return 2

    try:
        config = load_data_config()
    except ConfigError as exc:
        print(f"Cannot read configs/data.yaml: {exc}", file=sys.stderr)
        return 1

    output_root = args.output_root or Path(config.storage["raw"])
    manifest_dir = args.manifest_dir or Path(config.storage["manifests"])
    request = _build_request(config, args.task_name)

    print(RULE)
    print("TerraMind AI - Phase 3 MODIS pilot acquisition (MOD13Q1.061)")
    print(RULE)
    print(f"Product  : {PRODUCT}")
    print(f"Layers   : {', '.join(LAYERS)}")
    print(
        f"Window   : {request.start.isoformat()} .. {request.end.isoformat()}"
        f"  (AppEEARS receives {request.to_payload()['params']['dates'][0]['startDate']}"
        f" .. {request.to_payload()['params']['dates'][0]['endDate']})"
    )
    print(f"bbox     : {request.bbox}  (search envelope, not the Gujarat border)")
    print(
        f"Output   : {request.output_format}, projection {request.projection}"
        " (no server-side resampling)"
    )
    print(f"Raw root : {output_root.as_posix()}")
    print(f"Manifests: {manifest_dir.as_posix()}")

    if args.dry_run:
        print()
        print("DRY RUN - exact POST /api/task body, no credentials read, no task submitted")
        print(RULE)
        print(json.dumps(request.to_payload(), indent=2, ensure_ascii=False))
        return 0

    # AppEEARS /api/login wants HTTP Basic auth, so an EDL bearer token in
    # EARTHDATA_TOKEN cannot be exchanged here; the username and password are
    # read directly and never printed, logged, or passed to a manifest.
    load_env_file()
    missing = [name for name in (USERNAME_ENV_VAR, PASSWORD_ENV_VAR) if not os.environ.get(name)]
    if missing:
        print(
            f"\nMissing credentials: {', '.join(missing)}."
            " AppEEARS login needs the username/password pair; an EDL token cannot be used.",
            file=sys.stderr,
        )
        return 1

    task_id: str | None = None
    stage = "layer metadata check"
    generated_at = _now()
    try:
        print()
        print("[1/6] Layer metadata (anonymous catalogue read)")
        layer_metadata, layer_lines = _check_layer_metadata(args.timeout)
        for line in layer_lines:
            print(line)

        stage = "login"
        print()
        print("[2/6] AppEEARS login")
        token = login(
            os.environ[USERNAME_ENV_VAR],
            os.environ[PASSWORD_ENV_VAR],
            timeout=args.timeout,
        )
        print(f"  Authenticated. Token type {token.token_type}, expires {token.expiration}.")

        stage = "submit"
        print()
        if args.task_id is not None:
            task_id = args.task_id
            print(f"[3/6] Resuming task {task_id} - no new task is submitted")
        else:
            print("[3/6] Submitting extraction task")
            submission = submit_task(request, token, timeout=args.timeout)
            task_id = submission.task_id
            print(f"  task_id : {task_id}")
            print(f"  status  : {submission.status}")

        stage = "poll"
        print()
        print(f"[4/6] Polling every {args.poll_interval:.0f}s, budget {args.task_timeout:.0f}s")
        seen: list[str] = []

        def on_poll(status: str) -> None:
            if not seen or status != seen[-1]:
                seen.append(status)
                print(f"  {_now()}  status: {status}")

        record = wait_for_task(
            task_id,
            token,
            timeout=args.task_timeout,
            interval=args.poll_interval,
            on_poll=on_poll,
        )
        finished_at = _now()
        summary = record.get("summary")
        print(f"  Task finished. Summary: {summary if summary is not None else 'none reported'}")

        stage = "bundle listing"
        print()
        print("[5/6] Bundle listing")
        files = list_bundle(task_id, token, timeout=args.timeout)
        grouped = select_layer_files(files, LAYERS)
        print(f"  {len(files)} file(s) in the bundle.")
        for entry in files:
            print(
                f"    {entry.file_name}"
                f"  {_human_bytes(entry.file_size)}"
                f"  sha256 {'published' if entry.sha256 else 'not published'}"
            )

        stage = "download"
        print()
        print("[6/6] Download and verification")
        records, download_lines = _download_layer_files(
            grouped,
            task_id=task_id,
            token=token,
            output_root=output_root,
            timeout=args.timeout,
        )
        for line in download_lines:
            print(line)

        for record_item in records:
            print()
            for line in _describe_raster(record_item):
                print(line)

        verified_layers = {record_item.layer for record_item in records}
        missing_layers = [layer for layer in LAYERS if layer not in verified_layers]
        if missing_layers:
            raise AppEEARSError(f"no verified file for layer(s) {missing_layers}")

        total_bytes = sum(record_item.size_bytes for record_item in records)
        generated_at = _now()
        payload = {
            "manifest_type": "acquisition",
            "status": "ok",
            "source": "appeears",
            "service": "NASA AppEEARS area extraction (POST /api/task)",
            "product": PRODUCT,
            "dataset_key": "modis_mod13q1",
            "task": {
                "task_id": task_id,
                "task_name": request.task_name,
                "resumed": args.task_id is not None,
                "status": record.get("status", "done"),
                "submitted_at": None,
                "finished_at": finished_at,
                "statuses_seen": seen,
                "summary": summary,
            },
            "request": request.to_payload(),
            "request_note": (
                "Reconstructed from configs/data.yaml for this run; on a resumed task "
                "the original submission was made by an earlier run."
                if args.task_id is not None
                else "The exact body sent to POST /api/task by this run."
            ),
            "requested_layers": list(LAYERS),
            "date_range": {
                "start": request.start.isoformat(),
                "end": request.end.isoformat(),
                "request_format": "MM-DD-YYYY (converted from the ISO dates above)",
            },
            "bounding_box": list(request.bbox),
            "bounding_box_note": (
                "Rectangular search envelope around Gujarat; not the state boundary, "
                "so pixels outside the state are included."
            ),
            "output": {
                "format": request.output_format,
                "projection": request.projection,
                "resampling": "none - native MODIS sinusoidal grid, no reprojection",
            },
            "layer_metadata": layer_metadata,
            "bundle": [
                {**record_item.bundle.to_dict(), "layer": record_item.layer}
                for record_item in records
            ],
            "files": [record_item.to_dict() for record_item in records],
            "total_size_bytes": total_bytes,
            "generated_at": generated_at,
            "limitations": [
                "Pixel values are stored integers; NDVI scale factor 0.0001 is "
                "documented but deliberately NOT applied to the raw files.",
                "Quality flags are preserved as a separate band and are not masked "
                "or interpreted in this phase.",
                "The GeoTIFF may not embed the catalogue scale factor; whatever the "
                "file declares is recorded verbatim.",
                "AppEEARS bundle files expire about 30 days after the task finishes; "
                "the copies under data/raw are the durable record.",
            ],
        }
        path = write_json_atomic(payload, _manifest_path(manifest_dir, generated_at))
    except (AppEEARSError, AuthError, ConfigError, RasterioError, OSError) as exc:
        print()
        print(f"FAILED while {stage}: {exc}", file=sys.stderr)
        generated_at = _now()
        failure_path = _write_failure_manifest(
            manifest_dir,
            stage=stage,
            error=str(exc),
            request=request,
            task_id=task_id,
            generated_at=generated_at,
        )
        if failure_path is not None:
            print(f"Failure recorded in: {failure_path.as_posix()}", file=sys.stderr)
        if task_id is not None:
            print(
                f"The task id {task_id} may still be usable: it can be inspected at "
                f"https://appeears.earthdatacloud.nasa.gov/task/{task_id}",
                file=sys.stderr,
            )
        return 1

    print()
    print(RULE)
    print("Summary")
    print(RULE)
    print(f"  Task ID  : {task_id}")
    print(f"  Files    : {len(records)} for {len(LAYERS)} layers, {_human_bytes(total_bytes)}")
    print(f"  Manifest : {path.as_posix()}")
    print("  Raw files were verified in place and never overwritten.")
    print(RULE)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
