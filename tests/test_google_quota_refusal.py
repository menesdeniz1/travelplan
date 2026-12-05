"""A Google page quota refusal (google_budget) is reported as a full quota, not as "no flights".

No browser, no network: the budget governor is replaced by a fake that refuses every page, and the
provider's scrape function is replaced by a mock that must never be called.
"""
import os
import shutil
import tempfile
import unittest
from unittest import mock

from tests.test_best_first import DAY, FakeCosts, flight
from travel_engine.airports import AirportDB
from travel_engine.daemon_tracker import STATUS_QUOTA, DaemonTracker
from travel_engine.google_budget import (
    PRIORITY_INTERACTIVE,
    PRIORITY_PREFETCH,
    PRIORITY_WATCH,
    _current_priority,
    get_current_priority,
    set_current_priority,
)
from travel_engine.providers import google_flights_provider as gfp
from travel_engine.providers.google_flights_provider import GoogleFlightsProvider
from travel_engine.route_engine import BUDGET_WARNING, RouteEngine
from travel_engine.route_engine.constants import google_quota_warning, is_google_quota_warning
from travel_engine.telegram_bot import _engine_warnings
from travel_engine.tracker import PriceTracker


class RefusingBudget:
    """Stands in for GoogleBudgetGovernor: every page is refused."""

    def __init__(self):
        self.asked = 0

    def take(self, kind=None):
        self.asked += 1
        return False

    def stats(self):
        return {"total_granted": 0, "total_refused": self.asked}


