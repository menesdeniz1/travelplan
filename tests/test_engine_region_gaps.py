"""Region destination gaps of the route engine (Faz 1 leftovers 3 and 4).

3. The next-day queue is round-robin over the destination endpoints; run_plan must keep that order when
   known price bounds reorder the queue (known-bound ordering stays inside one (date, endpoint round) block).
4. The same-day hub -> destination searches of the hub_chains category cover every destination endpoint
   (Crete: HER and CHQ), first endpoints of every hub before any second endpoint.

Single-endpoint destinations keep exactly the searches and the order they had before.
No network: fake flight/ground providers and costs, real AirportDB and the real RouteEngine.
"""

import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest import mock

from test_route_engine import DAY, make_engine
from travel_engine.route_engine.helpers import _next_day
from travel_engine.route_engine.planning import _PlanningMixin

NEXT = "2026-10-29"
LATER = "2026-10-30"


def set_calendar(flights, prices):
    """Give the fake flight provider a calendar: {(origin request, destination request): {date: price}}."""
    flights.get_calendar_prices = lambda origin, destination, trip_type="oneway": dict(
        prices.get((origin, destination), {}))


def capture_run(table, origin, destination, dates, budget=60):
    """Run a real search and return (run, flights) of its _Run, captured when it plans."""
    runs = []
    real = _PlanningMixin.run_plan

    def recording(run, categories, next_day):
        runs.append(run)
        return real(run, categories, next_day)

    engine, flights, _, _ = make_engine(table)
    with mock.patch.object(_PlanningMixin, "run_plan", recording):
        engine.search(origin, destination, list(dates), max_stops=1, flight_search_budget=budget)
    assert runs
    return runs[0], flights


def record_categories(run):
    """Replace run_categories of this run with a recorder; returns the list of recorded categories."""
    recorded = []
    run.run_categories = lambda categories, capped: recorded.append((capped, list(categories)))
    return recorded


def queue_of(recorded, label):
    for _capped, categories in recorded:
        for name, _share, queue in categories:
            if name == label:
                return list(queue)
    return None


# ---------------------------------------------------------------- reference copies of the old code

def old_next_day_queue(run):
    """next_day_queue of the code before this change (round-robin over the endpoints inside one date)."""
    if run.via or run.max_stops < 1:
        return []
    dest = run.places[1]
    dest_reqs = [run.request(dest)] if dest.kind == "country" else run.endpoints(dest)
    dest_codes = set(dest.codes)
    connect = list(dict.fromkeys(list(run.hubs) + [ap.iata for ap, _, own in run.dest_side if not own]))
    out = []
    for date in run.dates:
        nxt = _next_day(date)
        if run.arrive_by is not None and run.arrive_by.date() < datetime.strptime(nxt, "%Y-%m-%d").date():
            continue
        landed = {f.to for (day, _frm), flights in run.flight_index.items() if day == date for f in flights}
        sources = [code for code in connect if code in landed and code not in dest_codes]
        sources += [ap.iata for ap, _km in run.origin_far]
        for dest_req in dest_reqs:
            out.extend(((code, code), dest_req, nxt) for code in sources)
    return out


def old_run_plan_next_day_order(run):
    """Search order of the next-day pass in the old run_plan: one known-bound sort over the whole queue."""
    return run.order_by_known_bound(old_next_day_queue(run))


def old_hub_pairs(run):
    """hub_chains pairs of the old plan_auto (hub -> destination only for the first endpoint)."""
    o_ends, d_ends = run.endpoints(run.places[0]), run.endpoints(run.places[1])
    pairs = []
    for hub in run.hubs:
        pairs.append((o_ends[0], (hub, hub)))
        pairs.append(((hub, hub), d_ends[0]))
    if run.max_stops >= 2:
        first_o = next((ap for ap, _, own in run.origin_side if not own), None)
        first_d = next((ap for ap, _, own in run.dest_side if not own), None)
        for hub in run.hubs:
            if first_o is not None:
                pairs.append(((first_o.iata, first_o.iata), (hub, hub)))
            if first_d is not None:
                pairs.append(((hub, hub), (first_d.iata, first_d.iata)))
    if run.max_stops >= 3:
        top = run.hubs[:3]
        pairs += [((h1, h1), (h2, h2)) for h1 in top for h2 in top if h1 != h2]
    return pairs


