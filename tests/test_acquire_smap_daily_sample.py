"""Tests for the SMAP L4 daily-sample acquisition script, with NASA faked.

``scripts/`` is not an importable package, so the script is loaded by path: the
object under test is the same file a person runs from the terminal.

What is real here and what is not
---------------------------------
Real: argument parsing, the configuration loader, the approved-scope gate,
granule selection and temporal checking (the genuine
:func:`terramind.acquisition.smap.select_daily_sample` runs over the faked CMR
answer), the reuse decision, the single verification pass, the disk-space
abort, and the atomic manifest writer.

Faked: CMR's HTTP endpoints, the Earthdata credential loader, the download
transport and the free-space probe. Nothing contacts NASA and no test needs an
Earthdata account.

The CMR answer is deliberately realistic: 737 granules for the window, which is
eight sampling labels per day plus one extra evening granule, exactly the shape
the live catalogue showed in November 2026. Only the 92 granules at label
``103000`` may survive selection.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from terramind.acquisition.auth import AuthError, AuthResult
from terramind.acquisition.config import SearchWindow
from terramind.acquisition.download import DownloadResult
from terramind.acquisition.errors import DownloadError
from terramind.acquisition.models import GranuleRecord
from terramind.acquisition.smap import approved_window, expected_dates

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = PROJECT_ROOT / "scripts" / "acquire_smap_daily_sample.py"
DATA_CONFIG = PROJECT_ROOT / "configs" / "data.yaml"

GRANULE_PREFIX = "SMAP_L4_SM_gph_"
APPROVED_LABEL = "103000"

#: Every label the catalogue produces each day, 3-hourly from 01:30 UTC.
ALL_LABELS = ("013000", "043000", "073000", "103000", "133000", "163000", "193000", "223000")

#: One granule's CMR size in MiB. Round-trips through the script's parser to
#: 152,469,351 bytes, which is the live mean for the approved sample.
PER_GRANULE_MIB = 152_469_351 / (1024 * 1024)
PER_GRANULE_BYTES = 152_469_351

HDF5_SIGNATURE = b"\x89HDF\r\n\x1a\n"
GIB = 1024**3


@pytest.fixture(scope="module")
def script() -> ModuleType:
    """Load ``scripts/acquire_smap_daily_sample.py`` as a module, as written."""
    assert SCRIPT.is_file(), f"missing: {SCRIPT}"
    spec = importlib.util.spec_from_file_location("terramind_acquire_smap", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # ``from __future__ import annotations`` plus dataclasses means the module
    # must be reachable in ``sys.modules`` while its body executes.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# A realistic CMR answer
# ---------------------------------------------------------------------------


def _granule_id(compact: str, label: str, *, version: str = "Vv8010") -> str:
    return f"{GRANULE_PREFIX}{compact}T{label}_{version}_001.h5"


def _record(compact: str, label: str, *, version: str = "Vv8010") -> GranuleRecord:
    """One catalogue entry, shaped like the live legacy-echo response."""
    observation_date = f"{compact[0:4]}-{compact[4:6]}-{compact[6:8]}"
    # The label names the *end* of the previous three-hour window, so the
    # granule labelled 103000 covers 09:00-12:00 UTC.
    start_hour = (int(label[:2]) - 1) % 24
    begin = f"{observation_date}T{start_hour:02d}:00:00.000Z"
    end = f"{observation_date}T{(start_hour + 3) % 24:02d}:00:00.000Z"
    identifier = _granule_id(compact, label, version=version)
    return GranuleRecord(
        dataset_name="SMAP L4 Global 3-hourly 9 km Surface and Root Zone Soil Moisture",
        product_short_name="SPL4SMGP",
        collection_version="008",
        cmr_concept_id="C3480440870-NSIDC_CPRD",
        granule_id=identifier,
        observation_date=observation_date,
        temporal_range={"begin": begin, "end": end},
        spatial_extent=None,
        download_url=(
            "https://data.nsidc.earthdatacloud.nasa.gov/nsidc-cumulus-prod-protected/"
            f"SMAP/SPL4SMGP/008/{compact[0:4]}/{compact[4:6]}/{compact[6:8]}/{identifier}"
        ),
        access_metadata={"granule_concept_id": "G1234567890-NSIDC_CPRD"},
        file_format="h5",
        file_size_mb=PER_GRANULE_MIB,
        search_status="ok",
    )


def _records(*, skip: frozenset[tuple[str, str]] = frozenset()) -> list[GranuleRecord]:
    """737 records: eight labels a day, plus one drifting evening granule."""
    records: list[GranuleRecord] = []
    for day in expected_dates(approved_window()):
        compact = day.replace("-", "")
        for label in ALL_LABELS:
            if (compact, label) in skip:
                continue
            records.append(_record(compact, label))
    # NASA re-processed a single evening granule; the identifier differs, so it
    # is a distinct record and not a duplicate.
    if ("20230831", "223000") not in skip:
        records.append(_record("20230831", "223000", version="Vv8012"))
    return records


def _local_filename(compact: str, label: str = APPROVED_LABEL) -> str:
    return _granule_id(compact, label)


# ---------------------------------------------------------------------------
# Replacing every external touchpoint
# ---------------------------------------------------------------------------


@dataclass
class Calls:
    """Every outside action the script took, recorded instead of performed."""

    config_paths: list[Path | None] = field(default_factory=list)
    config: Any = None
    env_loads: int = 0
    auths: int = 0
    sessions: int = 0
    downloads: list[str] = field(default_factory=list)
    count_timeouts: list[float] = field(default_factory=list)
    search_limits: list[int] = field(default_factory=list)
    extracts: int = 0
    free_calls: int = 0


def _install(
    monkeypatch: pytest.MonkeyPatch,
    script: ModuleType,
    tmp_path: Path,
    *,
    records: list[GranuleRecord] | None = None,
    hits: int | None = None,
    disk_plan: list[int] | None = None,
    download_error: Exception | None = None,
    auth_error: Exception | None = None,
    config_window: SearchWindow | None = None,
) -> Calls:
    """Replace every external touchpoint and return the call log."""
    calls = Calls()
    catalogue = _records() if records is None else list(records)
    plan = [20 * GIB] if disk_plan is None else list(disk_plan)
    # Capture the real loader before patching the module attribute, otherwise
    # the fake would call itself.
    real_load_config = script.load_data_config

    def fake_load_config(path: Path | None = None) -> Any:
        calls.config_paths.append(path)
        base = real_load_config(DATA_CONFIG)
        updates: dict[str, Any] = {
            "storage": {
                **base.storage,
                "raw": str(tmp_path / "raw"),
                "manifests": str(tmp_path / "manifests"),
            }
        }
        if config_window is not None:
            updates["window"] = config_window
        calls.config = replace(base, **updates)
        return calls.config

    def fake_load_env_file(path: Path | None = None) -> bool:
        calls.env_loads += 1
        return True

    def fake_authenticate(*, persist: bool = False) -> AuthResult:
        calls.auths += 1
        if auth_error is not None:
            raise auth_error
        return AuthResult(username="tester", source="environment")

    def fake_count(
        dataset: Any,
        window: Any,
        bbox: Any,
        *,
        timeout: float = 60.0,
        session: Any = None,
    ) -> int:
        calls.count_timeouts.append(timeout)
        return len(catalogue) if hits is None else hits

    def fake_search(dataset: Any, window: Any, bbox: Any, *, limit: int) -> list[GranuleRecord]:
        calls.search_limits.append(limit)
        return list(catalogue)

    def fake_extract(granule: GranuleRecord, dataset: Any) -> GranuleRecord:
        calls.extracts += 1
        return granule

    def fake_free(path: Path) -> int:
        calls.free_calls += 1
        # Pop while more than one value remains, then repeat the last: a plan
        # can simulate the disk filling up and staying full.
        if len(plan) > 1:
            return plan.pop(0)
        return plan[0]

    def fake_download(
        url: str,
        destination: Path,
        session: Any,
        **kwargs: Any,
    ) -> DownloadResult:
        calls.downloads.append(url)
        if download_error is not None:
            raise download_error
        body = HDF5_SIGNATURE + b"\x00" * 64
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(body)
        return DownloadResult(
            path=destination,
            bytes_written=len(body),
            server_size=len(body),
            resumed=False,
            attempts=1,
            sha256=hashlib.sha256(body).hexdigest(),
        )

    def get_session() -> str:
        calls.sessions += 1
        return "fake-session"

    monkeypatch.setattr(script, "load_data_config", fake_load_config)
    monkeypatch.setattr(script, "load_env_file", fake_load_env_file)
    monkeypatch.setattr(script, "authenticate", fake_authenticate)
    monkeypatch.setattr(script, "count_granules", fake_count)
    monkeypatch.setattr(script, "search_granules", fake_search)
    monkeypatch.setattr(script, "extract_granule", fake_extract)
    monkeypatch.setattr(script, "free_disk_space", fake_free)
    monkeypatch.setattr(script, "download_file", fake_download)
    monkeypatch.setattr(
        script,
        "earthaccess",
        SimpleNamespace(get_requests_https_session=get_session),
    )
    return calls


def _argv(tmp_path: Path, *extra: str) -> list[str]:
    return [
        "--output-root",
        str(tmp_path / "raw"),
        "--manifest-dir",
        str(tmp_path / "manifests"),
        *extra,
    ]


def _manifest(tmp_path: Path) -> dict[str, Any]:
    files = sorted((tmp_path / "manifests").glob("acquire__smap_spl4smgp__*.json"))
    assert len(files) == 1, [path.name for path in files]
    return json.loads(files[0].read_text(encoding="utf-8"))


def _sha256_of_file(path: Path) -> str:
    """Hash a file by streaming it, independently of the code under test."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# The gate runs before any transfer
