"""Tests for the MODIS pilot acquisition script, with all of NASA faked.

``scripts/`` is not an importable package, so the script is loaded by path: the
object under test is the same file a person runs from the terminal.

What is real here and what is not
---------------------------------
Real: argument parsing, the request that would be sent to AppEEARS, the
control flow of all six stages, the refusal to overwrite raw files, the raster
metadata reader (against genuine GeoTIFFs written by rasterio) and the manifest
writer.

Faked: the AppEEARS HTTP endpoints and the credential loader. Nothing contacts
NASA and no test needs an Earthdata account.

The GeoTIFFs are staged before a bundle is described, so the SHA-256 that the
fake bundle publishes is the true hash of the bytes that get "downloaded". A
test that claimed integrity checking while handing over an invented hash would
prove nothing.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from terramind.acquisition.appeears import AppEEARSLayer
from terramind.acquisition.appeears_task import AuthToken, BundleFile, TaskSubmission
from terramind.acquisition.config import ConfigError
from terramind.acquisition.errors import AppEEARSError

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = PROJECT_ROOT / "scripts" / "acquire_modis_pilot.py"
DATA_CONFIG = PROJECT_ROOT / "configs" / "data.yaml"

NDVI_LAYER = "_250m_16_days_NDVI"
QA_LAYER = "_250m_16_days_VI_Quality"

#: Bundle entries as AppEEARS actually spells them (read from a live bundle on
#: 2026-11-17): the whole bundle sits under a folder named after the product and
#: its day-of-year window, and every file repeats the product with a *double*
#: underscore before the layer name.
BUNDLE_PREFIX = "MOD13Q1.061_2023137_to_2023181"
NDVI_FILE = "MOD13Q1.061__250m_16_days_NDVI_20230610T000000_aid0001.tif"
QA_FILE = "MOD13Q1.061__250m_16_days_VI_Quality_20230610T000000_aid0001.tif"
NDVI_BUNDLE_NAME = f"{BUNDLE_PREFIX}/{NDVI_FILE}"
QA_BUNDLE_NAME = f"{BUNDLE_PREFIX}/{QA_FILE}"


@pytest.fixture(scope="module")
def pilot() -> ModuleType:
    """Load ``scripts/acquire_modis_pilot.py`` as a module, exactly as written."""
    assert SCRIPT.is_file(), f"missing: {SCRIPT}"
    spec = importlib.util.spec_from_file_location("terramind_acquire_pilot", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # ``from __future__ import annotations`` plus a dataclass means the module
    # must be reachable in ``sys.modules`` while its body executes.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write_geotiff(path: Path, *, dtype: str = "int16", nodata: float = -3000.0) -> None:
    """Write a tiny but genuine GeoTIFF, so metadata is read from a real file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=4,
        height=3,
        count=1,
        dtype=dtype,
        crs="EPSG:4326",
        transform=from_origin(68.1, 24.7, 0.0025, 0.0025),
        nodata=nodata,
    ) as sink:
        # rasterio needs an array-like buffer, not a nested Python list.
        sink.write_band(1, np.arange(1, 13, dtype=np.dtype(dtype)).reshape(3, 4))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@dataclass
class Staged:
    """A file waiting to be handed out by the fake bundle."""

    entry: BundleFile
    source: Path


@dataclass
class Calls:
    """Every outside action the script took, recorded instead of performed."""

    env_loads: int = 0
    layer_reads: int = 0
    logins: list[tuple[str, str]] = field(default_factory=list)
    submissions: list[Any] = field(default_factory=list)
    polls: int = 0
    bundle_lists: int = 0
    downloads: list[str] = field(default_factory=list)
    config_paths: list[Path | None] = field(default_factory=list)


def _layer(name: str, *, quality: bool) -> AppEEARSLayer:
    return AppEEARSLayer(
        name=name,
        description=f"fake {name}",
        output_type="float32" if not quality else "uint16",
        source_type="int16" if not quality else "uint16",
        scale_factor=None if quality else 0.0001,
        add_offset=0.0,
        fill_value=65535.0 if quality else -3000.0,
        valid_min=-0.2 if not quality else 0.0,
        valid_max=1.0 if not quality else 65534.0,
        units="NDVI" if not quality else "bit field",
        is_quality=quality,
        quality_layers=(),
    )


