"""Classic (no trip_query) watch, end to end: the multimodal check through the real planner chain.

Real DaemonTracker -> real TripPlanner.plan_trip -> real RouteEngine (real AirportDB.load_default(),
the real costs module). Only the outermost providers are fakes (no network): one flight provider
shared by the daemon's direct search and the route engine, and the route engine's ground provider.
The notifier records the calls; the watch storage lives in a temp directory.

Data (Milano -> Barcelona on DAY, the tests.test_multimodal_daemon route at daytime hours): the
direct Iberia MXP -> BCN flight costs 9000 TRY; the side route is Ryanair BGY -> GRO 1200 + RegioJet
Girona -> Barcelona-Sants 300, plus whatever the real costs module adds (airport transfers).
"""

import os
import shutil
import tempfile
import threading
import unittest
from dataclasses import replace
from unittest import mock

from tests.test_multimodal_daemon import RecordingNotifier
from tests.test_route_engine import DAY, FakeGround, flight, seg
from travel_engine import daemon_tracker
from travel_engine.airports import AirportDB
from travel_engine.daemon_tracker import DaemonTracker
from travel_engine.route_engine import BUDGET_WARNING, RouteEngine
from travel_engine.tracker import PriceTracker
from travel_engine.trip_planner import ROUTE_SIDE_KINDS, TripPlanner

RET = "2026-11-04"
BUDGET = 6000.0
DIRECT_ONEWAY = 9000.0
DIRECT_ROUNDTRIP = 11000.0
TICKETS_SIDE = 1500.0          # BGY -> GRO 1200 + Girona -> Barcelona 300 (ticket prices only)

# Daytime times: the real costs module prices early-morning airport transfers as taxis and an
# overnight wait as a hotel night, which would lift the side route over the budget.
DIRECT_TABLE = {("Milano", "Barcelona", DAY): [flight("Iberia", "12:00 – 14:10", DIRECT_ONEWAY, "MXP ➔ BCN")]}
SIDE_TABLE = {("BGY", "GRO", DAY): [flight("Ryanair", "11:00 – 12:20", 1200, "BGY ➔ GRO")]}
SIDE_SEGMENTS = {("Girona", "Barcelona"): [seg("Girona", "Barcelona-Sants", "15:00", 60, 300)]}
RETURN_TABLE = {("Barcelona", "Milano", RET): [flight("Vueling", "14:00 – 15:40", 1000, "BCN ➔ MXP")]}
UNPRICED_SEGMENTS = {("Girona", "Barcelona"): [
    replace(seg("Girona", "Barcelona-Sants", "15:00", 60, 300), price_try=None)]}

_AIRPORT_DB = None


def _airport_db():
    """AirportDB.load_default(), loaded once for the module."""
    global _AIRPORT_DB
    if _AIRPORT_DB is None:
        _AIRPORT_DB = AirportDB.load_default()
    return _AIRPORT_DB


class SharedFlights:
    """The one fake flight provider (the outermost one): the daemon's direct search and the engine's.

    One-way searches answer from table[(origin, destination, date)]; the daemon's round-trip direct
    search (trip_type "roundtrip") answers DIRECT_ROUNDTRIP. While the planner runs (in_plan) every
    call is also recorded in plan_calls. fail_in_plan / fail_always make the searches raise.
    """

    def __init__(self, table):
        self.table = table
        self.calls = []
        self.plan_calls = []
        self.in_plan = False
        self.fail_in_plan = False
        self.fail_always = False
        self._lock = threading.Lock()

    def search_flights(self, origin="", destination="", departure_date="", return_date=None, trip_type="oneway"):
        call = (origin, destination, departure_date)
        with self._lock:
            self.calls.append(call)
            if self.in_plan:
                self.plan_calls.append(call)
        if self.fail_always or (self.in_plan and self.fail_in_plan):
            raise RuntimeError("Google Flights: blocked (test)")
        if trip_type == "roundtrip":
            return [flight("Iberia", "08:00 – 10:10", DIRECT_ROUNDTRIP, "MXP ➔ BCN")]
        return [dict(item) for item in self.table.get(call, [])]