# ---------------------------------------------------------------- 3: next-day queue order in run_plan

class NextDayOrderInRunPlanTests(unittest.TestCase):

    def setup_sources(self, run, dates):
        run.hubs = ["ATH", "SOF", "BUD"]
        run.dates = list(dates)
        for date in dates:
            run.flight_index[(date, "TEST")] = [SimpleNamespace(to="ATH"), SimpleNamespace(to="SOF"),
                                                SimpleNamespace(to="BUD")]
        run.origin_far = [(SimpleNamespace(iata="VAR"), 400.0)]

    def test_region_keeps_first_end_of_every_airport_before_any_second_end(self):
        run, flights = capture_run({}, "Istanbul", "Girit", [DAY])
        self.setup_sources(run, [DAY])
        ends = run.endpoints(run.places[1])
        self.assertEqual([e[0] for e in ends], ["HER", "CHQ"])
        # ATH -> CHQ (second end) is known to be the cheapest: a global sort would move it first
        set_calendar(flights, {
            ("ATH", "HER"): {NEXT: 5000.0},
            ("SOF", "HER"): {NEXT: 3000.0},
            ("ATH", "CHQ"): {NEXT: 100.0},
            ("BUD", "CHQ"): {NEXT: 200.0},
        })
        recorded = record_categories(run)
        run.run_plan([], next_day=True)
        queue = queue_of(recorded, "next_day")
        self.assertIsNotNone(queue)
        firsts = [i for i, item in enumerate(queue) if item[1][0] == "HER"]
        seconds = [i for i, item in enumerate(queue) if item[1][0] == "CHQ"]
        self.assertEqual(len(firsts), 4)
        self.assertEqual(len(seconds), 4)
        self.assertLess(max(firsts), min(seconds),
                        f"second end searched before every first end: {[(i[0][0], i[1][0]) for i in queue]}")
        # Inside each endpoint block the known bounds still come cheapest first
        self.assertEqual([(i[0][0], i[1][0]) for i in queue],
                         [("SOF", "HER"), ("ATH", "HER"), ("BUD", "HER"), ("VAR", "HER"),
                          ("ATH", "CHQ"), ("SOF", "CHQ"), ("BUD", "CHQ"), ("VAR", "CHQ")])
        self.assertEqual(sorted(queue), sorted(old_next_day_queue(run)))

    def test_single_endpoint_search_order_is_unchanged(self):
        run, flights = capture_run({}, "Atina", "Prag", [DAY])
        self.setup_sources(run, [DAY, NEXT])
        # Bounds on both dates: the old global sort moves items across dates
        set_calendar(flights, {
            ("BUD", "Prag"): {NEXT: 4000.0, LATER: 900.0},
            ("SOF", "Prag"): {NEXT: 1500.0},
            ("VAR", "Prag"): {LATER: 300.0, NEXT: 2500.0},
            ("ATH", "Prag"): {LATER: 700.0},
        })
        expected = old_run_plan_next_day_order(run)
        self.assertNotEqual(expected, old_next_day_queue(run))  # the bounds do reorder the queue
        # The real searches of the next-day pass, in the order they ran
        run.flight_cache = {}
        run.used, run.budget = 0, 1000
        run.should_prune = lambda *args: False
        mark = len(flights.calls)
        run.run_plan([], next_day=True)
        self.assertEqual(flights.calls[mark:], [(f[0], t[0], d) for f, t, d in expected])


# ---------------------------------------------------------------- 4: same-day hub -> every region airport

