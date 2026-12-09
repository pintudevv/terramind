"""Select the SMAP L4 daily sample that Phase 4 is allowed to download.

Why a selection step exists
---------------------------
``SPL4SMGP`` publishes eight granules per calendar day, one per three-hour
sampling window (``013000Z`` ... ``223000Z``). The Phase 4 plan approved
exactly one window, ``103000Z`` (09:00-12:00 UTC), for the 92 days of June,
July and August 2023. Downloading by date range alone would fetch all 737
granules and 103.6 GiB instead of 92 granules and 13.1 GiB.

This module therefore decides *which* granules are in scope, and records
everything it rejects together with the reason. Nothing here touches the
network, the filesystem or credentials: it turns already-discovered
:class:`~terramind.acquisition.models.GranuleRecord` objects into a plan that
can be reviewed before a single byte is downloaded.

Filename parsing, and why it is not an equality test
----------------------------------------------------
The real identifiers are not uniform::

    SMAP_L4_SM_gph_20230601T103000_Vv8010_001.h5
    SMAP_L4_SM_gph_20230831T103000_Vv8012_001.h5_u9loH5HD

The processing version changes mid-period and some names carry a trailing
provider suffix. Matching a literal filename would silently drop files, so the
date (``[15:23]``) and the sampling label (``[24:30]``) are parsed by position
and the local filename keeps everything up to and including ``.h5``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Final

from terramind.acquisition.config import SearchWindow
from terramind.acquisition.errors import SmapSelectionError
from terramind.acquisition.models import GranuleRecord

#: Every SPL4SMGP granule identifier starts with this.
GRANULE_PREFIX: Final[str] = "SMAP_L4_SM_gph_"

#: The single approved sampling label. See ``docs/proposals/smap-l4-daily-sample.md``.
SAMPLING_LABEL: Final[str] = "103000"

#: Human-readable form of that label, for reports and manifests.
SAMPLING_WINDOW_UTC: Final[str] = "09:00-12:00"

#: ``SMAP_L4_SM_gph_`` is 15 characters, then ``YYYYMMDD`` (8), ``T``, ``HHMMSS``.
_DATE_SLICE: Final[slice] = slice(15, 23)
_LABEL_SLICE: Final[slice] = slice(24, 30)
_SEPARATOR_INDEX: Final[int] = 23

#: Characters allowed in a local filename. The real names use nothing else, and
#: rejecting separators and spaces keeps a hostile identifier from escaping the
#: destination directory.
_LOCAL_NAME_ALLOWED: Final[frozenset[str]] = frozenset(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-+"
)

#: CMR reports granule size in MiB despite calling the unit "MB". Multiplying by
#: this gives bytes; the evidence for the unit is in the Phase 3 manifest, where
#: 144.012 MiB matches a 151,007,499-byte granule.
_BYTES_PER_MIB: Final[int] = 1024 * 1024

#: Expected UTC clock time at the start of a ``103000`` granule.
_EXPECTED_BEGIN_TIME: Final[time] = time(9, 0, 0)
_EXPECTED_END_TIME: Final[time] = time(12, 0, 0)

#: Allowed difference between the catalogue's timestamp and the expected one.
#: Real UMM-G values carry fractional seconds (``09:00:00.000Z``), so an exact
#: string comparison would reject valid granules; one second is far tighter than
#: the three-hour spacing between sampling windows.
_TEMPORAL_TOLERANCE: Final[timedelta] = timedelta(seconds=1)


@dataclass(frozen=True, slots=True)
class SmapGranule:
    """One approved granule, with everything needed to download and audit it."""

    granule_id: str
    """NASA's original identifier, exactly as CMR reported it. Never rewritten."""

    observation_date: str
    """``YYYY-MM-DD`` parsed from the identifier."""

    label: str
    """The ``HHMMSS`` sampling label; always :data:`SAMPLING_LABEL` here."""

    local_filename: str
    """Basename to write locally: the identifier truncated after ``.h5``."""

    download_url: str
    size_bytes: int
    """Bytes estimated from CMR's MiB figure. A plausibility check, not a checksum."""

    temporal_begin: str | None
    temporal_end: str | None
    cmr_granule_concept_id: str

    def to_dict(self) -> dict[str, Any]:
        """Manifest-friendly form. Keys are stable; later phases may add more."""
        return {
            "granule_id": self.granule_id,
            "observation_date": self.observation_date,
            "label": self.label,
            "local_filename": self.local_filename,
            "download_url": self.download_url,
            "size_bytes": self.size_bytes,
            "temporal_begin": self.temporal_begin,
            "temporal_end": self.temporal_end,
            "cmr_granule_concept_id": self.cmr_granule_concept_id,
        }

    @property
    def year(self) -> str:
        return self.observation_date[:4]

    @property
    def month(self) -> str:
        return self.observation_date[5:7]


