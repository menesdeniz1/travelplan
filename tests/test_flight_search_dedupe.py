"""O-3: identical concurrent flight searches share one page; /api/trip-search runs one search at a time.

No browser, no network, no sleeping: the page read (_run_scrape) and the trip planner are replaced by fakes
that block on threading.Event objects the test opens.
"""
import json
import os
import threading
import unittest
from io import BytesIO
from unittest import mock

import server_v2
from server_v2 import TravelPlanAPIHandler
from tests.test_best_first import DAY
from travel_engine.google_budget import (
    PRIORITY_INTERACTIVE,
    PRIORITY_WATCH,
    _current_priority,
    set_current_priority,
)
from travel_engine.providers import google_flights_provider as gfp
from travel_engine.providers.google_flights_provider import GoogleFlightsProvider

WAIT = 10.0  # upper bound for every wait on another thread; never reached when the code is right


def card(airports):
    return {"airline": "X", "times": "10:00 – 12:00", "total_price_try": 1000.0, "duration": "2 sa.",
            "airports": airports, "is_direct": True, "stops": "Aktarmasız"}


def page_state(cards):
    return {"raw_results": [dict(c) for c in cards], "page_read": True,
            "page_url": "https://www.google.com/travel/flights", "body_text": "Arama sonuçları",
            "card_count": len(cards), "error_detail": None, "calendar": None}


class CountingBudget:
    """Stands in for GoogleBudgetGovernor: grants every page and counts the units taken."""

    def __init__(self, refuse=False, hold_first=None):
        self.refuse = refuse  # True: refuse every page; a set of priorities: refuse those only
        self.hold_first = hold_first  # an Event the first take() waits for (keeps a refusal "in flight")
        self.asked = 0
        self.granted = 0
        self.refunded = 0
        self.first_taking = threading.Event()  # set when the first take() starts (its caller leads)
        self._lock = threading.Lock()

    def take(self, kind=None):
        with self._lock:
            self.asked += 1
            first = self.asked == 1
        if first:
            self.first_taking.set()
        if first and self.hold_first is not None:
            self.hold_first.wait(WAIT)
        if self.refuse is True or (isinstance(self.refuse, (set, frozenset)) and kind in self.refuse):
            return False
        with self._lock:
            self.granted += 1
        return True

    def refund(self, kind=None):
        with self._lock:
            self.refunded += 1

    def stats(self):
        return {"total_granted": self.granted}