# ---------------------------------------------------------------------------


def test_dry_run_checks_the_gate_and_reads_no_credentials(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls = _install(monkeypatch, script, tmp_path)

    assert script.main(_argv(tmp_path, "--dry-run")) == 0
    out = capsys.readouterr().out

    assert "CMR hits for the window : 737" in out
    assert "At label 103000Z          : 92" in out
    assert "PASS: window, count, dates, total size and disk space all approved" in out
    assert "DRY RUN - no credentials read, no file written, nothing downloaded" in out

    assert calls.env_loads == 0, "a dry run must not touch credentials"
    assert calls.auths == 0
    assert calls.downloads == []
    assert calls.sessions == 0
    assert not (tmp_path / "raw").exists()
    assert not (tmp_path / "manifests").exists()


def test_short_selection_is_refused_before_anything_is_downloaded(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    skipped = frozenset({("20230831", APPROVED_LABEL)})
    calls = _install(monkeypatch, script, tmp_path, records=_records(skip=skipped))

    assert script.main(_argv(tmp_path)) == 1
    err = capsys.readouterr().err

    payload = _manifest(tmp_path)
    assert payload["status"] == "failed"
    assert payload["stage"] == "pre-download gate"
    error = payload["error"]
    assert "selection has 91 granules but the approved daily sample has 92" in error
    assert "approved date 2023-08-31 has no granule at label 103000" in error
    assert payload["selection"]["selected_count"] == 91
    assert payload["selection"]["missing_dates"] == ["2023-08-31"]
    assert payload["cmr_hits_at_run"] == 736

    assert "FAILED while pre-download gate:" in err
    assert calls.downloads == []
    assert calls.env_loads == 0
    assert not (tmp_path / "raw").exists()


def test_dry_run_refuses_when_disk_space_is_too_small(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls = _install(monkeypatch, script, tmp_path, disk_plan=[GIB])

    assert script.main(_argv(tmp_path, "--dry-run")) == 1
    err = capsys.readouterr().err

    payload = _manifest(tmp_path)
    assert payload["stage"] == "pre-download gate"
    assert "only 1073741824 bytes are free on the destination volume" in payload["error"]
    assert "FAILED while pre-download gate:" in err
    assert calls.free_calls == 1
    assert calls.env_loads == 0
    assert calls.downloads == []


def test_window_drift_is_refused_before_discovery(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    drifted = SearchWindow(start=date(2023, 6, 1), end=date(2023, 9, 30))
    calls = _install(monkeypatch, script, tmp_path, config_window=drifted)

    assert script.main(_argv(tmp_path)) == 2
    err = capsys.readouterr().err

    payload = _manifest(tmp_path)
    assert payload["status"] == "failed"
    assert payload["stage"] == "approved-scope check"
    assert "2023-09-30" in payload["error"]
    assert "2023-08-31" in payload["error"]
    assert "WINDOW DRIFT:" in err

    assert calls.count_timeouts == []
    assert calls.search_limits == []
    assert calls.env_loads == 0
    assert calls.downloads == []
    assert not (tmp_path / "raw").exists()


# ---------------------------------------------------------------------------
# The happy path
# ---------------------------------------------------------------------------


def test_full_run_downloads_and_verifies_all_92_granules(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls = _install(monkeypatch, script, tmp_path)

    assert script.main(_argv(tmp_path)) == 0
    out = capsys.readouterr().out

    raw_root = tmp_path / "raw" / "smap" / "SPL4SMGP" / "2023"
    files = sorted(raw_root.glob("*/*.h5"))
    assert len(files) == 92
    assert all(path.stat().st_size == 72 for path in files)
    assert (raw_root / "06" / _local_filename("20230601")).is_file()
    assert (raw_root / "08" / _local_filename("20230831")).is_file()

    assert calls.auths == 1
    assert calls.sessions == 1
    assert len(calls.downloads) == 92
    assert all(url.endswith(".h5") for url in calls.downloads)
    assert calls.free_calls == 93, "one gate probe plus one per downloaded granule"

    payload = _manifest(tmp_path)
    assert payload["status"] == "ok"
    assert payload["manifest_type"] == "acquisition"
    assert payload["product"] == "SPL4SMGP"
    assert payload["cmr_hits_at_run"] == 737
    assert payload["dataset"]["version"] == "008"
    assert payload["dataset"]["concept_id"] == "C3480440870-NSIDC_CPRD"

    assert payload["selection"]["selected_count"] == 92
    assert payload["selection"]["missing_dates"] == []
    assert payload["selection"]["sampling_label"] == APPROVED_LABEL
    assert payload["scope"]["sampling"]["window_utc"] == "09:00-12:00"
    assert payload["scope"]["bounding_box"] == [68.1, 20.1, 74.5, 24.7]

    assert payload["totals"]["selected"] == 92
    assert payload["totals"]["verified"] == 92
    assert payload["totals"]["downloaded"] == 92
    assert payload["totals"]["reused"] == 0
    assert payload["totals"]["failed"] == 0
    assert payload["totals"]["bytes_on_disk"] == 92 * 72

    assert payload["verification"]["verified_count"] == 92
    assert payload["verification"]["duplicate_granule_ids"] is False
    assert payload["verification"]["hdf5_signature_checked"] is True
    assert payload["verification"]["hdf5_science_variables_read"] is False

    assert payload["auth"] == {"source": "environment", "persisted": False}
    assert payload["disk"]["free_before_bytes"] == 20 * GIB
    assert payload["failures"] == []
    assert len(payload["granules"]) == 92
    assert all(entry["verified"] for entry in payload["granules"])

    assert "SMAP daily sample complete: all 92 granules present and verified." in out


def test_every_download_error_marks_the_run_failed(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _install(
        monkeypatch,
        script,
        tmp_path,
        download_error=DownloadError("connection reset by peer"),
    )

    assert script.main(_argv(tmp_path)) == 1
    captured = capsys.readouterr()
    err = captured.err

    payload = _manifest(tmp_path)
    assert payload["status"] == "failed"
    assert payload["totals"]["downloaded"] == 0
    assert payload["totals"]["verified"] == 0
    assert payload["totals"]["failed"] == 92
    assert payload["verification"]["verified_count"] == 0

    assert len(payload["failures"]) == 92
    assert {entry["reason"] for entry in payload["failures"]} == {"connection reset by peer"}
    assert all(not entry["verified"] for entry in payload["granules"])

    assert "SMAP daily sample INCOMPLETE" in captured.out
    assert "connection reset by peer" in err
    assert not (tmp_path / "raw").exists() or not any((tmp_path / "raw").rglob("*.h5"))


# ---------------------------------------------------------------------------
# Existing files are never overwritten
# ---------------------------------------------------------------------------


def test_existing_complete_file_is_reused_without_overwriting(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls = _install(monkeypatch, script, tmp_path)
    path = tmp_path / "raw" / "smap" / "SPL4SMGP" / "2023" / "06" / _local_filename("20230601")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        handle.write(HDF5_SIGNATURE)
        handle.truncate(PER_GRANULE_BYTES)
    expected_sha256 = _sha256_of_file(path)

    assert script.main(_argv(tmp_path)) == 0

    payload = _manifest(tmp_path)
    assert payload["status"] == "ok"
    assert payload["totals"]["reused"] == 1
    assert payload["totals"]["downloaded"] == 91
    assert payload["totals"]["verified"] == 92
    assert len(calls.downloads) == 91
    assert all("20230601T103000" not in url for url in calls.downloads)

    reused = [
        entry
        for entry in payload["granules"]
        if entry["granule_id"].startswith(f"{GRANULE_PREFIX}20230601")
    ]
    assert len(reused) == 1
    assert reused[0]["status"] == "reused"
    assert reused[0]["bytes_written"] == 0
    assert reused[0]["disk_size_bytes"] == PER_GRANULE_BYTES
    assert reused[0]["sha256"] == expected_sha256
    assert reused[0]["verified"] is True
    assert path.stat().st_size == PER_GRANULE_BYTES


def test_implausible_existing_file_is_rejected_and_left_untouched(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls = _install(monkeypatch, script, tmp_path)
    path = tmp_path / "raw" / "smap" / "SPL4SMGP" / "2023" / "06" / _local_filename("20230601")
    path.parent.mkdir(parents=True, exist_ok=True)
    original = b"x" * 1024
    path.write_bytes(original)

    assert script.main(_argv(tmp_path)) == 1

    payload = _manifest(tmp_path)
    assert payload["status"] == "failed"
    assert payload["totals"]["reused"] == 0
    assert payload["totals"]["downloaded"] == 91
    assert payload["totals"]["verified"] == 91
    assert payload["totals"]["failed"] == 1
    assert len(calls.downloads) == 91

    rejected = payload["failures"][0]
    assert rejected["observation_date"] == "2023-06-01"
    assert rejected["reason"].startswith("existing file rejected: existing file is 1024 bytes")
    assert "move it aside to download it again" in rejected["reason"]

    assert path.read_bytes() == original, "a rejected file must not be modified"


# ---------------------------------------------------------------------------
# Failure handling and argument validation
# ---------------------------------------------------------------------------


def test_authentication_failure_is_recorded_and_nothing_is_downloaded(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls = _install(
        monkeypatch,
        script,
        tmp_path,
        auth_error=AuthError("Earthdata rejected the credentials"),
    )

    assert script.main(_argv(tmp_path)) == 1
    err = capsys.readouterr().err

    payload = _manifest(tmp_path)
    assert payload["status"] == "failed"
    assert payload["stage"] == "authentication"
    assert "Earthdata rejected the credentials" in payload["error"]
    assert payload["selection"]["selected_count"] == 92

    assert calls.env_loads == 1
    assert calls.downloads == []
    assert "FAILED while authentication:" in err
    assert not (tmp_path / "raw").exists()


@pytest.mark.parametrize(
    ("flag", "value", "message"),
    [
        ("--timeout", "-1", "--timeout must be positive"),
        ("--retries", "0", "--retries must be at least 1"),
        ("--retry-delay", "-1", "--retry-delay must not be negative"),
    ],
)
def test_invalid_timings_are_rejected_before_the_config_is_read(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    flag: str,
    value: str,
    message: str,
) -> None:
    calls = _install(monkeypatch, script, tmp_path)

    assert script.main(_argv(tmp_path, f"{flag}={value}")) == 2
    assert message in capsys.readouterr().err
    assert calls.config_paths == []
    assert calls.env_loads == 0
    assert calls.downloads == []


def test_disk_exhaustion_mid_run_aborts_remaining_granules(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls = _install(
        monkeypatch,
        script,
        tmp_path,
        disk_plan=[20 * GIB, 20 * GIB, GIB - 1],
    )

    assert script.main(_argv(tmp_path)) == 1

    payload = _manifest(tmp_path)
    assert payload["status"] == "failed"
    assert payload["totals"]["downloaded"] == 1
    assert payload["totals"]["verified"] == 1
    assert payload["totals"]["failed"] == 91

    reason = "run aborted: free disk space fell below 1.00 GB"
    assert {entry["reason"] for entry in payload["failures"]} == {reason}
    assert calls.free_calls == 3, "the run must stop probing once it has aborted"
    assert len(calls.downloads) == 1


# ---------------------------------------------------------------------------
# Discovery wiring
# ---------------------------------------------------------------------------


def test_discovery_asks_cmr_for_the_whole_window_and_extracts_every_granule(
    script: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls = _install(monkeypatch, script, tmp_path)
    # Load the configuration the same way ``main`` does, so the fake exposes it.
    script.load_data_config(None)
    dataset = calls.config.dataset("smap_l4")
    window = approved_window()
    bbox = calls.config.region.search_bbox

    hits, records, selection = script._discover(dataset, window, bbox, timeout=12.5)

    assert hits == 737
    assert len(records) == 737
    assert selection.count == 92
    assert calls.count_timeouts == [12.5]
    assert calls.search_limits == [737], "the metadata request must cover every hit"
    assert calls.extracts == 737
    assert selection.dates[0] == "2023-06-01"
    assert selection.dates[-1] == "2023-08-31"
    assert all(granule.label == APPROVED_LABEL for granule in selection.granules)
    assert selection.missing_dates == ()
