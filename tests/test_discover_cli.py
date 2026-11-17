"""Tests for the discovery command line, with every network call replaced.

``scripts/`` is not an importable package, so the script is loaded by path.
That is the same file a person runs from the terminal, not a copy of it, so
these tests exercise the real argument parsing, the real control flow and the
real manifest writer.

What is stubbed is only the outside world: the four source helpers, the
credential loader and the config loader. Nothing here contacts NASA, and no
test needs a real Earthdata account.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType

import pytest

from terramind.acquisition.auth import AuthResult
from terramind.acquisition.config import ConfigError, DataConfig
from terramind.acquisition.errors import AppEEARSError, CMRError, PowerError

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = PROJECT_ROOT / "scripts" / "discover_datasets.py"
DATA_CONFIG = PROJECT_ROOT / "configs" / "data.yaml"


@pytest.fixture(scope="module")
def cli() -> ModuleType:
    """Load ``scripts/discover_datasets.py`` as a module, exactly as written."""
    assert SCRIPT.is_file(), f"missing: {SCRIPT}"
    spec = importlib.util.spec_from_file_location("terramind_discover_cli", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # A script module that uses ``from __future__ import annotations`` must be
    # reachable in ``sys.modules`` or dataclasses cannot resolve its own field
    # types while the module body executes.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def real_config(cli: ModuleType) -> DataConfig:
    """The genuine catalogue, so unknown keys fail the way they really do."""
    return cli.load_data_config(DATA_CONFIG)


@dataclass
class Calls:
    """Every side effect the CLI could have, recorded instead of performed."""

    env_loads: int = 0
    authentications: int = 0
    cmr: list[tuple[str, int]] = field(default_factory=list)
    power: int = 0
    appeears: int = 0
    config_paths: list[Path | None] = field(default_factory=list)


def _install(
    monkeypatch: pytest.MonkeyPatch,
    cli: ModuleType,
    real_config: DataConfig,
    *,
    failures: Mapping[str, Exception] | None = None,
    config_error: Exception | None = None,
) -> Calls:
    """Replace every external touchpoint and return the call log."""
    calls = Calls()
    errors = dict(failures or {})

    def fake_load_env_file() -> None:
        calls.env_loads += 1

    def fake_authenticate() -> AuthResult:
        calls.authentications += 1
        return AuthResult(username="piyuzz", source="environment")

    def fake_load_data_config(path: Path | None = None) -> DataConfig:
        calls.config_paths.append(path)
        if config_error is not None:
            raise config_error
        return real_config

    def fake_cmr(
        key: str,
        config: DataConfig,
        *,
        limit: int,
        timeout: float,
        output_dir: Path | None,
    ) -> tuple[Path, list[str]]:
        calls.cmr.append((key, limit))
        error = errors.get(key)
        if error is not None:
            raise error
        return Path(f"/manifests/{key}.json"), [f"  stub {key}"]

    def fake_power(
        config: DataConfig,
        *,
        timeout: float,
        output_dir: Path | None,
    ) -> tuple[Path, list[str]]:
        calls.power += 1
        error = errors.get("power")
        if error is not None:
            raise error
        return Path("/manifests/power.json"), ["  stub power"]

    def fake_appeears(
        config: DataConfig,
        *,
        timeout: float,
        output_dir: Path | None,
    ) -> tuple[Path, list[str]]:
        calls.appeears += 1
        error = errors.get("modis_mod13q1")
        if error is not None:
            raise error
        return Path("/manifests/modis_mod13q1.json"), ["  stub appeears"]

    monkeypatch.setattr(cli, "load_env_file", fake_load_env_file)
    monkeypatch.setattr(cli, "authenticate", fake_authenticate)
    monkeypatch.setattr(cli, "load_data_config", fake_load_data_config)
    monkeypatch.setattr(cli, "_discover_cmr_dataset", fake_cmr)
    monkeypatch.setattr(cli, "_discover_power", fake_power)
    monkeypatch.setattr(cli, "_discover_appeears", fake_appeears)
    return calls


def test_limit_below_one_is_rejected_before_any_credential_is_read(
    cli: ModuleType,
    real_config: DataConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls = _install(monkeypatch, cli, real_config)

    assert cli.main(["--limit", "0"]) == 2

    captured = capsys.readouterr()
    assert "--limit must be at least 1" in captured.err
    assert captured.out == ""
    assert calls.env_loads == 0
    assert calls.authentications == 0
    assert calls.config_paths == []


def test_an_unknown_dataset_is_skipped_and_the_run_fails(
    cli: ModuleType,
    real_config: DataConfig,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls = _install(monkeypatch, cli, real_config)

    assert cli.main(["--dataset", "not_a_dataset", "--output-dir", str(tmp_path)]) == 1

    captured = capsys.readouterr()
    assert "SKIPPED" in captured.out
    assert "unknown dataset 'not_a_dataset'" in captured.out
    assert "1 of 1 dataset(s) failed" in captured.out
    # A skipped dataset must not leave a manifest that looks like a real search.
    assert list(tmp_path.iterdir()) == []
    assert calls.cmr == []
    assert calls.power == 0
    assert calls.appeears == 0


def test_all_four_sources_are_discovered_with_one_authentication(
    cli: ModuleType,
    real_config: DataConfig,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls = _install(monkeypatch, cli, real_config)

    assert cli.main(["--output-dir", str(tmp_path)]) == 0

    captured = capsys.readouterr()
    assert "Credentials: authenticated as piyuzz (via environment)" in captured.out
    assert "All requested datasets were discovered. Nothing was downloaded." in captured.out
    assert "2 of 4" not in captured.out
    assert calls.env_loads == 1
    assert calls.authentications == 1
    assert [key for key, _ in calls.cmr] == ["imerg", "smap_l4"]
    assert calls.power == 1
    assert calls.appeears == 1


def test_only_the_requested_datasets_run(
    cli: ModuleType,
    real_config: DataConfig,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls = _install(monkeypatch, cli, real_config)

    argv = ["--dataset", "imerg", "--dataset", "power", "--output-dir", str(tmp_path)]
    assert cli.main(argv) == 0

    captured = capsys.readouterr()
    assert "Datasets requested: imerg, power" in captured.out
    assert calls.cmr == [("imerg", 5)]
    assert calls.power == 1
    assert calls.appeears == 0


def test_limit_is_forwarded_to_every_cmr_dataset(
    cli: ModuleType,
    real_config: DataConfig,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    calls = _install(monkeypatch, cli, real_config)

    assert cli.main(["--limit", "3", "--output-dir", str(tmp_path)]) == 0

    assert calls.cmr == [("imerg", 3), ("smap_l4", 3)]


def test_one_failing_source_is_recorded_and_does_not_hide_the_others(
    cli: ModuleType,
    real_config: DataConfig,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls = _install(
        monkeypatch,
        cli,
        real_config,
        failures={"smap_l4": CMRError("CMR returned HTTP 503")},
    )

    assert cli.main(["--output-dir", str(tmp_path)]) == 1

    captured = capsys.readouterr()
    assert "FAILED: CMR returned HTTP 503" in captured.out
    assert "OK    imerg" in captured.out
    assert "1 of 4 dataset(s) failed" in captured.out
    # The run continued past the failure instead of aborting.
    assert calls.power == 1
    assert calls.appeears == 1

    written = list(tmp_path.iterdir())
    assert len(written) == 1, f"expected one failure manifest, got {written}"
    payload = json.loads(written[0].read_text(encoding="utf-8"))
    assert payload["source"] == "discovery"
    assert payload["dataset_key"] == "smap_l4"
    assert payload["errors"] == ["CMR returned HTTP 503"]
    assert payload["result_count"] == 0


def test_a_broken_catalogue_stops_before_authentication(
    cli: ModuleType,
    real_config: DataConfig,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls = _install(
        monkeypatch,
        cli,
        real_config,
        config_error=ConfigError("missing key 'region'"),
    )

    assert cli.main([]) == 1

    captured = capsys.readouterr()
    assert "Cannot read configs/data.yaml: missing key 'region'" in captured.err
    assert calls.env_loads == 1
    assert calls.authentications == 0
    assert calls.cmr == []


@pytest.mark.parametrize(
    "error",
    [
        CMRError("count failed"),
        PowerError("POWER is unavailable"),
        AppEEARSError("catalogue is unavailable"),
    ],
)
def test_every_discovery_error_class_becomes_a_failure_manifest(
    error: Exception,
    cli: ModuleType,
    real_config: DataConfig,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    key = {
        CMRError: "imerg",
        PowerError: "power",
        AppEEARSError: "modis_mod13q1",
    }[type(error)]
    _install(monkeypatch, cli, real_config, failures={key: error})

    assert cli.main(["--dataset", key, "--output-dir", str(tmp_path)]) == 1

    written = list(tmp_path.iterdir())
    assert len(written) == 1
    payload = json.loads(written[0].read_text(encoding="utf-8"))
    assert payload["source"] == "discovery"
    assert payload["dataset_key"] == key
    assert payload["errors"] == [str(error)]
