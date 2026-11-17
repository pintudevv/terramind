"""Behaviour tests for the three discovery clients: CMR, POWER and AppEEARS.

Every test here runs offline. Network responses are replaced with small
hand-written fakes whose shapes were copied from real responses captured on
2026-11-16, so the assertions pin the *parsing contracts* rather than a live
service. Nothing in this file needs NASA credentials, and nothing touches the
network: if a test accidentally did, it would fail with a connection error
instead of silently passing.

The failure-path tests matter as much as the happy path. A discovery run that
quietly reports "0 granules" when CMR answered 500 is worse than one that
stops and says why.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
import requests

from terramind.acquisition import appeears, cmr, power
from terramind.acquisition.appeears import AppEEARSError, AppEEARSLayer
from terramind.acquisition.config import DatasetConfig, SearchWindow
from terramind.acquisition.errors import CMRError, PowerError
from terramind.acquisition.models import GranuleRecord, SpatialExtent

# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeResponse:
    """The four attributes the clients actually read."""

    def __init__(
        self,
        *,
        status_code: int = 200,
        payload: Any = None,
        text: str = "",
        headers: dict[str, str] | None = None,
        json_error: Exception | None = None,
    ) -> None:
        self.status_code = status_code
        self._payload = payload
        self.text = text
        self.headers = headers if headers is not None else {}
        self._json_error = json_error

    def json(self) -> Any:
        if self._json_error is not None:
            raise self._json_error
        if self._payload is None:
            # A real requests.Response whose body is text or empty raises here.
            # Returning None would let a parser silently invent an answer.
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
        return self._payload


class FakeSession:
    """Records every call, then answers with one prepared response."""

    def __init__(
        self,
        response: FakeResponse | None = None,
        error: Exception | None = None,
    ) -> None:
        self.response = response
        self.error = error
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append((url, kwargs))
        if self.error is not None:
            raise self.error
        assert self.response is not None, "FakeSession has neither response nor error"
        return self.response


def _dataset(**overrides: Any) -> DatasetConfig:
    fields: dict[str, Any] = {
        "key": "imerg",
        "name": "GPM IMERG Final Precipitation L3",
        "short_name": "GPM_3IMERGDF",
        "concept_id": "C2723754864-GES_DISC",
        "version": "07",
        "provider": "GES_DISC",
        "access": "earthaccess",
        "requires_auth": True,
    }
    fields.update(overrides)
    return DatasetConfig(**fields)


def _window() -> SearchWindow:
    return SearchWindow(start=date(2023, 6, 1), end=date(2023, 8, 31))


def _bbox() -> tuple[float, float, float, float]:
    return (68.1, 20.1, 74.5, 24.7)


# ---------------------------------------------------------------------------
# CMR: counting and listing use one filter
# ---------------------------------------------------------------------------


def test_cmr_filter_carries_product_and_full_day_window() -> None:
    assert cmr._cmr_filter(_dataset(), _window()) == {
        "short_name": "GPM_3IMERGDF",
        "version": "07",
        "temporal": "2023-06-01T00:00:00Z,2023-08-31T23:59:59Z",
    }


def test_cmr_filter_refuses_a_dataset_without_identifiers() -> None:
    with pytest.raises(Exception) as caught:
        cmr._cmr_filter(_dataset(short_name=None), _window())
    assert "cannot be searched in CMR" in str(caught.value)


def test_count_granules_sends_bbox_and_page_size_one() -> None:
    session = FakeSession(FakeResponse(headers={"CMR-Hits": "92"}))
    hits = cmr.count_granules(_dataset(), _window(), _bbox(), session=session)

    assert hits == 92
    assert len(session.calls) == 1
    url, kwargs = session.calls[0]
    assert url == cmr.CMR_GRANULES_URL
    # The header is the payload; page_size=1 keeps the body empty.
    assert kwargs["params"]["page_size"] == "1"
    assert kwargs["params"]["bounding_box"] == "68.1,20.1,74.5,24.7"
    assert kwargs["params"]["short_name"] == "GPM_3IMERGDF"
    assert kwargs["timeout"] == 60.0


def test_count_granules_reports_a_transport_failure() -> None:
    session = FakeSession(error=requests.ConnectionError("boom"))
    with pytest.raises(CMRError) as caught:
        cmr.count_granules(_dataset(), _window(), _bbox(), session=session)
    assert str(caught.value) == "CMR count request failed for 'imerg': boom"


def test_count_granules_reports_a_non_200_response() -> None:
    session = FakeSession(FakeResponse(status_code=500))
    with pytest.raises(CMRError) as caught:
        cmr.count_granules(_dataset(), _window(), _bbox(), session=session)
    assert str(caught.value) == ("CMR count returned HTTP 500 for 'imerg' (GPM_3IMERGDF v07)")


def test_count_granules_refuses_to_guess_when_the_header_is_gone() -> None:
    session = FakeSession(FakeResponse(headers={}))
    with pytest.raises(CMRError) as caught:
        cmr.count_granules(_dataset(), _window(), _bbox(), session=session)
    assert str(caught.value) == (
        "CMR count response for 'imerg' had no CMR-Hits header; "
        "the endpoint or its behaviour has changed"
    )


def test_count_granules_rejects_a_non_numeric_header() -> None:
    session = FakeSession(FakeResponse(headers={"CMR-Hits": "lots"}))
    with pytest.raises(CMRError) as caught:
        cmr.count_granules(_dataset(), _window(), _bbox(), session=session)
    assert str(caught.value) == "CMR-Hits was not an integer: 'lots'"


def test_search_granules_bounds_the_result_and_reuses_the_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    def fake_search(**kwargs: Any) -> list[str]:
        captured.update(kwargs)
        return ["granule-1"]

    monkeypatch.setattr(cmr.earthaccess, "search_data", fake_search)

    result = cmr.search_granules(_dataset(), _window(), _bbox(), limit=3)

    assert result == ["granule-1"]
    # No bounding_box string: earthaccess takes the tuple itself.
    assert captured == {
        "short_name": "GPM_3IMERGDF",
        "version": "07",
        "bounding_box": (68.1, 20.1, 74.5, 24.7),
        "temporal": ("2023-06-01", "2023-08-31"),
        "count": 3,
    }


def test_search_granules_refuses_a_zero_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    def exploding_search(**_: Any) -> list[str]:
        raise AssertionError("search_data must not be called for an invalid limit")

    monkeypatch.setattr(cmr.earthaccess, "search_data", exploding_search)

    with pytest.raises(ValueError) as caught:
        cmr.search_granules(_dataset(), _window(), _bbox(), limit=0)
    assert str(caught.value) == "limit must be at least 1, got 0"


# ---------------------------------------------------------------------------
# CMR: one granule becomes one honest record
# ---------------------------------------------------------------------------


class FakeGranule:
    """The three accessors ``extract_granule`` relies on."""

    def __init__(
        self,
        umm: Any = None,
        meta: Any = None,
        links: list[str] | None = None,
        size: Any = None,
    ) -> None:
        self._umm = umm
        self._meta = meta
        self._links = links if links is not None else []
        self.size = size

    def get(self, key: str) -> Any:
        return {"umm": self._umm, "meta": self._meta}.get(key)

    def data_links(self) -> list[str]:
        return self._links


def _umm(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "GranuleUR": "G2834720842-GES_DISC",
        "TemporalExtent": {
            "RangeDateTime": {
                "BeginningDateTime": "2023-06-01T00:00:00.000Z",
                "EndDateTime": "2023-06-01T23:59:59.999Z",
            }
        },
        "SpatialExtent": {
            "HorizontalSpatialDomain": {
                "Geometry": {
                    "BoundingRectangles": [
                        {
                            "WestBoundingCoordinate": -180.0,
                            "SouthBoundingCoordinate": -90.0,
                            "EastBoundingCoordinate": 180.0,
                            "NorthBoundingCoordinate": 90.0,
                        }
                    ]
                }
            }
        },
    }
    payload.update(overrides)
    return payload


def _meta(**overrides: Any) -> dict[str, Any]:
    payload = {
        "provider-id": "GES_DISC",
        "concept-id": "G2834720842-GES_DISC",
        "native-id": "3B-DAY.MS.MRG.3IMERG.20230601-S000000-E235959.V07B.nc4",
    }
    payload.update(overrides)
    return payload


def test_extract_granule_normalises_the_real_imerg_shape() -> None:
    granule = FakeGranule(
        umm=_umm(),
        meta=_meta(),
        links=["https://gpm1.gesdisc.eosdis.nasa.gov/data/IMERG/x.nc4?token=abc"],
        size=32.129,
    )
    record = cmr.extract_granule(granule, _dataset())

    assert isinstance(record, GranuleRecord)
    assert record.granule_id == "G2834720842-GES_DISC"
    assert record.observation_date == "2023-06-01"
    assert record.temporal_range == {
        "begin": "2023-06-01T00:00:00.000Z",
        "end": "2023-06-01T23:59:59.999Z",
    }
    assert record.spatial_extent == SpatialExtent(-180.0, -90.0, 180.0, 90.0)
    assert record.download_url is not None
    assert record.download_url.endswith("?token=abc")
    # The query string must not swallow the extension.
    assert record.file_format == "NetCDF-4"
    assert record.file_size_mb == pytest.approx(32.129)
    assert record.access_metadata == {
        "provider_id": "GES_DISC",
        "granule_concept_id": "G2834720842-GES_DISC",
        "native_id": "3B-DAY.MS.MRG.3IMERG.20230601-S000000-E235959.V07B.nc4",
    }
    assert record.search_status == "ok"


def test_extract_granule_treats_zero_size_as_unknown_not_empty() -> None:
    granule = FakeGranule(
        umm=_umm(),
        meta=_meta(),
        links=["https://example.test/image.nc4"],
        size=0.0,
    )
    record = cmr.extract_granule(granule, _dataset())

    assert record.file_size_mb is None
    assert record.search_status == "incomplete"


def test_extract_granule_marks_global_extent_rather_than_hiding_it() -> None:
    record = cmr.extract_granule(
        FakeGranule(umm=_umm(), meta=_meta(), links=["https://x.test/a.nc4"], size=1.5),
        _dataset(),
    )
    assert record.spatial_extent is not None
    assert record.spatial_extent.is_global is True


def test_extract_granule_falls_back_to_the_filename_for_the_format() -> None:
    granule = FakeGranule(
        umm=_umm(
            GranuleUR="SMAP_L4_SM_gph_20230531T223000_Vv8010_001.h5",
            SpatialExtent={},
            TemporalExtent={},
        ),
        meta=_meta(),
        links=[],  # no HTTPS link, so no URL to infer from
        size=143.6,
    )
    record = cmr.extract_granule(granule, _dataset())

    assert record.download_url is None
    assert record.file_format == "HDF5"
    assert record.spatial_extent is None
    assert record.search_status == "incomplete"


def test_extract_granule_survives_a_completely_empty_granule() -> None:
    record = cmr.extract_granule(
        FakeGranule(umm=None, meta=None, links=[], size=None),
        _dataset(provider=None),
    )

    # Missing metadata is a recorded fact, not an exception.
    assert record.granule_id == ""
    assert record.observation_date is None
    assert record.temporal_range is None
    assert record.spatial_extent is None
    assert record.download_url is None
    assert record.file_format == "unknown"
    assert record.file_size_mb is None
    assert record.access_metadata == {
        "provider_id": "",
        "granule_concept_id": "",
        "native_id": "",
    }
    assert record.search_status == "incomplete"


def test_extract_granule_ignores_a_non_numeric_size() -> None:
    record = cmr.extract_granule(
        FakeGranule(umm=_umm(), meta=_meta(), links=[], size="not a size"),
        _dataset(),
    )
    assert record.file_size_mb is None


def test_extract_granule_keeps_the_dataset_provider_when_meta_has_none() -> None:
    record = cmr.extract_granule(
        FakeGranule(umm=_umm(), meta={}, links=[], size=1.0),
        _dataset(provider="LPCLOUD"),
    )
    assert record.access_metadata["provider_id"] == "LPCLOUD"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://x.test/a.nc4", "NetCDF-4"),
        ("https://x.test/a.NC4?token=1#frag", "NetCDF-4"),
        ("https://x.test/a.h5", "HDF5"),
        ("https://x.test/a.hdf", "HDF4"),
        ("https://x.test/a.tif", "GeoTIFF"),
        ("https://x.test/a.zip", "ZIP"),
        ("https://x.test/a.unknown", "unknown"),
        ("https://x.test/no-suffix", "unknown"),
        ("", "unknown"),
        (None, "unknown"),
    ],
)
def test_format_from_url(url: str | None, expected: str) -> None:
    assert cmr.format_from_url(url) == expected


def test_summarise_an_empty_result_set() -> None:
    assert cmr.summarise([]) == {
        "count": 0,
        "total_size_mb": 0.0,
        "global_extent_count": 0,
        "formats": {},
        "first_date": None,
        "last_date": None,
        "incomplete_count": 0,
    }


def test_summarise_mixed_records_reports_real_totals() -> None:
    complete = cmr.extract_granule(
        FakeGranule(
            umm=_umm(),
            meta=_meta(),
            links=["https://x.test/a.nc4"],
            size=32.129,
        ),
        _dataset(),
    )
    incomplete = cmr.extract_granule(
        FakeGranule(
            umm=_umm(
                GranuleUR="SMAP_L4_SM_gph_20230531T223000_Vv8010_001.h5",
                TemporalExtent={
                    "RangeDateTime": {
                        "BeginningDateTime": "2023-05-31T22:30:00.000Z",
                        "EndDateTime": "2023-06-01T01:30:00.000Z",
                    }
                },
                SpatialExtent={},
            ),
            meta={},
            links=[],
            size=None,
        ),
        _dataset(),
    )

    summary = cmr.summarise([complete, incomplete])

    assert summary["count"] == 2
    assert summary["total_size_mb"] == pytest.approx(32.129)
    assert summary["global_extent_count"] == 1
    assert summary["formats"] == {"NetCDF-4": 1, "HDF5": 1}
    assert summary["first_date"] == "2023-05-31"
    assert summary["last_date"] == "2023-06-01"
    assert summary["incomplete_count"] == 1


# ---------------------------------------------------------------------------
# POWER: parsing, provenance and missing-value honesty
# ---------------------------------------------------------------------------


def _power_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "header": {
            "api": {"version": "v2.10.3"},
            "sources": ["MERRA2", "SYN1DEG"],
            "fill_value": -999.0,
            "time_standard": "LST",
        },
        "parameters": {
            "T2M": {"units": "C", "longname": "Temperature at 2 Meters"},
            "PRECTOTCORR": {
                "units": "mm/day",
                "longname": "Precipitation Corrected",
            },
            "ALLSKY_SFC_SW_DWN": {
                "units": "MJ/m^2/day",
                "longname": "All Sky Surface Shortwave Downward Irradiance",
            },
        },
        "properties": {
            "parameter": {
                "T2M": {"20230601": 33.76, "20230602": -999.0},
                "PRECTOTCORR": {
                    "20230601": 12.5,
                    "20230602": 0.0,
                    "20230603": "unavailable",
                },
                "ALLSKY_SFC_SW_DWN": {"20230601": 21.4, "20230602": -999.0},
            }
        },
    }
    payload.update(overrides)
    return payload


def _parse(payload: dict[str, Any]) -> power.PowerSeries:
    return power._parse_payload(
        payload,
        latitude=22.4,
        longitude=71.3,
        community="AG",
        start=date(2023, 6, 1),
        end=date(2023, 6, 3),
    )


def test_power_parse_keeps_units_and_provenance_verbatim() -> None:
    series = _parse(_power_payload())

    assert series.units == {
        "T2M": "C",
        "PRECTOTCORR": "mm/day",
        "ALLSKY_SFC_SW_DWN": "MJ/m^2/day",
    }
    assert series.sources == ("MERRA2", "SYN1DEG")
    assert series.fill_value == pytest.approx(-999.0)
    assert series.time_standard == "LST"
    assert series.provenance == (
        "POWER API v2.10.3 / sources: MERRA2, SYN1DEG "
        "(model/reanalysis context, not a raw satellite observation)"
    )


def test_power_parse_unions_dates_and_drops_unusable_values() -> None:
    series = _parse(_power_payload())

    # 20230603 exists only because PRECTOTCORR lists it; its value is
    # unparseable, so the day is kept with the value dropped.
    assert [entry.day for entry in series.days] == [
        date(2023, 6, 1),
        date(2023, 6, 2),
        date(2023, 6, 3),
    ]
    assert series.value("T2M", date(2023, 6, 1)) == pytest.approx(33.76)
    assert series.value("T2M", date(2023, 6, 3)) is None
    assert series.value("PRECTOTCORR", date(2023, 6, 3)) is None
    assert series.value("nope", date(2023, 6, 1)) is None


def test_power_parse_preserves_the_fill_marker_and_counts_it_as_missing() -> None:
    series = _parse(_power_payload())

    # -999.0 is evidence that the day exists, so it is not silently nulled.
    assert series.value("T2M", date(2023, 6, 2)) == pytest.approx(-999.0)
    assert series.days[1].missing == ["T2M", "ALLSKY_SFC_SW_DWN"]
    assert series.non_fill_count("T2M") == 1
    assert series.non_fill_count("PRECTOTCORR") == 2
    assert series.non_fill_count("ALLSKY_SFC_SW_DWN") == 1


def test_power_parse_skips_unparseable_date_keys() -> None:
    payload = _power_payload()
    payload["properties"]["parameter"]["T2M"]["2023"] = 1.0
    payload["properties"]["parameter"]["T2M"]["not-a-date"] = 2.0

    series = _parse(payload)

    assert len(series.days) == 3


def test_power_parse_rejects_a_payload_without_a_header() -> None:
    with pytest.raises(PowerError) as caught:
        _parse({"parameters": {}, "properties": {"parameter": {}}})
    assert str(caught.value) == ("POWER payload has no header block; cannot establish provenance")


def test_power_parse_rejects_a_payload_without_values() -> None:
    with pytest.raises(PowerError) as caught:
        _parse({"header": {"api": {"version": "v2"}}})
    assert str(caught.value) == ("POWER payload has no parameters/properties.parameter blocks")


def test_power_parse_defaults_a_missing_fill_marker() -> None:
    payload = _power_payload()
    del payload["header"]["fill_value"]
    payload["header"]["sources"] = "MERRA2"  # wrong type, not a list

    series = _parse(payload)

    assert series.fill_value == pytest.approx(power.DEFAULT_FILL_VALUE)
    assert series.sources == ()
    assert "sources: not reported" in series.provenance


def test_power_series_round_trips_to_json_safe_dicts() -> None:
    payload = _parse(_power_payload()).to_dict()

    assert payload["latitude"] == pytest.approx(22.4)
    assert payload["longitude"] == pytest.approx(71.3)
    assert payload["sources"] == ["MERRA2", "SYN1DEG"]
    assert payload["start"] == "2023-06-01"
    assert payload["days"][1] == {
        "date": "2023-06-02",
        "values": {
            "T2M": -999.0,
            "PRECTOTCORR": 0.0,
            "ALLSKY_SFC_SW_DWN": -999.0,
        },
        "missing_parameters": ["T2M", "ALLSKY_SFC_SW_DWN"],
    }


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (
            FakeResponse(text="  plain text failure  "),
            "plain text failure",
        ),
        (
            FakeResponse(payload={"messages": ["Invalid start date.", "Try 1981-01-01."]}),
            "Invalid start date.; Try 1981-01-01.",
        ),
        (FakeResponse(payload={"messages": "Single message."}), "Single message."),
        (FakeResponse(payload={"header": "Header explanation."}), "Header explanation."),
        (
            FakeResponse(status_code=500, payload={"header": {}, "messages": []}),
            "HTTP 500 with no explanation",
        ),
        (FakeResponse(payload=["a", "list"]), "['a', 'list']"),
        (FakeResponse(text=""), "no response body"),
    ],
)
def test_power_error_message_prefers_powers_own_words(
    response: FakeResponse,
    expected: str,
) -> None:
    assert power._error_message(response) == expected


def test_power_error_message_handles_a_json_decode_error() -> None:
    response = FakeResponse(text="<html>bad gateway</html>", json_error=ValueError("boom"))
    assert power._error_message(response) == "<html>bad gateway</html>"


def test_fetch_daily_point_requires_a_parameter() -> None:
    session = FakeSession(FakeResponse(payload=_power_payload()))
    with pytest.raises(PowerError) as caught:
        power.fetch_daily_point(22.4, 71.3, date(2023, 6, 1), date(2023, 6, 2), [], session=session)
    assert str(caught.value) == "at least one POWER parameter is required"
    assert session.calls == []


def test_fetch_daily_point_rejects_a_reversed_window() -> None:
    session = FakeSession(FakeResponse(payload=_power_payload()))
    with pytest.raises(PowerError) as caught:
        power.fetch_daily_point(
            22.4,
            71.3,
            date(2023, 6, 5),
            date(2023, 6, 1),
            ["T2M"],
            session=session,
        )
    assert str(caught.value) == "POWER window is not ordered: 2023-06-05 .. 2023-06-01"
    assert session.calls == []


def test_fetch_daily_point_sends_powers_expected_parameter_names() -> None:
    session = FakeSession(FakeResponse(payload=_power_payload()))
    series = power.fetch_daily_point(
        22.4,
        71.3,
        date(2023, 6, 1),
        date(2023, 6, 1),
        ["T2M", "PRECTOTCORR"],
        community="AG",
        session=session,
    )

    assert series.start == series.end == date(2023, 6, 1)
    url, kwargs = session.calls[0]
    assert url == power.POWER_DAILY_URL
    assert kwargs["params"] == {
        "parameters": "T2M,PRECTOTCORR",
        "community": "AG",
        "longitude": "71.3",
        "latitude": "22.4",
        "start": "20230601",
        "end": "20230601",
        "format": "JSON",
    }


def test_fetch_daily_point_surfaces_the_422_explanation() -> None:
    session = FakeSession(
        FakeResponse(
            status_code=422,
            payload={
                "header": "Invalid request",
                "messages": ["The requested start date is before 1981-01-01."],
            },
        )
    )
    with pytest.raises(PowerError) as caught:
        power.fetch_daily_point(
            22.4, 71.3, date(1980, 1, 1), date(1980, 1, 2), ["T2M"], session=session
        )
    assert str(caught.value) == (
        "POWER rejected the request (HTTP 422): The requested start date is before 1981-01-01."
    )


def test_fetch_daily_point_reports_a_transport_failure() -> None:
    session = FakeSession(error=requests.Timeout("timed out"))
    with pytest.raises(PowerError) as caught:
        power.fetch_daily_point(
            22.4, 71.3, date(2023, 6, 1), date(2023, 6, 2), ["T2M"], session=session
        )
    assert str(caught.value) == "POWER request failed: timed out"


def test_fetch_daily_point_rejects_non_json_content() -> None:
    session = FakeSession(FakeResponse(json_error=ValueError("Expecting value")))
    with pytest.raises(PowerError) as caught:
        power.fetch_daily_point(
            22.4, 71.3, date(2023, 6, 1), date(2023, 6, 2), ["T2M"], session=session
        )
    assert str(caught.value) == "POWER returned non-JSON content: Expecting value"


def test_fetch_daily_point_rejects_a_json_value_that_is_not_an_object() -> None:
    session = FakeSession(FakeResponse(payload=[1, 2, 3]))
    with pytest.raises(PowerError) as caught:
        power.fetch_daily_point(
            22.4, 71.3, date(2023, 6, 1), date(2023, 6, 2), ["T2M"], session=session
        )
    assert str(caught.value) == "POWER returned a JSON value that is not an object"


def _fill_only_series(latitude: float, longitude: float) -> power.PowerSeries:
    payload = {
        "header": {"api": {"version": "v2.10.3"}, "fill_value": -999.0},
        "parameters": {"T2M": {"units": "C"}, "PRECTOTCORR": {"units": "mm/day"}},
        "properties": {
            "parameter": {
                "T2M": {"20230601": 30.0},
                "PRECTOTCORR": {"20230601": -999.0},
            }
        },
    }
    return power._parse_payload(
        payload,
        latitude=latitude,
        longitude=longitude,
        community="AG",
        start=date(2023, 6, 1),
        end=date(2023, 6, 1),
    )


def test_probe_availability_separates_present_from_fill_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        power,
        "fetch_daily_point",
        lambda lat, lon, *a, **kw: _fill_only_series(lat, lon),
    )

    probes = power.probe_availability(
        22.4,
        71.3,
        ["T2M", "PRECTOTCORR"],
        [date(2023, 6, 1)],
    )

    assert len(probes) == 1
    probe = probes[0]
    assert probe.accepted is True
    assert probe.http_status == 200
    assert probe.api_version == "v2.10.3"
    assert probe.available_parameters == ("T2M",)
    assert probe.missing_parameters == ("PRECTOTCORR",)
    assert probe.message is None


def test_probe_availability_records_a_rejection_without_guessing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def rejecting(*_: Any, **__: Any) -> power.PowerSeries:
        raise PowerError(
            "POWER rejected the request (HTTP 422): The requested start date is before 1981-01-01."
        )

    monkeypatch.setattr(power, "fetch_daily_point", rejecting)

    probe = power.probe_availability(22.4, 71.3, ["T2M", "PRECTOTCORR"], [date(1980, 1, 1)])[0]

    assert probe.http_status == 422
    assert probe.accepted is False
    assert probe.api_version is None
    assert probe.sources == ()
    assert probe.available_parameters == ()
    assert probe.missing_parameters == ("T2M", "PRECTOTCORR")
    assert probe.message is not None
    assert "1981-01-01" in probe.message


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("POWER rejected the request (HTTP 422): nope", 422),
        ("POWER rejected the request (HTTP 500): boom", 500),
        ("POWER rejected the request (HTTP abc): ?", 0),
        ("POWER request failed: timed out", 0),
        ("", 0),
    ],
)
def test_status_from_error(message: str, expected: int) -> None:
    assert power._status_from_error(message) == expected


# ---------------------------------------------------------------------------
# AppEEARS: catalogue, layers and the auth evidence
# ---------------------------------------------------------------------------


def _catalogue_entry(**overrides: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "Product": "MOD13Q1",
        "Platform": "Combined MODIS",
        "Description": "Vegetation Indexes 16-Day L3 Global 250m",
        "RasterType": "Tile",
        "Resolution": "250m",
        "TemporalGranularity": "16 Day",
        "Version": "061",
        "Available": True,
        "DOI": "10.5067/MODIS/MOD13Q1.061",
        "TemporalExtentStart": "2000-02-18",
        "TemporalExtentEnd": "present",
        "ProductAndVersion": "MOD13Q1.061",
        "Info": {
            "collection_concept_id": "C1748066515-LPCLOUD",
            "provider_id": "LPCLOUD",
        },
    }
    entry.update(overrides)
    return entry


def test_fetch_products_reads_the_catalogue_and_its_cmr_ids() -> None:
    session = FakeSession(FakeResponse(payload=[_catalogue_entry(), "ignored"]))
    products = appeears.fetch_products(session=session)

    assert len(products) == 1
    product = products[0]
    assert product.product_and_version == "MOD13Q1.061"
    assert product.collection_concept_id == "C1748066515-LPCLOUD"
    assert product.provider_id == "LPCLOUD"
    assert product.available is True
    assert product.layers == ()
    assert session.calls[0][1]["headers"] == {"Accept": "application/json"}


def test_fetch_products_rejects_the_wrong_payload_shape() -> None:
    session = FakeSession(FakeResponse(payload={"products": []}))
    with pytest.raises(AppEEARSError) as caught:
        appeears.fetch_products(session=session)
    assert str(caught.value) == "product catalogue should be a list, got dict"


def test_fetch_products_reports_a_transport_failure() -> None:
    session = FakeSession(error=requests.ConnectionError("down"))
    with pytest.raises(AppEEARSError) as caught:
        appeears.fetch_products(session=session)
    assert str(caught.value) == "AppEEARS request failed for product catalogue: down"


def test_find_product_hit_and_miss() -> None:
    product = appeears._parse_product(_catalogue_entry())
    assert appeears.find_product([product], "MOD13Q1.061") is product
    assert appeears.find_product([product], "MOD13Q1.062") is None


def _layer_payload() -> dict[str, Any]:
    return {
        "_250m_16_days_NDVI": {
            "Layer": "_250m_16_days_NDVI",
            "Description": "Normalized Difference Vegetation Index",
            "DataType": "float32",
            "OrigDataType": "int16",
            "ScaleFactor": 0.0001,
            "AddOffset": 0,
            "FillValue": -3000,
            "ValidMin": -2000,
            "ValidMax": 10000,
            "Units": "NDVI",
            "IsQA": False,
            "QualityLayers": "['_250m_16_days_VI_Quality']",
        },
        "_250m_16_days_VI_Quality": {
            # No Layer key: the dict key must supply the name.
            "Description": "VI quality",
            "DataType": "uint16",
            "OrigDataType": "uint16",
            "ScaleFactor": "",
            "AddOffset": "",
            "FillValue": 65535,
            "ValidMin": 0,
            "ValidMax": 65534,
            "Units": "",
            "IsQA": True,
            "QualityLayers": "",
        },
    }


def test_fetch_layers_parses_types_scaling_and_quality_links() -> None:
    session = FakeSession(FakeResponse(payload=_layer_payload()))
    layers = appeears.fetch_layers("MOD13Q1.061", session=session)

    assert set(layers) == {"_250m_16_days_NDVI", "_250m_16_days_VI_Quality"}
    ndvi = layers["_250m_16_days_NDVI"]
    assert ndvi.output_type == "float32"
    assert ndvi.source_type == "int16"
    assert ndvi.scale_factor == pytest.approx(0.0001)
    assert ndvi.add_offset == 0.0  # zero is a real offset, not "missing"
    assert ndvi.quality_layers == ("_250m_16_days_VI_Quality",)
    assert ndvi.is_quality is False

    qa = layers["_250m_16_days_VI_Quality"]
    assert qa.name == "_250m_16_days_VI_Quality"
    assert qa.scale_factor is None  # "" must not become 0.0
    assert qa.add_offset is None
    assert qa.quality_layers == ()
    assert qa.is_quality is True


def test_fetch_layers_reports_the_404_body() -> None:
    session = FakeSession(FakeResponse(status_code=404, text='{"message": "Product not found"}'))
    with pytest.raises(AppEEARSError) as caught:
        appeears.fetch_layers("MOD13Q1.062", session=session)
    assert str(caught.value) == (
        'AppEEARS returned HTTP 404 for MOD13Q1.062: {"message": "Product not found"}'
    )


def test_fetch_layers_refuses_an_empty_layer_object() -> None:
    session = FakeSession(FakeResponse(payload={}))
    with pytest.raises(AppEEARSError) as caught:
        appeears.fetch_layers("MOD13Q1.061", session=session)
    assert str(caught.value) == "layer metadata for MOD13Q1.061 contained no layers"


def test_fetch_layers_rejects_the_wrong_payload_shape() -> None:
    session = FakeSession(FakeResponse(payload=[_layer_payload()]))
    with pytest.raises(AppEEARSError) as caught:
        appeears.fetch_layers("MOD13Q1.061", session=session)
    assert str(caught.value) == ("layer metadata for MOD13Q1.061 should be an object, got list")


def test_fetch_layers_rejects_non_json_content() -> None:
    session = FakeSession(FakeResponse(json_error=ValueError("Expecting value")))
    with pytest.raises(AppEEARSError) as caught:
        appeears.fetch_layers("MOD13Q1.061", session=session)
    assert str(caught.value).startswith("AppEEARS returned non-JSON content for MOD13Q1.061:")


def test_probe_task_auth_reads_a_403_as_the_healthy_answer() -> None:
    session = FakeSession(FakeResponse(status_code=403, payload={"message": "Token not found"}))
    probe = appeears.probe_task_auth(session=session)

    assert probe.http_status == 403
    assert probe.protected is True
    assert probe.message == "Token not found"
    assert probe.to_dict()["endpoint"] == appeears.TASKS_URL


def test_probe_task_auth_reports_an_open_endpoint_honestly() -> None:
    probe = appeears.probe_task_auth(
        session=FakeSession(FakeResponse(status_code=200, payload=[], text="[]"))
    )
    assert probe.protected is False
    assert probe.http_status == 200
    assert probe.message == "[]"


def test_probe_task_auth_falls_back_to_the_raw_body() -> None:
    session = FakeSession(
        FakeResponse(
            status_code=403,
            text="  Forbidden  ",
            json_error=ValueError("no json"),
        )
    )
    probe = appeears.probe_task_auth(session=session)

    assert probe.protected is True
    assert probe.message == "Forbidden"


def test_probe_task_auth_raises_when_it_cannot_ask() -> None:
    session = FakeSession(error=requests.ConnectionError("unreachable"))
    with pytest.raises(AppEEARSError) as caught:
        appeears.probe_task_auth(session=session)
    assert str(caught.value) == "AppEEARS task probe failed: unreachable"


def _layer(name: str, *, quality: bool) -> AppEEARSLayer:
    return AppEEARSLayer(
        name=name,
        description="",
        output_type="float32",
        source_type="int16",
        scale_factor=None,
        add_offset=None,
        fill_value=None,
        valid_min=None,
        valid_max=None,
        units="",
        is_quality=quality,
        quality_layers=(),
    )


def test_summarise_layers_counts_each_role() -> None:
    summary = appeears.summarise_layers(
        {
            "ndvi": _layer("ndvi", quality=False),
            "evi": _layer("evi", quality=False),
            "qa": _layer("qa", quality=True),
        }
    )

    assert summary == {
        "layer_count": 3,
        "data_layer_count": 2,
        "quality_layer_count": 1,
        "data_layers": ["ndvi", "evi"],
        "quality_layers": ["qa"],
    }


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        ("", None),
        ("1.5", 1.5),
        ("abc", None),
        (0, 0.0),
        (0.0001, 0.0001),
    ],
)
def test_number_tolerates_appeears_empty_strings(value: Any, expected: float | None) -> None:
    assert appeears._number(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, ()),
        ("", ()),
        (["a", " b ", ""], ("a", "b")),
        ("['_250m_16_days_VI_Quality']", ("_250m_16_days_VI_Quality",)),
        ("['a', 'b']", ("a", "b")),
        ("bare_name", ("bare_name",)),
    ],
)
def test_quality_layers_parser(value: Any, expected: tuple[str, ...]) -> None:
    assert appeears._parse_quality_layers(value) == expected
