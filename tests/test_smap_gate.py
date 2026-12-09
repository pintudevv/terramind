"""Tests for the pre-download gate that guards the Phase 4 SMAP transfer.

The gate exists because "the CMR query worked" is not the same statement as
"these are the 92 granules that were approved". A single mistyped date, a
changed collection, or a nearly-full disk should stop the run while it is still
free to stop, not 13 GiB later.

Everything here is offline: selections are built from hand-written
:class:`~terramind.acquisition.models.GranuleRecord` objects using the same
factory shape as ``test_smap_selection.py``.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from terramind.acquisition.config import SearchWindow
from terramind.acquisition.models import GranuleRecord
from terramind.acquisition.smap import (
    APPROVED_END,
    APPROVED_GRANULE_COUNT,
    APPROVED_START,
    APPROVED_TOTAL_BYTES,
    DISK_HEADROOM_BYTES,
    DISK_OVERHEAD_FACTOR,
    GRANULE_PREFIX,
    HDF5_SIGNATURE,
    SAMPLING_LABEL,
    SmapSelection,
    approved_window,
    destination_path,
    expected_dates,
    gate_failures,
    has_hdf5_signature,
    required_free_bytes,
    select_daily_sample,
)

WINDOW = SearchWindow(start=APPROVED_START, end=APPROVED_END)

#: One granule's CMR size in MiB, chosen so 92 of them land on the approved total.
PER_GRANULE_MIB = 152_469_351 / (1024 * 1024)


def _record(granule_id: str, *, size_mb: float) -> GranuleRecord:
    observation_date = f"{granule_id[15:19]}-{granule_id[19:21]}-{granule_id[21:23]}"
    return GranuleRecord(
        dataset_name="SMAP L4 Global 3-hourly 9 km Surface and Root Zone Soil Moisture",
        product_short_name="SPL4SMGP",
        collection_version="008",
        cmr_concept_id="C3480440870-NSIDC_CPRD",
        granule_id=granule_id,
        observation_date=observation_date,
        temporal_range={
            "begin": f"{observation_date}T09:00:00.000Z",
            "end": f"{observation_date}T12:00:00.000Z",
        },
        spatial_extent=None,
        download_url=(
            "https://data.nsidc.earthdatacloud.nasa.gov/nsidc-cumulus-prod-protected/"
            f"SMAP/SPL4SMGP/008/{observation_date[0:4]}/{observation_date[5:7]}/"
            f"{observation_date[8:10]}/{granule_id}"
        ),
        access_metadata={"granule_concept_id": "G1234567890-NSIDC_CPRD"},
        file_format="h5",
        file_size_mb=size_mb,
        search_status="ok",
    )


def _selection(
    start: date = APPROVED_START,
    end: date = APPROVED_END,
    *,
    size_mb: float = PER_GRANULE_MIB,
) -> SmapSelection:
    """Build a selection covering ``start..end`` at the approved label."""
    records: list[GranuleRecord] = []
    cursor = start
    while cursor <= end:
        compact = cursor.strftime("%Y%m%d")
        granule_id = f"{GRANULE_PREFIX}{compact}T{SAMPLING_LABEL}_Vv8010_001.h5"
        records.append(_record(granule_id, size_mb=size_mb))
        cursor += timedelta(days=1)
    # Always select against the approved window so a deliberately truncated
    # record set shows up as missing dates, which is what the gate checks.
    return select_daily_sample(records, WINDOW)


def test_approved_window_is_the_three_month_phase4_agreement() -> None:
    window = approved_window()

    assert window.start == date(2023, 6, 1)
    assert window.end == date(2023, 8, 31)
    assert len(expected_dates(window)) == APPROVED_GRANULE_COUNT == 92


def test_gate_passes_for_the_approved_selection() -> None:
    selection = _selection()

    assert selection.count == APPROVED_GRANULE_COUNT
    assert gate_failures(selection, WINDOW) == []


def test_gate_passes_with_enough_disk_space() -> None:
    selection = _selection()
    free = required_free_bytes(selection.total_bytes)

    assert gate_failures(selection, WINDOW, free_bytes=free) == []


def test_gate_rejects_a_window_that_drifted() -> None:
    selection = _selection()
    june_only = SearchWindow(start=date(2023, 6, 1), end=date(2023, 6, 30))

    failures = gate_failures(selection, june_only)

    assert len(failures) == 1
    assert "search window is 2023-06-01 .. 2023-06-30" in failures[0]
    assert "2023-06-01 .. 2023-08-31" in failures[0]


def test_gate_rejects_a_short_selection_and_names_the_missing_day() -> None:
    selection = _selection(end=date(2023, 8, 30))

    failures = gate_failures(selection, WINDOW)

    joined = " ".join(failures)
    assert "91 granules but the approved daily sample has 92" in joined
    assert "approved date 2023-08-31 has no granule at label 103000" in joined


def test_gate_rejects_a_total_outside_the_five_percent_band() -> None:
    selection = _selection(size_mb=PER_GRANULE_MIB * 2)

    failures = gate_failures(selection, WINDOW)

    assert len(failures) == 1
    assert "approved estimate" in failures[0]


def test_gate_accepts_a_total_just_inside_the_band() -> None:
    # 4% above the approved figure: still the same collection, within tolerance.
    inflated = APPROVED_TOTAL_BYTES * 1.04
    per_granule_mib = (inflated / APPROVED_GRANULE_COUNT) / (1024 * 1024)
    selection = _selection(size_mb=per_granule_mib)

    assert gate_failures(selection, WINDOW) == []


def test_gate_rejects_insufficient_disk_space() -> None:
    selection = _selection()

    failures = gate_failures(selection, WINDOW, free_bytes=1024)

    assert len(failures) == 1
    assert "only 1024 bytes are free" in failures[0]


def test_gate_skips_the_disk_check_when_free_space_is_unknown() -> None:
    selection = _selection()

    assert gate_failures(selection, WINDOW, free_bytes=None) == []


def test_gate_reports_every_failure_at_once() -> None:
    selection = _selection(end=date(2023, 8, 30), size_mb=PER_GRANULE_MIB * 3)
    wrong_window = SearchWindow(start=date(2023, 6, 1), end=date(2023, 6, 30))

    failures = gate_failures(selection, wrong_window, free_bytes=0)

    assert len(failures) == 5
    assert any("search window" in item for item in failures)
    assert any("granules but the approved" in item for item in failures)
    assert any("no granule at label" in item for item in failures)
    assert any("approved estimate" in item for item in failures)
    assert any("bytes are free" in item for item in failures)


def test_required_free_bytes_adds_overhead_and_headroom() -> None:
    estimate = 10_000_000_000

    expected = int(estimate * DISK_OVERHEAD_FACTOR) + DISK_HEADROOM_BYTES

    assert required_free_bytes(estimate) == expected
    assert required_free_bytes(0) == DISK_HEADROOM_BYTES


def test_required_free_bytes_rejects_a_negative_estimate() -> None:
    with pytest.raises(ValueError, match="must not be negative"):
        required_free_bytes(-1)


def test_destination_path_mirrors_nasas_object_layout() -> None:
    granule = _selection().granules[0]

    path = destination_path(Path("data/raw"), granule)

    assert path == Path(
        "data/raw/smap/SPL4SMGP/2023/06/SMAP_L4_SM_gph_20230601T103000_Vv8010_001.h5"
    )


def test_has_hdf5_signature_accepts_a_container_header(tmp_path: Path) -> None:
    path = tmp_path / "granule.h5"
    path.write_bytes(HDF5_SIGNATURE + b"\x00" * 16)

    assert has_hdf5_signature(path) is True


def test_has_hdf5_signature_rejects_an_html_error_page(tmp_path: Path) -> None:
    path = tmp_path / "granule.h5"
    path.write_bytes(b"<!DOCTYPE html><html>403 Forbidden</html>")

    assert has_hdf5_signature(path) is False


def test_has_hdf5_signature_returns_false_for_a_missing_file(tmp_path: Path) -> None:
    assert has_hdf5_signature(tmp_path / "absent.h5") is False
