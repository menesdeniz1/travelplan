"""Engine-independent journey helpers shared by the route engine and the trip planner.

Flight card time parsing ("19:30 – 21:45", "23:10 – 01:35+1"), the night-wait window and its ranking
penalty, the default value of time, and the booking site of a rail/bus operator. These lived in the old
multimodal router; they moved here unchanged when that router was removed.
"""

import re
import urllib.parse
from typing import Any, Dict, Optional, Tuple

MINS_PER_DAY = 24 * 60
# A transfer wait that overlaps the 00:00-06:00 window by at least this many minutes is a "night wait"
NIGHT_WINDOW_END_MINS = 6 * 60
NIGHT_WAIT_MIN_OVERLAP_MINS = 180
# Hassle penalty added to the ranking score of a night-wait journey (TRY-equivalent)
NIGHT_WAIT_PENALTY_TRY = 1500.0
DEFAULT_TIME_VALUE_TRY_PER_HOUR = 150.0


def get_operator_booking_url(operator: str) -> str:
    op_lower = operator.lower()
    if "regiojet" in op_lower:
        return "https://regiojet.com"
    elif "öbb" in op_lower or "oebb" in op_lower or "railjet" in op_lower:
        return "https://www.oebb.at"
    elif "db" in op_lower or "ice" in op_lower or "bahn" in op_lower:
        return "https://www.bahn.de"
    elif "čd" in op_lower or "cd" in op_lower:
        return "https://www.cd.cz"
    elif "flixbus" in op_lower:
        return "https://www.flixbus.com"
    elif "hellenic" in op_lower:
        return "https://www.hellenictrain.gr"
    return "https://www.google.com/search?q=" + urllib.parse.quote(f"{operator} train tickets")


_HHMM_RE = re.compile(r'\b(\d{1,2}):(\d{2})\b')
# Like _HHMM_RE but also captures an optional "+N" arrival day suffix, e.g. "01:35+1"
_TIMES_WITH_DAY_RE = re.compile(r'\b(\d{1,2}):(\d{2})\b(?:\s*\+\s*(\d+))?')


def extract_flight_times(flight: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    """Return (departure "HH:MM", arrival "HH:MM") for a flight dict, or None if unknown.

    Accepts explicit departure_time/arrival_time fields, or the GoogleFlightsProvider
    "times" string (e.g. "19:30 – 21:45" or "23:10 – 01:35+1").
    """
    dep = flight.get("departure_time")
    arr = flight.get("arrival_time")
    if dep and arr:
        return str(dep).strip(), str(arr).strip()

    matches = _HHMM_RE.findall(flight.get("times") or "")
    if len(matches) < 2:
        return None
    (dh, dm), (ah, am) = matches[0], matches[1]
    if int(dh) > 23 or int(ah) > 23 or int(dm) > 59 or int(am) > 59:
        return None
    return f"{int(dh):02d}:{dm}", f"{int(ah):02d}:{am}"


def extract_flight_day_offset(flight: Dict[str, Any]) -> int:
    """Days after the departure date on which the flight lands, from the "+N" suffix of its "times" string.

    "23:50 – 01:05+1" -> 1. Returns 0 when there is no suffix or the string is unparsable.
    The caller must still treat an arrival earlier than the departure as a next-day arrival.
    """
    matches = _TIMES_WITH_DAY_RE.findall(flight.get("times") or "")
    if len(matches) < 2:
        return 0
    suffix = matches[1][2]
    return int(suffix) if suffix else 0


def _night_overlap_mins(start_abs: int, end_abs: int) -> int:
    """Minutes of the interval [start_abs, end_abs] (absolute minutes from search-date 00:00) inside a 00:00-06:00 window."""
    if end_abs <= start_abs:
        return 0
    total = 0
    for day in range(start_abs // MINS_PER_DAY, end_abs // MINS_PER_DAY + 1):
        win_start = day * MINS_PER_DAY
        win_end = win_start + NIGHT_WINDOW_END_MINS
        total += max(0, min(end_abs, win_end) - max(start_abs, win_start))
    return total
