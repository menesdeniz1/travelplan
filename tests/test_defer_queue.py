"""Deferred flight search queue of the route engine (O-9), behind a switch that is off by default.

Off (the default): the plan runs exactly as before; a reference copy of the old run_plan / run_categories
(below) must make the same flight searches in the same order and give the same result.
On (RouteEngine(defer_queue=True) or TRAVELPLAN_DEFER_QUEUE=1), automatic mode:
a. a flight search from a candidate airport that the origin cannot reach by ground is put off;
b. the second leg of a connection is put off when its first leg returned nothing, or is too expensive;
c. putting off is not pruning: with enough budget the same set of searches runs, the deferred ones last.
   One exception, calendar pruning: a deferred search meets the best score of the end of the plan, which may
   have dropped far enough to prune it (DeferredPruneTests);
d. a decision uses only what the chain search uses: the real arrival times decide which flights and ground
   legs feed a search (WindowTests), and no ground query is made that the chain search would not make
   (GroundCallTests), so nothing is decided on the arrival end of a search.
No network: fake flight / ground providers and costs, real AirportDB and the real RouteEngine.
"""

import json
import os
import unittest
from dataclasses import replace
from typing import Any, List, Set, Tuple
from unittest import mock

from test_route_engine import DAY, FakeCosts, FakeFlights, FakeGround, flight, seg
from travel_engine.airports import AirportDB
from travel_engine.route_engine import RouteEngine
from travel_engine.route_engine.constants import (
    BUDGET_NOTE_PREFIX,
    BUDGET_WARNING,
    CALENDAR_PRUNE_MARGIN,
    DEFER_BOUND_MARGIN,
    DEFER_QUEUE_ENV,
    LATE_CATEGORIES,
    VIA_SIDE_MAX_SEARCHES,
)
from travel_engine.route_engine.helpers import Link, defer_queue_enabled, lower_bound, reachable
from travel_engine.route_engine.models import _BudgetStop
from travel_engine.route_engine.planning import _PlanningMixin, _QuotaStop

NEXT = "2026-10-29"
THIRD = "2026-10-30"
FOURTH = "2026-10-31"
DB = AirportDB.load_default()
BIG = 500
GROUND = dict(origin="Prag", destination="Atina")      # the ground scenario's search (ground_scenario)


class DatedGround(FakeGround):
    """A timetable that differs from day to day: keyed by (from_place, to_place, date)."""

    def find_ground(self, from_place, to_place, date_str, earliest_dep_time=None, from_coord=None,
                    to_coord=None, max_results=6, max_road_km=700.0):
        self.calls.append((from_place, to_place, date_str, earliest_dep_time))
        items = [item for item in self.segments.get((from_place, to_place, date_str), [])
                 if not (earliest_dep_time and item.departure_time < earliest_dep_time)]
        return [replace(item, date=date_str) for item in items][:max_results]


class MapsGround(FakeGround):
    """Every lookup loads one Google Maps page of the search's budget (see rail_bus_provider.MapsBudget)."""

    maps_budget_limit = 1000

    def find_ground(self, from_place, to_place, date_str, earliest_dep_time=None, from_coord=None,
                    to_coord=None, max_results=6, max_road_km=700.0, maps_budget=None):
        if maps_budget is not None and not maps_budget.take():
            self.calls.append((from_place, to_place, date_str, earliest_dep_time))
            return []
        return super().find_ground(from_place, to_place, date_str, earliest_dep_time, from_coord, to_coord,
                                   max_results, max_road_km)


class CalendarFlights(FakeFlights):
    """FakeFlights with a price calendar: {(from, to): {date: price}}."""

    def __init__(self, table, calendar):
        super().__init__(table)
        self.calendar = calendar

    def get_calendar_prices(self, frm, to, trip_type="oneway", max_age_secs=None):
        return dict(self.calendar.get((frm, to), {}))


def build(table, segments=None, ground=None, flights=None, **engine_kwargs):
    flights = FakeFlights(table) if flights is None else flights
    ground = FakeGround(segments) if ground is None else ground
    engine = RouteEngine(flights, ground, airport_db=DB, costs=FakeCosts(), **engine_kwargs)
    return engine, flights, ground


def search(table, segments=None, budget=BIG, origin="Atina", destination="Prag", dates=(DAY,), max_stops=1,
           via_fixed=None, defer_queue=False, **engine_kwargs):
    """Run a real search; returns (result, flight calls, the _Run, ground calls).

    defer_queue is explicit (False unless a test turns it on), so the tests do not depend on the
    environment; None leaves the decision to TRAVELPLAN_DEFER_QUEUE (SwitchTests).
    ground / flights: a provider to use instead of FakeGround(segments) / FakeFlights(table)."""
    runs = []
    real = _PlanningMixin.run_plan

    def recording(run, categories, next_day):
        runs.append(run)
        return real(run, categories, next_day)

    engine, flights, ground = build(table, segments, defer_queue=defer_queue, **engine_kwargs)
    with mock.patch.object(_PlanningMixin, "run_plan", recording):
        result = engine.search(origin, destination, list(dates), max_stops=max_stops, via_fixed=via_fixed,
                               flight_search_budget=budget)
    return result, list(flights.calls), (runs[0] if runs else None), list(ground.calls)


def deferred_calls(run) -> List[Tuple[str, str, str]]:
    return [(frm[0], to[0], date) for _label, frm, to, date in run.deferred]


def summary(result):
    return [(o["kind"], o["true_total_try"], o["score"], [(leg["from"], leg["to"]) for leg in o["legs"]])
            for o in result["options"]]


def city(code: str) -> str:
    """Ground name of a candidate airport's place (see _CandidatesMixin.airport_place)."""
    return DB.get(code).city


def probe(origin="Atina", destination="Prag", max_stops=1):
    return build({})[0].search(origin, destination, [DAY], max_stops=max_stops,
                               flight_search_budget=0)["candidates"]


# ---------------------------------------------------------------- reference copy of the old plan runner

