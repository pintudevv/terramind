"""NASA POWER daily point client, for discovery only.

POWER is not a satellite instrument
-----------------------------------
It is a service that serves *reanalysis and model output* - primarily MERRA-2
lineage, with satellite-informed corrections depending on the parameter and
date. The response says so itself in ``header.sources``. TerraMind records
that field verbatim and treats POWER as model context, never as an independent
observation alongside IMERG or SMAP.

What the response actually looks like
-------------------------------------
A successful daily request returns::

    {
      "header": {"api": {"version": ...}, "sources": [...],
                 "fill_value": -999.0, "time_standard": "LST", ...},
      "parameters": {"T2M": {"units": "C", "longname": "..."}, ...},
      "properties": {"parameter": {"T2M": {"20230601": 33.76, ...}}}
    }

Two traps are handled explicitly:

* ``-999.0`` is a *missing value marker*, not a measurement. It is preserved
  as a float in the payload but counted as missing in the summary; silently
  coercing it to ``None`` would erase the evidence that the date exists.
* A bad date range returns HTTP **422**, not 400 or 200, with the explanation
  in a JSON ``messages`` list. That message is surfaced verbatim.

Only ``GET`` works; POWER answers ``HEAD`` with 404, so reachability cannot be
tested with a HEAD probe.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any, Final

import requests

from terramind.acquisition.errors import PowerError

#: Daily point endpoint. ``temporal/daily/point`` is a single lat/lon series,
#: not a gridded field, which is why the region centre is used.
POWER_DAILY_URL: Final[str] = "https://power.larc.nasa.gov/api/temporal/daily/point"

#: POWER's documented community for agricultural applications.
DEFAULT_COMMUNITY: Final[str] = "AG"

#: The marker POWER uses for "no value". Never a valid measurement.
DEFAULT_FILL_VALUE: Final[float] = -999.0


@dataclass(frozen=True, slots=True)
class PowerDay:
    """One day of values, keyed by POWER parameter name."""

    day: date
    values: Mapping[str, float]

    @property
    def missing(self) -> list[str]:
        """Parameters whose value for this day is the fill marker."""
        return [name for name, value in self.values.items() if value == DEFAULT_FILL_VALUE]

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.day.isoformat(),
            "values": dict(self.values),
            "missing_parameters": self.missing,
        }


@dataclass(frozen=True, slots=True)
class PowerSeries:
    """A parsed POWER daily response with its provenance intact."""

    latitude: float
    longitude: float
    community: str
    start: date
    end: date
    api_version: str | None
    sources: tuple[str, ...]
    fill_value: float
    time_standard: str | None
    parameter_meta: Mapping[str, Mapping[str, str]]
    days: tuple[PowerDay, ...]

    @property
    def units(self) -> dict[str, str]:
        """Units exactly as POWER reported them (``C``, ``mm/day``, ``MJ/m^2/day``)."""
        return {name: meta.get("units", "") for name, meta in self.parameter_meta.items()}

    @property
    def provenance(self) -> str:
        """One-line description of where the numbers come from."""
        return (
            "POWER API "
            + (self.api_version or "unknown version")
            + " / sources: "
            + (", ".join(self.sources) if self.sources else "not reported")
            + " (model/reanalysis context, not a raw satellite observation)"
        )

    def value(self, parameter: str, day: date) -> float | None:
        """Look up one parameter on one day, or ``None`` if absent."""
        for entry in self.days:
            if entry.day == day:
                return entry.values.get(parameter)
        return None

    def non_fill_count(self, parameter: str) -> int:
        return sum(
            1
            for entry in self.days
            if entry.values.get(parameter, DEFAULT_FILL_VALUE) != DEFAULT_FILL_VALUE
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "latitude": self.latitude,
            "longitude": self.longitude,
            "community": self.community,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "api_version": self.api_version,
            "sources": list(self.sources),
            "fill_value": self.fill_value,
            "time_standard": self.time_standard,
            "provenance": self.provenance,
            "parameters": {name: dict(meta) for name, meta in self.parameter_meta.items()},
            "days": [entry.to_dict() for entry in self.days],
        }


@dataclass(frozen=True, slots=True)
class AvailabilityProbe:
    """What POWER returned for one candidate start date."""

    requested_start: date
    http_status: int
    api_version: str | None
    sources: tuple[str, ...]
    available_parameters: tuple[str, ...]
    missing_parameters: tuple[str, ...]
    message: str | None

    @property
    def accepted(self) -> bool:
        return self.http_status == 200

    def to_dict(self) -> dict[str, Any]:
        return {
            "requested_start": self.requested_start.isoformat(),
            "http_status": self.http_status,
            "accepted": self.accepted,
            "api_version": self.api_version,
            "sources": list(self.sources),
            "available_parameters": list(self.available_parameters),
            "missing_parameters": list(self.missing_parameters),
            "message": self.message,
        }


def _error_message(response: requests.Response) -> str:
    """Extract POWER's own explanation, never inventing one."""
    try:
        payload = response.json()
    except (ValueError, json.JSONDecodeError):
        return (response.text or "").strip()[:400] or "no response body"

    if not isinstance(payload, Mapping):
        return str(payload)[:400]

    messages = payload.get("messages")
    if isinstance(messages, list) and messages:
        return "; ".join(str(item) for item in messages)
    if isinstance(messages, str) and messages:
        return messages

    header = payload.get("header")
    if isinstance(header, str) and header:
        return header
    return f"HTTP {response.status_code} with no explanation"