class DedupeBase(unittest.TestCase):
    budget_kwargs = {}

    def setUp(self):
        patchers = [
            mock.patch.object(gfp, "PLAYWRIGHT_AVAILABLE", True),
            mock.patch.dict(os.environ, {"TRAVELPLAN_FLIGHT_CACHE": "off", "TRAVELPLAN_MAX_BROWSERS": "3"}),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        GoogleFlightsProvider.reset_shared_state()
        self.addCleanup(GoogleFlightsProvider.reset_shared_state)
        self.budget = CountingBudget(**self.budget_kwargs)
        budget_patch = mock.patch("travel_engine.google_budget.get_google_budget", return_value=self.budget)
        budget_patch.start()
        self.addCleanup(budget_patch.stop)

        self.release = threading.Event()   # opened by the test: the blocked page read may finish
        self.started = threading.Event()   # set when the first page read begins
        self.scrapes = []
        self.scrape_lock = threading.Lock()
        self.fail_with = None

        self.arrived = threading.Semaphore(0)  # one release per caller that starts waiting for a search

    def make_provider(self):
        provider = GoogleFlightsProvider(min_interval_secs=0.0)
        provider._run_scrape = self.fake_scrape
        original_wait = provider._wait_for_search

        def counting_wait(flight, query):
            self.arrived.release()
            return original_wait(flight, query)

        provider._wait_for_search = counting_wait
        return provider

    def fake_scrape(self, google_url, *args, **kwargs):
        with self.scrape_lock:
            self.scrapes.append(google_url)
        self.started.set()
        if DAY in google_url:  # only the searches of DAY block; other dates answer at once
            self.release.wait(WAIT)
        if self.fail_with is not None:
            raise self.fail_with
        return page_state([card("IST ➔ BER")])

    @staticmethod
    def search(provider, day=DAY):
        return provider.search_flights(origin="IST", destination="BER", departure_date=day,
                                       return_date=None, trip_type="oneway")

    def run_in_thread(self, provider, day=DAY, priority=None):
        box = {}

        def target():
            token = set_current_priority(priority) if priority else None
            try:
                box["result"] = self.search(provider, day)
            except BaseException as exc:  # noqa: BLE001 - the test inspects it
                box["error"] = exc
            finally:
                if token is not None:
                    _current_priority.reset(token)

        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        return thread, box

    def wait_for_waiters(self, count):
        for _ in range(count):
            self.assertTrue(self.arrived.acquire(timeout=WAIT), "a caller never started waiting")


class IdenticalSearchTests(DedupeBase):
    def test_three_identical_searches_load_one_page_and_take_one_unit(self):
        providers = [self.make_provider() for _ in range(3)]
        leader, leader_box = self.run_in_thread(providers[0])
        self.assertTrue(self.started.wait(WAIT))
        others = [self.run_in_thread(p) for p in providers[1:]]
        self.wait_for_waiters(2)
        self.release.set()
        for thread, _ in [(leader, leader_box)] + others:
            thread.join(WAIT)
            self.assertFalse(thread.is_alive())

        results = [leader_box["result"]] + [box["result"] for _, box in others]
        self.assertEqual(len(self.scrapes), 1, "one page for three identical searches")
        self.assertEqual(self.budget.granted, 1, "one quota unit")
        self.assertEqual(self.budget.asked, 1)
        self.assertEqual(GoogleFlightsProvider.stats()["page_loads"], 1)
        self.assertEqual(len(results[0]), 1)
        for result in results[1:]:
            self.assertEqual(result, results[0])
        # Each waiter carries the leader's outcome in its own status, marked as shared
        for provider in providers[1:]:
            self.assertEqual(provider.last_search_status["status"], "ok")
            self.assertEqual(provider.last_search_status["source"], "in_flight")
        self.assertEqual(providers[0].last_search_status["status"], "ok")
        self.assertEqual(gfp._in_flight_count(), 0, "nothing is left in the in-flight map")

    def test_different_keys_do_not_wait_for_each_other(self):
        provider = self.make_provider()
        blocked, blocked_box = self.run_in_thread(provider, DAY)
        self.assertTrue(self.started.wait(WAIT))
        other_day = "2030-01-02"
        self.assertNotEqual(other_day, DAY)
        free, free_box = self.run_in_thread(provider, other_day)
        free.join(WAIT)
        self.assertFalse(free.is_alive(), "another key finished while the first search still runs")
        self.assertEqual(len(free_box["result"]), 1)
        self.assertTrue(blocked.is_alive())
        self.release.set()
        blocked.join(WAIT)
        self.assertFalse(blocked.is_alive())
        self.assertEqual(len(self.scrapes), 2)
        self.assertEqual(self.budget.granted, 2)
        self.assertEqual(len(blocked_box["result"]), 1)

    def test_waiters_are_not_stuck_when_the_first_search_fails(self):
        self.fail_with = RuntimeError("page crashed")
        providers = [self.make_provider() for _ in range(3)]
        leader, leader_box = self.run_in_thread(providers[0])
        self.assertTrue(self.started.wait(WAIT))
        others = [self.run_in_thread(p) for p in providers[1:]]
        self.wait_for_waiters(2)
        self.release.set()
        leader.join(WAIT)
        for thread, _ in others:
            thread.join(WAIT)
            self.assertFalse(thread.is_alive(), "a waiter is stuck")
        self.assertIsInstance(leader_box.get("error"), RuntimeError, "the leader still sees its error")
        for (_, box), provider in zip(others, providers[1:]):
            self.assertEqual(box["result"], [])
            self.assertEqual(provider.last_search_status["status"], "error")
            self.assertIn("page crashed", provider.last_search_status["detail"])
        self.assertEqual(len(self.scrapes), 1, "the waiters do not load the page again")
        self.assertEqual(gfp._in_flight_count(), 0)

    def test_a_later_identical_search_is_not_shared(self):
        # The in-flight entry lives only while the search runs: nothing is shared afterwards.
        self.release.set()
        provider = self.make_provider()
        self.search(provider)
        provider.cache.clear()
        self.search(provider)
        self.assertEqual(len(self.scrapes), 2)


    def test_waiter_gives_up_after_the_wait_limit_without_loading_a_page(self):
        leader_provider, waiter_provider = self.make_provider(), self.make_provider()
        leader, leader_box = self.run_in_thread(leader_provider)
        self.assertTrue(self.started.wait(WAIT))
        with mock.patch.object(gfp, "IN_FLIGHT_WAIT_SECS", 0.0):  # the wait limit is already over
            result = self.search(waiter_provider)
        self.assertEqual(result, [])
        self.assertEqual(waiter_provider.last_search_status["status"], "error")
        self.assertTrue(waiter_provider.last_search_status["detail"].startswith("busy"))
        self.assertEqual(len(self.scrapes), 1, "the waiter loaded no page")
        self.assertEqual(self.budget.asked, 1, "the waiter took no quota unit")
        self.release.set()
        leader.join(WAIT)
        self.assertFalse(leader.is_alive())
        self.assertEqual(len(leader_box["result"]), 1)
        self.assertEqual(gfp._in_flight_count(), 0)


class QuotaRefusalTests(DedupeBase):
    """A quota refusal is not shared: each waiter asks the quota itself, under its own priority."""

    def setUp(self):
        self.hold = threading.Event()
        self.budget_kwargs = {"refuse": True, "hold_first": self.hold}
        super().setUp()

    def test_each_waiter_is_refused_under_its_own_priority(self):
        providers = [self.make_provider() for _ in range(3)]
        leader, leader_box = self.run_in_thread(providers[0])
        others = [self.run_in_thread(p) for p in providers[1:]]
        self.wait_for_waiters(2)
        self.hold.set()
        for thread, _ in [(leader, leader_box)] + others:
            thread.join(WAIT)
            self.assertFalse(thread.is_alive())
        self.assertEqual(self.scrapes, [])
        self.assertEqual(self.budget.asked, 3, "every caller asked the quota")
        stats = GoogleFlightsProvider.stats()
        self.assertEqual(stats["budget_refused"], 3)
        self.assertEqual(stats["budget_refused_by_priority"], {PRIORITY_INTERACTIVE: 3})
        for provider in providers:
            self.assertEqual(provider.last_search_status["status"], "budget_exhausted")


    def test_leader_and_waiter_of_different_priorities_are_each_counted_under_their_own(self):
        leader_provider, waiter_provider = self.make_provider(), self.make_provider()
        leader, _ = self.run_in_thread(leader_provider, priority=PRIORITY_WATCH)
        self.assertTrue(self.budget.first_taking.wait(WAIT))  # the watch caller leads
        waiter, _ = self.run_in_thread(waiter_provider, priority=PRIORITY_INTERACTIVE)
        self.wait_for_waiters(1)
        self.hold.set()
        for thread in (leader, waiter):
            thread.join(WAIT)
            self.assertFalse(thread.is_alive())
        self.assertEqual(self.scrapes, [])
        self.assertEqual(GoogleFlightsProvider.stats()["budget_refused_by_priority"],
                         {PRIORITY_WATCH: 1, PRIORITY_INTERACTIVE: 1})


class PriorityRefusalTests(DedupeBase):
    """The quota refuses the background leader; the interactive waiter is allowed and loads the page."""

    def setUp(self):
        self.hold = threading.Event()
        self.budget_kwargs = {"refuse": {PRIORITY_WATCH}, "hold_first": self.hold}
        super().setUp()
        self.release.set()

    def test_waiter_of_an_allowed_priority_searches_itself(self):
        leader_provider, waiter_provider = self.make_provider(), self.make_provider()
        leader, leader_box = self.run_in_thread(leader_provider, priority=PRIORITY_WATCH)
        self.assertTrue(self.budget.first_taking.wait(WAIT))  # the watch caller leads
        waiter, waiter_box = self.run_in_thread(waiter_provider, priority=PRIORITY_INTERACTIVE)
        self.wait_for_waiters(1)
        self.hold.set()
        for thread in (leader, waiter):
            thread.join(WAIT)
            self.assertFalse(thread.is_alive())
        self.assertEqual(leader_box["result"], [])
        self.assertEqual(leader_provider.last_search_status["status"], "budget_exhausted")
        self.assertEqual(len(waiter_box["result"]), 1)
        self.assertEqual(waiter_provider.last_search_status["status"], "ok")
        self.assertEqual(len(self.scrapes), 1)
        self.assertEqual(GoogleFlightsProvider.stats()["budget_refused_by_priority"], {PRIORITY_WATCH: 1})


# -- /api/trip-search: one search at a time --------------------------------------------------------------

class MockAPIHandler(TravelPlanAPIHandler):
    def __init__(self, request_bytes):
        self.client_address = ("127.0.0.1", 12345)
        self.rfile = BytesIO(request_bytes)
        self.wfile = BytesIO()
        self.raw_requestline = self.rfile.readline()
        self.parse_request()

    def log_message(self, format, *args):
        pass


def trip_get(path):
    handler = MockAPIHandler(f"GET {path} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode("utf-8"))
    handler.do_GET()
    raw = handler.wfile.getvalue()
    header_blob, body = raw.split(b"\r\n\r\n", 1)
    status = int(header_blob.decode("latin-1").split("\r\n")[0].split(" ")[1])
    return status, json.loads(body.decode("utf-8"))


TRIP_PATH = "/api/trip-search?origin=Atina&destination=Prag&depart_dates=2030-10-28"


class BlockingPlanner:
    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.block = True
        self.fail = False
        self.calls = 0

    def plan_trip(self, origin, destination, depart_dates, **kwargs):
        self.calls += 1
        if self.block:
            self.started.set()
            self.release.wait(WAIT)
        if self.fail:
            raise RuntimeError("engine broke")
        return {"query": {"origin": origin}, "options": [], "warnings": [], "budget_exhausted": False}


class TripSearchLockTests(unittest.TestCase):
    def setUp(self):
        self.planner = BlockingPlanner()
        patches = [
            mock.patch.object(server_v2, "trip_planner", self.planner),
            mock.patch.object(server_v2, "search_log", mock.Mock()),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def start_search(self):
        box = {}
        thread = threading.Thread(target=lambda: box.update(response=trip_get(TRIP_PATH)), daemon=True)
        thread.start()
        self.assertTrue(self.planner.started.wait(WAIT))
        return thread, box

    def test_second_search_is_busy_at_once_and_a_new_one_is_accepted_afterwards(self):
        thread, box = self.start_search()
        status, body = trip_get(TRIP_PATH)  # returns at once: the planner is still blocked
        self.assertEqual(status, 429)
        self.assertEqual(body["status"], "error")
        self.assertEqual(body["message"], server_v2.TRIP_SEARCH_BUSY_MESSAGE)
        self.assertIn("başka bir gezi araması", body["message"])
        self.assertEqual(self.planner.calls, 1, "the busy request did not reach the planner")
        self.planner.release.set()
        thread.join(WAIT)
        self.assertFalse(thread.is_alive())
        self.assertEqual(box["response"][0], 200)
        self.planner.block = False
        status, _ = trip_get(TRIP_PATH)
        self.assertEqual(status, 200)

    def test_lock_is_released_when_the_search_fails(self):
        self.planner.block = False
        self.planner.fail = True
        status, body = trip_get(TRIP_PATH)
        self.assertEqual(status, 500)
        self.planner.fail = False
        status, _ = trip_get(TRIP_PATH)
        self.assertEqual(status, 200)

    def test_invalid_request_is_still_a_400_while_a_search_runs(self):
        thread, _ = self.start_search()
        try:
            status, _ = trip_get("/api/trip-search?origin=Atina&destination=Prag&depart_dates=28.10.2030")
            self.assertEqual(status, 400)
        finally:
            self.planner.release.set()
            thread.join(WAIT)


if __name__ == "__main__":
    unittest.main()
