"""_Run: the state of one search call. Its methods live in the mixins of candidates, planning and chains."""

from __future__ import annotations

import contextlib
import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Tuple

from travel_engine.airports import Airport, AirportDB
from travel_engine.providers.rail_bus_provider import MapsBudget
from travel_engine.trace import SearchTrace

from .models import _Flight, _Place
from .candidates import _CandidatesMixin
from .planning import _PlanningMixin
from .chains import _ChainsMixin

if TYPE_CHECKING:  # annotation only; engine imports this module
    from .engine import RouteEngine


@dataclass
class _Run(_CandidatesMixin, _PlanningMixin, _ChainsMixin):
    """One search call. Holds the flight index, caches and the planning state."""

    engine: "RouteEngine"
    origin: str
    destination: str
    dates: List[str]
    arrive_by: Optional[datetime]
    depart_after: Optional[datetime]
    max_stops: int
    via_tokens: Optional[List[str]]
    budget: int
    time_value: float
    min_stay: Dict[str, int]
    cabin_bag: bool
    checked_bag: bool
    costs: Any
    db: AirportDB
    ground: Any
    schengen_single_entry: bool = False

    used: int = 0
    exhausted: bool = False
    # Flight searches the Google page quota refused (provider stats "budget_refused"); not counted in `used`.
    # The first refusal stops the plan (_QuotaStop) and the result gets google_quota_warning.
    quota_refused: int = 0
    warnings: List[str] = field(default_factory=list)
    flight_cache: Dict[Tuple[str, str, str], List[_Flight]] = field(default_factory=dict)
    flight_index: Dict[Tuple[str, str], List[_Flight]] = field(default_factory=dict)
    # Parallel flight searches per batch (1 = one search at a time, as before)
    concurrency: int = 1
    # Flight searches skipped by calendar pruning (not budget-limited, not reported as unsearched)
    pruned: Set[Tuple[str, str, str]] = field(default_factory=set)
    # Bumped whenever flights are added; the best score so far is recomputed only then
    flight_version: int = 0
    best_score_memo: Tuple[int, Optional[float]] = (-1, None)
    score_memo: Dict[Any, Optional[float]] = field(default_factory=dict)
    ground_cache: Dict[Tuple, List[Any]] = field(default_factory=dict)
    flight_stats_start: Dict[str, Any] = field(default_factory=dict)
    ground_stats_start: Dict[str, Any] = field(default_factory=dict)
    transfer_cache: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    coord_cache: Dict[str, Optional[Tuple[float, float]]] = field(default_factory=dict)
    min_stay_codes: Dict[str, int] = field(default_factory=dict)
    places: List[_Place] = field(default_factory=list)
    edges: Dict[int, List[Tuple[int, float]]] = field(default_factory=dict)
    target_by_code: Dict[str, List[int]] = field(default_factory=dict)
    origin_side: List[Tuple[Airport, float, bool]] = field(default_factory=list)
    dest_side: List[Tuple[Airport, float, bool]] = field(default_factory=list)
    origin_extra: List[Tuple[Airport, float, bool]] = field(default_factory=list)
    dest_extra: List[Tuple[Airport, float, bool]] = field(default_factory=list)
    # Far candidates (auto mode): (airport, road km) with a known ground connection from the place
    origin_far: List[Tuple[Airport, float]] = field(default_factory=list)
    dest_far: List[Tuple[Airport, float]] = field(default_factory=list)
    hubs: List[str] = field(default_factory=list)
    # Fixed mode: airport codes searched per place (origin, each waypoint, destination)
    via_tried: List[List[str]] = field(default_factory=list)
    via: bool = False
    via_on_date_input: Optional[Dict[str, str]] = None
    via_on_date: Dict[int, Any] = field(default_factory=dict)
    via_count: int = 0
    side_of: Dict[int, int] = field(default_factory=dict)
    side_role: Dict[int, str] = field(default_factory=dict)
    _country_ground_km: Dict[Tuple[str, int], Optional[float]] = field(default_factory=dict)
    _stay_cache: Dict[int, int] = field(default_factory=dict)
    _transfer_at_cache: Dict[Tuple[str, Optional[datetime]], Dict[str, Any]] = field(default_factory=dict)
    max_mains: int = 1
    truncated: bool = False
    price_cache: Dict[Tuple[str, str], float] = field(default_factory=dict)
    tz_cache: Dict[str, str] = field(default_factory=dict)
    # Unknown ({}) calendars the provider gave during this search, keyed (from, to, max_age_secs): see
    # calendar_prices. Cleared after every batch of flight searches (a search can fill a calendar);
    # guarded by _calendar_lock. Never shared between searches: every _Run starts with an empty one.
    _calendar_prices_memo: Dict[Tuple[str, str, Optional[float]], Dict[str, float]] = field(default_factory=dict)
    _calendar_generation: int = 0
    _calendar_lock: Any = field(default_factory=threading.Lock, repr=False, compare=False)
    _obs_min_price_memo: Dict[Tuple[str, str, str], Optional[float]] = field(default_factory=dict)
    # Deferred queue (O-9; candidates.defer_reason, planning.run_plan). Off: none of the fields below is used.
    defer: bool = False
    # Searches put off to the end of the plan, in the order they were deferred: (category, from, to, date)
    deferred: List[Tuple[str, Any, Any, str]] = field(default_factory=list)
    deferred_keys: Set[Tuple[str, str, str]] = field(default_factory=set)
    # Ground answers of the chain search's first step asked early to decide a deferral, kept out of ground_cache
    # (the ranking pools read it) until the chain search asks for the same key: key -> (segments, segments
    # dropped by real_data_only). Empty again once the search is over (trace counter defer_ground_unused).
    _link_cache: Dict[Tuple, Tuple[List[Any], int]] = field(default_factory=dict)
    # Planned searches by arrival airport code (the first legs of a connection), and the place index of every
    # airport reached by ground from the origin
    _feeders: Dict[str, List[Tuple[Any, Any, str]]] = field(default_factory=dict)
    _origin_cands: Dict[str, int] = field(default_factory=dict)
    # arrive_by / depart_after as aware UTC instants (set by bind_times): arrive_by is wall-clock time at the
    # destination, depart_after at the origin. arrive_by / depart_after above stay naive local times.
    arrive_by_utc: Optional[datetime] = None
    arrival_limit_utc: Optional[datetime] = None
    depart_after_utc: Optional[datetime] = None
    # "Sadece gerçek veriler": no estimate is used (see the module docstring)
    real_data_only: bool = False
    # Ground segments and options dropped by real_data_only; an empty result then gets REAL_ONLY_EMPTY_WARNING
    real_filtered: int = 0
    # Google Maps page loads of this search (shared by every find_ground call); refusals give MAPS_BUDGET_WARNING
    maps_budget: Optional[MapsBudget] = None
    # Google Hotels page loads of this search
    hotels_budget: Optional[Any] = None
    hotel_cache: Dict[Tuple[str, str], Optional[float]] = field(default_factory=dict)
    # Ranking pools of the known ground prices, memoised on the size of ground_cache
    rank_memo: Dict[str, Any] = field(default_factory=dict)
    # Phase times and counters of this search (OLC-1); None = not traced
    trace: Optional[SearchTrace] = None
    reject_counts: Dict[str, int] = field(default_factory=dict)
    _rejected: Set[Tuple[_Flight, str]] = field(default_factory=set)
    _date_checked: Set[Tuple[str, Tuple[str, ...]]] = field(default_factory=set)

    def phase(self, name: str) -> Any:
        """Context manager timing ``name`` in the trace (does nothing without a trace)."""
        return self.trace.phase(name) if self.trace is not None else contextlib.nullcontext()

    def count(self, name: str, amount: int = 1) -> None:
        if self.trace is not None:
            self.trace.add(name, amount)

    def reject(self, reason: str, flight: Optional[_Flight] = None, count: int = 1) -> None:
        if flight is not None:
            if (flight, reason) in self._rejected:
                return
            self._rejected.add((flight, reason))
        self.reject_counts[reason] = self.reject_counts.get(reason, 0) + count
        self.count(f"reject_{reason}", count)
