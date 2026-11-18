"""Tests for the atomic JSON writer shared by manifests and acquisition records.

``write_json_atomic`` exists for one reason: a JSON file on disk should either
be the whole document or not be there at all. A half-written manifest still
parses up to the cut-off point, so a downstream reader has no way to tell a
complete record from a truncated one. These tests pin the mechanics that make
that promise true - the temporary file, the rename, the cleanup on failure -
plus the formatting choices that keep diffs readable.

The failure-path test matters most: if serialisation raises, no partial file
may be left at the destination under any name.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from terramind.acquisition.config import REPO_ROOT
from terramind.acquisition.manifest import DEFAULT_MANIFEST_DIR, write_json_atomic


def _temp_files(directory: Path) -> list[Path]:
    """Any leftover temporary file the writer may have abandoned."""
    return sorted(directory.glob(".*.tmp"))


def test_write_json_atomic_creates_missing_parent_directories(tmp_path: Path) -> None:
    destination = tmp_path / "data" / "interim" / "manifests" / "record.json"

    written = write_json_atomic({"a": 1}, destination)

    assert written == destination
    assert destination.is_file()


def test_write_json_atomic_accepts_a_string_path(tmp_path: Path) -> None:
    destination = tmp_path / "record.json"

    write_json_atomic({"a": 1}, str(destination))  # type: ignore[arg-type]

    assert destination.is_file()


def test_write_json_atomic_formats_with_two_space_indent_and_a_trailing_newline(
    tmp_path: Path,
) -> None:
    destination = tmp_path / "record.json"

    write_json_atomic({"source": "cmr", "count": 2}, destination)

    text = destination.read_text(encoding="utf-8")
    assert text == '{\n  "source": "cmr",\n  "count": 2\n}\n'
    assert text.endswith("\n")
    # A trailing newline plus exactly one blank-free document round-trips.
    assert json.loads(text) == {"source": "cmr", "count": 2}


def test_write_json_atomic_keeps_non_ascii_readable(tmp_path: Path) -> None:
    destination = tmp_path / "record.json"

    write_json_atomic({"region": "Gujarāt", "unit": "°C"}, destination)

    text = destination.read_text(encoding="utf-8")
    assert "Gujarāt" in text
    assert "°C" in text
    assert "\\u" not in text, "ensure_ascii=False keeps names readable in review"


def test_write_json_atomic_preserves_key_order(tmp_path: Path) -> None:
    destination = tmp_path / "record.json"

    write_json_atomic({"z": 1, "a": 2, "m": 3}, destination)

    assert list(json.loads(destination.read_text(encoding="utf-8"))) == ["z", "a", "m"]


def test_write_json_atomic_writes_lf_line_endings_even_on_windows(tmp_path: Path) -> None:
    destination = tmp_path / "record.json"

    write_json_atomic({"a": 1, "b": 2}, destination)

    raw = destination.read_bytes()
    assert b"\r\n" not in raw, "CRLF would make committed manifests differ per platform"
    assert raw.count(b"\n") == 4


def test_write_json_atomic_leaves_no_temporary_file_behind(tmp_path: Path) -> None:
    destination = tmp_path / "record.json"

    write_json_atomic({"a": 1}, destination)

    assert _temp_files(tmp_path) == []
    assert sorted(entry.name for entry in tmp_path.iterdir()) == ["record.json"]


def test_write_json_atomic_replaces_an_existing_file(tmp_path: Path) -> None:
    destination = tmp_path / "record.json"
    destination.write_text('{"old": true}\n', encoding="utf-8")

    write_json_atomic({"new": True}, destination)

    assert json.loads(destination.read_text(encoding="utf-8")) == {"new": True}
    assert _temp_files(tmp_path) == []


def test_write_json_atomic_raises_type_error_and_leaves_no_file(tmp_path: Path) -> None:
    destination = tmp_path / "nested" / "record.json"

    with pytest.raises(TypeError):
        write_json_atomic({"payload": object()}, destination)

    assert not destination.exists()
    assert _temp_files(destination.parent) == []


def test_write_json_atomic_does_not_touch_an_existing_file_when_serialisation_fails(
    tmp_path: Path,
) -> None:
    destination = tmp_path / "record.json"
    original = '{"kept": "as-is"}\n'
    destination.write_text(original, encoding="utf-8")

    with pytest.raises(TypeError):
        write_json_atomic({"payload": object()}, destination)

    assert destination.read_text(encoding="utf-8") == original


def test_default_manifest_dir_matches_the_documented_storage_location() -> None:
    assert DEFAULT_MANIFEST_DIR == REPO_ROOT / "data" / "interim" / "manifests"
    assert DEFAULT_MANIFEST_DIR.is_absolute()
