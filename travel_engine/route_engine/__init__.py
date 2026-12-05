"""Route engine: cheapest / fastest chains from A to B through ground and air legs (Europe + Turkey).

Chain kinds
-----------
A flight A->B, a chain A ✈ C 🚆 B, A 🚌 C ✈ B, A 🚌 C ✈ D 🚆 B, A ✈ H ✈ B (separate tickets through
a low-cost hub) and their combinations. Automatic stops are chosen by the engine; fixed stops
(``via_fixed``) are visited in the given order.

Option kinds: "direct" (one flight, possibly single-ticket with layovers), "ground" (one train/bus
leg only), "side_route" (any chain with at least one ground leg), "multi_flight" (two or more
separately ticketed flights). A leg of type "transfer" is an airport <-> city transfer.

Algorithm
---------
1. Resolve. Origin and destination are resolved with AirportDB (airports, city, metro groups,
   country). A country place lists its airports by score (size, LCC status, then distance to the
   other end), not alphabetically.
   Side candidates are airports reached by ground from the place's own airports:
   - a candidate must be ground_reachable from one of the place's own airports (AirportDB). When
     AirportDB has no ground_reachable, islands are excluded unless the place itself is on an
     island (FALLBACK_ISLAND_AIRPORTS);
   - a non-own candidate must be an LCC_HUBS airport or have SearchLog history. Size alone is not
     used: the bundled data marks small regional airports (KLV, PED) as "large";
   - straight-line distance within origin_radius_km / dest_radius_km and road distance
     (ground_distance_km) within radius * 1.3. LCC_HUBS may also be used up to LCC_SIDE_KM (450 km
     road), with a small score instead of the strong one.
   Score: own airport +10, large +3 / medium +1, LCC_HUBS +4 when near (+1 when far), SearchLog
   history +1, minus road km / 100. Own airports are kept up to OWN_SIDE_KEEP; non-own up to
   ORIGIN_SIDE_KEEP (4) / DEST_SIDE_KEEP (5).
   Extra candidates: near (same road limit) non-LCC airports without history. They fail the volume
   gate, so they are searched only in the LATE category (side_extra), with budget left over.
   Hubs: LCC_HUBS airports that are not own airports or side candidates, whose detour
   (d(A,H)+d(H,B))/d(A,B) is at most 1.6; ranked by detour, top 4 kept.

2. Budget. Every new flight_provider.search_flights call counts; cached (from, to, date) lookups
   do not. Searches are planned in categories, in this order:
   C1 direct: origin -> destination, city-level, one search per depart date;
   C2 origin own airport -> LCC dest-side candidate (max_stops >= 1);
   C3 origin-side LCC candidate -> destination own airport (max_stops >= 1);
   C4 other side pairs: exactly one end is own (and not C2/C3); both non-own (max_stops >= 2);
   C4b far side (max_stops >= 1): LCC or large airports up to FAR_ROAD_KM by road from an end, with a
      known ground connection (live, FlixBus or table; an estimate only when the flight budget is at
      least FAR_ESTIMATE_MIN_BUDGET). Far origin -> LCC/own destination side, own origin -> far destination.
   C5 hub chains: origin -> H and H -> destination (max_stops >= 1); ground + hub chains and
      hub -> hub pairs (max_stops >= 2 / >= 3).
   Policy (no category starves): C1 is never capped. In a first pass C2, C3 and C4 may use at most
   BUDGET_SHARE_LCC_DEST (40%), BUDGET_SHARE_LCC_ORIGIN (15%) and BUDGET_SHARE_SIDE_PAIRS (15%) of
   the budget, C4b at most BUDGET_SHARE_FAR_SIDE (10%); C5 then takes the rest, so hub chains get at
   least 20%. A second pass runs the
   searches left over from C2-C4 in the same order. Within a category, pairs with a known cheapest
   historical price (SearchLog.cheapest_destinations; unknown prices are ignored) come first, and
   the (pair, date) queue is round-robin over the depart dates, so each pair gets a date in every
   round; inside one round, pairs with a known calendar price (see below) come cheapest first. When the
   budget runs out the plan stops, budget_exhausted=True and BUDGET_WARNING is added.
   Parallel searches: the searches of a category run in batches of up to the provider's capacity
   (search_concurrency(): one browser page per browser, TRAVELPLAN_MAX_BROWSERS). Budget is reserved in
   queue order before a batch runs, and the results are ingested in queue order, so the result does not
   depend on which search finishes first.
   Calendar pruning (conservative, never for the direct category): the Google calendar of a route gives the
   cheapest price of that route per day, known after any live search of the route (kept in the flight cache
   for TRAVELPLAN_FLIGHT_CACHE_TTL_SECS). A flight search is skipped when that price is above
   CALENDAR_PRUNE_MARGIN (1.3) x the best option score found so far: every chain using one of its flights
   costs at least that price, so it cannot be the best or the cheapest option. Skipped searches are counted
   in pruned_searches and are not reported as unsearched. Limitation: a skipped connection could be the
   fastest option; the bound says nothing about duration.
   A third pass, only when budget remains, searches the next-day second flight (step 4). The
   side_extra category (C6, extra near airports) runs last, after the next-day pass, so it never takes
   budget from C2-C5. When the budget runs out, the warning names the categories and dates not searched.
   Deferred queue (O-9; off by default: RouteEngine(defer_queue=True) or TRAVELPLAN_DEFER_QUEUE=1; automatic
   mode only, never the direct category). The queues are still fixed before the first search, but each search
   is looked at again when its turn comes, with what the earlier searches and the ground lookups returned
   (_Run.defer_reason; the two questions are the source-independent helpers.reachable and helpers.lower_bound):
   - no ground connection: the search leaves an airport reached by ground from the origin (side, extra or
     far candidate), no ground leg reaches its flights of that day, and no flight lands there either;
   - first leg: the search leaves a connection airport (a hub; a next-day second flight) and every planned
     first leg into that airport, on any day, was searched without a flight that feeds that day;
   - bound: it leaves a connection airport and the lower bound of its chains (the cheapest flight that feeds
     it + the leg's calendar minimum) is above DEFER_BOUND_MARGIN (1.3) x the best option score found so far.
   A decision uses only what the chain search (step 4) uses. Which day a ground leg or a flight feeds is the
   chain search's own rule applied to its real arrival time (lookup_days: the local day it arrives and the
   next one), not the day it was searched on. The ground queries are the ones the chain search makes in its
   first step (take_ground from the origin, run through the same code), asked early: no extra provider call
   and no extra Google Maps page. Nothing is decided on the arrival end of a search: the ground queries of a
   chain there depend on when the flight lands, which is not known before the search.
   Such a search is deferred, not pruned: it takes no budget and no share in its pass, and a last pass after
   the side_extra category searches the deferred ones in the order they were deferred, then builds the
   next-day queue once more. With enough budget the same set of searches runs as with the switch off; only
   the order differs. One exception, calendar pruning: the last pass applies it again with the best score of
   that moment, so a deferred search can be pruned where the undeferred plan searched it in its own turn
   (trace counter deferred_pruned). An undecided case (a first leg still ahead in the queue, an unknown
   price) never defers. With parallel searches a second leg is not reserved into the batch that holds its
   first leg: that batch runs first. Trace counters: deferred_searches = deferred_searched_later +
   deferred_pruned + deferred_unsearched; deferred_no_ground / deferred_first_leg / deferred_bound;
   defer_ground_lookups (ground queries asked early) and defer_ground_unused (those the chain search did not
   ask afterwards: 0).

3. Ground. Ground legs come from find_ground. Pure ground origin -> destination is allowed when
   ground_distance_km <= 700.

4. Chains. A depth-first search over states (city / airport location, time, legs). Rules:
   - A flight leaving a city is preceded by a transfer city -> airport. When the chain starts at the
     origin, the transfer is scheduled backwards (leave as late as possible). Otherwise the flight
     departs at least transfer + 120 min after arrival in the city.
   - A flight landing at an airport is followed by a transfer airport -> city, then the next ground
     leg departs at least transfer + 30 min after landing.
   - Flight -> flight on separate tickets needs at least 180 min between landing and departure.
     A connection airport may also depart on the next day; those flights exist only where the
     next-day searches of step 2 found them.
   - Ground -> ground at a city needs at least 30 min.
   - min_stay_mins (per named stop) raises the minimum gap at that stop; the option carries
     "stopover": {"place", "mins"}.
   - Automatic stops = number of main legs minus one; max_stops bounds the main legs.
   - Fixed stops (via_fixed): each waypoint (city, airport or country, resolved with AirportDB) must be
     reached in order. Between two waypoints exactly one main leg is used (max_stops 0). A single
     flight whose layover airport belongs to a waypoint passes through it (single ticket).
     Waypoint search endpoints: a country takes its 3 best airports, a multi-airport city its 2. Best
     means mainland before islands, then LCC bases, then large airports, then nearest to the neighbouring
     waypoints. Each endpoint is searched by its own IATA code, so arrivals are never ambiguous.
     A waypoint passed through at its airport with no minimum stay is connected airport -> airport
     (separate-ticket gap) when the next flight leaves the same airport: no city round trip and no transfer
     costs. A stay, or a ground leg from the city, keeps the airport -> city transfer.
   - Times are UTC instants (aware datetimes); each leg endpoint keeps its IANA zone. A flight card's
     "HH:MM" times are local: the departure in the origin airport's zone, the arrival in the destination's,
     "+N" counting days from the departure date (without it, an arrival that is not after the departure
     is the next day). A ground segment's arrival_time is local to the destination place (duration_mins is the
     cross-check). Buffers, stays and deadlines compare instants; arrive_by is local time at the destination,
     depart_after local time at the origin, and the night window (00:00-06:00) is local to the waiting place.
     A chain takes the flights of the day it stands on and the
     next day (feasibility is checked on the times). Fixed mode also searches every segment after a
     waypoint on the next day, and on the day after when a stay before it can push the traveller on
     (roll_dates; MAX_ROLL_DAYS). Ground legs may roll to later days; from the origin, an evening query
     (OVERNIGHT_FROM_HM) gives the overnight departures.
   - Fixed-stop segments take ground legs up to VIA_ROAD_LIMIT_KM (800 km road) next to the flights.

5. Filter by depart_after / arrive_by on full timestamps (see step 4 for the zones). If the DFS state or chain limit is hit,
   the result carries SEARCH_LIMIT_WARNING ("Arama sınırına ulaşıldı; sonuçlar eksik olabilir"). Options with the same leg sequence are
   merged. Near-duplicates (same flights, same kind, true totals within 1%) collapse to one option:
   the one with the fewest estimated ground legs, then the best score, then the earliest arrival.
   At most 2 options per flight set are kept. Each option gets:
   - night_wait when a gap overlaps 00:00-06:00 by at least 180 min; the cost includes a hotel night;
   - cost_breakdown (travel_engine.costs) and journey_risk (travel_engine.costs);
   - score = true_total + hours * time_value + (1500 * time_value / 150 if night_wait)
     + risk penalty (low 0, medium 400, high 1200).

6. Badges: "Önerilen" (best score), "En Ucuz" (lowest true total), "En Hızlı" (shortest),
   "Düşük Risk" (low risk and score within 15% of the best).

Output: each leg and option has depart_at / arrive_at (local wall-clock times of its endpoints, "YYYY-MM-DDTHH:MM"),
depart_tz / arrive_tz (IANA zones) and depart_utc / arrive_utc (ISO with Z).

Costs are imported lazily (``from travel_engine import costs``) unless an object is injected.

Unknown prices and real data only
---------------------------------
- A leg's ``price_try`` is None when the price is unknown (a real timetable without a fare, or an
  estimated transfer under real_data_only). It is never replaced by an estimate. ``price_known`` says
  whether a number is shown; ``price_from_try`` is an indicative "from" price (real, not date-specific).
- Option totals: ``true_total_try`` is the sum of the known prices (a lower bound). ``price_complete`` is
  False when a leg price or a cost part (baggage, transfers, hotel) is unknown; ``unknown_price_legs``
  counts the non-transfer legs with unknown prices and ``unknown_price_parts`` names the other unknown
  parts. ``total_lower_bound_try`` equals ``true_total_try``.
- Money (travel_engine/money.py): each leg also carries ``price`` ({"amount", "currency"}, the fare in the
  source's own currency, None when unknown) and ``price_from``; options carry ``total``, ``true_total`` and
  ``total_lower_bound`` as TRY Money next to the ``*_try`` floats. Only the floats feed totals and scores.
- Ranking (``rank_total_try`` and ``score``): an unknown leg adds a ranking-only value that is never shown
  and never part of a total: its ``price_from_try`` when given, else the median known ground price of the
  same travel-time band (RANK_BAND_MINS, a proxy for distance) among the ground segments of this search,
  else the median of all known ground prices, else UNKNOWN_RANK_TRY (0). Unknown transfers and bags add 0
  (no real price exists to compare with). Options with complete prices are ranked exactly as before.
- ``real_data_only=True`` ("Sadece gerçek veriler"): estimated ground segments (estimated times or
  fares) are dropped when the segments are read, and the distance-estimate fallback is not requested
  (the ground provider gets ``allow_estimate=False`` when it accepts that argument). Transfers and bags
  are not estimated in this mode: their price is unknown. A hotel night (always an estimate) excludes the
  option. An option that still has an estimated ground leg or an estimated cost part is dropped. If that
  drops every option, the result carries REAL_ONLY_EMPTY_WARNING.

Modules
-------
The engine is a package; ``travel_engine.route_engine`` re-exports every name the single-file module had,
so imports and patches through the package keep working. Dependencies go one way, top to bottom:

- ``constants``  limits, budget shares, thresholds, badge / warning texts, CATEGORY_NAMES, LCC_HUBS, the
                 package logger and ``_package()`` (see below).
- ``timeutil``   small text helpers, transfer labels, time zones (UTC instants, local wall-clock text).
- ``helpers``    stateless helpers: side scores, option keys, ground segment prices, ``_supports_kwarg``; the
                 deferred queue's source-independent ``Link``, ``reachable`` and ``lower_bound``.
- ``models``     records (_Place, _Flight, _Leg, _State), flight card parsing, leg serialisation,
                 _FallbackCosts, _BudgetStop.
- ``candidates`` _CandidatesMixin: step 1 (resolve, side / far candidates, hubs, fixed waypoints), and whether
                 a candidate or a connection airport is reached at all (the deferred queue's ``defer_reason``).
- ``planning``   _PlanningMixin: step 2 (flight searches, calendar pruning, categories and queues).
- ``chains``     _ChainsMixin: steps 3-4 (transfers, stays, ground segments, ranking penalty, ``dfs``).
- ``run``        _Run, the state of one search; its methods come from the three mixins above.
- ``options``    _OptionsMixin of RouteEngine: step 5-6 (options, dedupe, cost, score, badges, near misses,
                 result), the trace totals, candidate lists and the Schengen rule.
- ``engine``     RouteEngine and ``search``.

Names that tests patch on the package (``_coord_for_place``, ``MAX_DFS_STATES``, ``NEAR_MISS_CHAIN_CAP``,
``MAX_COMPLETE_CHAINS``) are read back from the package at call time by the code that uses them
(``constants._package``), so ``mock.patch("travel_engine.route_engine.<name>", ...)`` still takes effect.
"""