class SameDayHubToRegionTests(unittest.TestCase):

    def test_hub_to_second_region_airport_is_searched_on_the_same_day(self):
        engine, flights, _, _ = make_engine({})
        result = engine.search("Istanbul", "Girit", [DAY], max_stops=1, flight_search_budget=200)
        self.assertIn("ATH", result["candidates"]["hubs"])
        day_calls = [c for c in flights.calls if c[2] == DAY]
        self.assertIn(("ATH", "HER", DAY), day_calls)
        self.assertIn(("ATH", "CHQ", DAY), day_calls)

    def test_first_end_of_every_hub_comes_before_any_second_end(self):
        run, flights = capture_run({}, "Istanbul", "Girit", [DAY, LATER])
        run.hubs = ["ATH", "SOF", "BUD"]
        # The second end is known to be the cheapest: still searched after every first end
        set_calendar(flights, {
            ("ATH", "CHQ"): {DAY: 100.0, LATER: 120.0},
            ("SOF", "CHQ"): {DAY: 110.0},
            ("ATH", "HER"): {DAY: 5000.0, LATER: 4000.0},
            ("BUD", "HER"): {LATER: 3000.0},
        })
        recorded = record_categories(run)
        run.plan_auto()
        queue = queue_of(recorded, "hub_chains")
        to_region = [(i, item) for i, item in enumerate(queue) if item[1][0] in ("HER", "CHQ")]
        firsts = [i for i, item in to_region if item[1][0] == "HER"]
        seconds = [i for i, item in to_region if item[1][0] == "CHQ"]
        self.assertEqual(sorted((item[0][0], item[2]) for _, item in to_region if item[1][0] == "CHQ"),
                         sorted((hub, date) for hub in run.hubs for date in (DAY, LATER)))
        self.assertEqual(len(firsts), 6)
        self.assertLess(max(firsts), min(seconds))
        # Known bounds still order the second ends among themselves
        known = {("ATH", DAY), ("ATH", LATER), ("SOF", DAY)}
        self.assertEqual([(item[0][0], item[2]) for _, item in to_region
                          if item[1][0] == "CHQ" and (item[0][0], item[2]) in known],
                         [("ATH", DAY), ("SOF", DAY), ("ATH", LATER)])

    def test_single_endpoint_hub_chains_queue_is_unchanged(self):
        run, flights = capture_run({}, "Atina", "Prag", [DAY, LATER])
        self.assertEqual(len(run.endpoints(run.places[1])), 1)
        # BUD -> Prag on LATER (first round) costs more than on DAY (second round): the old global sort of
        # run_plan moves items across the rounds of round_robin
        set_calendar(flights, {
            ("BUD", "Prag"): {DAY: 100.0, LATER: 4000.0},
            ("Atina", "SOF"): {DAY: 300.0},
            ("KRK", "Prag"): {LATER: 200.0},
            ("Atina", "OTP"): {LATER: 2500.0, DAY: 50.0},
        })
        recorded = record_categories(run)
        run.plan_auto()
        expected = run.order_by_known_bound(run.round_robin(old_hub_pairs(run)))
        self.assertNotEqual(expected, run.round_robin(old_hub_pairs(run)))  # the global sort does reorder it
        self.assertEqual(queue_of(recorded, "hub_chains"), expected)

    def test_single_endpoint_searches_are_unchanged(self):
        """Atina -> Prag: hub -> destination is searched by the single request, nothing more."""
        engine, flights, _, _ = make_engine({})
        result = engine.search("Atina", "Prag", [DAY], max_stops=1, flight_search_budget=200)
        hubs = result["candidates"]["hubs"]
        self.assertTrue(hubs)
        to_dest = [c for c in flights.calls if c[0] in hubs and c[2] == DAY and c[1] != "Atina"
                   and c[1] not in hubs]
        self.assertEqual(sorted(to_dest), sorted((hub, "Prag", DAY) for hub in hubs))


if __name__ == "__main__":
    unittest.main()