def old_run_categories(self, categories, capped):
    """run_categories before O-9 (commit bf4efa4), verbatim."""
    width = max(1, int(self.concurrency))
    for label, share, queue in categories:
        if label == "via_side":
            limit = VIA_SIDE_MAX_SEARCHES
        else:
            limit = int(share * self.budget) if (capped and share is not None) else None
        spent = 0
        batch: List[Tuple[Any, Any, str]] = []
        batch_keys: Set[Tuple[str, str, str]] = set()

        def flush() -> None:
            if batch:
                items = list(batch)
                batch.clear()
                batch_keys.clear()
                self.run_batch(items)

        for frm, to, date in queue:
            key = (frm[0].upper(), to[0].upper(), date)
            if key in self.flight_cache or key in batch_keys:
                continue
            if self.should_prune(label, frm, to, date):
                self.pruned.add(key)
                continue
            if self.used >= self.budget:
                flush()
                raise _BudgetStop()
            if limit is not None and spent >= limit:
                break
            self.used += 1
            spent += 1
            batch.append((frm, to, date))
            batch_keys.add(key)
            if len(batch) >= width:
                flush()
        flush()


def old_run_plan(self, categories, next_day):
    """run_plan before O-9 (commit bf4efa4), verbatim except that it calls old_run_categories."""
    categories = [(label, share, self.order_queue(queue)) for label, share, queue in categories]
    main = [c for c in categories if c[0] not in LATE_CATEGORIES]
    late = [c for c in categories if c[0] in LATE_CATEGORIES]
    try:
        old_run_categories(self, main, capped=True)
        old_run_categories(self, main, capped=False)
        if next_day:
            old_run_categories(self, [("next_day", None, self.order_queue(self.next_day_queue()))], capped=False)
        old_run_categories(self, late, capped=False)
    except _QuotaStop:
        pass
    except _BudgetStop:
        self.exhausted = True
        self.warnings.append(BUDGET_WARNING)
        plan = list(main)
        if next_day:
            plan.append(("next_day", None, self.order_queue(self.next_day_queue())))
        plan.extend(late)
        note = self.unsearched_note(plan)
        if note:
            self.warnings.append(note)


def comparable(result):
    """A result without its timings (the trace's seconds differ from run to run)."""
    out = dict(result)
    out["trace"] = dict(out["trace"]["counters"])
    return json.dumps(out, sort_keys=True, ensure_ascii=False, default=str)


# ---------------------------------------------------------------- scenarios

def ground_scenario():
    """Prag -> Atina (search it with **GROUND): the first origin-side candidate has a ground connection from
    Prag, the others none. Every candidate has a flight to Athens, and so has the direct route."""
    side = [code for code in probe(**GROUND)["origin_side"] if code != "PRG"]
    assert len(side) >= 3, side
    linked, unlinked = side[0], side[1:]
    table = {("Prag", "Atina", DAY): [flight("Aegean", "09:00 – 11:00", 9000, "PRG ➔ ATH")]}
    for code in side:
        table[(code, "ATH", DAY)] = [flight("Ryanair", "15:00 – 18:00", 1000, f"{code} ➔ ATH")]
    segments = {("Prag", city(linked)): [seg("Praha hl.n.", city(linked), hm, 240, 500)
                                         for hm in ("06:00", "08:00", "19:00")]}
    return table, segments, linked, unlinked


def arrival_scenario():
    """Atina -> Prag, the mirror image: the first destination-side candidate has a ground connection to Prag,
    the others none. Every candidate has a flight from Athens, and so has the direct route."""
    side = [code for code in probe()["dest_side"] if code != "PRG"]
    assert len(side) >= 3, side
    linked, unlinked = side[0], side[1:]
    table = {("Atina", "Prag", DAY): [flight("Aegean", "09:00 – 11:00", 9000, "ATH ➔ PRG")]}
    for code in side:
        table[("ATH", code, DAY)] = [flight("Ryanair", "07:00 – 09:00", 1000, f"ATH ➔ {code}")]
    segments = {(city(linked), "Prag"): [seg(city(linked), "Praha hl.n.", hm, 240, 500)
                                         for hm in ("06:00", "12:00", "18:00")]}
    return table, segments, linked, unlinked


def hub_scenario():
    """Atina -> Prag through four hubs: the first has a cheap first leg, the second a very expensive one, the
    others none. Every hub has a second leg to Prag, and the direct flight gives a best score early."""
    hubs = probe()["hubs"]
    assert len(hubs) >= 3, hubs
    good, costly, empty = hubs[0], hubs[1], hubs[2:]
    table = {
        ("Atina", "Prag", DAY): [flight("Aegean", "09:00 – 11:00", 2000, "ATH ➔ PRG")],
        ("Atina", good, DAY): [flight("Wizz Air", "06:00 – 07:30", 300, f"ATH ➔ {good}")],
        ("Atina", costly, DAY): [flight("Wizz Air", "06:00 – 07:30", 60000, f"ATH ➔ {costly}")],
    }
    for hub in hubs:
        table[(hub, "Prag", DAY)] = [flight("Ryanair", "12:00 – 13:30", 400, f"{hub} ➔ PRG")]
    return table, good, costly, empty


# ---------------------------------------------------------------- helpers (source independent)

class ReachableTests(unittest.TestCase):
    def test_nothing_known_is_undecided(self):
        self.assertIsNone(reachable([]))
        self.assertIsNone(reachable([Link(known=False)]))

    def test_a_link_that_found_something_reaches(self):
        self.assertIs(reachable([Link(True, 3, 250.0)]), True)
        self.assertIs(reachable([Link(True, 1, None)]), True)       # a connection without a fare is one too
        self.assertIs(reachable([Link(True, 0), Link(True, 2, 90.0)]), True)
        self.assertIs(reachable([Link(known=False), Link(True, 1, 90.0)]), True)

    def test_every_link_asked_and_empty_does_not_reach(self):
        self.assertIs(reachable([Link(True, 0)]), False)
        self.assertIs(reachable([Link(True, 0), Link(True, 0)]), False)

    def test_an_unanswered_link_keeps_it_undecided(self):
        self.assertIsNone(reachable([Link(True, 0), Link(known=False)]))

    def test_it_takes_any_iterable_of_links(self):
        self.assertIs(reachable(Link(*item) for item in [(True, 0, None), (True, 1, 10.0)]), True)


