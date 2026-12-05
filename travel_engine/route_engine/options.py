"""Options and result of a search: trace totals, candidate lists, the Schengen rule, option building,
dedupe, cost, score, badges, near misses and reject reasons (_OptionsMixin of RouteEngine)."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from travel_engine.airports import AirportDB, _city_table_country
from travel_engine.money import add_try_money
from travel_engine.trace import SearchTrace
from travel_engine.journey_common import DEFAULT_TIME_VALUE_TRY_PER_HOUR, NIGHT_WAIT_PENALTY_TRY

from .constants import (
    BADGE_BEST,
    BADGE_CHEAPEST,
    BADGE_FASTEST,
    BADGE_LOW_RISK,
    BUDGET_WARNING,
    DATE_FMT,
    MAPS_BUDGET_WARNING,
    google_blocked_warning,
    google_quota_warning,
    google_wrong_place_warning,
    MAX_OPTIONS_PER_FLIGHT_SET,
    NEAR_MISS_MAX,
    NEAR_MISS_SAVING,
    REAL_ONLY_EMPTY_WARNING,
    RISK_PENALTY_TRY,
    SCHENGEN,
    SEARCH_LIMIT_WARNING,
)
from .timeutil import _fmt_local, _fmt_utc, _night_wait, _to_local, departure_date_warning
from .helpers import _estimated_ground_legs, _flight_key, _real_only_violation, _supports_kwarg, _totals_close
from .models import _State, _serialise_leg
from .run import _Run


def _provider_stats(provider: Any) -> Dict[str, Any]:
    getter = getattr(provider, "stats", None)
    if callable(getter):
        try:
            res = getter()
            if isinstance(res, dict):
                return res
        except Exception:
            return {}
    return {}

def _google_block_counts(run: "_Run") -> Tuple[int, int]:
    """(pages Google blocked, searches refused during the cooldown) since this run started."""
    start = run.flight_stats_start or {}
    end = _provider_stats(run.engine.flight_provider) if run.engine is not None else {}

    def diff(key: str) -> int:
        return max(0, int(end.get(key, 0) or 0) - int(start.get(key, 0) or 0))

    return diff("blocked"), diff("refused")


def _google_wrong_place_count(run: "_Run") -> int:
    """Flight searches since this run started where Google showed another place than the code sent."""
    start = run.flight_stats_start or {}
    end = _provider_stats(run.engine.flight_provider) if run.engine is not None else {}
    return max(0, int(end.get("wrong_place", 0) or 0) - int(start.get("wrong_place", 0) or 0))


def _finish_trace(run: "_Run") -> Dict[str, Any]:
    """The trace of a finished search: phase times plus the run's totals (see SearchTrace).

    Provider counters reflect the difference between end and start of search across process-wide
    and instance-level provider stats. Concurrent searches may see overlapping counts.
    """
    trace = run.trace if run.trace is not None else SearchTrace()
    trace.set("flight_searches", run.used)
    trace.set("pruned_searches", len(run.pruned))
    trace.set("budget_exhausted", bool(run.exhausted))
    trace.set("truncated", bool(run.truncated))
    trace.set("maps_page_loads", run.maps_budget.used if run.maps_budget is not None else 0)
    trace.set("hotel_page_loads", int(getattr(run.hotels_budget, "used", 0) or 0))

    flight_start = run.flight_stats_start or {}
    flight_end = _provider_stats(run.engine.flight_provider) if run.engine is not None else {}
    ground_start = run.ground_stats_start or {}
    ground_end = _provider_stats(run.ground)

    google_page_loads = max(0, int(flight_end.get("page_loads", 0) or 0) - int(flight_start.get("page_loads", 0) or 0))
    google_page_secs = max(0.0, round(float(flight_end.get("page_secs", 0.0) or 0.0) - float(flight_start.get("page_secs", 0.0) or 0.0), 3))
    l1_diff = max(0, int(flight_end.get("l1_hits", 0) or 0) - int(flight_start.get("l1_hits", 0) or 0))
    l2_diff = max(0, int(flight_end.get("l2_hits", 0) or 0) - int(flight_start.get("l2_hits", 0) or 0))
    google_cache_hits = l1_diff + l2_diff
    google_blocked = max(0, int(flight_end.get("blocked", 0) or 0) - int(flight_start.get("blocked", 0) or 0))

    src_start = ground_start.get("source_calls") or {}
    src_end = ground_end.get("source_calls") or {}
    all_sources = set(src_start.keys()) | set(src_end.keys())
    ground_source_calls = sum(max(0, int(src_end.get(s, 0) or 0) - int(src_start.get(s, 0) or 0)) for s in all_sources)

    ground_cache_hits = max(0, int(ground_end.get("cache_hits", 0) or 0) - int(ground_start.get("cache_hits", 0) or 0))
    maps_searches = max(0, int(ground_end.get("maps_searches", 0) or 0) - int(ground_start.get("maps_searches", 0) or 0))

    trace.set("google_page_loads", google_page_loads)
    trace.set("google_page_secs", google_page_secs)
    trace.set("google_cache_hits", google_cache_hits)
    trace.set("google_blocked", google_blocked)
    trace.set("google_quota_refused", int(run.quota_refused))
    trace.set("ground_source_calls", ground_source_calls)
    trace.set("ground_cache_hits", ground_cache_hits)
    trace.set("maps_searches", maps_searches)

    for name in ("dfs_steps", "complete_chains", "options_built", "best_score_recomputes",
                 "ground_queries", "ground_query_cache_hits"):
        trace.counters.setdefault(name, 0)
    if run.defer:
        # Deferred queue (O-9): searches put off = those that still ran in the last pass + those the calendar
        # pruned there (the best score had dropped by then) + those the budget left out; per reason:
        # deferred_no_ground / deferred_first_leg / deferred_bound. defer_ground_lookups: ground queries of the
        # chain search asked early; defer_ground_unused: those it never asked itself (0: no extra provider call).
        later = sum(1 for key in run.deferred_keys if key in run.flight_cache)
        pruned = sum(1 for key in run.deferred_keys if key not in run.flight_cache and key in run.pruned)
        trace.set("deferred_searches", len(run.deferred_keys))
        trace.set("deferred_searched_later", later)
        trace.set("deferred_pruned", pruned)
        trace.set("deferred_unsearched", len(run.deferred_keys) - later - pruned)
        trace.set("defer_ground_unused", len(run._link_cache))
        for name in ("deferred_no_ground", "deferred_first_leg", "deferred_bound", "defer_ground_lookups"):
            trace.counters.setdefault(name, 0)
    return trace.to_dict()


def _candidates(run: "_Run") -> Dict[str, List[str]]:
    """Airports tried. Auto mode: side candidates and hubs. Fixed mode: the airports searched at the origin,
    the destination, and (as hubs) at each waypoint."""
    if not run.via:
        return {
            "origin_side": [ap.iata for ap, _, _ in run.origin_side],
            "dest_side": [ap.iata for ap, _, _ in run.dest_side],
            "origin_far": [ap.iata for ap, _ in run.origin_far],
            "dest_far": [ap.iata for ap, _ in run.dest_far],
            "hubs": list(run.hubs),
        }
    tried = run.via_tried
    waypoints = [code for group in tried[1:-1] for code in group]
    return {
        "origin_side": list(tried[0]) if tried else [],
        "dest_side": list(tried[-1]) if tried else [],
        "hubs": list(dict.fromkeys(waypoints)),
    }


# ---------------------------------------------------------------- Schengen rule

def _violates_schengen(state: _State, db: AirportDB) -> bool:
    """Return True if the chain of legs violates the Schengen single-entry rule."""
    points: List[str] = []
    for i, leg in enumerate(state.legs):
        if i == 0:
            points.append(leg.frm)
        if leg.kind == "flight":
            if not getattr(leg, "is_direct", True) and not getattr(leg, "layovers", ()):
                return True
            for lay in getattr(leg, "layovers", ()):
                points.append(lay)
        points.append(leg.to)

    def _country(point: str) -> str:
        raw = (point or "").strip()
        if len(raw) == 3 and raw.isalpha():
            ap = db.get(raw.upper())
            if ap is not None:
                return ap.country
        airports = db.resolve(raw)
        if airports:
            return airports[0].country
        c = _city_table_country(raw)
        if c:
            return c
        return ""

    # A point whose country is unknown is skipped: it must not count as leaving Schengen
    countries = [c for c in (_country(p) for p in points) if c]
    if not countries:
        return False
    origin_country = countries[0]
    max_allowed = 0 if origin_country in SCHENGEN else 1
    entries = 0
    for prev, curr in zip(countries[:-1], countries[1:]):
        if prev not in SCHENGEN and curr in SCHENGEN:
            entries += 1
    return entries > max_allowed


class _OptionsMixin:
    """Option and result part of RouteEngine (see travel_engine.route_engine.engine)."""

    # ------------------------------------------------------------ options

    def _dedupe_options(self, found: List[Tuple[Dict[str, Any], str]]) -> List[Tuple[Dict[str, Any], str]]:
        if not found:
            return []
        # Identical leg sequences: keep the first (best scoring after the sort below)
        found.sort(key=lambda pair: (pair[0]["score"], pair[0]["true_total_try"],
                                     pair[0]["duration_mins"], pair[0]["depart_utc"]))
        # 1. identical leg sequences (operator, stations and times) are listed once
        seen_legs = set()
        distinct: List[Tuple[Dict[str, Any], str]] = []
        for option, date in found:
            key = tuple((l["type"], l["operator"], l["from"], l["to"], l["depart_at"], l["arrive_at"])
                        for l in option["legs"])
            if key in seen_legs:
                continue
            seen_legs.add(key)
            distinct.append((option, date))
        # 2. near-duplicates: same flights, same kind and true totals within DEDUPE_TOTAL_TOLERANCE. They differ
        #    only in ground timings (e.g. an estimated bus next to a live one). Ground-only options never merge.
        groups: List[List[Tuple[Dict[str, Any], str]]] = []
        buckets: Dict[Tuple[Any, str], List[List[Tuple[Dict[str, Any], str]]]] = {}
        keys: Dict[int, Any] = {}
        for pair in distinct:
            option = pair[0]
            flights = _flight_key(option)
            keys[id(option)] = flights
            if not flights:
                groups.append([pair])
                continue
            bucket = buckets.setdefault((flights, option["kind"]), [])
            for group in bucket:
                if _totals_close(group[0][0]["true_total_try"], option["true_total_try"]):
                    group.append(pair)
                    break
            else:
                group = [pair]
                bucket.append(group)
                groups.append(group)
        # Keep the group member with the fewest estimated ground legs (live beats estimate), then the best score,
        # then the earliest arrival.
        representatives = [
            min(group, key=lambda p: (_estimated_ground_legs(p[0]), p[0]["score"], p[0]["arrive_at"]))
            if len(group) > 1 else group[0]
            for group in groups
        ]
        # 3. at most MAX_OPTIONS_PER_FLIGHT_SET options per flight set
        unique: List[Tuple[Dict[str, Any], str]] = []
        flight_sets: Dict[Tuple, int] = {}
        for option, date in representatives:
            flights = keys.get(id(option))
            if flights is None:
                flights = _flight_key(option)
            if flights:
                count = flight_sets.get(flights, 0)
                if count >= MAX_OPTIONS_PER_FLIGHT_SET:
                    continue
                flight_sets[flights] = count + 1
            unique.append((option, date))
        return unique

    def _build_options(self, run: _Run, ok: bool) -> Tuple[List[Tuple[Dict[str, Any], str]], List[Tuple[Dict[str, Any], str]]]:
        if not ok:
            return [], []
        found: List[Tuple[Dict[str, Any], str]] = []
        near_misses_found: List[Tuple[Dict[str, Any], str]] = []
        for date in run.dates:
            with run.phase("dfs"):
                states = run.dfs(date)
            with run.phase("options"):
                for state in states:
                    if run.depart_after_utc is not None and state.legs[0].dep < run.depart_after_utc:
                        run.reject("depart_after")
                        continue
                    arr_time = state.legs[-1].arr
                    is_near_miss = False
                    if run.arrive_by_utc is not None and arr_time > run.arrive_by_utc:
                        if run.arrival_limit_utc is not None and arr_time <= run.arrival_limit_utc:
                            is_near_miss = True
                        else:
                            continue
                    if run.schengen_single_entry and _violates_schengen(state, run.db):
                        run.reject("schengen")
                        continue
                    option = self._option(run, state)
                    run.count("options_built")
                    if run.real_data_only and _real_only_violation(option):
                        run.real_filtered += 1
                        continue
                    if is_near_miss:
                        late_mins = int(round((arr_time - run.arrive_by_utc).total_seconds() / 60))
                        option["late_by_mins"] = late_mins
                        near_misses_found.append((option, date))
                    else:
                        found.append((option, date))
        if run.truncated:
            run.warnings.append(SEARCH_LIMIT_WARNING)
        return self._dedupe_options(found), self._dedupe_options(near_misses_found)

    def _option(self, run: _Run, state: _State) -> Dict[str, Any]:
        legs = list(state.legs)
        main = [leg for leg in legs if leg.main]
        separate = len(main) >= 2
        if len(main) == 1:
            kind = "direct" if main[0].kind == "flight" else "ground"
        elif any(leg.kind != "flight" for leg in main):
            kind = "side_route"
        else:
            kind = "multi_flight"

        night_places = [a.to for a, b in zip(legs, legs[1:]) if _night_wait(a.arr, b.dep, a.arr_tz)]
        night = bool(night_places)
        hotel_place = night_places[0] if night_places else None

        hotel_price_try = None
        if night and hotel_place:
            for a, b in zip(legs, legs[1:]):
                if _night_wait(a.arr, b.dep, a.arr_tz) and a.to == hotel_place:
                    night_date_str = _to_local(a.arr, a.arr_tz).strftime(DATE_FMT)
                    hotel_price_try = run.get_hotel_price(hotel_place, night_date_str)
                    break

        stops: List[str] = []
        for position, leg in enumerate(main):
            stops.extend(leg.covers)
            if position < len(main) - 1:
                stops.append(leg.to)

        serialised = [_serialise_leg(leg, run.db, run.coord_cache) for leg in legs]

        cost_kwargs = dict(run.cost_options())
        if _supports_kwarg(run.costs.cost_breakdown, "hotel_price_try"):
            cost_kwargs["hotel_price_try"] = hotel_price_try
        if _supports_kwarg(run.costs.cost_breakdown, "transfers_from_legs"):
            cost_kwargs["transfers_from_legs"] = True

        breakdown = run.costs.cost_breakdown(
            serialised, hotel_nights=len(night_places), hotel_place=hotel_place,
            cabin_bag=run.cabin_bag, checked_bag=run.checked_bag, **cost_kwargs)
        # Known parts only: a lower bound when a price is unknown
        true_total = round(float(breakdown.get("total", 0.0)), 2)
        unknown_price_legs = sum(1 for leg in legs if leg.kind != "transfer" and leg.price is None)
        unknown_parts = list(breakdown.get("unknown_parts") or [])
        if any(leg.kind == "transfer" and leg.price is None for leg in legs):
            unknown_parts.append("transfers")
        unknown_parts = list(dict.fromkeys(unknown_parts))
        price_complete = unknown_price_legs == 0 and not unknown_parts
        # Ranking only: the unknown legs' ranking values are added to the score, never to a total
        rank_total = round(true_total + sum(run.rank_penalty(leg) for leg in legs if leg.price is None), 2)
        risk = run.costs.journey_risk(serialised, separate_tickets=separate)
        duration = int((legs[-1].arr - legs[0].dep).total_seconds() // 60)
        level = str(risk.get("level", "medium"))
        score = rank_total + (duration / 60.0) * run.time_value
        if night:
            score += NIGHT_WAIT_PENALTY_TRY * run.time_value / DEFAULT_TIME_VALUE_TRY_PER_HOUR
        score += RISK_PENALTY_TRY.get(level, RISK_PENALTY_TRY["medium"])

        first, last = legs[0], legs[-1]
        option = {
            "kind": kind,
            "depart_at": _fmt_local(first.dep, first.dep_tz),
            "arrive_at": _fmt_local(last.arr, last.arr_tz),
            "depart_tz": first.dep_tz,
            "arrive_tz": last.arr_tz,
            "depart_utc": _fmt_utc(first.dep),
            "arrive_utc": _fmt_utc(last.arr),
            "total_try": round(sum(float(leg.price) for leg in legs if leg.price is not None), 2),
            "true_total_try": true_total,
            "total_lower_bound_try": true_total,
            "price_complete": price_complete,
            "unknown_price_legs": unknown_price_legs,
            "unknown_price_parts": unknown_parts,
            "rank_total_try": rank_total,
            "duration_mins": duration,
            "separate_tickets": separate,
            "via_stop": stops[0] if (run.via and stops) else None,
            "night_wait": night,
            "has_estimated_segments": any(leg.estimated for leg in legs),
            "score": round(score, 2),
            "badges": [],
            "legs": serialised,
            "stops": stops,
            "risk": risk,
            "cost_breakdown": breakdown,
            # "stopover" is the first stop with a minimum stay (single-stop consumers); "stopovers" lists all
            "stopover": dict(state.stays[0]) if state.stays else None,
            "stopovers": [dict(stay) for stay in state.stays],
        }
        return add_try_money(option, "total_try", "true_total_try", "total_lower_bound_try")

    # ------------------------------------------------------------ result

    def _result(self, run: _Run, found: List[Tuple[Dict[str, Any], str]],
                near_miss_found: List[Tuple[Dict[str, Any], str]],
                origin, destination, dates,
                arrive_by, depart_after, max_stops, via_tokens, budget, time_value,
                min_stay_mins, cabin_bag, checked_bag, cap,
                via_on_date: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        options = [option for option, _ in found]
        near_misses_raw = [option for option, _ in near_miss_found]
        if options:
            best_score = options[0]["score"]
            cheapest = min(options, key=lambda o: (o["rank_total_try"], o["score"]))
            fastest = min(options, key=lambda o: (o["duration_mins"], o["score"]))
            options[0]["badges"].append(BADGE_BEST)
            cheapest["badges"].append(BADGE_CHEAPEST)
            fastest["badges"].append(BADGE_FASTEST)
            for option in options:
                if option["risk"].get("level") == "low" and option["score"] <= best_score * 1.15:
                    option["badges"].append(BADGE_LOW_RISK)
        else:
            cheapest = fastest = None
        if options:
            # Per-date notes only when other dates produced options; with no options at all the
            # general no-option reason below is the only message.
            for day in dates:
                if not any(date == day for _, date in found):
                    run.warnings.append(departure_date_warning(day))
        if not options and run.real_data_only and run.real_filtered:
            run.warnings.append(REAL_ONLY_EMPTY_WARNING)
        if run.maps_budget is not None and run.maps_budget.exhausted:
            run.warnings.append(MAPS_BUDGET_WARNING)
        blocked, refused = _google_block_counts(run)
        if blocked or refused:
            run.warnings.append(google_blocked_warning(blocked, refused))
        wrong_place = _google_wrong_place_count(run)
        if wrong_place:
            run.warnings.append(google_wrong_place_warning(wrong_place))
        if run.quota_refused:
            # The page quota, not the run's budget, stopped the plan: "increase the budget" would be wrong advice
            run.warnings[:] = [w for w in run.warnings if w != BUDGET_WARNING]
            run.warnings.append(google_quota_warning(run.quota_refused))
        if not options and run.places:
            reason = run.no_option_reason()
            if reason:
                run.warnings.append(reason)
        top = options[:cap]

        near_misses: List[Dict[str, Any]] = []
        if run.arrive_by is not None:
            main_opts = top if top else options
            priced = [o for o in main_opts if o.get("price_complete") and o.get("true_total_try") is not None]
            if not priced and options:
                priced = [o for o in options if o.get("price_complete") and o.get("true_total_try") is not None]
            valid_candidates = [
                o for o in near_misses_raw
                if o.get("price_complete") and o.get("true_total_try") is not None
            ]
            if priced:
                min_priced = min(float(o["true_total_try"]) for o in priced)
                threshold = min_priced * (1.0 - NEAR_MISS_SAVING)
                qualifying = [o for o in valid_candidates if float(o["true_total_try"]) < threshold]
            else:
                qualifying = valid_candidates
            qualifying.sort(key=lambda o: (float(o["true_total_try"]),
                                          float(o.get("score") if o.get("score") is not None else float("inf"))))
            near_misses = qualifying[:NEAR_MISS_MAX]

        return {
            "query": {
                "origin": origin,
                "destination": destination,
                "depart_dates": dates,
                "arrive_by": arrive_by,
                "depart_after": depart_after,
                "max_stops": max_stops,
                "via_fixed": via_tokens,
                "flight_search_budget": budget,
                "time_value_try_per_hour": time_value,
                "min_stay_mins": dict(min_stay_mins or {}) or None,
                "via_on_date": dict(via_on_date) if via_on_date else None,
                "cabin_bag": bool(cabin_bag),
                "checked_bag": bool(checked_bag),
                "real_data_only": bool(run.real_data_only),
                "schengen_single_entry": bool(run.schengen_single_entry),
                "max_results": cap,
                "resolved": {
                    "origin": [p.iata for p in run.places[0].airports] if run.places else [],
                    "destination": [p.iata for p in run.places[run.last].airports] if run.places else [],
                    # One list of airport codes per fixed waypoint, in route order (fixed mode only)
                    "via": [[p.iata for p in place.airports] for place in run.places[1:run.last]]
                    if run.via and run.places else [],
                },
            },
            "options": top,
            "near_misses": near_misses,
            "best": top[0] if top else None,
            "cheapest": cheapest,
            "fastest": fastest,
            "flight_searches": run.used,
            # Searches skipped because the calendar price already rules them out (see _Run.should_prune)
            "pruned_searches": len(run.pruned),
            "budget_exhausted": run.exhausted,
            "candidates": _candidates(run),
            "reject_schengen": run.reject_counts.get("schengen", 0),
            "warnings": list(dict.fromkeys(run.warnings)),
        }