def _install(
    monkeypatch: pytest.MonkeyPatch,
    pilot: ModuleType,
    tmp_path: Path,
    *,
    layers: dict[str, AppEEARSLayer] | None = None,
    layer_error: Exception | None = None,
    config_error: Exception | None = None,
    with_credentials: bool = True,
) -> tuple[Calls, list[Staged]]:
    """Replace every external touchpoint and return the call log plus the bundle."""
    calls = Calls()
    # Capture the real loader before patching the module attribute, otherwise
    # the fake would call itself.
    real_load_config = pilot.load_data_config

    def fake_load_env_file(path: Path | None = None) -> bool:
        calls.env_loads += 1
        return True

    def fake_load_config(path: Path | None = None) -> Any:
        calls.config_paths.append(path)
        if config_error is not None:
            raise config_error
        return real_load_config(DATA_CONFIG)

    def fake_fetch_layers(product: str, *, timeout: float = 60.0) -> dict[str, AppEEARSLayer]:
        calls.layer_reads += 1
        assert product == "MOD13Q1.061"
        if layer_error is not None:
            raise layer_error
        return (
            layers
            if layers is not None
            else {
                NDVI_LAYER: _layer(NDVI_LAYER, quality=False),
                QA_LAYER: _layer(QA_LAYER, quality=True),
            }
        )

    def fake_login(username: str, password: str, **kwargs: Any) -> AuthToken:
        calls.logins.append((username, password))
        return AuthToken("fake-token", token_type="Bearer", expiration="2026-11-19T00:00:00")

    def fake_submit_task(request: Any, token: AuthToken, **kwargs: Any) -> TaskSubmission:
        calls.submissions.append(request)
        return TaskSubmission(task_id="task-abc123", status="pending", location="/api/status/x")

    def fake_wait_for_task(
        task_id: str, token: AuthToken, *, on_poll: Any = None, **kwargs: Any
    ) -> dict[str, Any]:
        calls.polls += 1
        if on_poll is not None:
            on_poll("pending")
            on_poll("processing")
            on_poll("done")
        return {"task_id": task_id, "status": "done", "summary": None}

    staging = tmp_path / "staging"
    _write_geotiff(staging / NDVI_FILE)
    _write_geotiff(staging / QA_FILE, dtype="uint16", nodata=65535.0)
    staged = [
        Staged(
            entry=BundleFile(
                file_id="file-ndvi",
                file_name=NDVI_BUNDLE_NAME,
                file_size=(staging / NDVI_FILE).stat().st_size,
                file_type="tif",
                sha256=_sha256(staging / NDVI_FILE),
            ),
            source=staging / NDVI_FILE,
        ),
        Staged(
            entry=BundleFile(
                file_id="file-qa",
                file_name=QA_BUNDLE_NAME,
                file_size=(staging / QA_FILE).stat().st_size,
                file_type="tif",
                sha256=_sha256(staging / QA_FILE),
            ),
            source=staging / QA_FILE,
        ),
    ]

    def fake_list_bundle(task_id: str, token: AuthToken, **kwargs: Any) -> list[BundleFile]:
        calls.bundle_lists += 1
        return [item.entry for item in staged]

    def fake_download(
        task_id: str,
        entry: BundleFile,
        destination: Path,
        token: AuthToken,
        **kwargs: Any,
    ) -> Path:
        calls.downloads.append(entry.file_name)
        match = next(item for item in staged if item.entry.file_id == entry.file_id)
        assert not destination.exists(), "the script must not ask to overwrite a raw file"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(match.source.read_bytes())
        return destination

    monkeypatch.setattr(pilot, "load_env_file", fake_load_env_file)
    monkeypatch.setattr(pilot, "load_data_config", fake_load_config)
    monkeypatch.setattr(pilot, "fetch_layers", fake_fetch_layers)
    monkeypatch.setattr(pilot, "login", fake_login)
    monkeypatch.setattr(pilot, "submit_task", fake_submit_task)
    monkeypatch.setattr(pilot, "wait_for_task", fake_wait_for_task)
    monkeypatch.setattr(pilot, "list_bundle", fake_list_bundle)
    monkeypatch.setattr(pilot, "download_bundle_file", fake_download)

    for name in ("EARTHDATA_USERNAME", "EARTHDATA_PASSWORD"):
        if with_credentials:
            monkeypatch.setenv(name, "tester")
            monkeypatch.setenv("EARTHDATA_PASSWORD", "secret-value")
        else:
            monkeypatch.delenv(name, raising=False)

    return calls, staged


