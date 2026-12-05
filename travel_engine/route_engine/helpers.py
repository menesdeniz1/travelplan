"""Route engine helpers without engine state: side scores, option keys, ground prices, kwarg checks."""

from __future__ import annotations

import inspect
import math
import os
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Sequence, Tuple

from travel_engine import airports as _airports
from travel_engine.airports import Airport

from .constants import DATE_FMT, DEDUPE_TOTAL_TOLERANCE, DEFER_QUEUE_ENV, LCC_HUBS, _CODE_RE
from .timeutil import _moment_key


def _far_tier(ap: Airport) -> int:
    """Probe order of far candidates: LCC bases (flight volume) first, then major cities (the curated city
    table; the bundled data has no population), then other large airports. Nearest first inside a tier."""
    if ap.iata in LCC_HUBS:
        return 0
    if _airports._table_lookup(ap.city) is not None:
        return 1
    return 2


def _sorted_airports(airports: Sequence[Airport]) -> List[Airport]:
    return sorted(airports, key=lambda a: (a.size != "large", a.iata))


def _next_day(date: str) -> str:
    return (datetime.strptime(date, DATE_FMT) + timedelta(days=1)).strftime(DATE_FMT)


def _side_value(ap: Airport, km: float, own: bool, near: bool, history: bool) -> float:
    """Ranking score of a side candidate (higher is better)."""
    value = 10.0 if own else 0.0
    value += 3.0 if ap.size == "large" else 1.0
    if ap.iata in LCC_HUBS:
        value += 4.0 if (own or near) else 1.0
    value += 1.0 if history else 0.0
    return value - km / 100.0


def _layover_codes(raw: Dict[str, Any], frm: str, to: str) -> List[str]:
    ends = {frm, to}
    codes = _CODE_RE.findall(str(raw.get("layover_info") or ""))
    if not codes:
        codes = _CODE_RE.findall(str(raw.get("airports") or ""))
    out: List[str] = []
    for code in codes:
        if code not in ends and code not in out:
            out.append(code)
    return out


def _flight_key(option: Dict[str, Any]) -> Tuple[Tuple[str, str, str, str], ...]:
    """The flight set of an option: (from, to, depart, arrive) per flight leg. Empty for ground-only options."""
    return tuple((l["from"], l["to"], _moment_key(l, "depart"), _moment_key(l, "arrive"))
                 for l in option["legs"] if l["type"] == "flight")


def _totals_close(a: float, b: float) -> bool:
    return abs(a - b) <= DEDUPE_TOTAL_TOLERANCE * max(abs(a), abs(b), 1.0)


def _estimated_ground_legs(option: Dict[str, Any]) -> int:
    return sum(1 for l in option["legs"]
               if l["type"] not in ("flight", "transfer") and l.get("is_estimated"))


def _segment_price(seg: Any) -> Optional[float]:
    """A ground segment's price in TRY, or None when unknown (never a substitute value).

    A zero price on an estimated segment is a placeholder that a live source uses when it has no fare, so
    it counts as unknown too.
    """
    raw = getattr(seg, "price_try", None)
    if raw is None:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    if getattr(seg, "price_is_estimated", False) and value <= 0:
        return None
    return value


def _segment_price_from(seg: Any) -> Optional[float]:
    """The indicative "from" price of a segment (price_from_try, real but not date-specific), or None."""
    raw = getattr(seg, "price_from_try", None)
    if raw is None:
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 0 else None


def _real_segment(seg: Any) -> bool:
    """True when both the times and the price of a ground segment are real (neither is an estimate)."""
    return not (getattr(seg, "is_estimated", False) or getattr(seg, "price_is_estimated", False))


def _transfer_price_is_estimated(info: Dict[str, Any]) -> bool:
    """Transfer prices are estimates unless the cost module says otherwise (official fare: False)."""
    return bool(info.get("price_is_estimated", True))


_SUPPORTS_KWARG_CACHE: Dict[Tuple[Any, str], bool] = {}


def _signature_accepts(func: Any, name: str) -> bool:
    try:
        params = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return False
    if name in params:
        return True
    return any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