@dataclass(frozen=True, slots=True)
class SmapSelection:
    """The outcome of filtering a discovery result down to one daily sample."""

    granules: tuple[SmapGranule, ...]
    missing_dates: tuple[str, ...]
    ignored: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    """Reason -> rejected granule identifiers.

    Two reasons are produced here: ``label`` (a different sampling window) and
    ``outside_window`` (a granule dated outside the requested interval, such as
    the previous evening's ``21:00-24:00`` granule that a full-day CMR query
    returns).
    """

    @property
    def count(self) -> int:
        return len(self.granules)

    @property
    def total_bytes(self) -> int:
        return sum(granule.size_bytes for granule in self.granules)

    @property
    def dates(self) -> tuple[str, ...]:
        return tuple(granule.observation_date for granule in self.granules)


def parse_granule_id(granule_id: str) -> tuple[str, str]:
    """Return ``(YYYY-MM-DD, HHMMSS)`` parsed from a granule identifier.

    Raises
    ------
    SmapSelectionError
        If the identifier does not have the documented shape. The message names
        the identifier so a human can look it up in CMR.
    """
    name = granule_id.strip()
    if not name.startswith(GRANULE_PREFIX):
        raise SmapSelectionError(
            f"granule id does not start with '{GRANULE_PREFIX}': {granule_id!r}"
        )
    if len(name) < 30:
        raise SmapSelectionError(f"granule id is too short to carry a date and label: {name!r}")

    date_part = name[_DATE_SLICE]
    label_part = name[_LABEL_SLICE]
    if name[_SEPARATOR_INDEX] != "T":
        raise SmapSelectionError(
            f"granule id has no 'T' between date and time at position {_SEPARATOR_INDEX}: {name!r}"
        )
    if not date_part.isdigit() or len(date_part) != 8:
        raise SmapSelectionError(f"granule id has a non-numeric date '{date_part}': {name!r}")
    if not label_part.isdigit():
        raise SmapSelectionError(f"granule id has a non-numeric label '{label_part}': {name!r}")

    try:
        parsed = date.fromisoformat(f"{date_part[0:4]}-{date_part[4:6]}-{date_part[6:8]}")
    except ValueError as exc:
        raise SmapSelectionError(
            f"granule id carries an impossible date '{date_part}': {name!r}"
        ) from exc
    return parsed.isoformat(), label_part


def local_filename(granule_id: str) -> str:
    """Basename for a granule: the identifier truncated after the first ``.h5``.

    ``SMAP_L4_SM_gph_20230831T103000_Vv8012_001.h5_u9loH5HD`` becomes
    ``SMAP_L4_SM_gph_20230831T103000_Vv8012_001.h5``. Keeping the suffix would
    create a file whose extension is not ``.h5``; dropping the version would
    make two different processing versions collide.
    """
    name = granule_id.strip()
    marker = name.find(".h5")
    if marker == -1:
        raise SmapSelectionError(f"granule id does not contain '.h5': {name!r}")

    stem = name[: marker + 3]
    illegal = sorted(set(stem) - _LOCAL_NAME_ALLOWED)
    if illegal:
        raise SmapSelectionError(
            f"granule id contains characters not allowed in a local filename "
            f"({''.join(illegal)!r}): {name!r}"
        )
    return stem


