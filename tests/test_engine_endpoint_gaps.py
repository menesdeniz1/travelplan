"""Multi-airport endpoint gaps of the route engine's same-day hub chains (Faz 1 leftover 4).

1. A multi-airport origin (a region such as Crete: HER, CHQ) searches every later origin endpoint -> hub on the
   same day, one block per endpoint at the end of the hub_chains queue, after the destination endpoint blocks.
2. A region's airports past VIA_CITY_ENDS (Crete's third airport, JSH) are searched in tail blocks after
   those: origin endpoints / hubs -> JSH (destination), JSH -> destination endpoints / hubs (origin).
3. Ends that share an airport (Yunanistan -> Girit, HER -> Girit) never search it to itself (no HER -> HER), so
   no budget goes to such a call; searches without a shared airport keep their exact calls.
Every first-endpoint search of the main queue comes before any of these blocks, also when known price bounds
reorder the queue. Single-airport (and two-airport destination) searches keep exactly the queues of the old
code (reference copy below). No network: fake flight/ground providers and costs, real AirportDB and engine.
"""

import unittest
from unittest import mock

from test_engine_region_gaps import capture_run, queue_of, record_categories, set_calendar
from test_route_engine import DAY, make_engine
from travel_engine.route_engine.constants import (
    BUDGET_SHARE_FAR_SIDE,
    BUDGET_SHARE_LCC_DEST,
    BUDGET_SHARE_LCC_ORIGIN,
    BUDGET_SHARE_SIDE_PAIRS,
    LCC_HUBS,
)
from travel_engine.route_engine import planning
from travel_engine.route_engine.planning import _QueueBlocks

LATER = "2026-10-30"
HUBS = ["ATH", "SOF", "BUD"]


# ---------------------------------------------------------------- reference copy of the old plan_auto

def old_plan_auto_categories(run):
    """Categories of plan_auto before this change (hub -> later destination endpoints only), unordered."""
    origin, dest = run.places[0], run.places[1]
    o_ends, d_ends = run.endpoints(origin), run.endpoints(dest)
    direct = [(a, b) for a in o_ends for b in d_ends]
    categories = [("direct", None, run.round_robin(direct))]
    if run.max_stops >= 1:
        lcc_dest = run.side_pairs(lambda a, oa, b, ob: oa and not ob and b.iata in LCC_HUBS)
        lcc_origin = run.side_pairs(lambda a, oa, b, ob: ob and not oa and a.iata in LCC_HUBS)

        def rest(a, oa, b, ob):
            if oa and ob:
                return False
            if not oa and not ob:
                return run.max_stops >= 2
            if oa:
                return b.iata not in LCC_HUBS
            return a.iata not in LCC_HUBS

        side_rest = run.side_pairs(rest)
        hub_pairs = []
        for hub in run.hubs:
            hub_pairs.append((o_ends[0], (hub, hub)))
            hub_pairs.append(((hub, hub), d_ends[0]))
        if run.max_stops >= 2:
            first_o = next((ap for ap, _, own in run.origin_side if not own), None)
            first_d = next((ap for ap, _, own in run.dest_side if not own), None)
            for hub in run.hubs:
                if first_o is not None:
                    hub_pairs.append(((first_o.iata, first_o.iata), (hub, hub)))
                if first_d is not None:
                    hub_pairs.append(((hub, hub), (first_d.iata, first_d.iata)))
        if run.max_stops >= 3:
            top = run.hubs[:3]
            hub_pairs += [((h1, h1), (h2, h2)) for h1 in top for h2 in top if h1 != h2]
        hub_queue = run.round_robin(hub_pairs)
        if len(d_ends) > 1:
            hub_queue = _QueueBlocks([hub_queue] + [
                run.round_robin([((hub, hub), end) for hub in run.hubs]) for end in d_ends[1:]])
        extra_pairs = run.side_pairs(
            lambda a, oa, b, ob: not (oa and ob) and (oa or ob or run.max_stops >= 2),
            origin_items=run.origin_side + run.origin_extra,
            dest_items=run.dest_side + run.dest_extra)
        categories += [
            ("lcc_dest", BUDGET_SHARE_LCC_DEST, run.round_robin(lcc_dest)),
            ("lcc_origin", BUDGET_SHARE_LCC_ORIGIN, run.round_robin(lcc_origin)),
            ("side_pairs", BUDGET_SHARE_SIDE_PAIRS, run.round_robin(side_rest)),
            ("far_side", BUDGET_SHARE_FAR_SIDE, run.round_robin(run.far_pairs())),
            ("hub_chains", None, hub_queue),
            ("side_extra", None, run.round_robin(extra_pairs)),
        ]
    return categories