class LowerBoundTests(unittest.TestCase):
    def test_nothing_known_is_zero(self):
        self.assertEqual(lower_bound(), 0.0)
        self.assertEqual(lower_bound(None, [], []), 0.0)

    def test_the_leg_price_alone(self):
        self.assertEqual(lower_bound(1200.0), 1200.0)
        self.assertEqual(lower_bound(0), 0.0)
        self.assertEqual(lower_bound(-5), 0.0)
        self.assertEqual(lower_bound(float("nan")), 0.0)

    def test_access_and_egress_add_their_cheapest_known_price(self):
        access = [Link(True, 2, 700.0), Link(True, 5, 400.0)]
        egress = [Link(True, 12, 350.0)]
        self.assertEqual(lower_bound(1000.0, access, egress), 1750.0)
        self.assertEqual(lower_bound(None, access), 400.0)
        self.assertEqual(lower_bound(None, (), egress), 350.0)

    def test_an_empty_answer_next_to_a_priced_one_changes_nothing(self):
        self.assertEqual(lower_bound(None, [Link(True, 0), Link(True, 1, 400.0)]), 400.0)

    def test_unknown_parts_add_nothing_so_the_bound_never_overstates(self):
        # A first leg still ahead in the queue could be cheaper than anything known
        self.assertEqual(lower_bound(None, [Link(True, 1, 400.0), Link(known=False)]), 0.0)
        # A connection without a real fare
        self.assertEqual(lower_bound(None, [Link(True, 1, None)]), 0.0)
        self.assertEqual(lower_bound(None, [Link(True, 1, None), Link(True, 1, 400.0)]), 0.0)
        # Nothing found at all: unreachable, which reachable() reports; the bound stays 0
        self.assertEqual(lower_bound(500.0, [Link(True, 0)]), 500.0)

    def test_the_helpers_know_no_price_source(self):
        """Source independent: helpers.py imports no provider and no Google module."""
        import travel_engine.route_engine.helpers as helpers
        with open(helpers.__file__, encoding="utf-8") as handle:
            source = handle.read()
        self.assertNotIn("providers", source)
        self.assertNotIn("google", source.lower())


# ---------------------------------------------------------------- the switch

class SwitchTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(DEFER_QUEUE_ENV, None)

    def test_default_is_off(self):
        self.assertEqual(DEFER_QUEUE_ENV, "TRAVELPLAN_DEFER_QUEUE")
        self.assertFalse(defer_queue_enabled())
        table, segments, _linked, _unlinked = ground_scenario()
        result, _calls, run, _ground = search(table, segments, defer_queue=None, **GROUND)
        self.assertFalse(run.defer)
        self.assertEqual(run.deferred, [])
        self.assertFalse([name for name in result["trace"]["counters"] if name.startswith("defer")])

    def test_environment_variable_turns_it_on(self):
        for value, expected in (("1", True), ("true", True), ("YES", True), ("0", False), ("", False),
                                ("off", False)):
            with self.subTest(value=value):
                os.environ[DEFER_QUEUE_ENV] = value
                self.assertEqual(defer_queue_enabled(), expected)
                table, segments, _linked, _unlinked = ground_scenario()
                result, _calls, run, _ground = search(table, segments, defer_queue=None, **GROUND)
                self.assertEqual(run.defer, expected)
                self.assertEqual("deferred_searches" in result["trace"]["counters"], expected)

    def test_constructor_argument_wins_over_the_environment(self):
        table, segments, _linked, _unlinked = ground_scenario()
        os.environ[DEFER_QUEUE_ENV] = "1"
        self.assertFalse(search(table, segments, defer_queue=False, **GROUND)[2].defer)
        os.environ[DEFER_QUEUE_ENV] = "0"
        self.assertTrue(search(table, segments, defer_queue=True, **GROUND)[2].defer)


# ---------------------------------------------------------------- off: exactly the old plan

class OffIsTheOldPlanTests(unittest.TestCase):
    """The switch off: the same flight searches in the same order, and the same result, as the old runner."""

    def cases(self):
        ground_table, ground_segments, _linked, _unlinked = ground_scenario()
        arrival_table, arrival_segments, _linked, _unlinked = arrival_scenario()
        hub_table, _good, _costly, _empty = hub_scenario()
        yield "ground", dict(table=ground_table, segments=ground_segments, **GROUND)
        yield "ground, arrival side", dict(table=arrival_table, segments=arrival_segments)
        yield "hubs", dict(table=hub_table)
        yield "hubs two stops", dict(table=hub_table, max_stops=2)
        yield "two dates", dict(table=hub_table, dates=(DAY, NEXT))
        yield "fixed stop", dict(table=hub_table, origin="Prag", destination="İstanbul", via_fixed=["Selanik"])

    def setUp(self):
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(DEFER_QUEUE_ENV, None)

    def test_same_searches_same_order_same_result(self):
        for name, case in self.cases():
            for budget in (3, 7, 12, BIG):
                for parallel in (1, 2):
                    with self.subTest(case=name, budget=budget, parallel=parallel):
                        new_result, new_calls, _run, new_ground = search(
                            budget=budget, max_parallel_searches=parallel, defer_queue=None, **case)
                        with mock.patch.object(_PlanningMixin, "run_plan", old_run_plan):
                            engine, flights, ground = build(case["table"], case.get("segments"),
                                                            max_parallel_searches=parallel)
                            old_result = engine.search(
                                case.get("origin", "Atina"), case.get("destination", "Prag"),
                                list(case.get("dates", (DAY,))), max_stops=case.get("max_stops", 1),
                                via_fixed=case.get("via_fixed"), flight_search_budget=budget)
                        if parallel == 1:
                            self.assertEqual(new_calls, flights.calls)
                            self.assertEqual(new_ground, ground.calls)
                        else:  # searches of one batch run in threads: the calls arrive in any order
                            self.assertEqual(sorted(new_calls), sorted(flights.calls))
                        self.assertEqual(comparable(new_result), comparable(old_result))

    def test_explicit_false_is_the_same_as_the_default(self):
        table, _good, _costly, _empty = hub_scenario()
        default = search(table, budget=9, defer_queue=None)
        explicit = search(table, budget=9, defer_queue=False)
        self.assertEqual(default[1], explicit[1])
        self.assertEqual(comparable(default[0]), comparable(explicit[0]))


