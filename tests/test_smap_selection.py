"""Behaviour tests for the SMAP daily-sample selection step.

The selection module is the only thing standing between \"the CMR query
succeeded\" and \"13 GiB of the wrong granules are on disk\". A date-range query
for June-August 2023 returns 737 granules; the approved plan is 92 of them. The
tests below therefore concentrate on the two reasons a granule is dropped
(another sampling window, another day) and on the seven conditions that must
abort the whole plan rather than quietly produce a smaller selection.

Everything is offline: records are built by hand in the shape
:func:`terramind.acquisition.cmr.extract_granule` produces, including the
fractional-second UMM-G timestamps (``2023-06-01T09:00:00.000Z``) that a naive
string comparison against ``...T09:00:00Z`` would reject.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from terramind.acquisition.config import SearchWindow
from terramind.acquisition.errors import SmapSelectionError
from terramind.acquisition.models import GranuleRecord
from terramind.acquisition.smap import (
    GRANULE_PREFIX,
    SAMPLING_LABEL,
    expected_dates,
    local_filename,
    parse_granule_id,
    select_daily_sample,
    summarise_selection,
)

WINDOW = SearchWindow(start=date(2023, 6, 1), end=date(2023, 8, 31))

ALL_LABELS = ("013000", "043000", "073000", "103000", "133000", "163000", "193000", "223000")


def _record(
    granule_id: str,
    *,
    observation_date: str | None = None,
    size_mb: float | None = 145.0,
    url: str | None = None,
    begin: str | None = None,
    end: str | None = None,
    concept_id: str = "G1234567890-NSIDC_CPRD",
) -> GranuleRecord:
    """Build the record shape that :func:`cmr.extract_granule` returns."""
    parsed_date = observation_date or (
        f"{granule_id[15:19]}-{granule_id[19:21]}-{granule_id[21:23]}"
    )
    temporal: dict[str, str] | None
    if begin is None and end is None:
        temporal = {
            "begin": f"{parsed_date}T09:00:00.000Z",
            "end": f"{parsed_date}T12:00:00.000Z",
        }
    else:
        temporal = {}
        if begin is not None:
            temporal["begin"] = begin
        if end is not None:
            temporal["end"] = end
    return GranuleRecord(
        dataset_name="SMAP L4 Global 3-hourly 9 km Surface and Root Zone Soil Moisture",
        product_short_name="SPL4SMGP",
        collection_version="008",
        cmr_concept_id="C3480440870-NSIDC_CPRD",
        granule_id=granule_id,
        observation_date=parsed_date,
        temporal_range=temporal,
        spatial_extent=None,
        download_url=url
        if url is not None
        else f"https://data.nsidc.earthdatacloud.nasa.gov/nsidc-cumulus-prod-protected/"
        f"SMAP/SPL4SMGP/008/{parsed_date[0:4]}/{parsed_date[5:7]}/{parsed_date[8:10]}/{granule_id}",
        access_metadata={"granule_concept_id": concept_id, "provider": "NSIDC_CPRD"},
        file_format="h5",
        file_size_mb=size_mb,
        search_status="ok",
    )


def _granule(day: str, label: str = SAMPLING_LABEL, suffix: str = "") -> str:
    """``day`` is ``YYYY-MM-DD``; returns a realistic granule identifier."""
    compact = day.replace("-", "")
    return f"{GRANULE_PREFIX}{compact}T{label}_Vv8010_001.h5{suffix}"


def _day(year: int, month: int, day_number: int) -> str:
    return date(year, month, day_number).isoformat()


# ---------------------------------------------------------------------------
# Identifier parsing
# ---------------------------------------------------------------------------


def test_parse_granule_id_reads_date_and_label_by_position() -> None:
    observed, label = parse_granule_id("SMAP_L4_SM_gph_20230601T103000_Vv8010_001.h5")
    assert observed == "2023-06-01"
    assert label == "103000"


def test_parse_granule_id_tolerates_trailing_provider_suffix() -> None:
    # The last granule of the period really is named like this.
    name = "SMAP_L4_SM_gph_20230831T103000_Vv8012_001.h5_u9loH5HD"
    assert parse_granule_id(name) == ("2023-08-31", "103000")
    assert local_filename(name) == "SMAP_L4_SM_gph_20230831T103000_Vv8012_001.h5"


def test_parse_granule_id_rejects_another_product() -> None:
    with pytest.raises(SmapSelectionError, match="does not start with"):
        parse_granule_id("SMAP_L3_SM_P_20230601T103000_R18290_001.h5")


def test_parse_granule_id_rejects_a_truncated_name() -> None:
    with pytest.raises(SmapSelectionError, match="too short"):
        parse_granule_id("SMAP_L4_SM_gph_2023")


def test_parse_granule_id_rejects_an_impossible_date() -> None:
    with pytest.raises(SmapSelectionError, match="impossible date"):
        parse_granule_id("SMAP_L4_SM_gph_20230231T103000_Vv8010_001.h5")


def test_parse_granule_id_rejects_a_missing_separator() -> None:
    with pytest.raises(SmapSelectionError, match="no 'T'"):
        parse_granule_id("SMAP_L4_SM_gph_20230601X103000_Vv8010_001.h5")


def test_local_filename_rejects_an_identifier_without_h5() -> None:
    with pytest.raises(SmapSelectionError, match=r"does not contain '\.h5'"):
        local_filename("SMAP_L4_SM_gph_20230601T103000_Vv8010_001.dat")


def test_local_filename_rejects_characters_that_could_escape_the_directory() -> None:
    with pytest.raises(SmapSelectionError, match="not allowed in a local filename"):
        local_filename("SMAP_L4_SM_gph_20230601T103000_Vv8010 001.h5")


# ---------------------------------------------------------------------------
# Expected date coverage
# ---------------------------------------------------------------------------


def test_expected_dates_covers_the_full_quarter() -> None:
    days = expected_dates(WINDOW)
    assert len(days) == 92
    assert days[0] == "2023-06-01"
    assert days[-1] == "2023-08-31"


def test_expected_dates_rejects_a_reversed_window() -> None:
    reversed_window = SearchWindow(start=date(2023, 8, 31), end=date(2023, 6, 1))
    with pytest.raises(SmapSelectionError, match="ends before it starts"):
        expected_dates(reversed_window)


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------


def test_selection_keeps_only_the_approved_window() -> None:
    records = [
        _record(_granule(day, label))
        for day in (_day(2023, 6, 1), _day(2023, 6, 2))
        for label in ALL_LABELS
    ]
    selection = select_daily_sample(records, SearchWindow(date(2023, 6, 1), date(2023, 6, 2)))

    assert selection.count == 2
    assert selection.dates == ("2023-06-01", "2023-06-02")
    assert all(granule.label == SAMPLING_LABEL for granule in selection.granules)
    assert len(selection.ignored["label"]) == 14
    assert "label" in selection.ignored


def test_selection_drops_the_previous_afternoons_granule_as_outside_window() -> None:
    # A query starting at 2023-06-01T00:00:00Z still returns 2023-05-31T210000,
    # because that granule's three-hour window ends after midnight.
    records = [
        _record(_granule("2023-05-31", "223000")),
        _record(_granule("2023-06-01")),
    ]
    selection = select_daily_sample(records, SearchWindow(date(2023, 6, 1), date(2023, 6, 1)))

    assert selection.dates == ("2023-06-01",)
    assert selection.ignored == {"outside_window": (_granule("2023-05-31", "223000"),)}


def test_selection_sorts_by_date_regardless_of_input_order() -> None:
    records = [
        _record(_granule("2023-06-03")),
        _record(_granule("2023-06-01")),
        _record(_granule("2023-06-02")),
    ]
    selection = select_daily_sample(records, SearchWindow(date(2023, 6, 1), date(2023, 6, 3)))
    assert selection.dates == ("2023-06-01", "2023-06-02", "2023-06-03")


def test_selection_reports_dates_that_are_missing() -> None:
    records = [_record(_granule("2023-06-02"))]
    selection = select_daily_sample(records, SearchWindow(date(2023, 6, 1), date(2023, 6, 3)))
    assert selection.missing_dates == ("2023-06-01", "2023-06-03")


def test_selection_refuses_a_duplicate_granule_id() -> None:
    identifier = _granule("2023-06-01")
    records = [_record(identifier), _record(identifier)]
    with pytest.raises(SmapSelectionError, match="appears more than once"):
        select_daily_sample(records, WINDOW)


def test_selection_refuses_two_granules_for_one_day() -> None:
    records = [
        _record("SMAP_L4_SM_gph_20230601T103000_Vv8010_001.h5"),
        _record("SMAP_L4_SM_gph_20230601T103000_Vv8011_001.h5"),
    ]
    with pytest.raises(SmapSelectionError, match="two granules claim 2023-06-01"):
        select_daily_sample(records, WINDOW)


def test_selection_refuses_a_granule_without_a_download_url() -> None:
    records = [_record(_granule("2023-06-01"), url="")]
    with pytest.raises(SmapSelectionError, match="no HTTPS download link"):
        select_daily_sample(records, WINDOW)


def test_selection_refuses_a_granule_without_a_size() -> None:
    records = [_record(_granule("2023-06-01"), size_mb=None)]
    with pytest.raises(SmapSelectionError, match="reported no size"):
        select_daily_sample(records, WINDOW)


def test_selection_refuses_a_granule_with_a_zero_size() -> None:
    records = [_record(_granule("2023-06-01"), size_mb=0.0)]
    with pytest.raises(SmapSelectionError, match="non-positive size"):
        select_daily_sample(records, WINDOW)


# ---------------------------------------------------------------------------
# Temporal cross-check
# ---------------------------------------------------------------------------


def test_temporal_check_accepts_fractional_seconds() -> None:
    # The real UMM-G value; a startswith("...T09:00:00Z") test would reject it.
    records = [
        _record(
            _granule("2023-06-01"),
            begin="2023-06-01T09:00:00.000Z",
            end="2023-06-01T12:00:00.000Z",
        )
    ]
    selection = select_daily_sample(records, SearchWindow(date(2023, 6, 1), date(2023, 6, 1)))
    assert selection.count == 1


def test_temporal_check_accepts_a_utc_offset_spelling() -> None:
    records = [
        _record(
            _granule("2023-06-01"),
            begin="2023-06-01T09:00:00+00:00",
            end="2023-06-01T12:00:00+00:00",
        )
    ]
    selection = select_daily_sample(records, SearchWindow(date(2023, 6, 1), date(2023, 6, 1)))
    assert selection.count == 1


def test_temporal_check_rejects_a_start_that_contradicts_the_label() -> None:
    records = [_record(_granule("2023-06-01"), begin="2023-06-01T06:00:00.000Z")]
    with pytest.raises(SmapSelectionError, match="starts at"):
        select_daily_sample(records, WINDOW)


def test_temporal_check_rejects_an_end_that_contradicts_the_label() -> None:
    records = [
        _record(
            _granule("2023-06-01"),
            begin="2023-06-01T09:00:00.000Z",
            end="2023-06-01T15:00:00.000Z",
        )
    ]
    with pytest.raises(SmapSelectionError, match="ends at"):
        select_daily_sample(records, WINDOW)


def test_temporal_check_requires_a_start_time() -> None:
    records = [_record(_granule("2023-06-01"), begin="", end="2023-06-01T12:00:00.000Z")]
    with pytest.raises(SmapSelectionError, match="no start time"):
        select_daily_sample(records, WINDOW)


def test_temporal_check_rejects_a_timestamp_without_a_time_zone() -> None:
    records = [_record(_granule("2023-06-01"), begin="2023-06-01T09:00:00")]
    with pytest.raises(SmapSelectionError, match="without a time zone"):
        select_daily_sample(records, WINDOW)


def test_temporal_check_rejects_an_unparsable_timestamp() -> None:
    records = [_record(_granule("2023-06-01"), begin="not-a-timestamp")]
    with pytest.raises(SmapSelectionError, match="unparsable start timestamp"):
        select_daily_sample(records, WINDOW)


# ---------------------------------------------------------------------------
# Sizes and summary
# ---------------------------------------------------------------------------


def test_cmr_megabytes_are_treated_as_mib() -> None:
    # 144.012 MiB is the mean granule in the live inventory and matches a
    # 151,007,499-byte object, so the conversion factor must be 1024 * 1024.
    records = [_record(_granule("2023-06-01"), size_mb=144.012)]
    selection = select_daily_sample(records, SearchWindow(date(2023, 6, 1), date(2023, 6, 1)))
    assert selection.total_bytes == round(144.012 * 1024 * 1024)
    assert 150_900_000 < selection.total_bytes < 151_100_000


def test_summarise_selection_reports_counts_sizes_and_ignores() -> None:
    records = [
        _record(_granule("2023-06-01"), size_mb=100.0),
        _record(_granule("2023-06-02"), size_mb=120.0),
        _record(_granule("2023-06-02", "043000")),
    ]
    window = SearchWindow(date(2023, 6, 1), date(2023, 6, 3))
    summary = summarise_selection(select_daily_sample(records, window), window)

    assert summary["product"] == "SPL4SMGP"
    assert summary["sampling_label"] == SAMPLING_LABEL
    assert summary["sampling_window_utc"] == "09:00-12:00"
    assert summary["window"] == {"start": "2023-06-01", "end": "2023-06-03", "days": 3}
    assert summary["selected_count"] == 2
    assert summary["selected_bytes"] == round(220.0 * 1024 * 1024)
    assert summary["missing_dates"] == ["2023-06-03"]
    assert summary["ignored"] == {"label": 1}
    assert summary["first_date"] == "2023-06-01"
    assert summary["last_date"] == "2023-06-02"


def test_summarise_selection_handles_an_empty_selection() -> None:
    window = SearchWindow(date(2023, 6, 1), date(2023, 6, 2))
    summary = summarise_selection(select_daily_sample([], window), window)
    assert summary["selected_count"] == 0
    assert summary["mean_bytes"] == 0
    assert summary["first_date"] is None
    assert summary["missing_dates"] == ["2023-06-01", "2023-06-02"]


def test_selected_granule_carries_the_manifest_fields() -> None:
    identifier = _granule("2023-06-01", suffix="_u9loH5HD")
    selection = select_daily_sample(
        [_record(identifier)], SearchWindow(date(2023, 6, 1), date(2023, 6, 1))
    )
    granule = selection.granules[0]
    payload: dict[str, Any] = granule.to_dict()

    assert payload["granule_id"] == identifier
    assert payload["local_filename"] == "SMAP_L4_SM_gph_20230601T103000_Vv8010_001.h5"
    assert payload["label"] == SAMPLING_LABEL
    assert payload["cmr_granule_concept_id"] == "G1234567890-NSIDC_CPRD"
    assert payload["observation_date"] == "2023-06-01"
    assert granule.year == "2023"
    assert granule.month == "06"