def planned(run):
    """Categories plan_auto hands to run_categories (after run_plan's known-bound ordering), first pass."""
    recorded = record_categories(run)
    run.plan_auto()
    # First call: the main categories (capped pass); last call: the LATE categories (side_extra)
    return [(label, share, list(queue)) for label, share, queue in recorded[0][1] + recorded[-1][1]]


def old_planned(run):
    """The same for the old plan_auto: run_plan orders each queue with order_queue (unchanged)."""
    return [(label, share, run.order_queue(queue)) for label, share, queue in old_plan_auto_categories(run)]


def codes(queue):
    return [(f[0], t[0], d) for f, t, d in queue]


# ---------------------------------------------------------------- invariants: unchanged queues

class UnchangedQueueTests(unittest.TestCase):

    BOUNDS = {
        ("BUD", "Prag"): {DAY: 100.0, LATER: 4000.0},
        ("Atina", "SOF"): {DAY: 300.0},
        ("KRK", "Prag"): {LATER: 200.0},
        ("Atina", "OTP"): {LATER: 2500.0, DAY: 50.0},
        ("Istanbul", "ATH"): {DAY: 900.0, LATER: 80.0},
        ("ATH", "TFS"): {DAY: 60.0},
    }

    def assert_same_as_old(self, origin, destination, max_stops):
        run, flights = capture_run({}, origin, destination, [DAY, LATER])
        run.max_stops = max_stops
        set_calendar(flights, self.BOUNDS)
        self.assertEqual(planned(run), old_planned(run))
        return run

    def test_single_airport_ends_keep_every_queue(self):
        for max_stops in (1, 2, 3):
            with self.subTest(max_stops=max_stops):
                run = self.assert_same_as_old("Atina", "Prag", max_stops)
                self.assertEqual(run.tail_ends(run.places[0]), [])
                self.assertEqual(run.tail_ends(run.places[1]), [])

    def test_metro_origin_single_airport_destination_keeps_every_queue(self):
        self.assert_same_as_old("Istanbul", "Viyana", 2)

    def test_country_ends_have_no_hubs_and_keep_every_queue(self):
        """A country place has no center, so pick_hubs gives no hub: no later endpoint -> hub search exists."""
        for origin, destination in (("Türkiye", "Prag"), ("Prag", "Türkiye")):
            with self.subTest(origin=origin, destination=destination):
                run = self.assert_same_as_old(origin, destination, 1)
                self.assertEqual(run.hubs, [])
                self.assertEqual(len(run.endpoints(run.places[0 if origin == "Türkiye" else 1])), 3)

    def test_two_airport_destination_keeps_every_queue(self):
        run = self.assert_same_as_old("Istanbul", "Tenerife", 1)
        self.assertEqual(len(run.endpoints(run.places[1])), 2)
        self.assertEqual(run.tail_ends(run.places[1]), [])

    def test_single_airport_searches_are_unchanged_end_to_end(self):
        engine, flights, _, _ = make_engine({})
        engine.search("Atina", "Prag", [DAY], max_stops=2, flight_search_budget=300)
        run, _ = capture_run({}, "Atina", "Prag", [DAY], budget=300)
        run.max_stops = 2
        expected = {(f[0], t[0], d) for _label, _share, queue in old_plan_auto_categories(run)
                    for f, t, d in queue}
        same_day = {c for c in flights.calls if c[2] == DAY}
        self.assertEqual(same_day, expected)


