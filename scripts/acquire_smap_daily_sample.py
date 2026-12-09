"""Acquire the approved SMAP L4 daily sample: SPL4SMGP v008, one granule per day.

Scope
-----
The 92 granules that carry the ``103000`` sampling label over the approved
window (2023-06-01 .. 2023-08-31). Nothing else: no other sampling window, no
anomaly calculation, no reprojection, no aggregation, no scientific
interpretation.

Why a daily *sample* and not the whole collection
-------------------------------------------------
SPL4SMGP is produced every three hours, so this window holds 8 granules per day
(737 in total, ~103.6 GiB). The approved sample keeps only the granule whose
file name carries ``T103000``, which covers 09:00-12:00 UTC. That single window
is the closest daily match to Gujarat's late-morning conditions and it reduces
the transfer to 92 granules (~13.06 GiB). See
``docs/proposals/smap-l4-daily-sample.md`` for the evidence behind the choice.

Order of operations, and why it matters
---------------------------------------
1. The approved window is compared against ``configs/data.yaml`` *before*
   anything else. A config edit that widens the window would otherwise turn
   this script into a 100 GiB download.
2. ``--dry-run`` discovers the granules anonymously, runs the full pre-download
   gate and stops *before* any credential is read.
3. A live run discovers, gates, authenticates, downloads, verifies, and writes
   the manifest.

The gate is a refusal, not a warning
------------------------------------
:func:`terramind.acquisition.smap.gate_failures` decides whether the live CMR
answer still matches the approved scope: right window, 92 granules, no missing
dates, total size within five percent, and enough free disk. Any failure stops
the run before a single byte is transferred.

Raw files are append-only
-------------------------
A file that already exists is never overwritten. It is accepted only if it is
non-empty and its size is plausible for the granule, and it is then hashed so
every granule in the manifest carries a checksum. ``existing="skip"`` is not
used because it compares the real byte count with CMR's whole-MiB estimate,
which would reject every genuinely complete file.

What this script deliberately does not claim
--------------------------------------------
It proves the *files* are intact: non-empty, the right size, an HDF5 container
signature, and a recorded SHA-256. ``h5py`` is not installed yet, so no science
variable is read here. Verifying the soil-moisture fields is a Phase 5 job.

Exit codes
----------
0   all 92 granules are present and verified.
1   anything failed; the failure is printed and recorded in a manifest.
2   bad command-line arguments, or the configured window drifted from the
    approved one.

Run with the project virtual environment, from the repository root::

    .\\.venv\\Scripts\\python.exe scripts\\acquire_smap_daily_sample.py --dry-run
    .\\.venv\\Scripts\\python.exe scripts\\acquire_smap_daily_sample.py
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import earthaccess

from terramind.acquisition.auth import AuthError, authenticate, load_env_file
from terramind.acquisition.cmr import count_granules, extract_granule, search_granules
from terramind.acquisition.config import (
    ConfigError,
    DatasetConfig,
    SearchWindow,
    load_data_config,
)
from terramind.acquisition.download import (
    SIZE_TOLERANCE_BYTES,
    DownloadResult,
    download_file,
    free_disk_space,
    sha256_file,
)
from terramind.acquisition.errors import (
    CMRError,
    DownloadAuthError,
    DownloadError,
    SmapSelectionError,
)
from terramind.acquisition.manifest import write_json_atomic
from terramind.acquisition.models import GranuleRecord
from terramind.acquisition.smap import (
    APPROVED_GRANULE_COUNT,
    SAMPLING_LABEL,
    SAMPLING_WINDOW_UTC,
    SmapGranule,
    SmapSelection,
    approved_window,
    destination_path,
    gate_failures,
    has_hdf5_signature,
    required_free_bytes,
    select_daily_sample,
    summarise_selection,
)

#: Key in ``configs/data.yaml``. Resolved at run time so the short name,
#: version and concept ID come from one reviewed place.
DATASET_KEY: str = "smap_l4"

#: Abort the download loop rather than fill the disk completely.
MIN_FREE_BYTES_DURING_RUN: int = 1024**3

RULE: str = "=" * 72


@dataclass(slots=True)
class GranuleOutcome:
    """What happened to one granule in this run."""

    granule: SmapGranule
    record: GranuleRecord
    path: Path
    status: str
    """``downloaded``, ``reused`` or ``failed``."""
    bytes_written: int
    """Bytes received in this run; 0 for a reused file."""
    disk_size_bytes: int
    server_size: int | None
    """``Content-Length`` of the response that produced the file, when known."""
    sha256: str | None
    attempts: int
    resumed: bool
    verified: bool = False
    failure_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        entry = dict(self.granule.to_dict())
        entry.update(
            {
                "status": self.status,
                "local_path": self.path.as_posix(),
                "bytes_written": self.bytes_written,
                "disk_size_bytes": self.disk_size_bytes,
                "server_size_bytes": self.server_size,
                "sha256": self.sha256,
                "attempts": self.attempts,
                "resumed": self.resumed,
                "verified": self.verified,
                "failure_reason": self.failure_reason,
                "spatial_extent": (
                    self.record.spatial_extent.to_dict()
                    if self.record.spatial_extent is not None
                    else None
                ),
                "access_metadata": dict(self.record.access_metadata),
            }
        )
        return entry


def _now() -> str:
    """Current UTC instant as ISO-8601, second resolution."""
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _stamp(moment: str) -> str:
    """Compact timestamp for filenames: ``20231118T101500Z``."""
    return datetime.fromisoformat(moment).strftime("%Y%m%dT%H%M%SZ")


def _human_bytes(count: int | float) -> str:
    """Render a byte count in the unit a person would use for it."""
    megabytes = float(count) / (1024.0 * 1024.0)
    if megabytes >= 1024.0:
        return f"{megabytes / 1024.0:.2f} GB"
    return f"{megabytes:.2f} MB"


def _manifest_path(directory: Path, generated_at: str) -> Path:
    return directory / f"acquire__smap_spl4smgp__{_stamp(generated_at)}.json"


def _dataset_block(dataset: DatasetConfig) -> dict[str, Any]:
    return {
        "short_name": dataset.short_name,
        "version": dataset.version,
        "concept_id": dataset.concept_id,
        "provider": dataset.provider,
        "key": DATASET_KEY,
        "collection_version": dataset.version,
    }


def _scope_block(window: SearchWindow, bbox: tuple[float, float, float, float]) -> dict[str, Any]:
    return {
        "window": {
            "start": window.start.isoformat(),
            "end": window.end.isoformat(),
            "cmr_temporal": window.cmr_temporal(),
        },
        "bounding_box": list(bbox),
        "bounding_box_reference": "WGS84 (min_lon, min_lat, max_lon, max_lat)",
        "sampling": {
            "label": SAMPLING_LABEL,
            "window_utc": SAMPLING_WINDOW_UTC,
            "rule": (
                "granule file-name clock equals window start plus 90 minutes, so "
                "T103000 is the 09:00-12:00 UTC window"
            ),
        },
    }


def _write_failure_manifest(
    directory: Path,
    *,
    stage: str,
    error: str,
    generated_at: str,
    dataset: DatasetConfig,
    window: SearchWindow,
    bbox: tuple[float, float, float, float],
    extra: dict[str, Any] | None = None,
) -> Path | None:
    """Record a failed run so the attempt is not silently lost."""
    payload: dict[str, Any] = {
        "manifest_type": "acquisition",
        "status": "failed",
        "source": "nsidc-cumulus",
        "service": "NSIDC Cumulus protected HTTPS download",
        "product": "SPL4SMGP",
        "dataset": _dataset_block(dataset),
        "stage": stage,
        "error": error,
        "scope": _scope_block(window, bbox),
        "generated_at": generated_at,
    }
    if extra:
        payload.update(extra)
    try:
        return write_json_atomic(payload, _manifest_path(directory, generated_at))
    except OSError as exc:
        print(f"  Could not write the failure manifest: {exc}", file=sys.stderr)
        return None


def _discover(
    dataset: DatasetConfig,
    window: SearchWindow,
    bbox: tuple[float, float, float, float],
    *,
    timeout: float,
) -> tuple[int, list[GranuleRecord], SmapSelection]:
    """Ask CMR for the window, then filter down to the approved daily sample."""
    hits = count_granules(dataset, window, bbox, timeout=timeout)
    # ``search_granules`` insists on a positive limit, and asking for zero
    # metadata is pointless: one request either answers the question or proves
    # the window is empty.
    records_raw = search_granules(dataset, window, bbox, limit=max(hits, 1))
    records = [extract_granule(granule, dataset) for granule in records_raw]
    selection = select_daily_sample(records, window)
    return hits, records, selection


def _verify(
    outcome: GranuleOutcome,
    *,
    tolerance: int = SIZE_TOLERANCE_BYTES,
) -> None:
    """Confirm an on-disk file is present, non-empty, plausible and HDF5.

    ``server_size`` wins when a download reported it, because that is the exact
    body length. The CMR estimate is only a tolerance-bounded stand-in.
    """
    path = outcome.path
    try:
        size = path.stat().st_size
    except OSError as exc:
        outcome.verified = False
        outcome.failure_reason = f"file is missing or unreadable: {exc}"
        return

    if size <= 0:
        outcome.verified = False
        outcome.failure_reason = "file is empty"
        return

    if outcome.server_size is not None:
        if size != outcome.server_size:
            outcome.verified = False
            outcome.failure_reason = (
                f"size {size} does not match the {outcome.server_size} bytes the server sent"
            )
            return
    elif abs(size - outcome.granule.size_bytes) > tolerance:
        outcome.verified = False
        outcome.failure_reason = (
            f"size {size} is not within {tolerance} bytes of the CMR estimate "
            f"{outcome.granule.size_bytes}"
        )
        return

    if not has_hdf5_signature(path):
        outcome.verified = False
        outcome.failure_reason = "file does not begin with the HDF5 signature"
        return

    outcome.verified = True
    outcome.failure_reason = None


def _failed(
    granule: SmapGranule,
    record: GranuleRecord,
    path: Path,
    reason: str,
) -> GranuleOutcome:
    return GranuleOutcome(
        granule=granule,
        record=record,
        path=path,
        status="failed",
        bytes_written=0,
        disk_size_bytes=0,
        server_size=None,
        sha256=None,
        attempts=0,
        resumed=False,
        verified=False,
        failure_reason=reason,
    )


def _reuse_decision(
    granule: SmapGranule,
    path: Path,
) -> tuple[int, str]:
    """Return ``(size, sha256)`` for an existing file, or raise ``DownloadError``."""
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise DownloadError(f"cannot stat existing file: {exc}") from exc
    if size <= 0:
        raise DownloadError("existing file is empty; it cannot be a complete granule")
    if abs(size - granule.size_bytes) > SIZE_TOLERANCE_BYTES:
        raise DownloadError(
            f"existing file is {size} bytes, which is not within "
            f"{SIZE_TOLERANCE_BYTES} bytes of the CMR estimate {granule.size_bytes}; "
            "move it aside to download it again"
        )
    return size, sha256_file(path)


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Download the approved SMAP L4 SPL4SMGP daily sample: the 92 granules "
            "at sampling label 103000 over 2023-06-01 .. 2023-08-31."
        )
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "discover the granules anonymously, print the selection and the gate "
            "result, then exit without reading credentials"
        ),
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
        "--timeout",
        type=float,
        default=120.0,
        help="per-request socket timeout in seconds, default 120",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=3,
        help="total attempts per granule, including the first, default 3",
    )
    parser.add_argument(
        "--retry-delay",
        type=float,
        default=5.0,
        help="base delay between attempts in seconds, default 5",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.timeout <= 0:
        print("--timeout must be positive", file=sys.stderr)
        return 2
    if args.retries < 1:
        print("--retries must be at least 1", file=sys.stderr)
        return 2
    if args.retry_delay < 0:
        print("--retry-delay must not be negative", file=sys.stderr)
        return 2

    try:
        config = load_data_config()
        dataset = config.dataset(DATASET_KEY)
    except ConfigError as exc:
        print(f"Cannot read configs/data.yaml: {exc}", file=sys.stderr)
        return 1

    window = config.window
    approved = approved_window()
    raw_root = args.output_root or Path(config.storage["raw"])
    manifest_dir = args.manifest_dir or Path(config.storage["manifests"])
    bbox = config.region.search_bbox

    print(RULE)
    print("TerraMind AI - Phase 4 SMAP L4 daily-sample acquisition (SPL4SMGP)")
    print(RULE)
    print(f"Collection : {dataset.short_name} v{dataset.version}")
    print(f"Concept ID : {dataset.concept_id}")
    print(f"Window     : {window.start.isoformat()} .. {window.end.isoformat()}")
    print(f"bbox       : {bbox}  (search envelope, not the Gujarat border)")
    print(f"Sample     : label {SAMPLING_LABEL}Z = {SAMPLING_WINDOW_UTC} UTC, one granule per day")
    print(f"Raw root   : {raw_root.as_posix()}")
    print(f"Manifests  : {manifest_dir.as_posix()}")

    if window != approved:
        message = (
            f"configs/data.yaml requests {window.start} .. {window.end}, but the "
            f"approved SMAP sample is {approved.start} .. {approved.end}. "
            "Refusing to download a different window."
        )
        print(f"\nWINDOW DRIFT: {message}", file=sys.stderr)
        generated_at = _now()
        path = _write_failure_manifest(
            manifest_dir,
            stage="approved-scope check",
            error=message,
            generated_at=generated_at,
            dataset=dataset,
            window=window,
            bbox=bbox,
        )
        if path is not None:
            print(f"Failure recorded in: {path.as_posix()}", file=sys.stderr)
        return 2

    stage = "discovery"
    generated_at = _now()
    hits = 0
    selection: SmapSelection | None = None
    records_by_id: dict[str, GranuleRecord] = {}
    try:
        print()
        print("[1/5] CMR discovery (anonymous catalogue read)")
        hits, records, selection = _discover(dataset, window, bbox, timeout=args.timeout)
        records_by_id = {record.granule_id: record for record in records}
        summary = summarise_selection(selection, window)
        print(f"  CMR hits for the window : {hits}")
        print(f"  Granule records read    : {len(records)}")
        print(f"  At label {SAMPLING_LABEL}Z          : {summary['selected_count']}")
        print(
            f"  Total estimate          : {_human_bytes(summary['selected_bytes'])}"
            f"  ({summary['selected_gib']:.3f} GiB)"
        )
        print(f"  First / last date       : {summary['first_date']} / {summary['last_date']}")
        if summary["missing_dates"]:
            print(f"  Missing dates           : {', '.join(summary['missing_dates'])}")
        for reason, count in summary["ignored"].items():
            print(f"  Ignored ({reason})       : {count}")

        stage = "pre-download gate"
        free_bytes = free_disk_space(raw_root)
        required = required_free_bytes(summary["selected_bytes"])
        print()
        print("[2/5] Pre-download gate")
        print(f"  Free disk now           : {_human_bytes(free_bytes)}")
        print(f"  Required for this run   : {_human_bytes(required)}")
        problems = gate_failures(selection, window, free_bytes=free_bytes)
        if problems:
            for problem in problems:
                print(f"  FAIL: {problem}")
            raise SmapSelectionError(
                "the live selection does not match the approved scope: " + "; ".join(problems)
            )
        print("  PASS: window, count, dates, total size and disk space all approved")
    except (CMRError, SmapSelectionError) as exc:
        print()
        print(f"FAILED while {stage}: {exc}", file=sys.stderr)
        generated_at = _now()
        extra: dict[str, Any] = {"cmr_hits_at_run": hits}
        if selection is not None:
            extra["selection"] = summarise_selection(selection, window)
        path = _write_failure_manifest(
            manifest_dir,
            stage=stage,
            error=str(exc),
            generated_at=generated_at,
            dataset=dataset,
            window=window,
            bbox=bbox,
            extra=extra,
        )
        if path is not None:
            print(f"Failure recorded in: {path.as_posix()}", file=sys.stderr)
        return 1

    # ``selection`` is assigned on every path that reaches here.
    assert selection is not None
    summary = summarise_selection(selection, window)

    if args.dry_run:
        print()
        print("DRY RUN - no credentials read, no file written, nothing downloaded")
        print("The selection above matches the approved sample; a live run would proceed.")
        print(RULE)
        return 0

    stage = "authentication"
    try:
        print()
        print("[3/5] NASA Earthdata authentication")
        load_env_file()
        auth = authenticate()
        print(f"  {auth}")
        session = earthaccess.get_requests_https_session()
    except AuthError as exc:
        print()
        print(f"FAILED while {stage}: {exc}", file=sys.stderr)
        generated_at = _now()
        path = _write_failure_manifest(
            manifest_dir,
            stage=stage,
            error=str(exc),
            generated_at=generated_at,
            dataset=dataset,
            window=window,
            bbox=bbox,
            extra={"selection": summary},
        )
        if path is not None:
            print(f"Failure recorded in: {path.as_posix()}", file=sys.stderr)
        return 1

    stage = "download"
    print()
    print(
        f"[4/5] Download and verification  ({selection.count} granules, "
        f"{_human_bytes(summary['selected_bytes'])})"
    )
    outcomes: dict[str, GranuleOutcome] = {}
    aborted: str | None = None

    for index, granule in enumerate(selection.granules, start=1):
        record = records_by_id[granule.granule_id]
        path = destination_path(raw_root, granule)
        prefix = f"  [{index:>3}/{selection.count}] {granule.observation_date}"

        if aborted is not None:
            outcomes[granule.granule_id] = _failed(granule, record, path, aborted)
            continue

        if free_disk_space(raw_root) < MIN_FREE_BYTES_DURING_RUN:
            aborted = (
                f"run aborted: free disk space fell below {_human_bytes(MIN_FREE_BYTES_DURING_RUN)}"
            )
            outcomes[granule.granule_id] = _failed(granule, record, path, aborted)
            print(f"{prefix}  SKIPPED - {aborted}")
            continue

        if path.exists():
            try:
                size, digest = _reuse_decision(granule, path)
            except (DownloadError, OSError) as exc:
                outcomes[granule.granule_id] = _failed(
                    granule, record, path, f"existing file rejected: {exc}"
                )
                print(f"{prefix}  FAILED - existing file rejected: {exc}")
                continue
            outcome = GranuleOutcome(
                granule=granule,
                record=record,
                path=path,
                status="reused",
                bytes_written=0,
                disk_size_bytes=size,
                server_size=None,
                sha256=digest,
                attempts=0,
                resumed=False,
            )
            outcomes[granule.granule_id] = outcome
            print(f"{prefix}  reused  {_human_bytes(size)}  sha256 {digest[:12]}")
            continue

        try:
            result: DownloadResult = download_file(
                granule.download_url,
                path,
                session,
                expected_size=granule.size_bytes,
                existing="error",
                max_attempts=args.retries,
                retry_delay=args.retry_delay,
                timeout=args.timeout,
            )
        except DownloadAuthError as exc:
            aborted = f"run aborted: download authentication failed: {exc}"
            outcomes[granule.granule_id] = _failed(granule, record, path, str(exc))
            print(f"{prefix}  FAILED - authentication: {exc}")
            continue
        except DownloadError as exc:
            outcomes[granule.granule_id] = _failed(granule, record, path, str(exc))
            print(f"{prefix}  FAILED - {exc}")
            continue

        outcome = GranuleOutcome(
            granule=granule,
            record=record,
            path=result.path,
            status="downloaded",
            bytes_written=result.bytes_written,
            disk_size_bytes=result.bytes_written,
            server_size=result.server_size,
            sha256=result.sha256,
            attempts=result.attempts,
            resumed=result.resumed,
        )
        outcomes[granule.granule_id] = outcome
        note = "resumed" if result.resumed else "downloaded"
        print(
            f"{prefix}  {note}  {_human_bytes(result.bytes_written)}"
            f"  attempt(s) {result.attempts}  sha256 {(result.sha256 or '')[:12]}"
        )

    # A single verification pass, so a file that was reused is checked by the
    # same rules as one that was just transferred.
    for outcome in outcomes.values():
        if outcome.status != "failed":
            _verify(outcome)

    verified = [outcome for outcome in outcomes.values() if outcome.verified]
    failed = [outcome for outcome in outcomes.values() if not outcome.verified]
    bytes_on_disk = sum(outcome.disk_size_bytes for outcome in verified)

    print()
    print("[5/5] Result")
    print(f"  Verified : {len(verified)}/{selection.count}")
    print(
        f"  Downloaded this run : {sum(1 for o in outcomes.values() if o.status == 'downloaded')}"
    )
    print(f"  Reused existing     : {sum(1 for o in outcomes.values() if o.status == 'reused')}")
    print(f"  Failed              : {len(failed)}")
    print(f"  On disk (verified)  : {_human_bytes(bytes_on_disk)}")

    missing_dates = list(selection.missing_dates)
    # Compare against the raw CMR result, not the selection: a healthy run reads
    # hundreds of granules (every sampling window) and keeps 92, so counting the
    # selected granules against the discovered ones would flag every good run.
    record_ids = [record.granule_id for record in records]
    duplicates = len(set(record_ids)) != len(record_ids)
    complete = (
        len(verified) == APPROVED_GRANULE_COUNT
        and not failed
        and not missing_dates
        and not duplicates
        and selection.count == APPROVED_GRANULE_COUNT
    )
    verification = {
        "expected_count": APPROVED_GRANULE_COUNT,
        "selected_count": selection.count,
        "verified_count": len(verified),
        "failed_count": len(failed),
        "duplicate_granule_ids": duplicates,
        "missing_dates": missing_dates,
        "bytes_on_disk": bytes_on_disk,
        "hdf5_signature_checked": True,
        "hdf5_science_variables_read": False,
        "hdf5_science_variables_note": (
            "h5py is not installed yet; only the eight-byte HDF5 signature, the "
            "byte count and a SHA-256 were checked. Reading the soil-moisture "
            "fields is a Phase 5 task."
        ),
    }

    generated_at = _now()
    failures = [
        {
            "granule_id": outcome.granule.granule_id,
            "observation_date": outcome.granule.observation_date,
            "reason": outcome.failure_reason,
        }
        for outcome in failed
    ]
    payload: dict[str, Any] = {
        "manifest_type": "acquisition",
        "status": "ok" if complete else "failed",
        "source": "nsidc-cumulus",
        "service": "NSIDC Cumulus protected HTTPS download",
        "product": "SPL4SMGP",
        "dataset": _dataset_block(dataset),
        "scope": _scope_block(window, bbox),
        "cmr_hits_at_run": hits,
        "selection": summary,
        "verification": verification,
        "totals": {
            "selected": selection.count,
            "verified": len(verified),
            "downloaded": sum(1 for o in outcomes.values() if o.status == "downloaded"),
            "reused": sum(1 for o in outcomes.values() if o.status == "reused"),
            "failed": len(failed),
            "bytes_written_this_run": sum(outcome.bytes_written for outcome in outcomes.values()),
            "bytes_on_disk": bytes_on_disk,
        },
        "disk": {
            "root": raw_root.as_posix(),
            "free_before_bytes": free_bytes,
            "required_before_bytes": required,
            "minimum_free_during_run_bytes": MIN_FREE_BYTES_DURING_RUN,
        },
        "auth": {"source": auth.source, "persisted": False},
        "failures": failures,
        "granules": [
            outcomes[granule.granule_id].to_dict()
            for granule in selection.granules
            if granule.granule_id in outcomes
        ],
        "notes": [
            "Files are stored unmodified; no reprojection, resampling or scaling was applied.",
            "The bounding box is a rectangle around Gujarat, not the state border.",
            "CMR granule sizes are rounded to whole MiB and are estimates, not checksums.",
            "SPL4SMGP is a model-and-assimilation product, so it is not an independent "
            "soil-moisture retrieval like the SMAP Level 2/3 radiometer products.",
        ],
        "generated_at": generated_at,
    }

    try:
        manifest_path = write_json_atomic(payload, _manifest_path(manifest_dir, generated_at))
    except OSError as exc:
        print(f"\nCould not write the acquisition manifest: {exc}", file=sys.stderr)
        return 1

    print(f"  Manifest : {manifest_path.as_posix()}")
    print(RULE)
    if complete:
        print("SMAP daily sample complete: all 92 granules present and verified.")
        return 0

    print("SMAP daily sample INCOMPLETE - see the failures above and in the manifest.")
    for failure in failures[:10]:
        print(f"  {failure['observation_date']}  {failure['reason']}", file=sys.stderr)
    if len(failures) > 10:
        print(f"  ... and {len(failures) - 10} more", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
