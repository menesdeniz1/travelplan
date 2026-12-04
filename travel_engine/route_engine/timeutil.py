"""Small text helpers and time-zone helpers of the route engine (UTC instants, local wall-clock text)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from travel_engine.journey_common import NIGHT_WAIT_MIN_OVERLAP_MINS, _night_overlap_mins

from .constants import DATETIME_FMT, _HHMM_RE


# ---------------------------------------------------------------- small helpers

def _station_name(value: Any) -> Optional[str]:
    """A station name as text, or None when missing or blank."""
    text = str(value or "").strip()
    return text or None


def _hhmm(text: Any) -> Optional[Tuple[int, int]]:
    match = _HHMM_RE.match(str(text or ""))
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        return None
    return hour, minute


def _hm_text(moment: datetime) -> str:
    return f"{moment.hour:02d}:{moment.minute:02d}"


def departure_date_warning(day: str) -> str:
    """"28.10 kalkışlı uygun seçenek bulunamadı" for an ISO departure date (the warning is about departures)."""
    try:
        label = datetime.strptime(str(day), "%Y-%m-%d").strftime("%d.%m")
    except ValueError:
        label = str(day)
    return f"{label} kalkışlı uygun seçenek bulunamadı"


# Human labels for airport transfer legs (the UI shows these as the leg's operator). The costs module
# supplies "label" itself; this table is only for cost modules that do not (fakes, old results).
TRANSFER_FALLBACK_LABEL = "Tahmini transfer"
_TRANSFER_MODE_LABELS = {"bus": "otobüs", "metro": "metro", "train": "tren", "taxi": "taksi"}


def _transfer_label(info: Dict[str, Any]) -> str:
    label = str(info.get("label") or "").strip()
    if label:
        return label
    return _TRANSFER_MODE_LABELS.get(str(info.get("mode") or ""), TRANSFER_FALLBACK_LABEL)


# ---------------------------------------------------------------- time zones
#
# Every instant inside the engine is an aware datetime in UTC: arithmetic (buffers, durations, stays)
# is done on UTC, because adding a timedelta to a zoneinfo datetime is wall-clock arithmetic and is
# wrong across a DST change. The zone of each leg endpoint is kept next to the instant and is used only
# to read a wall-clock time (a station timetable, a flight card, the night window) or to print it.

UTC = timezone.utc


@lru_cache(maxsize=256)
def _zone(name: str) -> ZoneInfo:
    return ZoneInfo(name)


def _wall_to_utc(wall: datetime, zone: str) -> datetime:
    """A naive wall-clock time in IANA zone ``zone`` as an aware UTC datetime (fold=0 in an overlap)."""
    return wall.replace(tzinfo=_zone(zone)).astimezone(UTC)


def _to_local(moment: datetime, zone: str) -> datetime:
    """An aware instant as a naive wall-clock time in ``zone``."""
    return moment.astimezone(_zone(zone)).replace(tzinfo=None)


def _fmt(moment: datetime) -> str:
    """Naive local wall-clock text (YYYY-MM-DDTHH:MM) of an already-local datetime."""
    return moment.strftime(DATETIME_FMT)


def _fmt_local(moment: datetime, zone: str) -> str:
    return _fmt(_to_local(moment, zone))


def _fmt_utc(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _place_at_or_after(base: datetime, hhmm: Tuple[int, int], zone: str,
                       not_before: Optional[datetime]) -> datetime:
    """Clock time ``hhmm`` on the local day of ``base`` in ``zone`` (UTC), moved to later days until it is
    not before ``not_before`` (an aware UTC instant)."""
    wall = base.replace(hour=hhmm[0], minute=hhmm[1], second=0, microsecond=0)
    candidate = _wall_to_utc(wall, zone)
    while not_before is not None and candidate < not_before:
        wall += timedelta(days=1)
        candidate = _wall_to_utc(wall, zone)
    return candidate


def _night_wait(start: datetime, end: datetime, zone: str) -> bool:
    """True when the wait from ``start`` to ``end`` (aware UTC) overlaps the local 00:00-06:00 window of the
    waiting place (``zone``) by at least NIGHT_WAIT_MIN_OVERLAP_MINS. The wait is measured in real minutes."""
    if end <= start:
        return False
    local = _to_local(start, zone)
    start_m = local.hour * 60 + local.minute
    end_m = start_m + int((end - start).total_seconds() // 60)
    return _night_overlap_mins(start_m, end_m) >= NIGHT_WAIT_MIN_OVERLAP_MINS


def _ground_arrival(seg: Any, dep: datetime, src_zone: str, dst_zone: str) -> Optional[datetime]:
    """Arrival instant (aware UTC) of a ground segment that departs at ``dep``.

    The segment's arrival_time is a clock time in the destination zone. Its day is the one of the local
    departure date, or a day either side, whichever puts the arrival after the departure and closest to
    departure + duration_mins (the cross-check). Without arrival_time the duration alone decides.
    """
    try:
        minutes: Optional[int] = int(seg.duration_mins)
    except (TypeError, ValueError):
        minutes = None
    expected = dep + timedelta(minutes=minutes) if minutes is not None else None
    arr_hm = _hhmm(getattr(seg, "arrival_time", ""))
    if arr_hm is None:
        return expected
    dep_day = _to_local(dep, src_zone).replace(hour=0, minute=0, second=0, microsecond=0)
    candidates: List[datetime] = []
    for offset in (-1, 0, 1, 2):
        wall = (dep_day + timedelta(days=offset)).replace(hour=arr_hm[0], minute=arr_hm[1])
        moment = _wall_to_utc(wall, dst_zone)
        if moment > dep:
            candidates.append(moment)
    if not candidates:
        return expected
    if expected is None:
        return min(candidates)
    return min(candidates, key=lambda m: (abs((m - expected).total_seconds()), m))


def _moment_key(leg: Dict[str, Any], key: str) -> str:
    """An option leg's instant as a sort/identity key (UTC when the leg carries it)."""
    return str(leg.get(f"{key}_utc") or leg.get(f"{key}_at"))
