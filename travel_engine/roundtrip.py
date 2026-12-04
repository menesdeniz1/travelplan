"""Round-trip combinations (Faz 2c "Gidiş-dönüş kombinasyonları").

Outbound and return options are optimised separately by the route/trip planner. This module pairs
them: a return must leave after the outbound arrives, with a minimum stay, and optionally within a
maximum stay. Pure functions, no network.

Option dicts are the ones produced by ``travel_engine.trip_planner`` / ``route_engine`` and use
``kind``, ``depart_at``, ``arrive_at``, ``true_total_try``, ``duration_mins``, ``score`` and
``night_wait``. Timestamps are naive or timezone-aware ISO strings.

Time zones: ``depart_at`` / ``arrive_at`` are local wall-clock times (origin and destination zones).
When an option carries ``depart_utc`` and ``arrive_utc`` (aware, from the route engine), the stay of a
pair is computed on those instants, so an outbound that lands in London and a return that leaves
Istanbul are compared correctly. A pair uses the UTC instants only when both sides have them; otherwise
the local strings are used, as for legacy options. Pairs whose local strings cannot be compared (mixed
naive and aware) are skipped.

Combination dict::

    {"outbound": opt, "return": opt, "total_try": float, "stay_hours": float,
     "score": float, "label": "Gidiş: ... + Dönüş: ...", "badges": [...]}

Badges (assigned among the returned combinations): "En Ucuz Kombinasyon" (lowest total_try),
"En Hızlı Kombinasyon" (shortest outbound + return travel time, stay excluded), "Önerilen" (first
in the list, i.e. lowest score).

Algorithm: each side is sorted by score and only its best ``SIDE_CANDIDATES`` (30) options are
paired, which bounds the work at 900 pairs. A good pair can therefore be missed if both of its
options rank outside the top 30 on their side. Combinations are sorted by score, then total, then
stay, and cut to ``top_n``.

``cheapest_side_combo`` picks, from the same pairs (same stay rules) and before the ``top_n`` cut, the
cheapest combination (each side's priced side-route options are candidates even outside the
``SIDE_CANDIDATES`` cut) with a side route on at least one side and known ticket prices on both sides
(``option_price``). Watches compare it with their side budget: a cheap but slow side-route pair can
rank outside the ``top_n`` combinations when there are many direct pairs.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple
from travel_engine.money import add_try_money

SIDE_CANDIDATES = 30

BADGE_CHEAPEST = "En Ucuz Kombinasyon"
BADGE_FASTEST = "En Hızlı Kombinasyon"
BADGE_BEST = "Önerilen"

KIND_LABELS = {
    "direct": "Direkt uçuş",
    "via_single_ticket": "Aktarmalı uçuş (tek bilet)",
    "via_separate": "Ayrı biletli aktarma",
    "side_route": "Kara + uçuş zinciri",
    "multi_flight": "Ayrı biletli uçuşlar",
    "ground": "Kara yolu (tren/otobüs)",
}

# Mirrors the planner's fallback penalties (travel_engine.journey_common / route_engine), used only
# when an option has no usable "score" of its own.
_NIGHT_WAIT_PENALTY_TRY = 1500.0
_NIGHT_WAIT_REFERENCE_TV = 150.0
_SEPARATE_TICKET_RISK_TRY = 500.0


def _usable_price(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        price = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(price) or price <= 0:
        return None
    return round(price, 2)


def option_price(option: Any) -> Optional[float]:
    """True total price of a planner option, or None when it has none.

    Every ticket price must be known: an option with unknown ticket legs (unknown_price_legs > 0)
    has no usable total and yields None. Unknown extras (transfers, baggage, hotel) do not prevent
    a reading; they are noted in the alert instead. When unknown_price_legs is absent (legacy planner
    output), price_complete False yields None.
    """
    if not isinstance(option, dict):
        return None
    if "unknown_price_legs" in option:
        try:
            if int(option.get("unknown_price_legs") or 0) > 0:
                return None
        except (TypeError, ValueError):
            return None
    elif option.get("price_complete") is False:
        return None
    try:
        value = option.get("true_total_try")
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _parse_ts(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).strip())
    except (TypeError, ValueError):
        return None


def _parse_utc(value: Any) -> Optional[datetime]:
    """An aware timestamp as UTC, or None when it is missing, malformed or has no offset."""
    parsed = _parse_ts(value)
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _fallback_score(option: Dict[str, Any], price: float, duration_mins: float, time_value: float) -> float:
    score = price + (duration_mins / 60.0) * time_value
    if option.get("night_wait"):
        score += _NIGHT_WAIT_PENALTY_TRY * time_value / _NIGHT_WAIT_REFERENCE_TV
    if option.get("separate_tickets"):
        score += _SEPARATE_TICKET_RISK_TRY
    return score


class _Side:
    """One usable option with its parsed times, price and score."""

    __slots__ = ("option", "price", "depart", "arrive", "depart_utc", "arrive_utc", "duration_mins", "score")

    def __init__(self, option, price, depart, arrive, depart_utc, arrive_utc, duration_mins, score):
        self.option = option
        self.price = price
        self.depart = depart            # local wall-clock, may be None when only the UTC pair exists
        self.arrive = arrive
        self.depart_utc = depart_utc    # both set or both None
        self.arrive_utc = arrive_utc
        self.duration_mins = duration_mins
        self.score = score


def _prepare(options: List[Dict[str, Any]], time_value: float,
             extra_kinds: Optional[frozenset] = None) -> List[_Side]:
    """Usable options, best score first, cut to SIDE_CANDIDATES.

    With extra_kinds, options of those kinds with known ticket prices (option_price) that fall
    outside the cut are kept as well, after the first SIDE_CANDIDATES (cheapest_side_combo only).
    """
    sides: List[_Side] = []
    for option in options or []:
        if not isinstance(option, dict):
            continue
        price = _usable_price(option.get("true_total_try"))
        if price is None:
            continue
        depart = _parse_ts(option.get("depart_at"))
        arrive = _parse_ts(option.get("arrive_at"))
        depart_utc = _parse_utc(option.get("depart_utc"))
        arrive_utc = _parse_utc(option.get("arrive_utc"))
        if depart_utc is None or arrive_utc is None:
            depart_utc = arrive_utc = None  # the UTC pair is used as a whole or not at all
        if depart_utc is not None:
            span_mins = (arrive_utc - depart_utc).total_seconds() / 60.0
        elif depart is not None and arrive is not None:
            try:
                span_mins = (arrive - depart).total_seconds() / 60.0
            except TypeError:
                continue
        else:
            continue
        if not math.isfinite(span_mins) or span_mins < 0:
            continue
        duration = option.get("duration_mins")
        if isinstance(duration, (int, float)) and not isinstance(duration, bool) and math.isfinite(duration) \
                and duration >= 0:
            duration_mins = float(duration)
        else:
            duration_mins = span_mins
        score_raw = option.get("score")
        if isinstance(score_raw, (int, float)) and not isinstance(score_raw, bool) and math.isfinite(score_raw):
            score = float(score_raw)
        else:
            score = _fallback_score(option, price, duration_mins, time_value)
        sides.append(_Side(option, price, depart, arrive, depart_utc, arrive_utc, duration_mins, score))
    sides.sort(key=lambda s: s.score)
    kept = sides[:SIDE_CANDIDATES]
    if extra_kinds:
        kept += [s for s in sides[SIDE_CANDIDATES:]
                 if s.option.get("kind") in extra_kinds and option_price(s.option) is not None]
    return kept


def _label(option: Dict[str, Any]) -> str:
    kind = str(option.get("kind") or "")
    return KIND_LABELS.get(kind, kind or "Bilinmeyen")


def _pair_gap(out: _Side, ret: _Side, min_stay: timedelta,
              max_stay: Optional[timedelta]) -> Optional[timedelta]:
    """The stay between out and ret, or None when the pair is not valid (stay rules, time order)."""
    if out.arrive_utc is not None and ret.depart_utc is not None:
        gap = ret.depart_utc - out.arrive_utc
    elif out.arrive is not None and ret.depart is not None:
        try:
            gap = ret.depart - out.arrive
        except TypeError:  # mixed naive and aware local strings
            return None
    else:
        return None
    if gap < min_stay:
        return None
    if max_stay is not None and gap > max_stay:
        return None
    return gap


def _pair_label(out: _Side, ret: _Side) -> str:
    return f"Gidiş: {_label(out.option)} + Dönüş: {_label(ret.option)}"


def _make_combo(out: _Side, ret: _Side, gap: timedelta) -> Dict[str, Any]:
    combo = {
        "outbound": out.option,
        "return": ret.option,
        "total_try": round(out.price + ret.price, 2),
        "stay_hours": round(gap.total_seconds() / 3600.0, 2),
        "score": round(out.score + ret.score, 2),
        "label": _pair_label(out, ret),
        "badges": [],
    }
    add_try_money(combo, "total_try")
    return combo


def _all_pairs(
    outbound_options: List[Dict[str, Any]],
    return_options: List[Dict[str, Any]],
    min_stay_hours: float,
    max_stay_days: Optional[float],
    time_value_try_per_hour: float,
    extra_kinds: Optional[frozenset] = None,
) -> List[Tuple[Tuple, Dict[str, Any]]]:
    """Every valid pair as (sort key, {"combo": ..., "travel": ...}), best sort key first.

    extra_kinds widens each side's candidates (see _prepare); combine_roundtrip never passes it.
    """
    time_value = float(time_value_try_per_hour)
    min_stay = timedelta(hours=max(0.0, float(min_stay_hours or 0.0)))
    max_stay = None if max_stay_days is None else timedelta(days=float(max_stay_days))

    outs = _prepare(outbound_options, time_value, extra_kinds)
    rets = _prepare(return_options, time_value, extra_kinds)

    pairs: List[Tuple[Tuple, Dict[str, Any]]] = []
    for out in outs:
        for ret in rets:
            gap = _pair_gap(out, ret, min_stay, max_stay)
            if gap is None:
                continue
            combo = _make_combo(out, ret, gap)
            travel = out.duration_mins + ret.duration_mins
            pairs.append(((combo["score"], combo["total_try"], combo["stay_hours"], combo["label"]),
                          {"combo": combo, "travel": travel}))

    pairs.sort(key=lambda item: item[0])
    return pairs


def combine_roundtrip(
    outbound_options: List[Dict[str, Any]],
    return_options: List[Dict[str, Any]],
    min_stay_hours: float = 0.0,
    max_stay_days: Optional[float] = None,
    top_n: int = 10,
    time_value_try_per_hour: float = 150.0,
) -> List[Dict[str, Any]]:
    """Pair outbound and return options into round-trip combinations, best score first.

    - A pair is kept when ``return.depart_at >= outbound.arrive_at + min_stay_hours``
      (``min_stay_hours`` is clamped to >= 0).
    - If ``max_stay_days`` is given, the stay must also be at most that many days.
    - ``top_n`` caps the result (<= 0 or empty inputs give ``[]``).
    """
    if top_n is None or int(top_n) <= 0:
        return []
    pairs = _all_pairs(outbound_options, return_options, min_stay_hours, max_stay_days,
                       time_value_try_per_hour)
    shown = [item[1] for item in pairs[: int(top_n)]]
    if not shown:
        return []

    cheapest = min(shown, key=lambda s: (s["combo"]["total_try"], s["combo"]["score"]))
    fastest = min(shown, key=lambda s: (s["travel"], s["combo"]["score"]))
    shown[0]["combo"]["badges"].append(BADGE_BEST)
    cheapest["combo"]["badges"].append(BADGE_CHEAPEST)
    fastest["combo"]["badges"].append(BADGE_FASTEST)
    return [s["combo"] for s in shown]


def cheapest_side_combo(
    outbound_options: List[Dict[str, Any]],
    return_options: List[Dict[str, Any]],
    side_kinds: Sequence[str],
    min_stay_hours: float = 0.0,
    max_stay_days: Optional[float] = None,
    time_value_try_per_hour: float = 150.0,
) -> Optional[Dict[str, Any]]:
    """Cheapest combination with a side route on at least one side and known ticket prices on both.

    Pairs are built exactly as in ``combine_roundtrip`` (same arguments, same stay rules), but the
    choice is made over all of them, not only the ``top_n`` best-scored ones. On each side, options of
    a ``side_kinds`` kind with known ticket prices are candidates even when they rank outside the
    ``SIDE_CANDIDATES`` best-scored ones (``combine_roundtrip``'s candidates are not widened). A side counts as a
    side route when its ``kind`` is in ``side_kinds``; its ticket prices are known when
    ``option_price`` gives a value. Ties go to the better sort key (score, then stay, then label).
    The result has the ``combine_roundtrip`` combination shape (``badges`` empty), or is None.
    """
    kinds = frozenset(side_kinds)
    if not kinds:
        return None
    time_value = float(time_value_try_per_hour)
    min_stay = timedelta(hours=max(0.0, float(min_stay_hours or 0.0)))
    max_stay = None if max_stay_days is None else timedelta(days=float(max_stay_days))

    # Same candidates and order as _all_pairs(..., extra_kinds=kinds); the index in that order is the
    # final tie-break (the reference sorts stably over pairs built outbound-major).
    def eligible(options):
        return [(index, side, side.option.get("kind") in kinds)
                for index, side in enumerate(_prepare(options, time_value, kinds))
                if option_price(side.option) is not None]

    outs = eligible(outbound_options)
    rets = sorted(eligible(return_options), key=lambda item: item[1].price)
    side_rets = [item for item in rets if item[2]]
    outs.sort(key=lambda item: item[1].price)

    # The choice key is (total_try, score, total_try, stay_hours, label, out index, ret index), as in
    # sorting every valid pair. round(a + b, 2) never decreases as b grows, so once a return makes the
    # total exceed the best one, the remaining (dearer) returns of that outbound cannot win.
    best_key = None
    best = None
    for out_index, out, out_is_side in outs:
        for ret_index, ret, _ in (rets if out_is_side else side_rets):
            total = round(out.price + ret.price, 2)
            if best_key is not None and total > best_key[0]:
                break
            gap = _pair_gap(out, ret, min_stay, max_stay)
            if gap is None:
                continue
            key = (total, round(out.score + ret.score, 2), total, round(gap.total_seconds() / 3600.0, 2),
                   _pair_label(out, ret), out_index, ret_index)
            if best_key is None or key < best_key:
                best_key, best = key, (out, ret, gap)
    if best is None:
        return None
    return _make_combo(*best)