# ---------------------------------------------------------------- 1: later origin endpoints -> hub

class OriginEndpointTests(unittest.TestCase):

    def test_second_origin_end_to_hub_is_searched_on_the_same_day(self):
        engine, flights, _, _ = make_engine({})
        result = engine.search("Girit", "Istanbul", [DAY], max_stops=1, flight_search_budget=200)
        self.assertIn("ATH", result["candidates"]["hubs"])
        day_calls = [c for c in flights.calls if c[2] == DAY]
        self.assertIn(("HER", "ATH", DAY), day_calls)
        self.assertIn(("CHQ", "ATH", DAY), day_calls)

    def test_first_origin_end_of_every_hub_comes_before_any_second_end(self):
        run, flights = capture_run({}, "Girit", "Istanbul", [DAY, LATER])
        run.hubs = list(HUBS)
        first, second = [e[0] for e in run.endpoints(run.places[0])]
        # The second end is known to be the cheapest: still searched after every first end
        set_calendar(flights, {
            (second, "ATH"): {DAY: 100.0, LATER: 120.0},
            (second, "SOF"): {DAY: 110.0},
            (first, "ATH"): {DAY: 5000.0, LATER: 4000.0},
            (first, "BUD"): {LATER: 3000.0},
        })
        queue = queue_of(record_categories_and_plan(run), "hub_chains")
        to_hub = [(i, item) for i, item in enumerate(queue) if item[1][0] in HUBS and item[0][0] in (first, second)]
        firsts = [i for i, item in to_hub if item[0][0] == first]
        seconds = [i for i, item in to_hub if item[0][0] == second]
        self.assertEqual(sorted((item[1][0], item[2]) for _, item in to_hub if item[0][0] == second),
                         sorted((hub, date) for hub in HUBS for date in (DAY, LATER)))
        self.assertEqual(len(firsts), 6)
        self.assertLess(max(firsts), min(seconds))
        # Known bounds still order the second end's searches among themselves
        known = {("ATH", DAY), ("ATH", LATER), ("SOF", DAY)}
        self.assertEqual([(item[1][0], item[2]) for _, item in to_hub
                          if item[0][0] == second and (item[1][0], item[2]) in known],
                         [("ATH", DAY), ("SOF", DAY), ("ATH", LATER)])

    def test_origin_blocks_come_after_destination_blocks(self):
        run, _ = capture_run({}, "Girit", "Tenerife", [DAY])
        run.hubs = list(HUBS)
        o_ends, d_ends = run.endpoints(run.places[0]), run.endpoints(run.places[1])
        self.assertEqual(len(o_ends), 2)
        self.assertEqual(len(d_ends), 2)
        queue = codes(queue_of(record_categories_and_plan(run), "hub_chains"))
        hub_to_d2 = [i for i, c in enumerate(queue) if c[0] in HUBS and c[1] == d_ends[1][0]]
        o2_to_hub = [i for i, c in enumerate(queue) if c[0] == o_ends[1][0] and c[1] in HUBS]
        self.assertEqual(len(hub_to_d2), 3)
        self.assertEqual(len(o2_to_hub), 3)
        self.assertLess(max(hub_to_d2), min(o2_to_hub))
        # Everything before the destination blocks is the old main hub queue
        old = run.round_robin([pair for h in HUBS for pair in ((o_ends[0], (h, h)), ((h, h), d_ends[0]))])
        self.assertEqual(queue[:len(old)], codes(old))


# ---------------------------------------------------------------- 2: region airports past VIA_CITY_ENDS