def _supports_kwarg(func: Any, name: str) -> bool:
    """True when ``func`` takes a keyword ``name``: declared by name, or through a ``**kwargs`` that forwards it
    (a wrapper such as a timing shim). Checked once per call, no exceptions."""
    key = (getattr(func, "__func__", func), name)
    try:
        if key in _SUPPORTS_KWARG_CACHE:
            return _SUPPORTS_KWARG_CACHE[key]
    except TypeError:
        return _signature_accepts(func, name)

    result = _signature_accepts(func, name)
    try:
        _SUPPORTS_KWARG_CACHE[key] = result
    except TypeError:
        pass
    return result


def _real_only_violation(option: Dict[str, Any]) -> bool:
    """True when an option uses any estimate, so real_data_only drops it: an estimated non-transfer leg
    (estimated ground times or fare) or an estimated cost part (tickets, baggage, transfers, hotel)."""
    for leg in option["legs"]:
        if leg["type"] not in ("flight", "transfer") and leg.get("is_estimated"):
            return True
    return bool((option.get("cost_breakdown") or {}).get("estimated_parts"))


def _flight_card_price(raw: Dict[str, Any]) -> Optional[float]:
    """A flight card's fare in TRY, or None when missing, unreadable, not finite or not positive."""
    try:
        price = float(raw.get("total_price_try"))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(price) or price <= 0:
        return None
    return price


# ---------------------------------------------------------------- deferred queue (O-9)
# Source-independent: these know nothing about a price source, a provider or the engine's state. The caller
# turns what it knows (ground segments, flights of earlier searches, a calendar minimum) into Link records.

def defer_queue_enabled() -> bool:
    """Opt-in: True only when TRAVELPLAN_DEFER_QUEUE is '1', 'true' or 'yes'. Read on every call, default off."""
    return os.environ.get(DEFER_QUEUE_ENV, "").strip().lower() in ("1", "true", "yes")


class Link(NamedTuple):
    """One way to get to a stop, or on from it: a ground connection, or the flights of an earlier leg.

    known: False while the answer has not been asked yet (a search still ahead in the queue).
    count: services or flights found (0 with known=True: asked, nothing found).
    price: the cheapest real price among them; None when unknown (no fare, or only an estimate).
    """
    known: bool = True
    count: int = 0
    price: Optional[float] = None


def reachable(links: Iterable[Link]) -> Optional[bool]:
    """Can a stop (a side candidate, a connection airport) really be reached through ``links``?

    True: at least one link found something (a ground connection exists, or the first leg returned flights).
    False: every link was asked and none found anything.
    None: undecided: no link at all, or nothing found so far while an answer is still missing.
    """
    links = list(links)
    if any(link.count > 0 for link in links):
        return True
    if links and all(link.known for link in links):
        return False
    return None


def _cheapest_link(links: Iterable[Link]) -> float:
    """Lower bound of the price of getting through ``links``: 0 unless every link is known and every link that
    found something has a real price (then the cheapest of them)."""
    links = list(links)
    found = [link for link in links if link.count > 0]
    if not found or any(not link.known for link in links) or any(link.price is None for link in found):
        return 0.0
    return max(0.0, min(float(link.price) for link in found))


def lower_bound(leg_price: Optional[float] = None, access: Iterable[Link] = (),
                egress: Iterable[Link] = ()) -> float:
    """Lower bound of the total price of any chain that uses the searched leg.

    leg_price: the known minimum price of the leg itself (None: unknown, adds 0).
    access: the ways to the leg's departure end; egress: the ways on from its arrival end. Each side adds its
    cheapest known price; a side without links, with an unanswered link or with an unpriced one adds 0, so the
    result never overstates. It is compared with the best total found so far (see _Run.defer_reason).
    The caller must give a side every way a chain could take there, or leave the side out: the bound is only
    as low as the cheapest link it is given.
    """
    own = float(leg_price) if leg_price is not None and math.isfinite(float(leg_price)) and leg_price > 0 else 0.0
    return own + _cheapest_link(access) + _cheapest_link(egress)