# ---------------------------------------------------------------- (a) no ground connection to a candidate

class NoGroundConnectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.table, cls.segments, cls.linked, cls.unlinked = ground_scenario()
        cls.off_result, cls.off_calls, _run, cls.off_ground = search(cls.table, cls.segments, **GROUND)
        cls.on_result, cls.on_calls, cls.on_run, cls.on_ground = search(cls.table, cls.segments,
                                                                         defer_queue=True, **GROUND)

    def test_flights_from_candidates_without_ground_are_deferred(self):
        deferred = deferred_calls(self.on_run)
        for code in self.unlinked:
            self.assertIn((code, "ATH", DAY), deferred)
        self.assertNotIn((self.linked, "ATH", DAY), deferred)
        self.assertNotIn(("Prag", "Atina", DAY), deferred)      # the direct category is never deferred
        counters = self.on_result["trace"]["counters"]
        self.assertEqual(counters["deferred_searches"], len(deferred))
        # The hubs of this scenario have no first leg at all: their second legs are deferred for that reason
        second_legs = [call for call in deferred if call[0] in self.on_run.hubs]
        self.assertTrue(second_legs)
        self.assertEqual(counters["deferred_first_leg"], len(second_legs))
        self.assertEqual(counters["deferred_no_ground"], len(deferred) - len(second_legs))
        self.assertEqual(counters["deferred_bound"], 0)

    def test_every_search_from_an_unreachable_candidate_is_deferred(self):
        """Side, extra and far candidates alike: whatever leaves an airport the origin cannot reach."""
        reachable_codes = {"PRG", "Prag", self.linked} | set(self.on_run.hubs)
        from_candidates = [call for call in self.off_calls if call[0] not in reachable_codes and call[2] == DAY]
        self.assertGreater(len(from_candidates), len(self.unlinked), "the scenario should search extra airports")
        self.assertEqual(set(from_candidates), {call for call in deferred_calls(self.on_run)
                                                if call[0] not in self.on_run.hubs})

    def test_small_budget_is_not_spent_on_them(self):
        # Exactly the budget of the searches that come before the deferred pass
        budget = min(self.on_calls.index(call) for call in deferred_calls(self.on_run))
        _result, off_calls, _run, _ground = search(self.table, self.segments, budget=budget, **GROUND)
        self.assertTrue(set(off_calls) & set(deferred_calls(self.on_run)), "today it is spent on them")
        result, on_calls, run, _ground = search(self.table, self.segments, budget=budget, defer_queue=True,
                                                **GROUND)
        self.assertEqual(on_calls, self.on_calls[:budget])      # the budget went to the other searches
        self.assertFalse(set(on_calls) & set(deferred_calls(run)))
        self.assertFalse(any(call[0] in self.unlinked for call in on_calls))
        self.assertIn((self.linked, "ATH", DAY), on_calls)
        counters = result["trace"]["counters"]
        self.assertEqual(counters["deferred_searched_later"], 0)
        self.assertEqual(counters["deferred_pruned"], 0)
        self.assertEqual(counters["deferred_unsearched"], counters["deferred_searches"])
        self.assertTrue(result["budget_exhausted"])
        # What the budget left out is still reported, deferred searches included
        self.assertTrue(any(w.startswith(BUDGET_NOTE_PREFIX) for w in result["warnings"]))

    def test_large_budget_searches_them_last(self):
        deferred = deferred_calls(self.on_run)
        self.assertFalse(self.on_result["budget_exhausted"])
        same_day = [call for call in self.on_calls if call[2] == DAY]
        self.assertEqual(same_day[-len(deferred):], deferred)   # after every other same-day search
        counters = self.on_result["trace"]["counters"]
        self.assertEqual(counters["deferred_searched_later"], len(deferred))
        self.assertEqual(counters["deferred_pruned"], 0)
        self.assertEqual(counters["deferred_unsearched"], 0)

    def test_large_budget_without_calendar_pruning_makes_the_same_searches_and_options(self):
        """No calendar is known here, so nothing is pruned: see DeferredPruneTests for the exception."""
        self.assertEqual(len(self.on_calls), len(set(self.on_calls)))
        self.assertEqual(set(self.on_calls), set(self.off_calls))
        self.assertNotEqual(self.on_calls, self.off_calls)      # only the order differs
        self.assertEqual(summary(self.on_result), summary(self.off_result))
        self.assertEqual(self.on_result["warnings"], self.off_result["warnings"])

    def test_a_deferred_search_that_lands_at_a_connection_airport_starts_its_next_day_search(self):
        """Two stops: candidate -> hub is searched in the last pass and lands at the hub. The undeferred plan
        would have searched hub -> destination of the next day after it; the last pass does so too."""
        candidates = probe(max_stops=2, **GROUND)
        cand = next(code for code in candidates["origin_side"] if code != "PRG")
        hub = candidates["hubs"][0]
        table = {(cand, hub, DAY): [flight("Ryanair", "20:00 – 21:30", 500, f"{cand} ➔ {hub}")]}
        _result, off_calls, _run, _ground = search(table, max_stops=2, **GROUND)
        _result, on_calls, run, _ground = search(table, max_stops=2, defer_queue=True, **GROUND)
        self.assertIn((cand, hub, DAY), deferred_calls(run))
        self.assertIn((hub, "Atina", NEXT), off_calls)
        self.assertIn((hub, "Atina", NEXT), on_calls)
        self.assertEqual(len(on_calls), len(set(on_calls)))
        self.assertEqual(set(on_calls), set(off_calls))

    def test_the_ground_answer_is_known_before_the_flight_search(self):
        """The ground lookup of a candidate is made before any flight search from it could run."""
        engine, flights, ground = build(self.table, self.segments, defer_queue=True)
        seen = {}
        real = flights.search_flights

        def recording(origin="", destination="", departure_date="", **kwargs):
            seen[(origin, destination)] = [call for call in ground.calls if call[1] == city(self.linked)]
            return real(origin=origin, destination=destination, departure_date=departure_date, **kwargs)

        flights.search_flights = recording
        engine.search("Prag", "Atina", [DAY], max_stops=1, flight_search_budget=BIG)
        self.assertTrue(seen[(self.linked, "ATH")], "no ground lookup before the flight search")


