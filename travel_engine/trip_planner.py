"""Trip planner: ranked travel options for one origin -> destination request.

``plan_trip`` delegates the chain search to ``travel_engine.route_engine.RouteEngine.search`` (the only
search engine; a route engine is required) and maps its options to the planner contract. Mapping:
- engine kind "direct" -> "direct" (category direct). With a via set it becomes "via_single_ticket".
- engine kind "side_route", "ground" -> category side, kind unchanged.
- engine kind "multi_flight" -> category side, kind "multi_flight"; with a via set, "via_separate".
- include_side_routes=False maps to max_stops=0 and also drops single-leg "ground" options.
Extra features: ``flex_days`` (date window, "flex" key), ``return_dates`` (second search
destination -> origin, "roundtrip" key with combinations) and ``search_log`` (price advice, "advice" key).
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from travel_engine import advisor
from travel_engine.flexdates import expand_flex_dates, flex_summary
from travel_engine.providers.base import FlightProvider
from travel_engine.money import add_try_money, ensure_leg_price
from travel_engine.journey_common import DEFAULT_TIME_VALUE_TRY_PER_HOUR
from travel_engine.roundtrip import cheapest_side_combo, combine_roundtrip

logger = logging.getLogger(__name__)

DATE_FMT = "%Y-%m-%d"
# Route engine results are requested with this cap so category bests (cheapest direct / side) see every
# option; the public "options" list is trimmed to max_results afterwards.
ENGINE_MAX_RESULTS = 500
FLEX_MAX_DATES = 7
ROUTE_DIRECT_KINDS = ("direct", "via_single_ticket")
ROUTE_SIDE_KINDS = ("side_route", "via_separate", "ground", "multi_flight")

BADGE_CHEAPEST = "En Ucuz"
BADGE_FASTEST = "En Hızlı"
BADGE_BEST = "Önerilen"


# ---------------------------------------------------------------- helpers

def _parse_date(value: Any, name: str) -> datetime:
    try:
        return datetime.strptime(str(value).strip(), DATE_FMT)
    except ValueError as exc:
        raise ValueError(f"{name} must be YYYY-MM-DD, got {value!r}") from exc


def _via_tokens(via: Any) -> Optional[List[str]]:
    if via is None:
        return None
    items = [via] if isinstance(via, str) else list(via)
    tokens = [str(item).strip() for item in items if item is not None and str(item).strip()]
    return tokens or None


def _station_name(value: Any) -> Optional[str]:
    """A station name as text, or None when missing or blank."""
    text = str(value or "").strip()
    return text or None


def _leg_source(value: Any) -> Optional[str]:
    """A leg's price/time source (live, flixbus, table, estimate, google_flights) or None when missing."""
    text = str(value or "").strip()
    return text or None


def _optional_flag(value: Any) -> Optional[bool]:
    """A leg's price_is_estimated as a bool, or None when the leg does not say."""
    return None if value is None else bool(value)


def _with_station_names(leg: Dict[str, Any]) -> Dict[str, Any]:
    """A copy of an engine leg that always carries origin_station_name / dest_station_name, source and
    price_is_estimated (null when the engine did not set them), and the engine's zone fields (depart_tz,
    arrive_tz, depart_utc, arrive_utc) unchanged. A leg without the Money fields (another engine, an old
    record) gets ``price`` / ``price_from`` derived from its TRY fields (see travel_engine/money.py)."""
    return ensure_leg_price({
        **leg,
        "depart_tz": leg.get("depart_tz"),
        "arrive_tz": leg.get("arrive_tz"),
        "depart_utc": leg.get("depart_utc"),
        "arrive_utc": leg.get("arrive_utc"),
        "origin_station_name": _station_name(leg.get("origin_station_name")),
        "dest_station_name": _station_name(leg.get("dest_station_name")),
        "source": _leg_source(leg.get("source")),
        "price_is_estimated": _optional_flag(leg.get("price_is_estimated")),
        "from_coord": leg.get("from_coord"),
        "to_coord": leg.get("to_coord"),
    })


def _rank_total(option: Dict[str, Any]) -> float:
    """Ranking value of an option for "cheapest" picks: the known total plus the ranking-only value of its
    unknown prices (see route_engine). Equal to true_total_try when every price is known."""
    value = option.get("rank_total_try", option.get("true_total_try"))
    try:
        return float(value)
    except (TypeError, ValueError):
        return float("inf")


def _map_engine_option(option: Dict[str, Any], via_on: bool) -> Dict[str, Any]:
    """Copy of a RouteEngine option with the planner's kind names (see the module docstring)."""
    mapped = dict(option)
    mapped["badges"] = list(option.get("badges") or [])
    if isinstance(option.get("legs"), list):
        mapped["legs"] = [_with_station_names(leg) for leg in option["legs"] if isinstance(leg, dict)]
    kind = option.get("kind")
    if via_on and kind == "direct":
        mapped["kind"] = "via_single_ticket"
    elif via_on and kind == "multi_flight":
        mapped["kind"] = "via_separate"
    return add_try_money(mapped, *_OPTION_TOTALS)