def _parse_payload(
    payload: Mapping[str, Any],
    *,
    latitude: float,
    longitude: float,
    community: str,
    start: date,
    end: date,
) -> PowerSeries:
    header = payload.get("header")
    if not isinstance(header, Mapping):
        raise PowerError("POWER payload has no header block; cannot establish provenance")

    api = header.get("api") if isinstance(header.get("api"), Mapping) else {}
    sources = header.get("sources")
    parameter_meta_raw = payload.get("parameters")
    values_raw = (payload.get("properties") or {}).get("parameter")

    if not isinstance(parameter_meta_raw, Mapping) or not isinstance(values_raw, Mapping):
        raise PowerError("POWER payload has no parameters/properties.parameter blocks")

    parameter_meta = {
        str(name): {str(k): str(v) for k, v in meta.items()}
        for name, meta in parameter_meta_raw.items()
        if isinstance(meta, Mapping)
    }

    # Union of dates across parameters: a parameter can be absent for a day
    # even when another parameter has a value.
    all_dates: set[str] = set()
    for series in values_raw.values():
        if isinstance(series, Mapping):
            all_dates.update(str(key) for key in series)

    days: list[PowerDay] = []
    for stamp in sorted(all_dates):
        try:
            day = date(int(stamp[:4]), int(stamp[4:6]), int(stamp[6:8]))
        except (ValueError, IndexError):
            continue
        values: dict[str, float] = {}
        for name, series in values_raw.items():
            if isinstance(series, Mapping) and stamp in series:
                try:
                    values[str(name)] = float(series[stamp])
                except (TypeError, ValueError):
                    continue
        days.append(PowerDay(day=day, values=values))

    raw_fill = header.get("fill_value", DEFAULT_FILL_VALUE)
    try:
        fill_value = float(raw_fill)
    except (TypeError, ValueError):
        fill_value = DEFAULT_FILL_VALUE

    api_version = api.get("version") if isinstance(api, Mapping) else None

    return PowerSeries(
        latitude=latitude,
        longitude=longitude,
        community=community,
        start=start,
        end=end,
        api_version=str(api_version) if api_version else None,
        sources=tuple(str(item) for item in sources) if isinstance(sources, list) else (),
        fill_value=fill_value,
        time_standard=str(header["time_standard"]) if header.get("time_standard") else None,
        parameter_meta=parameter_meta,
        days=tuple(days),
    )