from __future__ import annotations

import inspect  # noqa: F401  (tests patch travel_engine.route_engine.inspect.signature)

from travel_engine import airports as _airports  # noqa: F401
from travel_engine.airports import (  # noqa: F401
    Airport,
    AirportDB,
    _city_table_country,
    haversine_km,
)
from travel_engine.providers.base import (  # noqa: F401
    FlightProvider,
    GroundProvider,
)
from travel_engine.money import (  # noqa: F401
    Money,
    add_try_money,
    original_price,
    price_field,
    try_money,
)
from travel_engine.providers.rail_bus_provider import (  # noqa: F401
    DEFAULT_MAPS_BUDGET,
    MapsBudget,
)
from travel_engine.trace import (  # noqa: F401
    SearchTrace,
)
from travel_engine.journey_common import (  # noqa: F401
    DEFAULT_TIME_VALUE_TRY_PER_HOUR,
    NIGHT_WAIT_MIN_OVERLAP_MINS,
    NIGHT_WAIT_PENALTY_TRY,
    _night_overlap_mins,
    extract_flight_day_offset,
    extract_flight_times,
    get_operator_booking_url,
)

from .constants import (  # noqa: F401
    AIRPORT_BUFFER_MINS,
    BADGE_BEST,
    BADGE_CHEAPEST,
    BADGE_FASTEST,
    BADGE_LOW_RISK,
    BUDGET_SHARE_FAR_SIDE,
    BUDGET_SHARE_LCC_DEST,
    BUDGET_SHARE_LCC_ORIGIN,
    BUDGET_SHARE_SIDE_PAIRS,
    BUDGET_WARNING,
    CALENDAR_PRUNE_MARGIN,
    CATEGORY_NAMES,
    CITY_STOP_MINS,
    DATETIME_FMT,
    DATE_FMT,
    DEDUPE_TOTAL_TOLERANCE,
    DEFER_BOUND_MARGIN,
    DEFER_QUEUE_ENV,
    DEST_SIDE_KEEP,
    EXTRA_SIDE_KEEP,
    FALLBACK_ISLAND_AIRPORTS,
    FAR_ESTIMATE_MIN_BUDGET,
    FAR_PROBE_LIMIT,
    FAR_ROAD_KM,
    FAR_SIDE_KEEP,
    GROUND_MAX_RESULTS,
    HUB_KEEP,
    KNOWN_GROUND_SOURCES,
    LATE_CATEGORIES,
    LCC_HUBS,
    LCC_SIDE_KM,
    MAPS_BUDGET_WARNING,
    MAX_COMPLETE_CHAINS,
    MAX_DFS_STATES,
    MAX_HUB_DETOUR,
    MAX_OPTIONS_PER_FLIGHT_SET,
    MAX_ROLL_DAYS,
    MAX_STOPS_LIMIT,
    NEAR_MISS_CHAIN_CAP,
    NEAR_MISS_HOURS,
    NEAR_MISS_MAX,
    NEAR_MISS_SAVING,
    ORIGIN_SIDE_KEEP,
    OVERNIGHT_FROM_HM,
    OWN_SIDE_KEEP,
    RANK_BAND_MINS,
    REAL_ONLY_EMPTY_WARNING,
    REASON_LABELS,
    RISK_PENALTY_TRY,
    ROAD_LIMIT_KM,
    SCHENGEN,
    SEARCH_LIMIT_WARNING,
    SEPARATE_TICKET_GAP_MINS,
    SIDE_NEAR_FACTOR,
    UNKNOWN_RANK_TRY,
    VIA_CITY_ENDS,
    VIA_COUNTRY_ENDS,
    VIA_ROAD_LIMIT_KM,
    VIA_SIDE_KEEP,
    VIA_SIDE_MAX_SEARCHES,
    _CODE_RE,
    _HHMM_RE,
    logger,
)
from .timeutil import (  # noqa: F401
    TRANSFER_FALLBACK_LABEL,
    UTC,
    _TRANSFER_MODE_LABELS,
    _fmt,
    _fmt_local,
    _fmt_utc,
    _ground_arrival,
    _hhmm,
    _hm_text,
    _moment_key,
    _night_wait,
    _place_at_or_after,
    _station_name,
    _to_local,
    _transfer_label,
    _wall_to_utc,
    _zone,
    departure_date_warning,
)
from .helpers import (  # noqa: F401
    Link,
    _SUPPORTS_KWARG_CACHE,
    _estimated_ground_legs,
    _far_tier,
    _flight_card_price,
    _flight_key,
    _layover_codes,
    _next_day,
    _real_only_violation,
    _real_segment,
    _segment_price,
    _segment_price_from,
    _side_value,
    _signature_accepts,
    _sorted_airports,
    _supports_kwarg,
    _totals_close,
    _transfer_price_is_estimated,
    defer_queue_enabled,
    lower_bound,
    reachable,
)
from .models import (  # noqa: F401
    _BudgetStop,
    _FallbackCosts,
    _Flight,
    _Leg,
    _Place,
    _State,
    _coord_for_place,
    _parse_flight,
    _serialise_leg,
)
from .run import (  # noqa: F401
    _Run,
)
from .options import (  # noqa: F401
    _candidates,
    _finish_trace,
    _provider_stats,
    _violates_schengen,
)
from .engine import (  # noqa: F401
    RouteEngine,
)