def expected_dates(window: SearchWindow) -> tuple[str, ...]:
    """Every calendar date in ``window``, inclusive, as ``YYYY-MM-DD``."""
    if window.end < window.start:
        raise SmapSelectionError(
            f"search window ends before it starts: {window.start} .. {window.end}"
        )

    days: list[str] = []
    cursor = window.start
    while cursor <= window.end:
        days.append(cursor.isoformat())
        cursor += timedelta(days=1)
    return tuple(days)


def _size_bytes(record: GranuleRecord) -> int:
    if record.file_size_mb is None:
        raise SmapSelectionError(
            f"CMR reported no size for '{record.granule_id}'; refusing to plan a "
            "download whose volume cannot be estimated"
        )
    size = round(float(record.file_size_mb) * _BYTES_PER_MIB)
    if size <= 0:
        raise SmapSelectionError(
            f"CMR reported a non-positive size for '{record.granule_id}': {record.file_size_mb} MiB"
        )
    return size


def _parse_timestamp(value: str, *, field_name: str, granule_id: str) -> datetime:
    """Parse a UMM-G timestamp into an aware UTC ``datetime``.

    CMR answers with ``2023-06-01T09:00:00.000Z``: fractional seconds and a
    bare ``Z`` suffix, neither of which ``datetime.fromisoformat`` accepted
    before Python 3.11 handled ``Z``. Mapping ``Z`` to ``+00:00`` first keeps
    this working on every supported version.
    """
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise SmapSelectionError(
            f"granule '{granule_id}' has an unparsable {field_name} timestamp {value!r}"
        ) from exc
    if parsed.tzinfo is None:
        raise SmapSelectionError(
            f"granule '{granule_id}' has a {field_name} timestamp without a time zone "
            f"({value!r}); UTC cannot be assumed"
        )
    return parsed.astimezone(UTC)


def _check_temporal(record: GranuleRecord, observation_date: str) -> tuple[str | None, str | None]:
    """Confirm the granule's own temporal extent matches the ``103000`` window.

    The label is derived from the filename, but the filename is metadata too.
    Checking the time range CMR reports catches a mislabelled or renamed object
    before 145 MiB are transferred.
    """
    temporal = record.temporal_range or {}
    begin = temporal.get("begin") or None
    end = temporal.get("end") or None
    if begin is None:
        raise SmapSelectionError(
            f"CMR reported no start time for '{record.granule_id}'; the sampling "
            "window cannot be confirmed"
        )

    expected_day = date.fromisoformat(observation_date)
    begin_at = _parse_timestamp(begin, field_name="start", granule_id=record.granule_id)
    expected_begin = datetime.combine(expected_day, _EXPECTED_BEGIN_TIME, tzinfo=UTC)
    if abs(begin_at - expected_begin) > _TEMPORAL_TOLERANCE:
        raise SmapSelectionError(
            f"granule '{record.granule_id}' has label {SAMPLING_LABEL} but starts at "
            f"{begin!r}; expected {expected_begin.isoformat()}"
        )

    if end is not None:
        end_at = _parse_timestamp(end, field_name="end", granule_id=record.granule_id)
        expected_end = datetime.combine(expected_day, _EXPECTED_END_TIME, tzinfo=UTC)
        if abs(end_at - expected_end) > _TEMPORAL_TOLERANCE:
            raise SmapSelectionError(
                f"granule '{record.granule_id}' has label {SAMPLING_LABEL} but ends at "
                f"{end!r}; expected {expected_end.isoformat()}"
            )
    return begin, end