# ---------------------------------------------------------------- (d) no ground query of its own

class GroundCallTests(unittest.TestCase):
    """A deferral asks only the ground queries the chain search asks anyway (its first step, from the origin),
    earlier. The provider gets the same calls, and the Google Maps budget of the search loads the same pages."""

    @classmethod
    def setUpClass(cls):
        cls.table, cls.segments, cls.linked, cls.unlinked = ground_scenario()

    def both(self, table=None, segments=None, **case):
        table = self.table if table is None else table
        segments = self.segments if segments is None else segments
        return search(table, segments, **case), search(table, segments, defer_queue=True, **case)

    def test_the_provider_gets_the_same_ground_calls(self):
        for case in (dict(GROUND), dict(GROUND, max_stops=2), dict(GROUND, dates=(DAY, NEXT, THIRD))):
            with self.subTest(**case):
                (_res, _calls, _run, off_ground), (result, _calls, run, on_ground) = self.both(**case)
                self.assertTrue(run.deferred)
                self.assertEqual(len(on_ground), len(set(on_ground)))       # nothing is asked twice
                self.assertEqual(sorted(on_ground, key=str), sorted(off_ground, key=str))
                counters = result["trace"]["counters"]
                self.assertGreater(counters["defer_ground_lookups"], 0)
                self.assertEqual(counters["defer_ground_unused"], 0)
                self.assertEqual(run._link_cache, {})                       # every early answer was taken over

    def test_an_early_answer_waits_outside_the_ranking_pool_until_the_chain_search_asks(self):
        """ground_cache feeds the ranking pools, which must not depend on the switch: an answer asked early
        waits in _link_cache and moves over when the chain search asks for the same key."""
        seen = []
        real = _PlanningMixin.run_deferred

        def spying(run, main, next_day):
            seen.append((set(run._link_cache), set(run.ground_cache)))
            return real(run, main, next_day)

        with mock.patch.object(_PlanningMixin, "run_deferred", spying):
            _result, _calls, run, _ground = search(self.table, self.segments, defer_queue=True, **GROUND)
        waiting, pooled = seen[0]
        self.assertTrue(waiting)
        self.assertFalse(waiting & pooled)
        self.assertEqual(run._link_cache, {})
        self.assertLessEqual(waiting, set(run.ground_cache))

    def test_no_search_is_decided_on_its_arrival_end(self):
        """Atina -> Prag with destination-side candidates that have no ground on to Prag: which ground queries
        a chain makes there depends on when its flight lands, so nothing is asked ahead and nothing deferred."""
        table, segments, linked, unlinked = arrival_scenario()
        (_res, off_calls, _run, off_ground), (result, on_calls, run, on_ground) = self.both(table, segments)
        deferred = deferred_calls(run)
        for code in [linked] + unlinked:
            self.assertNotIn(("ATH", code, DAY), deferred)
        self.assertFalse([call for call in deferred if call[0] in ("ATH", "Atina")])
        self.assertEqual(sorted(on_ground, key=str), sorted(off_ground, key=str))
        self.assertEqual(result["trace"]["counters"]["defer_ground_unused"], 0)
        self.assertEqual(set(on_calls), set(off_calls))

    def test_the_maps_budget_of_the_search_loads_the_same_pages(self):
        """Every lookup costs a Maps page here: the deferred queue must not take pages from the chain search."""
        for case in (dict(GROUND), dict(GROUND, dates=(DAY, NEXT))):
            with self.subTest(**case):
                off = search(self.table, ground=MapsGround(self.segments), **case)
                on = search(self.table, ground=MapsGround(self.segments), defer_queue=True, **case)
                self.assertTrue(on[2].deferred)
                self.assertGreater(off[0]["trace"]["counters"]["maps_page_loads"], 0)
                self.assertEqual(on[0]["trace"]["counters"]["maps_page_loads"],
                                 off[0]["trace"]["counters"]["maps_page_loads"])
                self.assertEqual(on[2].maps_budget.denied, 0)
                self.assertEqual(summary(on[0]), summary(off[0]))

    def test_a_flight_that_lands_at_an_origin_candidate_keeps_its_searches_in_place(self):
        """Prag -> Viyana: BTS and KTW are candidates of both ends. Without ground from Prag a search out of
        them waits, unless a flight landed there: whether a chain may fly on from it is the chain search's
        business (a minimum stay allows it), so the search is not put off."""
        table = {("PRG", "BTS", DAY): [flight("Ryanair", "06:00 – 07:00", 300, "PRG ➔ BTS")],
                 ("BTS", "VIE", DAY): [flight("Ryanair", "12:00 – 13:00", 400, "BTS ➔ VIE")]}
        case = dict(origin="Prag", destination="Viyana")
        _result, off_calls, _run, _ground = search(table, **case)
        _result, on_calls, run, _ground = search(table, defer_queue=True, **case)
        self.assertLess(off_calls.index(("PRG", "KTW", DAY)), off_calls.index(("KTW", "VIE", DAY)))
        deferred = deferred_calls(run)
        self.assertNotIn(("BTS", "VIE", DAY), deferred)     # PRG -> BTS landed
        self.assertIn(("KTW", "VIE", DAY), deferred)        # PRG -> KTW was searched and found nothing
        self.assertIn(("BER", "VIE", DAY), deferred)        # no flight is planned into BER at all
        self.assertEqual(set(on_calls), set(off_calls))
        # BTS is entered through its city, and that transfer can end after midnight: the landing of the 28th
        # counts for the 28th and the 29th (as at a hub) and for one day more
        feeds = {day: reachable(run.flight_links("BTS", day)[0]) for day in (DAY, NEXT, THIRD, FOURTH)}
        self.assertEqual(feeds, {DAY: True, NEXT: True, THIRD: True, FOURTH: False})