class ThirdRegionAirportTests(unittest.TestCase):

    def test_crete_tail_end_is_jsh(self):
        run, _ = capture_run({}, "Istanbul", "Girit", [DAY])
        self.assertEqual([e[0] for e in run.endpoints(run.places[1])], ["HER", "CHQ"])
        self.assertEqual(run.tail_ends(run.places[1]), [("JSH", "JSH")])
        self.assertEqual(run.tail_ends(run.places[0]), [])  # metro city

    def test_jsh_is_searched_as_destination(self):
        engine, flights, _, _ = make_engine({})
        result = engine.search("Istanbul", "Girit", [DAY], max_stops=1, flight_search_budget=200)
        self.assertIn("ATH", result["candidates"]["hubs"])
        self.assertIn(("Istanbul", "JSH", DAY), flights.calls)
        self.assertIn(("ATH", "JSH", DAY), flights.calls)

    def test_jsh_is_searched_as_origin(self):
        engine, flights, _, _ = make_engine({})
        result = engine.search("Girit", "Istanbul", [DAY], max_stops=1, flight_search_budget=200)
        self.assertIn("ATH", result["candidates"]["hubs"])
        self.assertIn(("JSH", "Istanbul", DAY), flights.calls)
        self.assertIn(("JSH", "ATH", DAY), flights.calls)

    def test_jsh_flight_reaches_the_destination(self):
        from test_route_engine import flight
        table = {("Istanbul", "JSH", DAY): [flight("Sky Express", "10:00 – 11:30", 1200, "SAW ➔ JSH")]}
        engine, _, _, _ = make_engine(table)
        result = engine.search("Istanbul", "Girit", [DAY], max_stops=1, flight_search_budget=200)
        flown = [(leg["from"], leg["to"]) for opt in result["options"] for leg in opt["legs"]
                 if leg["type"] == "flight"]
        self.assertIn(("SAW", "JSH"), flown)

    def test_jsh_comes_after_every_other_hub_chain_search(self):
        run, flights = capture_run({}, "Istanbul", "Girit", [DAY, LATER])
        run.hubs = list(HUBS)
        # JSH is known to be the cheapest: still searched after every HER / CHQ search of the category
        set_calendar(flights, {
            ("ATH", "JSH"): {DAY: 10.0, LATER: 10.0},
            ("Istanbul", "JSH"): {DAY: 20.0},
            ("SOF", "CHQ"): {DAY: 5000.0},
        })
        queue = codes(queue_of(record_categories_and_plan(run), "hub_chains"))
        jsh = [i for i, c in enumerate(queue) if c[1] == "JSH"]
        others = [i for i, c in enumerate(queue) if c[1] != "JSH"]
        self.assertEqual(sorted(queue[i] for i in jsh),
                         sorted([("Istanbul", "JSH", d) for d in (DAY, LATER)]
                                + [(h, "JSH", d) for h in HUBS for d in (DAY, LATER)]))
        self.assertLess(max(others), min(jsh))
        # The direct category itself still searches only the two endpoints
        direct = codes(queue_of(record_categories_and_plan(run), "direct"))
        self.assertEqual({c[1] for c in direct}, {"HER", "CHQ"})

    def test_tail_takes_only_budget_left_after_the_other_searches(self):
        # Istanbul -> Girit, hub ATH: direct HER, CHQ; Istanbul -> ATH, ATH -> HER; ATH -> CHQ; then JSH
        engine, flights, _, _ = make_engine({})
        engine.search("Istanbul", "Girit", [DAY], max_stops=1, flight_search_budget=5)
        self.assertEqual(len(flights.calls), 5)
        self.assertFalse([c for c in flights.calls if "JSH" in (c[0], c[1])])
        engine, flights, _, _ = make_engine({})
        engine.search("Istanbul", "Girit", [DAY], max_stops=1, flight_search_budget=6)
        self.assertEqual(flights.calls[-1], ("Istanbul", "JSH", DAY))

    def test_tail_airport_is_never_searched_to_itself(self):
        for origin, destination in (("JSH", "Girit"), ("Girit", "JSH"), ("Girit", "Girit")):
            with self.subTest(origin=origin, destination=destination):
                engine, flights, _, _ = make_engine({})
                engine.search(origin, destination, [DAY, LATER], max_stops=1, flight_search_budget=200)
                self.assertFalse([c for c in flights.calls if c[0] == c[1] == "JSH"], flights.calls)
                self.assertTrue([c for c in flights.calls if "JSH" in c[:2]])  # JSH is still searched

    def test_non_stop_search_does_not_search_jsh(self):
        engine, flights, _, _ = make_engine({})
        engine.search("Istanbul", "Girit", [DAY], max_stops=0, flight_search_budget=50)
        self.assertEqual({c[1] for c in flights.calls}, {"HER", "CHQ"})