def select_daily_sample(records: Sequence[GranuleRecord], window: SearchWindow) -> SmapSelection:
    """Filter discovered granules down to one per day at the approved label.

    Raises
    ------
    SmapSelectionError
        On an unparsable identifier, a duplicate identifier, two granules for
        the same day, a missing download URL, an unverifiable size, or a
        temporal extent that contradicts the label. All of these mean the
        discovery result is not the approved sample.
    """
    wanted = set(expected_dates(window))
    selected: dict[str, SmapGranule] = {}
    seen_ids: set[str] = set()
    ignored: dict[str, list[str]] = {"label": [], "outside_window": []}

    for record in records:
        observation_date, label = parse_granule_id(record.granule_id)

        if record.granule_id in seen_ids:
            raise SmapSelectionError(
                f"granule '{record.granule_id}' appears more than once in the CMR result"
            )
        seen_ids.add(record.granule_id)

        if observation_date not in wanted:
            ignored["outside_window"].append(record.granule_id)
            continue
        if label != SAMPLING_LABEL:
            ignored["label"].append(record.granule_id)
            continue
        if observation_date in selected:
            existing = selected[observation_date]
            raise SmapSelectionError(
                f"two granules claim {observation_date}: '{existing.granule_id}' and "
                f"'{record.granule_id}'; the daily sample is ambiguous"
            )
        if not record.download_url:
            raise SmapSelectionError(f"granule '{record.granule_id}' has no HTTPS download link")

        begin, end = _check_temporal(record, observation_date)
        concept_id = str(record.access_metadata.get("granule_concept_id") or "")

        selected[observation_date] = SmapGranule(
            granule_id=record.granule_id,
            observation_date=observation_date,
            label=label,
            local_filename=local_filename(record.granule_id),
            download_url=record.download_url,
            size_bytes=_size_bytes(record),
            temporal_begin=begin,
            temporal_end=end,
            cmr_granule_concept_id=concept_id,
        )

    granules = tuple(selected[key] for key in sorted(selected))
    missing = tuple(day for day in sorted(wanted) if day not in selected)
    return SmapSelection(
        granules=granules,
        missing_dates=missing,
        ignored={reason: tuple(ids) for reason, ids in ignored.items() if ids},
    )


def summarise_selection(selection: SmapSelection, window: SearchWindow) -> dict[str, Any]:
    """Aggregate a selection for the pre-download gate and the manifest."""
    total = selection.total_bytes
    return {
        "product": "SPL4SMGP",
        "sampling_label": SAMPLING_LABEL,
        "sampling_window_utc": SAMPLING_WINDOW_UTC,
        "window": {
            "start": window.start.isoformat(),
            "end": window.end.isoformat(),
            "days": len(expected_dates(window)),
        },
        "selected_count": selection.count,
        "selected_bytes": total,
        "selected_gib": round(total / (1024**3), 3),
        "mean_bytes": int(total / selection.count) if selection.count else 0,
        "first_date": selection.dates[0] if selection.granules else None,
        "last_date": selection.dates[-1] if selection.granules else None,
        "missing_dates": list(selection.missing_dates),
        "ignored": {reason: len(ids) for reason, ids in selection.ignored.items()},
        "ignored_examples": {reason: list(ids[:3]) for reason, ids in selection.ignored.items()},
    }


# ---------------------------------------------------------------------------
# Approved-scope gate
# ---------------------------------------------------------------------------
# The numbers below are the Phase 4 agreement, not a convenience default. Before
# a 13 GiB transfer starts, the live CMR answer is compared against them and the
# run stops if anything drifted. Keeping the policy here (rather than in the
# script) means it is importable, typed and testable without touching a network.
#
# Evidence for the figures is in
# ``data/interim/manifests/smap_cadence_probe__20261118.json``.

#: First and last day of the approved sample, inclusive.
APPROVED_START: Final[date] = date(2023, 6, 1)
APPROVED_END: Final[date] = date(2023, 8, 31)

#: One granule per day for 92 days.
APPROVED_GRANULE_COUNT: Final[int] = 92

#: Sum of the 92 granules' CMR-reported sizes: 13.064 GiB.
APPROVED_TOTAL_BYTES: Final[int] = 14_027_180_252

#: CMR sizes are rounded to whole MiB and the catalogue changes over time, so a
#: small drift is expected. Five percent is a sanity band, not an equality test:
#: a missing granule is caught by the count, this catches a wrong collection.
TOTAL_BYTES_TOLERANCE: Final[float] = 0.05

#: Disk needed = estimate * this factor, plus a flat headroom for manifests,
#: logs and the partial file that a resume leaves behind.
DISK_OVERHEAD_FACTOR: Final[float] = 1.1
DISK_HEADROOM_BYTES: Final[int] = 2 * 1024**3