# Option totals that carry a TRY Money twin without the suffix (true_total_try -> true_total, ...)
_OPTION_TOTALS = ("total_try", "true_total_try", "total_lower_bound_try")


# ---------------------------------------------------------------- planner

class TripPlanner:
    """Builds ranked options for origin -> destination on one or more dates.

    flight_provider: object with search_flights(origin=, destination=, departure_date=, trip_type=).
    route_engine: the RouteEngine that does every search (required, keyword-only).
    search_log: optional SearchLog; when set, results carry an "advice" buy-or-wait suggestion.
    """

    def __init__(
        self,
        flight_provider: FlightProvider,
        *,
        route_engine: Any = None,
        search_log: Any = None,
    ):
        if route_engine is None:
            raise ValueError(
                "TripPlanner needs a route_engine: the route engine is the only search engine "
                "(the legacy planner and the old multimodal engine were removed)."
            )
        if not callable(getattr(route_engine, "search", None)):
            raise TypeError(f"route_engine must have a search() method, got {type(route_engine).__name__}")
        self.flight_provider = flight_provider
        self.route_engine = route_engine
        self.search_log = search_log

    # ------------------------------------------------------------ public entry point

    def plan_trip(
        self,
        origin: str,
        destination: str,
        depart_dates: List[str],
        arrive_by: Optional[str] = None,
        depart_after: Optional[str] = None,
        via: Optional[Any] = None,
        include_side_routes: bool = True,
        time_value_try_per_hour: float = DEFAULT_TIME_VALUE_TRY_PER_HOUR,
        max_results: int = 10,
        max_stops: int = 2,
        flight_search_budget: int = 20,
        min_stay_mins: Optional[Dict[str, int]] = None,
        cabin_bag: bool = False,
        checked_bag: bool = False,
        flex_days: int = 0,
        return_dates: Optional[Any] = None,
        return_arrive_by: Optional[str] = None,
        return_depart_after: Optional[str] = None,
        return_via: Optional[Any] = None,
        min_stay_hours: float = 0.0,
        real_data_only: bool = False,
        via_on_date: Optional[Any] = None,
        return_via_on_date: Optional[Any] = None,
        schengen_single_entry: bool = False,
    ) -> Dict[str, Any]:
        """Ranked options for origin -> destination, optionally with flexible dates and a return leg.

        Old keyword arguments keep their meaning. The new ones:
        - max_stops, flight_search_budget, min_stay_mins, cabin_bag, checked_bag: route engine only.
        - flex_days: each depart date is widened to +-flex_days (at most 7 dates in total); the result
          gets "flex" = flex_summary(...) against the first requested date. Outbound only.
        - return_dates: a second search destination -> origin using return_arrive_by, return_depart_after,
          return_via (same search rules otherwise). The result gets "roundtrip" = {"return": <result for
          the return>, "combos": combine_roundtrip(outbound, return, min_stay_hours), "cheapest_side_combo":
          cheapest_side_combo(...)} (the cheapest combination with a ROUTE_SIDE_KINDS side and known
          ticket prices on both sides, chosen before the combos' top_n cut; None if there is none).
        - search_log is set: the result gets "advice" (advisor.advice_for_route for the first date and the
          best option's price); the value is None if the advice could not be computed.
        """
        requested = self._normalize_dates(depart_dates)
        cap = max(0, int(max_results))
        time_value = max(0.0, float(time_value_try_per_hour))
        flex = max(0, int(flex_days or 0))
        search_dates = self._expand_flex_dates(requested, flex) if flex else requested

        real = bool(real_data_only)
        all_options, result = self._search_one(
            origin, destination, search_dates,
            arrive_by=arrive_by, depart_after=depart_after, via=via,
            include_side_routes=include_side_routes, time_value=time_value, cap=cap,
            max_stops=max_stops, flight_search_budget=flight_search_budget,
            min_stay_mins=min_stay_mins, cabin_bag=cabin_bag, checked_bag=checked_bag,
            real_data_only=real,
            via_on_date=via_on_date,
            schengen_single_entry=schengen_single_entry,
        )
        result["query"]["depart_dates"] = requested
        result["query"]["real_data_only"] = real
        result["query"]["schengen_single_entry"] = bool(schengen_single_entry)
        if flex:
            result["query"]["flex_dates"] = search_dates
            result["flex"] = flex_summary(all_options, requested[0])

        if return_dates:
            return_day_list = self._normalize_dates(return_dates)
            return_all, return_result = self._search_one(
                destination, origin, return_day_list,
                arrive_by=return_arrive_by, depart_after=return_depart_after, via=return_via,
                include_side_routes=include_side_routes, time_value=time_value, cap=cap,
                max_stops=max_stops, flight_search_budget=flight_search_budget,
                min_stay_mins=min_stay_mins, cabin_bag=cabin_bag, checked_bag=checked_bag,
                real_data_only=real,
                via_on_date=return_via_on_date,
                schengen_single_entry=schengen_single_entry,
            )
            result["roundtrip"] = {
                "return": return_result,
                "combos": combine_roundtrip(
                    all_options, return_all, min_stay_hours=min_stay_hours,
                    time_value_try_per_hour=time_value),
                # Watches' side budget: chosen among all pairs, not only the top_n combos above
                "cheapest_side_combo": cheapest_side_combo(
                    all_options, return_all, ROUTE_SIDE_KINDS, min_stay_hours=min_stay_hours,
                    time_value_try_per_hour=time_value),
            }

        if self.search_log is not None:
            best = result.get("best") or (result["options"][0] if result["options"] else None)
            price = best.get("true_total_try") if isinstance(best, dict) else None
            try:
                result["advice"] = advisor.advice_for_route(
                    self.search_log, origin, destination, requested[0], price)
            except Exception as exc:  # advice is optional; never fail the search over it
                logger.warning("Price advice for %s->%s failed: %s", origin, destination, exc)
                result["advice"] = None
        return result

    # ------------------------------------------------------------ searching

    @staticmethod
    def _expand_flex_dates(requested: List[str], flex_days: int) -> List[str]:
        """Dates within +-flex_days of each requested date, at most FLEX_MAX_DATES in total."""
        out: List[str] = []
        for day in requested:
            for candidate in expand_flex_dates(day, flex_days, max_count=FLEX_MAX_DATES):
                if candidate not in out:
                    out.append(candidate)
                if len(out) >= FLEX_MAX_DATES:
                    break
            if len(out) >= FLEX_MAX_DATES:
                break
        # Dates in the past are dropped by expand_flex_dates; keep the request if nothing is left
        return sorted(out) if out else list(requested)

    def _search_one(
        self,
        origin: str,
        destination: str,
        dates: List[str],
        *,
        arrive_by: Optional[str],
        depart_after: Optional[str],
        via: Optional[Any],
        include_side_routes: bool,
        time_value: float,
        cap: int,
        max_stops: int,
        flight_search_budget: int,
        min_stay_mins: Optional[Dict[str, int]],
        cabin_bag: bool,
        checked_bag: bool,
        real_data_only: bool = False,
        via_on_date: Optional[Any] = None,
        schengen_single_entry: bool = False,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """One search with the route engine. Returns (all ranked options, public result trimmed to cap)."""
        return self._search_with_engine(
            origin, destination, dates,
            arrive_by=arrive_by, depart_after=depart_after, via=via,
            include_side_routes=include_side_routes, time_value=time_value, cap=cap,
            max_stops=max_stops, flight_search_budget=flight_search_budget,
            min_stay_mins=min_stay_mins, cabin_bag=cabin_bag, checked_bag=checked_bag,
            real_data_only=real_data_only,
            via_on_date=via_on_date,
            schengen_single_entry=schengen_single_entry,
        )

    def _search_with_engine(
        self,
        origin: str,
        destination: str,
        dates: List[str],
        *,
        arrive_by: Optional[str],
        depart_after: Optional[str],
        via: Optional[Any],
        include_side_routes: bool,
        time_value: float,
        cap: int,
        max_stops: int,
        flight_search_budget: int,
        min_stay_mins: Optional[Dict[str, int]],
        cabin_bag: bool,
        checked_bag: bool,
        real_data_only: bool = False,
        via_on_date: Optional[Any] = None,
        schengen_single_entry: bool = False,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        via_fixed = _via_tokens(via)
        via_on = via_fixed is not None
        effective_stops = int(max_stops) if include_side_routes else 0
        # The flag is passed only when set, so route engines without it keep working unchanged
        real_kwargs = {"real_data_only": True} if real_data_only else {}
        via_date_kwargs = {"via_on_date": dict(via_on_date)} if via_on_date else {}
        schengen_kwargs = {"schengen_single_entry": True} if schengen_single_entry else {}
        raw = self.route_engine.search(
            origin, destination, dates,
            arrive_by=arrive_by,
            depart_after=depart_after,
            max_stops=effective_stops,
            via_fixed=via_fixed,
            flight_search_budget=int(flight_search_budget),
            time_value_try_per_hour=time_value,
            min_stay_mins=dict(min_stay_mins) if min_stay_mins else None,
            cabin_bag=bool(cabin_bag),
            checked_bag=bool(checked_bag),
            max_results=ENGINE_MAX_RESULTS,
            **via_date_kwargs,
            **real_kwargs,
            **schengen_kwargs,
        ) or {}

        options = [_map_engine_option(o, via_on) for o in raw.get("options") or [] if isinstance(o, dict)]
        near_misses = [_map_engine_option(o, via_on) for o in raw.get("near_misses") or [] if isinstance(o, dict)]
        if not include_side_routes:
            # Without side routes a single-leg ground trip is not a flight option either: drop it and
            # recompute the badges, since the engine's best/cheapest/fastest may have been ground legs.
            kept = [o for o in options if o["kind"] != "ground"]
            if len(kept) != len(options):
                options = kept
                for option in options:
                    option["badges"] = []
                self._assign_badges(options)
            near_misses = [o for o in near_misses if o["kind"] != "ground"]
            best = options[0] if options else None
            cheapest = min(options, key=_rank_total, default=None)
            fastest = min(options, key=lambda o: o["duration_mins"], default=None)
        else:
            best = _map_engine_option(raw["best"], via_on) if raw.get("best") else None
            cheapest = _map_engine_option(raw["cheapest"], via_on) if raw.get("cheapest") else None
            fastest = _map_engine_option(raw["fastest"], via_on) if raw.get("fastest") else None

        direct = [o for o in options if o["kind"] in ROUTE_DIRECT_KINDS]
        side = [o for o in options if o["kind"] in ROUTE_SIDE_KINDS]
        engine_query = raw.get("query") or {}
        engine_resolved = engine_query.get("resolved") if isinstance(engine_query.get("resolved"), dict) else {}
        resolved_via: Optional[List[str]] = None
        if via_on:
            # Resolved IATA codes of the via waypoints, in route order (each waypoint's airports)
            resolved_via = list(dict.fromkeys(
                str(code) for group in (engine_resolved.get("via") or []) for code in (group or [])
            ))
        result = {
            "query": {
                "origin": origin,
                "destination": destination,
                "depart_dates": list(dates),
                "arrive_by": arrive_by,
                "depart_after": depart_after,
                "via": via,
                "via_fixed": via_fixed,
                "include_side_routes": bool(include_side_routes),
                "time_value_try_per_hour": time_value,
                "max_results": cap,
                "max_stops": effective_stops,
                "flight_search_budget": int(flight_search_budget),
                "min_stay_mins": dict(min_stay_mins) if min_stay_mins else None,
                "via_on_date": dict(via_on_date) if via_on_date else None,
                "cabin_bag": bool(cabin_bag),
                "checked_bag": bool(checked_bag),
                "resolved": engine_resolved,
                "resolved_via": resolved_via,
                "engine": "route_engine",
            },
            "options": options[:cap],
            "near_misses": near_misses,
            "best_direct": direct[0] if direct else None,
            "best_side_route": side[0] if side else None,
            "cheapest_direct": min(direct, key=_rank_total, default=None),
            "cheapest_side_route": min(side, key=_rank_total, default=None),
            "cheapest_direct_priced": min(
                [o for o in direct if o.get("unknown_price_legs") == 0 and o.get("true_total_try") is not None],
                key=lambda o: float(o.get("true_total_try", float("inf"))), default=None,
            ),
            "cheapest_side_route_priced": min(
                [o for o in side if o.get("unknown_price_legs") == 0 and o.get("true_total_try") is not None],
                key=lambda o: float(o.get("true_total_try", float("inf"))), default=None,
            ),
            "searched_dates": sorted(set(dates)),
            "flight_searches": int(raw.get("flight_searches") or 0),
            "warnings": list(raw.get("warnings") or []),
            "budget_exhausted": bool(raw.get("budget_exhausted")),
            "candidates": dict(raw.get("candidates") or {}),
            "best": best,
            "cheapest": cheapest,
            "fastest": fastest,
            "trace": raw.get("trace"),
        }
        return options, result

    # ------------------------------------------------------------ helpers

    @staticmethod
    def _normalize_dates(depart_dates: Any) -> List[str]:
        items = [depart_dates] if isinstance(depart_dates, str) else list(depart_dates or [])
        dates: List[str] = []
        for item in items:
            day = _parse_date(item, "depart_dates").strftime(DATE_FMT)
            if day not in dates:
                dates.append(day)
        if not dates:
            raise ValueError("depart_dates must contain at least one date")
        return sorted(dates)

    # ------------------------------------------------------------ badges

    @staticmethod
    def _assign_badges(options: List[Dict[str, Any]]) -> None:
        if not options:
            return
        cheapest = min(options, key=lambda o: (_rank_total(o), o["score"]))
        fastest = min(options, key=lambda o: (o["duration_mins"], o["score"]))
        best = options[0]  # already sorted by score
        cheapest["badges"].append(BADGE_CHEAPEST)
        fastest["badges"].append(BADGE_FASTEST)
        best["badges"].append(BADGE_BEST)