def _argv(tmp_path: Path, *extra: str) -> list[str]:
    return [
        "--output-root",
        str(tmp_path / "raw"),
        "--manifest-dir",
        str(tmp_path / "manifests"),
        *extra,
    ]


def test_dry_run_prints_the_exact_request_and_reads_no_credentials(
    pilot: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls, _ = _install(monkeypatch, pilot, tmp_path)

    assert pilot.main(["--dry-run"]) == 0
    printed = capsys.readouterr().out
    payload = json.loads(printed.split("DRY RUN", 1)[1].split("=" * 72, 1)[1])

    assert payload["task_type"] == "area"
    assert payload["task_name"] == "terramind_modis_pilot_2023_06"
    assert [layer["layer"] for layer in payload["params"]["layers"]] == [NDVI_LAYER, QA_LAYER]
    assert {layer["product"] for layer in payload["params"]["layers"]} == {"MOD13Q1.061"}
    assert payload["params"]["dates"] == [{"startDate": "06-01-2023", "endDate": "06-30-2023"}]
    assert payload["params"]["output"] == {
        "format": {"type": "geotiff", "filename_date": "calendar"},
        "projection": "native",
    }

    ring = payload["params"]["geo"]["features"][0]["geometry"]["coordinates"][0]
    assert ring[0] == ring[-1], "the polygon must be closed"
    assert ring == [[68.1, 20.1], [74.5, 20.1], [74.5, 24.7], [68.1, 24.7], [68.1, 20.1]]

    assert calls.env_loads == 0, "a dry run must not touch credentials"
    assert calls.logins == []
    assert calls.submissions == []
    assert not (tmp_path / "raw").exists()


@pytest.mark.parametrize(
    "flag, value",
    [("--timeout", "0"), ("--task-timeout", "-1"), ("--poll-interval", "0")],
)
def test_non_positive_timings_are_rejected_before_anything_else(
    pilot: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    flag: str,
    value: str,
) -> None:
    calls, _ = _install(monkeypatch, pilot, tmp_path)

    assert pilot.main(_argv(tmp_path, flag, value)) == 2
    assert "must be positive" in capsys.readouterr().err
    assert calls.config_paths == []
    assert calls.env_loads == 0


def test_full_run_downloads_both_layers_and_records_a_manifest(
    pilot: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls, _ = _install(monkeypatch, pilot, tmp_path)

    assert pilot.main(_argv(tmp_path)) == 0
    out = capsys.readouterr().out

    ndvi_dir = tmp_path / "raw" / "modis" / "MOD13Q1" / "2023" / "06" / "NDVI"
    qa_dir = tmp_path / "raw" / "modis" / "MOD13Q1" / "2023" / "06" / "QA"
    assert (ndvi_dir / NDVI_FILE).is_file()
    assert (qa_dir / QA_FILE).is_file()
    assert not (ndvi_dir / BUNDLE_PREFIX).exists(), (
        "the bundle's folder prefix must not become a nested directory"
    )

    assert calls.logins == [("tester", "secret-value")]
    assert len(calls.submissions) == 1
    assert calls.submissions[0].product == "MOD13Q1.061"
    assert calls.submissions[0].layers == (NDVI_LAYER, QA_LAYER)
    assert calls.polls == 1
    assert sorted(calls.downloads) == sorted([NDVI_BUNDLE_NAME, QA_BUNDLE_NAME])

    manifests = sorted((tmp_path / "manifests").glob("acquire__modis_mod13q1__*.json"))
    assert len(manifests) == 1
    payload = json.loads(manifests[0].read_text(encoding="utf-8"))

    assert payload["status"] == "ok"
    assert payload["product"] == "MOD13Q1.061"
    assert payload["task"]["task_id"] == "task-abc123"
    assert payload["task"]["statuses_seen"] == ["pending", "processing", "done"]
    assert payload["requested_layers"] == [NDVI_LAYER, QA_LAYER]
    assert payload["date_range"]["start"] == "2023-06-01"
    assert payload["date_range"]["end"] == "2023-06-30"
    assert payload["bounding_box"] == [68.1, 20.1, 74.5, 24.7]
    assert payload["output"]["resampling"].startswith("none")

    assert len(payload["files"]) == 2
    for record in payload["files"]:
        assert record["local_path"].rsplit("/", 1)[-1] == record["file_name"].rsplit("/", 1)[-1]
        assert record["sha256_matches_bundle"] is True
        assert record["reused_existing_file"] is False
        assert record["size_bytes"] > 0
        raster = record["raster"]
        assert raster["driver"] == "GTiff"
        assert (raster["width"], raster["height"]) == (4, 3)
        assert raster["crs_epsg"] == 4326
        assert raster["crs_is_geographic"] is True
        assert raster["band_count"] == 1
        assert raster["pixel_size"] == [0.0025, 0.0025]
        assert raster["bounds"]["left"] == pytest.approx(68.1)
        assert raster["bounds"]["top"] == pytest.approx(24.7)

    assert payload["total_size_bytes"] == sum(item["size_bytes"] for item in payload["files"])
    assert payload["layer_metadata"][NDVI_LAYER]["scale_factor"] == 0.0001
    assert payload["layer_metadata"][QA_LAYER]["is_quality"] is True
    assert "task-abc123" in out
    assert "secret-value" not in out
    assert "secret-value" not in json.dumps(payload)


def test_an_unreadable_catalogue_stops_before_any_task_is_submitted(
    pilot: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls, _ = _install(
        monkeypatch, pilot, tmp_path, layer_error=AppEEARSError("catalogue is down")
    )

    assert pilot.main(_argv(tmp_path)) == 1
    assert "catalogue is down" in capsys.readouterr().err
    assert calls.logins == []
    assert calls.submissions == []
    assert calls.downloads == []

    manifests = sorted((tmp_path / "manifests").glob("*.json"))
    assert len(manifests) == 1
    payload = json.loads(manifests[0].read_text(encoding="utf-8"))
    assert payload["status"] == "failed"
    assert payload["stage"] == "layer metadata check"
    assert payload["task_id"] is None
    assert payload["request"]["params"]["layers"][0]["layer"] == NDVI_LAYER


def test_a_missing_layer_in_the_catalogue_names_the_available_ones(
    pilot: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls, _ = _install(
        monkeypatch, pilot, tmp_path, layers={NDVI_LAYER: _layer(NDVI_LAYER, quality=False)}
    )

    assert pilot.main(_argv(tmp_path)) == 1
    err = capsys.readouterr().err
    assert QA_LAYER in err
    assert NDVI_LAYER in err
    assert calls.submissions == []


def test_an_existing_file_with_a_matching_hash_is_reused_not_refetched(
    pilot: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls, staged = _install(monkeypatch, pilot, tmp_path)

    ndvi_dir = tmp_path / "raw" / "modis" / "MOD13Q1" / "2023" / "06" / "NDVI"
    ndvi_dir.mkdir(parents=True)
    pre_existing = ndvi_dir / NDVI_FILE
    pre_existing.write_bytes(staged[0].source.read_bytes())

    assert pilot.main(_argv(tmp_path)) == 0
    assert calls.downloads == [QA_BUNDLE_NAME], "the verified local copy must not be fetched again"

    payload = json.loads(
        next((tmp_path / "manifests").glob("acquire__modis_mod13q1__*.json")).read_text(
            encoding="utf-8"
        )
    )
    reused = {item["file_name"]: item["reused_existing_file"] for item in payload["files"]}
    assert reused[NDVI_BUNDLE_NAME] is True
    assert reused[QA_BUNDLE_NAME] is False
    assert "hash verified" in capsys.readouterr().out


def test_an_existing_file_with_a_different_hash_is_never_overwritten(
    pilot: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls, _ = _install(monkeypatch, pilot, tmp_path)

    ndvi_dir = tmp_path / "raw" / "modis" / "MOD13Q1" / "2023" / "06" / "NDVI"
    ndvi_dir.mkdir(parents=True)
    pre_existing = ndvi_dir / NDVI_FILE
    pre_existing.write_bytes(b"a previous, different acquisition")

    assert pilot.main(_argv(tmp_path)) == 1
    assert "refusing to overwrite" in capsys.readouterr().err
    assert pre_existing.read_bytes() == b"a previous, different acquisition"
    assert calls.downloads == []

    payload = json.loads(next((tmp_path / "manifests").glob("*.json")).read_text(encoding="utf-8"))
    assert payload["status"] == "failed"
    assert payload["stage"] == "download"
    assert payload["task_id"] == "task-abc123"


def test_resuming_a_finished_task_skips_submission_and_downloads_its_bundle(
    pilot: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A task that already ran must be picked up, never submitted a second time."""
    calls, _ = _install(monkeypatch, pilot, tmp_path)
    existing = "4b439cea-8785-4235-9218-0aa1b5bc45f8"

    assert pilot.main(_argv(tmp_path, "--task-id", existing)) == 0
    out = capsys.readouterr().out

    assert calls.submissions == [], "resuming must not create another extraction job"
    assert len(calls.logins) == 1, "a bearer token is still needed to read the task"
    assert calls.polls == 1
    assert sorted(calls.downloads) == sorted([NDVI_BUNDLE_NAME, QA_BUNDLE_NAME])

    payload = json.loads(
        next((tmp_path / "manifests").glob("acquire__modis_mod13q1__*.json")).read_text(
            encoding="utf-8"
        )
    )
    assert payload["status"] == "ok"
    assert payload["task"]["task_id"] == existing
    assert payload["task"]["resumed"] is True
    assert "original submission was made by an earlier run" in payload["request_note"]
    assert existing in out


def test_a_fresh_run_is_flagged_as_not_resumed(
    pilot: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install(monkeypatch, pilot, tmp_path)

    assert pilot.main(_argv(tmp_path)) == 0

    payload = json.loads(
        next((tmp_path / "manifests").glob("acquire__modis_mod13q1__*.json")).read_text(
            encoding="utf-8"
        )
    )
    assert payload["task"]["resumed"] is False
    assert payload["request_note"].startswith("The exact body sent")


def test_missing_credentials_fail_without_attempting_a_login(
    pilot: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls, _ = _install(monkeypatch, pilot, tmp_path, with_credentials=False)

    assert pilot.main(_argv(tmp_path)) == 1
    err = capsys.readouterr().err
    assert "EARTHDATA_USERNAME" in err
    assert "EARTHDATA_PASSWORD" in err
    assert calls.logins == []
    assert calls.layer_reads == 0
    assert not (tmp_path / "manifests").exists()


def test_an_unreadable_config_exits_one_before_any_display(
    pilot: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls, _ = _install(monkeypatch, pilot, tmp_path, config_error=ConfigError("no data.yaml"))

    assert pilot.main(_argv(tmp_path)) == 1
    assert "no data.yaml" in capsys.readouterr().err
    assert calls.env_loads == 0
    assert calls.submissions == []


def test_the_pilot_window_is_june_2023_and_does_not_come_from_the_config(
    pilot: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The config's three-month ``temporal`` block must never widen this request."""
    _install(monkeypatch, pilot, tmp_path)
    config = pilot.load_data_config(DATA_CONFIG)
    request = pilot._build_request(config, "terramind_modis_pilot_2023_06")

    assert (request.start.isoformat(), request.end.isoformat()) == ("2023-06-01", "2023-06-30")
    assert request.bbox == (68.1, 20.1, 74.5, 24.7)
    assert request.projection == "native"
    assert request.output_format == "geotiff"
    assert request.layers == (NDVI_LAYER, QA_LAYER)
    assert isinstance(request.layers, tuple) and isinstance(request.layers, Sequence)