#: Directory created under the raw data root: ``smap/SPL4SMGP/YYYY/MM/``.
PRODUCT_DIRECTORY: Final[str] = "SPL4SMGP"
RAW_CATEGORY: Final[str] = "smap"

#: Every HDF5 file starts with this eight-byte signature. Without ``h5py`` this
#: is the strongest "is it actually an HDF5 container?" check available; reading
#: the science fields is a Phase 5 job.
HDF5_SIGNATURE: Final[bytes] = b"\x89HDF\r\n\x1a\n"


def approved_window() -> SearchWindow:
    """The approved date range as a :class:`SearchWindow`."""
    return SearchWindow(start=APPROVED_START, end=APPROVED_END)


def required_free_bytes(estimate: int) -> int:
    """Disk space that must be free before downloading ``estimate`` bytes."""
    if estimate < 0:
        raise ValueError(f"estimate must not be negative, got {estimate}")
    return int(estimate * DISK_OVERHEAD_FACTOR) + DISK_HEADROOM_BYTES


def destination_path(raw_root: Path, granule: SmapGranule) -> Path:
    """Where one granule belongs: ``<raw>/smap/SPL4SMGP/YYYY/MM/<name>.h5``.

    The product/version directories mirror NASA's own object layout so a local
    tree can be compared against a remote listing by eye.
    """
    return (
        Path(raw_root)
        / RAW_CATEGORY
        / PRODUCT_DIRECTORY
        / granule.year
        / granule.month
        / granule.local_filename
    )


def has_hdf5_signature(path: Path) -> bool:
    """True when the first eight bytes of ``path`` are the HDF5 signature."""
    try:
        with Path(path).open("rb") as handle:
            return handle.read(len(HDF5_SIGNATURE)) == HDF5_SIGNATURE
    except OSError:
        return False


def gate_failures(
    selection: SmapSelection,
    window: SearchWindow,
    *,
    free_bytes: int | None = None,
) -> list[str]:
    """Return every reason the selection is not the approved Phase 4 sample.

    An empty list means the gate passed. Each string is a complete sentence a
    human can act on, because this list is printed verbatim before an abort.

    ``free_bytes`` is optional: when omitted only the selection is judged, which
    is what a review of a stored manifest can do offline.
    """
    failures: list[str] = []

    if window.start != APPROVED_START or window.end != APPROVED_END:
        failures.append(
            f"search window is {window.start.isoformat()} .. {window.end.isoformat()} "
            f"but the approved window is {APPROVED_START.isoformat()} .. "
            f"{APPROVED_END.isoformat()}"
        )

    if selection.count != APPROVED_GRANULE_COUNT:
        failures.append(
            f"selection has {selection.count} granules but the approved daily sample "
            f"has {APPROVED_GRANULE_COUNT}"
        )

    if selection.missing_dates:
        count = len(selection.missing_dates)
        listed = ", ".join(selection.missing_dates[:5])
        if count == 1:
            failures.append(f"approved date {listed} has no granule at label {SAMPLING_LABEL}")
        else:
            more = f" (+{count - 5} more)" if count > 5 else ""
            failures.append(
                f"{count} approved dates have no granule at label {SAMPLING_LABEL}: {listed}{more}"
            )

    total = selection.total_bytes
    low = int(APPROVED_TOTAL_BYTES * (1.0 - TOTAL_BYTES_TOLERANCE))
    high = int(APPROVED_TOTAL_BYTES * (1.0 + TOTAL_BYTES_TOLERANCE))
    if not low <= total <= high:
        failures.append(
            f"selection totals {total} bytes but the approved estimate is "
            f"{APPROVED_TOTAL_BYTES} bytes; {low}..{high} is the accepted band"
        )

    if free_bytes is not None:
        required = required_free_bytes(total)
        if free_bytes < required:
            failures.append(
                f"only {free_bytes} bytes are free on the destination volume but "
                f"{required} bytes are needed for this download"
            )

    return failures