class _E2EBase(unittest.TestCase):
    TABLE = {**DIRECT_TABLE, **SIDE_TABLE, **RETURN_TABLE}
    SEGMENTS = SIDE_SEGMENTS

    def setUp(self):
        env_patch = mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": ""})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        # The real costs module asks fx for the EUR/TRY rate: fixed here, so the test makes no
        # network request and its prices do not move with the live rate.
        fx_patch = mock.patch("travel_engine.fx.get_eur_try_rate", return_value=(54.0, "test", False))
        fx_patch.start()
        self.addCleanup(fx_patch.stop)
        self.tmpdir = tempfile.mkdtemp(prefix="classic_e2e_")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.tracker = PriceTracker(storage_path=os.path.join(self.tmpdir, "watches.json"))

        self.flights = SharedFlights(self.TABLE)
        self.ground = FakeGround(self.SEGMENTS)
        # Real engine with its default (real) costs module
        self.engine = RouteEngine(self.flights, self.ground, airport_db=_airport_db())
        self.planner = TripPlanner(self.flights, route_engine=self.engine)

        # Observe the real chain without changing it: the plans the daemon got, and the provider
        # calls of each engine search (one per direction).
        self.plans = []
        self.search_call_counts = []
        real_plan, real_search = self.planner.plan_trip, self.engine.search

        def observed_plan(*args, **kwargs):
            self.flights.in_plan = True
            try:
                plan = real_plan(*args, **kwargs)
            finally:
                self.flights.in_plan = False
            self.plans.append(plan)
            return plan

        def observed_search(*args, **kwargs):
            before = len(self.flights.plan_calls)
            result = real_search(*args, **kwargs)
            self.search_call_counts.append(len(self.flights.plan_calls) - before)
            return result

        self.planner.plan_trip = observed_plan
        self.engine.search = observed_search
        self.notifier = RecordingNotifier()

    def make(self, **overrides):
        daemon = DaemonTracker(tracker=self.tracker, notifier=self.notifier, provider=self.flights,
                               trip_planner=self.planner, rail_provider=object())
        kwargs = dict(origin="Milano", destination="Barcelona", target_budget_try=BUDGET,
                      departure_date=DAY, include_multimodal=True)
        kwargs.update(overrides)
        return daemon, self.tracker.add_watch(**kwargs)

    def assert_not_notified(self, watch):
        self.assertEqual(self.notifier.multimodal, [])
        self.assertIsNone(watch.last_mm_alert_price)
        self.assertIsNone(watch.last_mm_alert_at)
        reloaded = PriceTracker(storage_path=os.path.join(self.tmpdir, "watches.json")).get_watch(watch.id)
        self.assertIsNone(reloaded.last_mm_alert_price)
        self.assertIsNone(reloaded.last_mm_alert_at)


# ---------------------------------------------------------------- (a) side route under the budget

class SideRouteAlertTests(_E2EBase):
    def test_side_route_under_budget_alerts_with_the_engine_option_price(self):
        daemon, watch = self.make()
        res = daemon.scan_watch(watch)

        self.assertEqual(res["current_price"], DIRECT_ONEWAY)   # the direct is over the budget
        self.assertEqual(self.notifier.direct, [])
        self.assertTrue(res["triggered"])
        self.assertEqual(len(self.plans), 1)
        plan = self.plans[0]
        option = plan["cheapest_side_route_priced"]
        self.assertIsNotNone(option)
        self.assertIn(option["kind"], ROUTE_SIDE_KINDS)
        self.assertEqual(option["unknown_price_legs"], 0)
        engine_price = option["true_total_try"]
        self.assertGreaterEqual(engine_price, TICKETS_SIDE)       # tickets plus the real cost extras
        self.assertLess(engine_price, BUDGET)

        self.assertEqual(len(self.notifier.multimodal), 1)
        alert = self.notifier.multimodal[0]
        self.assertEqual(alert["multimodal_price"], engine_price)
        self.assertEqual(alert["savings_vs_direct"], DIRECT_ONEWAY - engine_price)
        self.assertEqual(alert["target_budget"], BUDGET)
        self.assertEqual(alert["departure_date"], DAY)
        self.assertEqual(alert["option_kind"], option["kind"])
        self.assertIn("BGY→GRO", alert["segments_summary"])
        self.assertEqual(watch.last_mm_alert_price, engine_price)
        self.assertIsNotNone(watch.last_mm_alert_at)

    def test_round_trip_alert_price_is_the_planner_side_combination_total(self):
        daemon, watch = self.make(trip_type="roundtrip", return_date=RET)
        res = daemon.scan_watch(watch)

        self.assertEqual(res["current_price"], DIRECT_ROUNDTRIP)
        combo = self.plans[0]["roundtrip"]["cheapest_side_combo"]
        self.assertIsNotNone(combo)
        self.assertEqual(len(self.notifier.multimodal), 1)
        alert = self.notifier.multimodal[0]
        self.assertEqual(alert["multimodal_price"], combo["total_try"])
        self.assertLess(alert["multimodal_price"], BUDGET)
        self.assertTrue(alert["segments_summary"].startswith("Gidiş-dönüş"))
        self.assertEqual(watch.last_mm_alert_price, combo["total_try"])


# ---------------------------------------------------------------- (b) flight search budget