# ---------------------------------------------------------------- 3: overlapping ends never search to themselves

def search_calls(origin, destination, budget, filtered=True):
    """Provider calls of one same-day search; filtered=False recreates the old unfiltered pairs."""
    pairs_filter = planning._distinct_pairs if filtered else (lambda pairs: list(pairs))
    with mock.patch.object(planning, "_distinct_pairs", pairs_filter):
        engine, flights, _, _ = make_engine({})
        engine.search(origin, destination, [DAY], max_stops=1, flight_search_budget=budget)
    return flights.calls


class SelfSearchTests(unittest.TestCase):
    OVERLAPPING = (("Yunanistan", "Girit"), ("Girit", "Yunanistan"), ("HER", "Girit"), ("Girit", "Girit"))

    def test_overlapping_ends_have_self_pairs(self):
        """Guard: these searches do share an airport between their ends (the old code searched HER -> HER)."""
        for origin, destination in self.OVERLAPPING:
            with self.subTest(origin=origin, destination=destination):
                old = search_calls(origin, destination, 200, filtered=False)
                self.assertTrue([c for c in old if c[0] == c[1]], old)

    def test_no_self_search_and_no_budget_spent_on_it(self):
        for origin, destination in self.OVERLAPPING:
            old = [c for c in search_calls(origin, destination, 200, filtered=False) if c[0] != c[1]]
            for budget in (3, 5, 200):
                with self.subTest(origin=origin, destination=destination, budget=budget):
                    calls = search_calls(origin, destination, budget)
                    self.assertFalse([c for c in calls if c[0] == c[1]], calls)
                    # The budget goes to the other searches, in their old order
                    self.assertEqual(calls, old[:budget])
                    self.assertEqual(len(calls), min(budget, len(old)))

    def test_direct_category_drops_only_self_pairs(self):
        run, _ = capture_run({}, "Yunanistan", "Girit", [DAY])
        direct = codes(queue_of(record_categories_and_plan(run), "direct"))
        o_ends, d_ends = run.endpoints(run.places[0]), run.endpoints(run.places[1])
        expected = {(a[0], b[0], DAY) for a in o_ends for b in d_ends if a[0] != b[0]}
        self.assertEqual(set(direct), expected)
        self.assertEqual(len(direct), len(expected))

    def test_name_end_is_not_dropped(self):
        """A name end ("Istanbul", None) never matches a code end: Istanbul -> Girit calls are unchanged."""
        run, _ = capture_run({}, "Istanbul", "Girit", [DAY])
        self.assertEqual(run.endpoints(run.places[0]), [("Istanbul", None)])
        for budget in (3, 5, 200):
            with self.subTest(budget=budget):
                self.assertEqual(search_calls("Istanbul", "Girit", budget),
                                 search_calls("Istanbul", "Girit", budget, filtered=False))
        self.assertEqual(search_calls("Istanbul", "Girit", 3),
                         [("Istanbul", "HER", DAY), ("Istanbul", "CHQ", DAY), ("Istanbul", "ATH", DAY)])


def record_categories_and_plan(run):
    recorded = record_categories(run)
    run.plan_auto()
    return recorded


if __name__ == "__main__":
    unittest.main()