def fetch_daily_point(
    latitude: float,
    longitude: float,
    start: date,
    end: date,
    parameters: Sequence[str],
    *,
    community: str = DEFAULT_COMMUNITY,
    timeout: float = 60.0,
    session: requests.Session | None = None,
) -> PowerSeries:
    """Fetch and parse a daily point series.

    Raises
    ------
    PowerError
        On a transport failure, a non-200 response, or an unparseable payload.
        For HTTP 4xx/5xx the message is POWER's own, verbatim.
    """
    if not parameters:
        raise PowerError("at least one POWER parameter is required")
    if start > end:
        raise PowerError(f"POWER window is not ordered: {start} .. {end}")

    params = {
        "parameters": ",".join(parameters),
        "community": community,
        "longitude": f"{longitude}",
        "latitude": f"{latitude}",
        "start": start.strftime("%Y%m%d"),
        "end": end.strftime("%Y%m%d"),
        "format": "JSON",
    }

    owns_session = session is None
    http = requests.Session() if session is None else session
    try:
        response = http.get(POWER_DAILY_URL, params=params, timeout=timeout)
    except requests.RequestException as exc:
        raise PowerError(f"POWER request failed: {exc}") from exc
    finally:
        if owns_session:
            http.close()

    if response.status_code != 200:
        raise PowerError(
            f"POWER rejected the request (HTTP {response.status_code}): {_error_message(response)}"
        )

    try:
        payload = response.json()
    except (ValueError, json.JSONDecodeError) as exc:
        raise PowerError(f"POWER returned non-JSON content: {exc}") from exc

    if not isinstance(payload, Mapping):
        raise PowerError("POWER returned a JSON value that is not an object")

    return _parse_payload(
        payload,
        latitude=latitude,
        longitude=longitude,
        community=community,
        start=start,
        end=end,
    )


def probe_availability(
    latitude: float,
    longitude: float,
    parameters: Sequence[str],
    probe_dates: Sequence[date],
    *,
    community: str = DEFAULT_COMMUNITY,
    span_days: int = 2,
    timeout: float = 60.0,
) -> list[AvailabilityProbe]:
    """Probe several candidate start dates to establish temporal coverage.

    A short span keeps each probe cheap: the question is "does the service
    accept this date and return real values?", not "what happened that week".
    POWER answers a too-early date with HTTP 422 and a sentence naming the
    first available day, which is captured here rather than guessed.
    """
    from datetime import timedelta  # local: only this function needs it

    probes: list[AvailabilityProbe] = []
    for probe_start in probe_dates:
        probe_end = probe_start + timedelta(days=max(span_days - 1, 0))
        try:
            series = fetch_daily_point(
                latitude,
                longitude,
                probe_start,
                probe_end,
                parameters,
                community=community,
                timeout=timeout,
            )
        except PowerError as exc:
            message = str(exc)
            status = _status_from_error(message)
            probes.append(
                AvailabilityProbe(
                    requested_start=probe_start,
                    http_status=status,
                    api_version=None,
                    sources=(),
                    available_parameters=(),
                    missing_parameters=tuple(parameters),
                    message=message,
                )
            )
            continue

        available: list[str] = []
        missing: list[str] = []
        for name in parameters:
            if series.non_fill_count(name) > 0:
                available.append(name)
            else:
                missing.append(name)

        probes.append(
            AvailabilityProbe(
                requested_start=probe_start,
                http_status=200,
                api_version=series.api_version,
                sources=series.sources,
                available_parameters=tuple(available),
                missing_parameters=tuple(missing),
                message=None,
            )
        )
    return probes


def _status_from_error(message: str) -> int:
    """Recover the HTTP status POWER reported, from the wrapped message."""
    marker = "HTTP "
    start = message.find(marker)
    if start == -1:
        return 0
    digits = ""
    for char in message[start + len(marker) :]:
        if not char.isdigit():
            break
        digits += char
    return int(digits) if digits else 0