# ---------------------------------------------------------------- (d) the days a flight or a ground leg feeds

class WindowTests(unittest.TestCase):
    """Which searches a flight or a ground leg feeds is decided by its real arrival time, with the chain
    search's own rule (lookup_days: the local day it arrives and the next one), not by the day it was
    searched on."""

    def test_an_overnight_first_leg_feeds_the_second_leg_two_search_days_later(self):
        """Prag -> ATH is searched on the 28th, leaves at 23:00 and lands on the 29th at 02:00: the chain search
        takes ATH -> HER of the 30th after it (the day after it landed)."""
        table = {
            ("Prag", "CHQ", DAY): [flight("Aegean", "09:00 – 12:00", 9000, "PRG ➔ CHQ")],
            ("Prag", "ATH", DAY): [flight("Wizz", "23:00 – 02:00", 300, "PRG ➔ ATH")],
            ("ATH", "HER", THIRD): [flight("Ryanair", "12:00 – 13:00", 400, "ATH ➔ HER")],
        }
        case = dict(origin="Prag", destination="Girit", dates=(DAY, NEXT, THIRD))
        key = ("ATH", "HER", THIRD)

        def through_athens(result):
            return [o for o in result["options"] if o["kind"] == "multi_flight" and o["stops"] == ["ATH"]]

        off_result, off_calls, _run, _ground = search(table, **case)
        on_result, on_calls, run, _ground = search(table, defer_queue=True, **case)
        self.assertTrue(through_athens(off_result))
        self.assertNotIn(key, deferred_calls(run))
        self.assertTrue(through_athens(on_result))
        self.assertEqual(set(on_calls), set(off_calls))
        # The budget that reaches the second leg today reaches it with the deferred queue too
        budget = off_calls.index(key) + 1
        self.assertTrue(through_athens(search(table, budget=budget, **case)[0]))
        tight_result, tight_calls, tight_run, _ground = search(table, budget=budget, defer_queue=True, **case)
        self.assertIn(key, tight_calls)
        self.assertTrue(through_athens(tight_result))
        # Every first leg has run by now: the days the landing feeds are the two the chain search looks up
        feeds = {day: reachable(run.flight_links("ATH", day)[0]) for day in (DAY, NEXT, THIRD, FOURTH)}
        self.assertEqual(feeds, {DAY: False, NEXT: True, THIRD: True, FOURTH: False})
        self.assertEqual(run.defer_reason(("ATH", "ATH"), ("HER", "HER"), DAY), "first_leg")
        self.assertIsNone(run.defer_reason(("ATH", "ATH"), ("HER", "HER"), THIRD))

    def test_the_bound_takes_the_cheapest_flight_that_feeds_the_search(self):
        """Two first legs feed ATH -> HER of the 30th: a 60000 one of the 30th itself and a 300 one that left
        on the 28th and landed on the 29th. The lower bound is built on the cheap one."""
        table = {
            ("Prag", "CHQ", DAY): [flight("Aegean", "09:00 – 12:00", 2000, "PRG ➔ CHQ")],
            ("Prag", "ATH", DAY): [flight("Wizz", "23:00 – 02:00", 300, "PRG ➔ ATH")],
            ("Prag", "ATH", THIRD): [flight("Wizz", "06:00 – 08:00", 60000, "PRG ➔ ATH")],
            ("ATH", "HER", THIRD): [flight("Ryanair", "12:00 – 13:00", 400, "ATH ➔ HER")],
        }
        case = dict(origin="Prag", destination="Girit", dates=(DAY, NEXT, THIRD))
        off_result, off_calls, _run, _ground = search(table, **case)
        on_result, on_calls, run, _ground = search(table, defer_queue=True, **case)
        best = off_result["options"][0]["score"]
        self.assertGreater(60000, DEFER_BOUND_MARGIN * best)
        self.assertNotIn(("ATH", "HER", THIRD), deferred_calls(run))
        links, _waiting = run.flight_links("ATH", THIRD)
        self.assertEqual((links[0].count, links[0].price), (2, 300.0))
        self.assertIsNone(run.defer_reason(("ATH", "ATH"), ("HER", "HER"), THIRD))
        # The day after, only the expensive landing of the 30th feeds: there the bound does defer
        links, _waiting = run.flight_links("ATH", FOURTH)
        self.assertEqual((links[0].count, links[0].price), (1, 60000.0))
        self.assertEqual(run.defer_reason(("ATH", "ATH"), ("HER", "HER"), FOURTH), "bound")
        self.assertEqual(summary(on_result), summary(off_result))
        self.assertEqual(set(on_calls), set(off_calls))

    def ground_case(self, departure, minutes):
        """Prag -> Atina on three dates; the only ground leg to the candidate runs on the first date."""
        cand = next(code for code in probe(**GROUND)["origin_side"] if code != "PRG")
        table = {("Prag", "Atina", DAY): [flight("Aegean", "09:00 – 11:00", 9000, "PRG ➔ ATH")]}
        for day in (DAY, NEXT, THIRD):
            table[(cand, "ATH", day)] = [flight("Ryanair", "15:00 – 18:00", 1000, f"{cand} ➔ ATH")]
        segments = {("Prag", city(cand), DAY): [seg("Praha hl.n.", city(cand), departure, minutes, 500)]}
        case = dict(GROUND, dates=(DAY, NEXT, THIRD))

        def run(**kwargs):
            return search(table, ground=DatedGround(segments), **case, **kwargs)

        return cand, run

    def flight_days(self, result, cand):
        """Days of the candidate's flights that the options use after the ground leg."""
        return sorted({leg["depart_at"][:10] for option in result["options"] for leg in option["legs"]
                       if leg["type"] == "flight" and leg["from"] == cand})

    def test_an_overnight_ground_leg_feeds_the_flights_of_the_next_two_days(self):
        """The train leaves on the 28th at 22:00 and arrives on the 29th at 06:00: the flights of the 29th and
        of the 30th are reached, those of the 28th are not."""
        cand, search_it = self.ground_case("22:00", 480)
        off_result, off_calls, _run, off_ground = search_it()
        on_result, on_calls, run, on_ground = search_it(defer_queue=True)
        self.assertEqual(self.flight_days(off_result, cand), [NEXT, THIRD])
        from_cand = [call for call in deferred_calls(run) if call[0] == cand]
        self.assertEqual(from_cand, [(cand, "ATH", DAY)])
        idx = run._origin_cands[cand]
        self.assertEqual([run.origin_link(idx, day).count for day in (DAY, NEXT, THIRD, FOURTH)], [0, 1, 1, 0])
        self.assertEqual(summary(on_result), summary(off_result))
        self.assertEqual(set(on_calls), set(off_calls))
        self.assertEqual(sorted(on_ground, key=str), sorted(off_ground, key=str))
        self.assertEqual(run._link_cache, {})

    def test_a_daytime_ground_leg_does_not_feed_the_flights_two_days_later(self):
        """The train leaves on the 28th at 08:00 and arrives at 12:00: the flights of the 28th and of the 29th
        are reached, those of the 30th are not (no train runs on the 29th or the 30th)."""
        cand, search_it = self.ground_case("08:00", 240)
        off_result, off_calls, _run, _ground = search_it()
        on_result, on_calls, run, _ground = search_it(defer_queue=True)
        self.assertEqual(self.flight_days(off_result, cand), [DAY, NEXT])
        from_cand = [call for call in deferred_calls(run) if call[0] == cand]
        self.assertEqual(from_cand, [(cand, "ATH", THIRD)])
        self.assertEqual(summary(on_result), summary(off_result))
        self.assertEqual(set(on_calls), set(off_calls))