class QuotaProviderBase(unittest.TestCase):
    def setUp(self):
        GoogleFlightsProvider.reset_shared_state()
        self.addCleanup(GoogleFlightsProvider.reset_shared_state)
        self.budget = RefusingBudget()
        patchers = [
            mock.patch.object(gfp, "PLAYWRIGHT_AVAILABLE", True),
            mock.patch("travel_engine.google_budget.get_google_budget", return_value=self.budget),
            mock.patch.dict(os.environ, {"TRAVELPLAN_FLIGHT_CACHE": "off"}),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.provider = GoogleFlightsProvider(min_interval_secs=0.0)
        self.scrape = mock.Mock(side_effect=AssertionError("no page may be loaded"))
        self.provider._run_scrape = self.scrape


class ProviderQuotaCounterTests(QuotaProviderBase):
    def test_refused_search_is_counted_as_budget_refused(self):
        result = self.provider.search_flights(origin="IST", destination="BER", departure_date=DAY,
                                              return_date=None, trip_type="oneway")
        self.assertEqual(result, [])
        self.assertEqual(GoogleFlightsProvider.stats()["budget_refused"], 1)
        self.assertEqual(self.provider.health_status()["stats"]["budget_refused"], 1)
        self.assertEqual(GoogleFlightsProvider.stats()["budget_refused_by_priority"], {PRIORITY_INTERACTIVE: 1})

    def test_refusal_is_counted_under_the_caller_priority(self):
        token = set_current_priority(PRIORITY_WATCH)
        try:
            self.provider.search_flights(origin="IST", destination="BER", departure_date=DAY,
                                         return_date=None, trip_type="oneway")
        finally:
            _current_priority.reset(token)
        self.assertEqual(GoogleFlightsProvider.stats()["budget_refused_by_priority"], {PRIORITY_WATCH: 1})
        GoogleFlightsProvider.reset_shared_state()
        self.assertEqual(GoogleFlightsProvider.stats()["budget_refused_by_priority"], {})
        self.assertEqual(self.provider.last_search_status["status"], "budget_exhausted")
        self.assertEqual(GoogleFlightsProvider.stats()["refused"], 0, "a quota refusal is not a block refusal")
        self.scrape.assert_not_called()


class EngineQuotaTests(QuotaProviderBase):
    def search(self, budget=20):
        engine = RouteEngine(self.provider, None, airport_db=AirportDB.load_default(), costs=FakeCosts())
        return engine.search("Istanbul", "Berlin", [DAY], flight_search_budget=budget)

    def test_quota_refusal_is_named_and_does_not_ask_for_a_bigger_budget(self):
        result = self.search()
        warnings = result["warnings"]
        quota = [w for w in warnings if is_google_quota_warning(w)]
        self.assertEqual(len(quota), 1, warnings)
        self.assertIn("kotası", quota[0])
        self.assertIn("1 uçuş araması yapılamadı", quota[0])
        self.assertNotIn(BUDGET_WARNING, warnings)
        self.assertFalse(any(w.startswith("Bütçe nedeniyle") for w in warnings), warnings)
        self.assertFalse(result["budget_exhausted"])
        self.assertLessEqual(result["trace"]["counters"]["flight_searches"], 1)
        self.assertLessEqual(result["flight_searches"], 1)
        self.assertEqual(result["trace"]["counters"]["google_quota_refused"], 1)
        # The plan stopped at the first refusal: one search reached the provider, no page was loaded
        self.assertEqual(self.budget.asked, 1)
        self.scrape.assert_not_called()


class StatsFlights:
    """Answers the first `ok_calls` searches, then behaves like a provider whose page quota is full."""

    def __init__(self, table, ok_calls, report_quota=True):
        self.table = table
        self.ok_calls = ok_calls
        self.report_quota = report_quota
        self.calls = 0
        self.budget_refused = 0

    def stats(self):
        stats = {"page_loads": min(self.calls, self.ok_calls), "blocked": 0, "refused": 0}
        if self.report_quota:
            stats["budget_refused"] = self.budget_refused
        return stats

    def search_flights(self, origin="", destination="", departure_date="", return_date=None, trip_type="oneway"):
        self.calls += 1
        if self.calls <= self.ok_calls:
            return [dict(item) for item in self.table.get((origin, destination, departure_date), [])]
        self.budget_refused += 1
        return []


def engine_search(provider, budget=20):
    engine = RouteEngine(provider, None, airport_db=AirportDB.load_default(), costs=FakeCosts())
    return engine.search("Istanbul", "Berlin", [DAY], flight_search_budget=budget)


class EngineQuotaAfterResultsTests(unittest.TestCase):
    TABLE = {("Istanbul", "Berlin", DAY): [flight("Pegasus", "10:00 – 12:00", 5000, "IST ➔ BER")]}

    def test_quota_after_some_results_keeps_the_options_found(self):
        provider = StatsFlights(self.TABLE, ok_calls=2)
        result = engine_search(provider)
        self.assertTrue(result["options"])
        self.assertEqual(provider.calls, 3, "no flight search after the first refusal")
        self.assertEqual(result["flight_searches"], 2, "the refused search is not taken from the run's budget")
        self.assertIn(google_quota_warning(1), result["warnings"])
        self.assertNotIn(BUDGET_WARNING, result["warnings"])

    def test_provider_without_quota_counter_keeps_old_behaviour(self):
        provider = StatsFlights(self.TABLE, ok_calls=2, report_quota=False)
        result = engine_search(provider, budget=6)
        self.assertEqual(result["flight_searches"], 6)
        self.assertIn(BUDGET_WARNING, result["warnings"])
        self.assertFalse(any(is_google_quota_warning(w) for w in result["warnings"]))


class PriorityFlights:
    """Reports quota refusals per priority, like the Google provider. Every search comes back empty (no
    flights); during the searches listed in `other_refusals` a search of another priority is refused."""

    def __init__(self, table=None, other_refusals=(), other_priority=PRIORITY_WATCH, own_refusals=()):
        self.table = table or {}
        self.other_refusals = set(other_refusals)
        self.own_refusals = set(own_refusals)
        self.other_priority = other_priority
        self.calls = 0
        self.by_priority = {}

    def _refuse(self, priority):
        self.by_priority[priority] = self.by_priority.get(priority, 0) + 1

    def stats(self):
        return {"page_loads": self.calls, "blocked": 0, "refused": 0,
                "budget_refused": sum(self.by_priority.values()),
                "budget_refused_by_priority": dict(self.by_priority)}

    def search_flights(self, origin="", destination="", departure_date="", return_date=None, trip_type="oneway"):
        self.calls += 1
        if self.calls in self.other_refusals:
            self._refuse(self.other_priority)   # e.g. the tracker, at the same moment, in the same process
        if self.calls in self.own_refusals:
            self._refuse(get_current_priority())
            return []
        return [dict(item) for item in self.table.get((origin, destination, departure_date), [])]


class QuotaPriorityTests(unittest.TestCase):
    def test_other_priority_refusal_during_a_legit_empty_search_does_not_stop_the_plan(self):
        provider = PriorityFlights(other_refusals={1, 2})
        result = engine_search(provider, budget=6)
        self.assertEqual(provider.calls, 6, "the plan did not stop")
        self.assertEqual(result["flight_searches"], 6, "nothing was given back to the budget")
        self.assertFalse(any(is_google_quota_warning(w) for w in result["warnings"]), result["warnings"])
        self.assertEqual(result["trace"]["counters"]["google_quota_refused"], 0)

    def test_own_priority_refusal_still_stops_the_plan(self):
        provider = PriorityFlights(own_refusals={2})
        result = engine_search(provider, budget=6)
        self.assertEqual(provider.calls, 2)
        self.assertEqual(result["flight_searches"], 1)
        self.assertIn(google_quota_warning(1), result["warnings"])

    def test_engine_under_watch_priority_looks_at_watch_refusals(self):
        token = set_current_priority(PRIORITY_WATCH)
        try:
            stopped = engine_search(PriorityFlights(own_refusals={1}), budget=6)
            other = PriorityFlights(other_refusals={1}, other_priority=PRIORITY_INTERACTIVE)
            not_stopped = engine_search(other, budget=6)
        finally:
            _current_priority.reset(token)
        self.assertIn(google_quota_warning(1), stopped["warnings"])
        self.assertEqual(other.calls, 6)
        self.assertFalse(any(is_google_quota_warning(w) for w in not_stopped["warnings"]))


    def test_parallel_searches_run_with_the_caller_priority(self):
        seen = []

        class Parallel(PriorityFlights):
            def search_concurrency(self):
                return 2

            def search_flights(self, *args, **kwargs):
                seen.append(get_current_priority())
                return super().search_flights(*args, **kwargs)

        token = set_current_priority(PRIORITY_WATCH)
        try:
            engine_search(Parallel(), budget=6)
        finally:
            _current_priority.reset(token)
        self.assertTrue(seen)
        self.assertEqual(set(seen), {PRIORITY_WATCH})


class TrackerQuotaPriorityTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="quota_priority_")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.tracker = PriceTracker(storage_path=os.path.join(self.tmpdir, "watches.json"))

    def scan(self, provider):
        daemon = DaemonTracker(tracker=self.tracker, notifier=FakeNotifier(), provider=provider)
        watch = self.tracker.add_watch("IST", "BER", 5000.0, departure_date=DAY, include_multimodal=False)
        return daemon.scan_watch(watch)

    def test_classic_watch_empty_result_with_other_priority_refusal_stays_no_results(self):
        for other in (PRIORITY_INTERACTIVE, PRIORITY_PREFETCH):
            with self.subTest(other=other):
                res = self.scan(PriorityFlights(other_refusals={1}, other_priority=other))
                self.assertEqual(res["status"], "no_results")

    def test_classic_watch_own_priority_refusal_is_quota(self):
        self.assertEqual(self.scan(PriorityFlights(own_refusals={1}))["status"], STATUS_QUOTA)