class FlightSearchBudgetTests(_E2EBase):
    def test_one_way_check_makes_at_most_the_budgeted_flight_searches(self):
        daemon, watch = self.make()
        daemon.scan_watch(watch)

        budget = daemon_tracker.CLASSIC_MM_FLIGHT_BUDGET
        self.assertEqual(budget, 6)
        self.assertEqual(len(self.search_call_counts), 1)
        self.assertLessEqual(len(self.flights.plan_calls), budget)
        # The cap is binding here: the real AirportDB offers more candidates than the budget allows
        self.assertIn(BUDGET_WARNING, self.plans[0]["warnings"])
        self.assertEqual(self.plans[0]["flight_searches"], len(self.flights.plan_calls))
        # The daemon's own direct search is the only call outside the planner
        self.assertEqual(len(self.flights.calls), len(self.flights.plan_calls) + 1)

    def test_round_trip_check_makes_at_most_the_budget_per_direction(self):
        daemon, watch = self.make(trip_type="roundtrip", return_date=RET)
        daemon.scan_watch(watch)

        budget = daemon_tracker.CLASSIC_MM_FLIGHT_BUDGET
        self.assertEqual(len(self.search_call_counts), 2)          # outbound, then return
        for count in self.search_call_counts:
            self.assertLessEqual(count, budget)
        self.assertLessEqual(len(self.flights.plan_calls), 2 * budget)
        self.assertEqual(sum(self.search_call_counts), len(self.flights.plan_calls))

    def test_max_stops_is_the_classic_limit(self):
        daemon, watch = self.make()
        daemon.scan_watch(watch)
        self.assertEqual(self.plans[0]["query"]["max_stops"], daemon_tracker.CLASSIC_MM_MAX_STOPS)
        self.assertEqual(self.plans[0]["query"]["flight_search_budget"], daemon_tracker.CLASSIC_MM_FLIGHT_BUDGET)


# ---------------------------------------------------------------- (c) the flight provider fails

class ProviderFailureTests(_E2EBase):
    def test_engine_flight_searches_that_raise_send_no_multimodal_alert(self):
        self.flights.fail_in_plan = True          # the daemon's direct search still answers
        daemon, watch = self.make()
        with self.assertLogs("travel_engine.route_engine", level="WARNING"):
            res = daemon.scan_watch(watch)

        self.assertEqual(res["current_price"], DIRECT_ONEWAY)
        self.assertFalse(res["triggered"])
        self.assertGreater(len(self.flights.plan_calls), 0)       # the engine did try
        self.assertTrue(any("Uçuş araması başarısız" in w for w in self.plans[0]["warnings"]))
        self.assert_not_notified(watch)

    def test_failed_scan_after_an_alert_does_not_rearm(self):
        daemon, watch = self.make()
        daemon.scan_watch(watch)                                  # alert at the engine price
        alerted = watch.last_mm_alert_price
        self.assertIsNotNone(alerted)

        self.flights.fail_in_plan = True
        with self.assertLogs("travel_engine.route_engine", level="WARNING"):
            daemon.scan_watch(watch)
        # A provider error is not "the price left the alert condition": the last alert stays
        self.assertEqual(watch.last_mm_alert_price, alerted)

        self.flights.fail_in_plan = False
        daemon.scan_watch(watch)                                  # same price again: no repeat
        self.assertEqual(len(self.notifier.multimodal), 1)

    def test_every_search_raising_ends_the_scan_without_alerts(self):
        self.flights.fail_always = True
        daemon, watch = self.make()
        res = daemon.scan_watch(watch)

        self.assertEqual(res["status"], "error")
        self.assertFalse(res["triggered"])
        self.assertEqual(self.notifier.direct, [])
        self.assertIsNone(watch.last_alert_price)
        self.assert_not_notified(watch)


# ---------------------------------------------------------------- (d) a leg with an unknown ticket price

class UnknownTicketPriceTests(_E2EBase):
    SEGMENTS = UNPRICED_SEGMENTS

    def test_side_route_with_an_unpriced_leg_does_not_alert(self):
        daemon, watch = self.make()
        res = daemon.scan_watch(watch)

        # The engine did build the side route, with a known-parts total under the budget
        side = [o for o in self.plans[0]["options"] if o["kind"] in ROUTE_SIDE_KINDS]
        self.assertTrue(side)
        self.assertTrue(all(o["unknown_price_legs"] > 0 for o in side))
        self.assertLess(min(o["true_total_try"] for o in side), BUDGET)
        self.assertIsNone(self.plans[0]["cheapest_side_route_priced"])

        self.assertFalse(res["triggered"])
        self.assert_not_notified(watch)

    def test_round_trip_combination_with_an_unpriced_leg_does_not_alert(self):
        daemon, watch = self.make(trip_type="roundtrip", return_date=RET)
        res = daemon.scan_watch(watch)

        self.assertIsNone(self.plans[0]["roundtrip"]["cheapest_side_combo"])
        self.assertFalse(res["triggered"])
        self.assert_not_notified(watch)


if __name__ == "__main__":
    unittest.main()