# ---------------------------------------------------------------- (c) the exception: calendar pruning

class DeferredPruneTests(unittest.TestCase):
    """A deferred search runs after every other search. The calendar rule (should_prune) meets it again there,
    with the best score of that moment: when the score dropped in between, a search that the undeferred plan
    made in its own turn is pruned. It stays pruned (searching it anyway would spend pages on a search that
    cannot give the best or the cheapest option), and is counted in deferred_pruned."""

    @classmethod
    def setUpClass(cls):
        candidates = probe(**GROUND)
        cand = next(code for code in candidates["origin_side"] if code != "PRG")
        hub = candidates["hubs"][0]
        cls.key = (cand, "ATH", DAY)
        # No ground at all: the candidate's search is deferred. Its calendar minimum (8000) is within the
        # margin of the only option known at its turn (the direct flight, 9000); the cheap connection found
        # later drops the best score to about 700.
        cls.table = {
            ("Prag", "Atina", DAY): [flight("Aegean", "09:00 – 11:00", 9000, "PRG ➔ ATH")],
            cls.key: [flight("Ryanair", "15:00 – 18:00", 8000, f"{cand} ➔ ATH")],
            ("Prag", hub, DAY): [flight("Wizz Air", "06:00 – 07:30", 300, f"PRG ➔ {hub}")],
            (hub, "Atina", DAY): [flight("Ryanair", "12:00 – 13:30", 400, f"{hub} ➔ ATH")],
        }
        calendar = {(cand, "ATH"): {DAY: 8000.0}}
        cls.off_result, cls.off_calls, cls.off_run, _ground = search(
            cls.table, flights=CalendarFlights(cls.table, calendar), **GROUND)
        cls.on_result, cls.on_calls, cls.on_run, _ground = search(
            cls.table, flights=CalendarFlights(cls.table, calendar), defer_queue=True, **GROUND)

    def test_the_undeferred_plan_searches_it_in_its_turn(self):
        self.assertIn(self.key, self.off_calls)
        self.assertNotIn(self.key, self.off_run.pruned)
        best = min(option["score"] for option in self.off_result["options"])
        self.assertGreater(8000.0, CALENDAR_PRUNE_MARGIN * best)    # asked at the end, it would be pruned

    def test_the_deferred_search_is_pruned_in_the_last_pass(self):
        self.assertIn(self.key, deferred_calls(self.on_run))
        self.assertNotIn(self.key, self.on_calls)
        self.assertIn(self.key, self.on_run.pruned)
        self.assertFalse(self.on_result["budget_exhausted"])        # not for want of budget
        self.assertEqual(set(self.off_calls) - set(self.on_calls), {self.key})
        self.assertFalse(set(self.on_calls) - set(self.off_calls))

    def test_it_is_counted(self):
        counters = self.on_result["trace"]["counters"]
        self.assertEqual(counters["deferred_pruned"], 1)
        self.assertEqual(counters["deferred_unsearched"], 0)
        self.assertEqual(counters["deferred_searches"],
                         counters["deferred_searched_later"] + counters["deferred_pruned"])
        self.assertNotIn("deferred_pruned", self.off_result["trace"]["counters"])

    def test_the_options_are_the_same(self):
        self.assertEqual(summary(self.on_result), summary(self.off_result))
        self.assertFalse(any(w.startswith(BUDGET_NOTE_PREFIX) for w in self.on_result["warnings"]))


# ---------------------------------------------------------------- (b) the second leg of a connection

class SecondLegTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.table, cls.good, cls.costly, cls.empty = hub_scenario()
        cls.off_result, cls.off_calls, _run, _ground = search(cls.table)
        cls.on_result, cls.on_calls, cls.on_run, _ground = search(cls.table, defer_queue=True)
        cls.second_legs = [(hub, "Prag", DAY) for hub in [cls.costly] + cls.empty]

    def test_second_leg_of_an_empty_first_leg_is_deferred(self):
        deferred = deferred_calls(self.on_run)
        for hub in self.empty:
            self.assertIn((hub, "Prag", DAY), deferred)
        self.assertEqual(self.on_result["trace"]["counters"]["deferred_first_leg"], len(self.empty))

    def test_second_leg_of_a_too_expensive_first_leg_is_deferred(self):
        best = self.off_result["options"][0]["score"]
        self.assertGreater(60000, DEFER_BOUND_MARGIN * best)
        deferred = deferred_calls(self.on_run)
        self.assertIn((self.costly, "Prag", DAY), deferred)
        # Its next-day second leg is bounded by the same first leg
        from_costly = [call for call in deferred if call[0] == self.costly]
        self.assertEqual(self.on_result["trace"]["counters"]["deferred_bound"], len(from_costly))

    def test_second_leg_of_a_cheap_first_leg_is_searched_in_place(self):
        self.assertNotIn((self.good, "Prag", DAY), deferred_calls(self.on_run))
        first, second = self.on_calls.index(("Atina", self.good, DAY)), self.on_calls.index((self.good, "Prag", DAY))
        self.assertEqual(second, first + 1)
        self.assertTrue([o for o in self.on_result["options"]
                         if o["kind"] == "multi_flight" and o["stops"] == [self.good]])

    def test_first_legs_are_never_deferred(self):
        deferred = deferred_calls(self.on_run)
        for hub in [self.good, self.costly] + self.empty:
            self.assertNotIn(("Atina", hub, DAY), deferred)

    def test_budget_for_everything_else_leaves_them_unsearched(self):
        deferred = set(deferred_calls(self.on_run))
        budget = len(self.off_calls) - len(deferred)
        result, calls, _run, _ground = search(self.table, budget=budget, defer_queue=True)
        self.assertEqual(set(calls), set(self.off_calls) - deferred)
        self.assertTrue(result["budget_exhausted"])
        self.assertEqual(result["trace"]["counters"]["deferred_searched_later"], 0)
        # Today the same budget is spent on the second legs and leaves later searches out
        _result, off_calls, _run, _ground = search(self.table, budget=budget)
        self.assertTrue(set(off_calls) & set(self.second_legs))

    def test_large_budget_without_calendar_pruning_makes_the_same_searches_and_options(self):
        self.assertFalse(self.on_result["budget_exhausted"])
        self.assertEqual(len(self.on_calls), len(set(self.on_calls)))
        self.assertEqual(set(self.on_calls), set(self.off_calls))
        self.assertNotEqual(self.on_calls, self.off_calls)
        self.assertEqual(summary(self.on_result), summary(self.off_result))
        counters = self.on_result["trace"]["counters"]
        self.assertEqual(counters["deferred_searched_later"], counters["deferred_searches"])
        self.assertEqual(counters["deferred_unsearched"], 0)

    def test_parallel_batches_decide_on_the_first_leg_too(self):
        """A second leg never rides in the same batch as its first leg: the batch runs first."""
        result, calls, run, _ground = search(self.table, defer_queue=True, max_parallel_searches=3)
        deferred = deferred_calls(run)
        for hub in [self.costly] + self.empty:
            self.assertIn((hub, "Prag", DAY), deferred)
        self.assertNotIn((self.good, "Prag", DAY), deferred)
        self.assertEqual(sorted(calls), sorted(self.off_calls))
        self.assertEqual(summary(result), summary(self.off_result))

    def test_next_day_second_legs_follow_the_same_set_rule_without_calendar_pruning(self):
        """Two stops and two dates: more second legs (hub -> candidate, next day); still the same set
        (no calendar is known here; a deferred search can be pruned later, see DeferredPruneTests)."""
        for case in (dict(max_stops=2), dict(dates=(DAY, NEXT)), dict(max_stops=2, dates=(DAY, NEXT))):
            with self.subTest(**case):
                off_result, off_calls, _run, _ground = search(self.table, **case)
                on_result, on_calls, run, _ground = search(self.table, defer_queue=True, **case)
                self.assertTrue(run.deferred)
                self.assertEqual(len(on_calls), len(set(on_calls)))
                self.assertEqual(set(on_calls), set(off_calls))
                self.assertEqual(summary(on_result), summary(off_result))

    def test_landings_of_the_late_categories_add_no_next_day_search(self):
        """Today the next-day queue is built before the late categories run, so a flight they find at a
        connection airport starts no next-day search. The deferred queue builds it a second time after
        everything else: it must still count the main categories only, or it would search more than today."""
        candidates = probe(max_stops=2)
        side = next(code for code in candidates["dest_side"] if code != "PRG")
        table = dict(self.table)
        late = [call for call in search(table, max_stops=2)[1] if call[1] == side and call[0] not in
                ["ATH"] + candidates["hubs"]]
        self.assertTrue(late, "the scenario should search an extra origin airport -> the side candidate")
        table[late[0]] = [flight("Ryanair", "07:00 – 09:00", 800, f"{late[0][0]} ➔ {side}")]
        _result, off_calls, _run, _ground = search(table, max_stops=2)
        _result, on_calls, run, _ground = search(table, max_stops=2, defer_queue=True)
        self.assertIn(late[0], off_calls)
        self.assertNotIn((side, "Prag", NEXT), off_calls)
        self.assertTrue(any(f.to == side for flights in run.flight_cache.values() for f in flights))
        self.assertEqual(len(on_calls), len(set(on_calls)))
        self.assertEqual(set(on_calls), set(off_calls))


# ---------------------------------------------------------------- scope

class ScopeTests(unittest.TestCase):
    def test_fixed_stop_mode_is_not_deferred(self):
        table, _good, _costly, _empty = hub_scenario()
        case = dict(origin="Prag", destination="İstanbul", via_fixed=["Selanik"])
        off_result, off_calls, _run, off_ground = search(table, **case)
        on_result, on_calls, run, on_ground = search(table, defer_queue=True, **case)
        self.assertTrue(run.via)
        self.assertEqual(on_calls, off_calls)
        self.assertEqual(on_ground, off_ground)
        self.assertEqual(run.deferred, [])
        self.assertEqual(on_result["trace"]["counters"]["deferred_searches"], 0)


if __name__ == "__main__":
    unittest.main()
