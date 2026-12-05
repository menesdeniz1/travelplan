"""RouteEngine: the public engine class and its search() entry point."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from travel_engine.airports import AirportDB
from travel_engine.providers.base import FlightProvider, GroundProvider
from travel_engine.providers.rail_bus_provider import DEFAULT_MAPS_BUDGET, MapsBudget
from travel_engine.trace import SearchTrace
from travel_engine.journey_common import DEFAULT_TIME_VALUE_TRY_PER_HOUR

from .constants import DATETIME_FMT, DATE_FMT, MAX_STOPS_LIMIT
from .helpers import defer_queue_enabled
from .models import _FallbackCosts
from .run import _Run
from .options import _OptionsMixin, _finish_trace, _provider_stats


class RouteEngine(_OptionsMixin):
    """Ranks multi-leg chains (flight, train, bus, airport transfer) from origin to destination."""

    def __init__(self, flight_provider: FlightProvider, ground_provider: GroundProvider,
                 airport_db: Optional[AirportDB] = None,
                 search_log: Any = None, costs: Any = None,
                 origin_radius_km: float = 300, dest_radius_km: float = 350,
                 max_parallel_searches: Optional[int] = None,
                 hotel_provider: Any = None,
                 observations: Any = None,
                 defer_queue: Optional[bool] = None):
        self.flight_provider = flight_provider
        self.ground_provider = ground_provider
        self.airport_db = airport_db or AirportDB.load_default()
        self.search_log = search_log
        self._costs = costs
        self.origin_radius_km = float(origin_radius_km)
        self.dest_radius_km = float(dest_radius_km)
        # None: as many flight searches at once as the provider allows (search_concurrency()); 1: one at a time
        self.max_parallel_searches = max_parallel_searches
        self.hotel_provider = hotel_provider
        self.observations = observations
        # Deferred queue (O-9). None: the TRAVELPLAN_DEFER_QUEUE environment variable decides at every search
        # (off unless it is 1 / true / yes); True / False: fixed for this engine.
        self.defer_queue = defer_queue

    def _defer_queue(self) -> bool:
        return defer_queue_enabled() if self.defer_queue is None else bool(self.defer_queue)

    def _concurrency(self) -> int:
        if self.max_parallel_searches is not None:
            return max(1, int(self.max_parallel_searches))
        getter = getattr(self.flight_provider, "search_concurrency", None)
        if not callable(getter):
            return 1
        try:
            return max(1, int(getter()))
        except Exception:
            return 1

    def _new_maps_budget(self) -> MapsBudget:
        """The Google Maps page-load budget of one search (the ground provider's maps_budget_limit)."""
        limit = getattr(self.ground_provider, "maps_budget_limit", None)
        return MapsBudget(limit if isinstance(limit, int) else DEFAULT_MAPS_BUDGET)

    def _new_hotels_budget(self) -> Any:
        """The Google Hotels page-load budget of one search."""
        provider = getattr(self, "hotel_provider", None)
        if provider is not None and hasattr(provider, "new_budget"):
            return provider.new_budget()
        return None

    def _costs_module(self, warnings: List[str]) -> Any:
        if self._costs is not None:
            return self._costs
        try:
            from travel_engine import costs as costs_module
        except ImportError:
            warnings.append("Maliyet modülü bulunamadı; tahmini toplam kullanıldı")
            return _FallbackCosts()
        return costs_module

    def search(self, origin: str, destination: str, depart_dates: List[str],
               arrive_by: Optional[str] = None, depart_after: Optional[str] = None,
               max_stops: int = 2,
               via_fixed: Optional[List[str]] = None,
               flight_search_budget: int = 20,
               time_value_try_per_hour: float = DEFAULT_TIME_VALUE_TRY_PER_HOUR,
               min_stay_mins: Optional[Dict[str, int]] = None,
               cabin_bag: bool = False, checked_bag: bool = False,
               max_results: int = 10, real_data_only: bool = False,
               via_on_date: Optional[Dict[str, str]] = None,
               schengen_single_entry: bool = False) -> Dict[str, Any]:
        if not (0 <= int(max_stops) <= MAX_STOPS_LIMIT):
            raise ValueError(f"max_stops must be between 0 and {MAX_STOPS_LIMIT}, got {max_stops!r}")
        dates = self._normalize_dates(depart_dates)
        arrive_by_dt = self._parse_dt(arrive_by, "arrive_by")
        depart_after_dt = self._parse_dt(depart_after, "depart_after")
        time_value = max(0.0, float(time_value_try_per_hour))
        cap = max(0, int(max_results))
        budget = max(0, int(flight_search_budget))
        via_tokens = [str(t).strip() for t in (via_fixed or []) if str(t or "").strip()] or None
        warnings: List[str] = []
        costs_module = self._costs_module(warnings)
        flight_stats_start = _provider_stats(self.flight_provider)
        ground_stats_start = _provider_stats(self.ground_provider)
        run = _Run(
            engine=self, origin=origin, destination=destination, dates=dates,
            arrive_by=arrive_by_dt, depart_after=depart_after_dt, max_stops=int(max_stops),
            via_tokens=via_tokens, budget=budget, time_value=time_value,
            min_stay=dict(min_stay_mins or {}), cabin_bag=bool(cabin_bag), checked_bag=bool(checked_bag),
            costs=costs_module, db=self.airport_db, ground=self.ground_provider,
            concurrency=self._concurrency(), real_data_only=bool(real_data_only),
            maps_budget=self._new_maps_budget(),
            hotels_budget=self._new_hotels_budget(),
            trace=SearchTrace(),
            flight_stats_start=flight_stats_start,
            ground_stats_start=ground_stats_start,
            via_on_date_input=via_on_date,
            schengen_single_entry=bool(schengen_single_entry),
            defer=self._defer_queue(),
        )
        run.warnings.extend(warnings)
        with run.phase("setup"):
            ok = run.setup_via() if via_tokens else run.setup_auto()
            if ok:
                run.setup_min_stay()
                run.bind_times()
        if ok:
            with run.phase("flight_plan"):
                if via_tokens:
                    run.plan_via()
                else:
                    run.plan_auto()
        with run.phase("build_options"):
            options_with_dates, near_miss_with_dates = self._build_options(run, ok) if ok else ([], [])
        with run.phase("result"):
            result = self._result(run, options_with_dates, near_miss_with_dates, origin, destination, dates, arrive_by, depart_after,
                                  max_stops, via_tokens, budget, time_value, min_stay_mins, cabin_bag,
                                  checked_bag, cap, via_on_date)
        result["trace"] = _finish_trace(run)
        return result

    # ------------------------------------------------------------ input helpers

    @staticmethod
    def _normalize_dates(depart_dates: Any) -> List[str]:
        items = [depart_dates] if isinstance(depart_dates, str) else list(depart_dates or [])
        dates: List[str] = []
        for item in items:
            try:
                day = datetime.strptime(str(item).strip(), DATE_FMT).strftime(DATE_FMT)
            except ValueError as exc:
                raise ValueError(f"depart_dates must be YYYY-MM-DD, got {item!r}") from exc
            if day not in dates:
                dates.append(day)
        if not dates:
            raise ValueError("depart_dates must contain at least one date")
        return sorted(dates)

    @staticmethod
    def _parse_dt(value: Optional[str], name: str) -> Optional[datetime]:
        if not value:
            return None
        try:
            return datetime.strptime(str(value).strip(), DATETIME_FMT)
        except ValueError as exc:
            raise ValueError(f"{name} must be YYYY-MM-DDTHH:MM, got {value!r}") from exc