class TelegramQuotaWarningTests(unittest.TestCase):
    def test_quota_warning_is_kept_and_listed_first(self):
        result = {"warnings": ["a", "b", "c", BUDGET_WARNING, google_quota_warning(2)]}
        shown = _engine_warnings(result)[:3]
        self.assertEqual(shown[0], google_quota_warning(2))
        self.assertNotIn(BUDGET_WARNING, shown)


class EnginePlanner:
    """Stands in for TripPlanner: one RouteEngine search with the given flight provider."""

    def __init__(self, provider):
        self.provider = provider

    def plan_trip(self, origin, destination, depart_dates, **_kwargs):
        engine = RouteEngine(self.provider, None, airport_db=AirportDB.load_default(), costs=FakeCosts())
        return engine.search(origin, destination, depart_dates, flight_search_budget=20)


class FakeNotifier:
    def send_alert(self, **kwargs):
        raise AssertionError("no alert expected")

    def send_multimodal_alert(self, **kwargs):
        raise AssertionError("no alert expected")


class TrackerQuotaTests(QuotaProviderBase):
    def setUp(self):
        super().setUp()
        self.tmpdir = tempfile.mkdtemp(prefix="quota_watch_")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.tracker = PriceTracker(storage_path=os.path.join(self.tmpdir, "watches.json"))
        self.daemon = DaemonTracker(tracker=self.tracker, notifier=FakeNotifier(), provider=self.provider,
                                    trip_planner=EnginePlanner(self.provider))

    def test_classic_watch_refused_by_quota_is_quota_not_no_results(self):
        watch = self.tracker.add_watch("IST", "BER", 5000.0, departure_date=DAY, include_multimodal=False)
        with self.assertLogs("DaemonTracker", level="WARNING") as logs:
            res = self.daemon.scan_watch(watch)
        self.assertEqual(res["status"], STATUS_QUOTA)
        self.assertNotEqual(res["status"], "no_results")
        self.assertTrue(any("quota" in line for line in logs.output), logs.output)
        self.scrape.assert_not_called()

    def test_trip_watch_refused_by_quota_is_quota_not_no_results(self):
        watch = self.tracker.add_watch("Istanbul", "Berlin", 5000.0, include_multimodal=False,
                                       trip_query={"depart_dates": [DAY]})
        with self.assertLogs("DaemonTracker", level="WARNING") as logs:
            res = self.daemon.scan_watch(watch)
        self.assertEqual(res["status"], STATUS_QUOTA)
        self.assertTrue(any(is_google_quota_warning(w) for w in res["warnings"]), res["warnings"])
        self.assertTrue(any("quota" in line for line in logs.output), logs.output)
        self.scrape.assert_not_called()


if __name__ == "__main__":
    unittest.main()
