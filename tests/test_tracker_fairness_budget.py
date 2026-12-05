"""O-5: fair watch scan order, quota counters refilled from the search log, no unit spent without a page.

No browser, no network, no sleeping: the flight provider is a fake, the pause between watch scans is
patched out, the search log lives in a temporary directory and the slot wait is 0 seconds.
"""
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

import server_v2
from tests.test_best_first import DAY
from travel_engine import search_log as search_log_module
from travel_engine.daemon_tracker import STATUS_QUOTA, DaemonTracker
from travel_engine.flight_cache import FlightCache, route_key
from travel_engine.google_budget import (
    PRIORITY_INTERACTIVE,
    PRIORITY_WATCH,
    GoogleBudgetGovernor,
    _current_priority,
    get_current_priority,
    reset_google_budget,
    set_current_priority,
)
from travel_engine.providers import google_flights_provider as gfp
from travel_engine.providers.google_flights_provider import GoogleFlightsProvider
from travel_engine.search_log import SearchLog
from travel_engine.tracker import PriceTracker


# -- (a) fair scan order ----------------------------------------------------------------------------------

class QuietNotifier:
    def send_alert(self, **kwargs):
        raise AssertionError("no alert expected")

    def send_multimodal_alert(self, **kwargs):
        raise AssertionError("no alert expected")


class UnitFlights:
    """A flight provider with a page quota of `units` searches; later searches are refused like Google's."""

    def __init__(self):
        self.units = 0
        self.searched = []
        self.by_priority = {}

    def stats(self):
        return {"budget_refused": sum(self.by_priority.values()),
                "budget_refused_by_priority": dict(self.by_priority)}

    def search_flights(self, origin="", destination="", departure_date="", return_date=None, trip_type="oneway"):
        if self.units <= 0:
            priority = get_current_priority()
            self.by_priority[priority] = self.by_priority.get(priority, 0) + 1
            return []
        self.units -= 1
        self.searched.append(destination)
        return []  # scanned, no flights


class FairOrderTests(unittest.TestCase):
    DESTINATIONS = ("BER", "PRG", "VIE")

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="fair_order_")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.tracker = PriceTracker(storage_path=os.path.join(self.tmpdir, "watches.json"))
        self.provider = UnitFlights()
        self.daemon = DaemonTracker(tracker=self.tracker, notifier=QuietNotifier(), provider=self.provider,
                                    rail_provider=mock.Mock(), now_fn=lambda: datetime(2026, 10, 1, 9, 0))
        self.watches = [
            self.tracker.add_watch("IST", dest, 1.0, departure_date=DAY, include_multimodal=False)
            for dest in self.DESTINATIONS
        ]
        self.stored_ids = list(self.tracker.watches)
        sleep = mock.patch("travel_engine.daemon_tracker.time.sleep")
        sleep.start()
        self.addCleanup(sleep.stop)

    def scan(self, units):
        self.provider.units = units
        self.provider.searched = []
        results = self.daemon.scan_all_watches()
        return results, list(self.provider.searched)

    def test_first_scanned_watch_changes_between_two_scans(self):
        first, searched_1 = self.scan(units=10)
        second, searched_2 = self.scan(units=10)
        self.assertEqual(len(searched_1), 3)
        self.assertEqual(len(searched_2), 3)
        self.assertNotEqual(first[0]["watch_id"], second[0]["watch_id"])
        self.assertNotEqual(searched_1[0], searched_2[0])
        self.assertEqual(list(self.tracker.watches), self.stored_ids, "stored order and ids unchanged")

    def test_one_unit_per_scan_scans_a_different_watch_each_time(self):
        first, searched_1 = self.scan(units=1)
        second, searched_2 = self.scan(units=1)
        third, searched_3 = self.scan(units=1)
        self.assertEqual(len(searched_1), 1)
        self.assertEqual(len(searched_2), 1)
        self.assertNotEqual(searched_1, searched_2, "two scans, two different watches")
        self.assertEqual(sorted(searched_1 + searched_2 + searched_3), sorted(self.DESTINATIONS),
                         "three scans of one unit reach all three watches")
        statuses = [r["status"] for r in first]
        self.assertEqual(statuses.count(STATUS_QUOTA), 2)
        self.assertEqual(list(self.tracker.watches), self.stored_ids)

    def test_quota_refused_watches_come_first_next_time(self):
        _, searched_1 = self.scan(units=2)
        _, searched_2 = self.scan(units=1)
        missing = (set(self.DESTINATIONS) - set(searched_1)).pop()
        self.assertEqual(searched_2, [missing])


    def test_review_scenario_two_units_then_enough(self):
        # 3 watches; scan 1 has 2 units (the third is refused), later scans have enough
        firsts = []
        for units in (2, 10, 10, 10, 10, 10):
            _, searched = self.scan(units=units)
            firsts.append(searched[0])
        for a, b in zip(firsts, firsts[1:]):
            self.assertNotEqual(a, b, firsts)
        self.assertEqual(firsts[:4], ["BER", "VIE", "PRG", "BER"])


class FairOrderModelTests(unittest.TestCase):
    """Every quota pattern over several full scans, 2-5 watches, on the queue of a DaemonTracker."""

    @staticmethod
    def daemon():
        return DaemonTracker(tracker=mock.Mock(), notifier=QuietNotifier(), provider=UnitFlights(),
                             rail_provider=mock.Mock())

    def run_pattern(self, daemon, watches, pattern):
        firsts, checked_per_scan = [], []
        for units in pattern:
            order = daemon._fair_order(watches)
            checked = [w.id for w in order[:units]]
            daemon._update_scan_queue([w.id for w in order], checked, order[0].id)
            firsts.append(order[0].id)
            checked_per_scan.append(set(checked))
        return firsts, checked_per_scan

    def test_first_never_repeats_and_nobody_starves(self):
        import itertools
        from types import SimpleNamespace
        for count in range(2, 6):
            watches = [SimpleNamespace(id=f"w{i}") for i in range(count)]
            scans = count + 1
            choices = sorted({0, 1, 2, count - 1, count})
            for pattern in itertools.product(choices, repeat=scans):
                firsts, checked = self.run_pattern(self.daemon(), watches, pattern)
                for a, b in zip(firsts, firsts[1:]):
                    self.assertNotEqual(a, b, (count, pattern, firsts))
                # Any `count` consecutive scans with at least one unit each reach every watch
                for start in range(scans - count + 1):
                    window = pattern[start:start + count]
                    if min(window) >= 1:
                        reached = set().union(*checked[start:start + count])
                        self.assertEqual(reached, {w.id for w in watches}, (count, pattern))

    def test_new_watches_come_first_and_deleted_ones_drop_out(self):
        from types import SimpleNamespace
        daemon = self.daemon()
        a, b, c = (SimpleNamespace(id=x) for x in "abc")
        self.run_pattern(daemon, [a, b], [2])
        self.assertEqual([w.id for w in daemon._fair_order([a, b, c])][0], "c")
        self.assertEqual([w.id for w in daemon._fair_order([b])], ["b"])


# -- (b) counters refilled from the search log ------------------------------------------------------------

NOW = datetime(2026, 11, 20, 14, 30, tzinfo=timezone.utc)


class SeedFromLogTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="budget_seed_")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.path = os.path.join(self.tmpdir, "search_log.db")

    def write(self, rows, at=NOW):
        log = SearchLog(self.path)
        with mock.patch.object(search_log_module, "_utc_now", return_value=at):
            for status, source, detail in rows:
                log.record("IST", "BER", DAY, status, 0, None, source=source, detail=detail)
        log.close()

    def open_log(self):
        log = SearchLog(self.path)
        self.addCleanup(log.close)
        return log

    @staticmethod
    def governor():
        return reset_google_budget(hourly_limit=60, daily_limit=300, clock=NOW.timestamp)

    def tearDown(self):
        reset_google_budget()

    def test_restart_counts_match_the_pages_in_the_log(self):
        pages = 4
        self.write([("ok", "google_flights", "cards=3")] * 2
                   + [("no_flights", "google_flights", ""), ("blocked", "google_flights_roundtrip", "return=x;")]
                   # no page loaded: these do not count
                   + [("budget_exhausted", "google_flights", "budget_exhausted"),
                      ("blocked_cooldown", "google_flights", ""), ("unavailable", "google_flights", ""),
                      ("error", "google_flights", "busy"), ("error", "google_flights_roundtrip", "return=x;busy"),
                      ("error", "google_flights", "busy: identical search still running")])
        governor = self.governor()
        self.assertTrue(governor.seed_from_log(self.open_log()))
        stats = governor.stats()
        self.assertEqual(stats["hourly_count"], pages)
        self.assertEqual(stats["daily_count"], pages)
        self.assertEqual(stats["hourly_remaining"], 60 - pages)
        # The log has no priority: only the totals are filled
        self.assertEqual(stats["hourly_by_kind"][PRIORITY_INTERACTIVE], 0)

    def test_earlier_hour_of_the_same_day_counts_only_for_the_day(self):
        self.write([("ok", "google_flights", "")] * 3)
        self.write([("ok", "google_flights", "")] * 2, at=NOW.replace(hour=9))
        self.write([("ok", "google_flights", "")] * 5, at=NOW.replace(day=19))  # yesterday (UTC)
        governor = self.governor()
        governor.seed_from_log(self.open_log())
        self.assertEqual(governor.stats()["hourly_count"], 3)
        self.assertEqual(governor.stats()["daily_count"], 5)

    def test_seeded_counts_hold_back_the_quota(self):
        self.write([("ok", "google_flights", "")] * 3)
        governor = GoogleBudgetGovernor(hourly_limit=4, daily_limit=300, clock=NOW.timestamp)
        governor.seed_from_log(self.open_log())
        self.assertTrue(governor.take(PRIORITY_INTERACTIVE))
        self.assertFalse(governor.take(PRIORITY_INTERACTIVE))

    def test_no_log_starts_from_zero(self):
        governor = self.governor()
        self.assertFalse(governor.seed_from_log(None))
        self.assertEqual(governor.stats()["hourly_count"], 0)
        self.assertEqual(governor.stats()["daily_count"], 0)

    def test_missing_log_file_through_the_server_is_zero_and_not_created(self):
        governor = self.governor()
        lazy = server_v2._LazySearchLog(self.path)
        with mock.patch.object(server_v2, "search_log", lazy):
            self.assertTrue(server_v2._seed_google_budget())
        self.assertEqual(governor.stats()["hourly_count"], 0)
        self.assertEqual(governor.stats()["daily_count"], 0)
        self.assertFalse(os.path.exists(self.path), "reading must not create the log")

    def test_server_start_fills_the_counters(self):
        self.write([("ok", "google_flights", "")] * 2)
        governor = self.governor()
        lazy = server_v2._LazySearchLog(self.path)
        with mock.patch.object(server_v2, "search_log", lazy):
            server_v2._seed_google_budget()
        lazy._opened().close()
        self.assertEqual(governor.stats()["hourly_count"], 2)

    def test_unreadable_log_keeps_zero_and_does_not_raise(self):
        broken = mock.Mock()
        broken.google_flight_pages_since.side_effect = RuntimeError("database is locked")
        governor = self.governor()
        self.assertFalse(governor.seed_from_log(broken))
        self.assertEqual(governor.stats()["hourly_count"], 0)
        with mock.patch.object(server_v2, "search_log", broken):
            self.assertFalse(server_v2._seed_google_budget())


# -- (c) no unit spent when no page follows ---------------------------------------------------------------

class SlotTimeoutRefundTests(unittest.TestCase):
    def setUp(self):
        patchers = [
            mock.patch.object(gfp, "PLAYWRIGHT_AVAILABLE", True),
            mock.patch.object(gfp, "BROWSER_SLOT_WAIT_SECS", 0.0),
            mock.patch.dict(os.environ, {"TRAVELPLAN_FLIGHT_CACHE": "off", "TRAVELPLAN_MAX_BROWSERS": "1"}),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        GoogleFlightsProvider.reset_shared_state()
        self.addCleanup(GoogleFlightsProvider.reset_shared_state)
        self.governor = reset_google_budget(hourly_limit=10, daily_limit=10)
        self.provider = GoogleFlightsProvider(min_interval_secs=0.0)
        self.scrape = mock.Mock(side_effect=AssertionError("no page may be loaded"))
        self.provider._run_scrape = self.scrape

    def search(self):
        return self.provider.search_flights(origin="IST", destination="BER", departure_date=DAY,
                                            return_date=None, trip_type="oneway")

    def test_slot_timeout_spends_no_unit(self):
        slots = gfp._browser_slots()
        self.assertTrue(slots.acquire(timeout=0))  # the only browser is busy
        try:
            for priority in (PRIORITY_INTERACTIVE, PRIORITY_WATCH):
                with self.subTest(priority=priority):
                    token = set_current_priority(priority)
                    try:
                        self.assertEqual(self.search(), [])
                    finally:
                        _current_priority.reset(token)
                    self.assertEqual(self.provider.last_search_status["detail"], "busy")
        finally:
            slots.release()
        stats = self.governor.stats()
        self.assertEqual(stats["hourly_count"], 0, "net units spent")
        self.assertEqual(stats["daily_count"], 0)
        self.assertEqual(stats["hourly_by_kind"][PRIORITY_WATCH], 0)
        self.assertEqual(stats["total_granted"], 0)
        self.assertEqual(stats["total_refunded"], 2)
        self.assertEqual(stats["total_refused"], 0, "a refund is not a refusal")
        self.assertEqual(GoogleFlightsProvider.stats()["budget_refused"], 0)
        self.scrape.assert_not_called()

    def test_page_after_a_free_slot_still_spends_one_unit(self):
        self.scrape.side_effect = lambda *a, **k: gfp._new_scrape_state()
        self.search()
        self.assertEqual(self.governor.stats()["hourly_count"], 1)
        self.assertEqual(self.governor.stats()["total_refunded"], 0)

    def test_refund_never_goes_below_zero(self):
        self.governor.refund(PRIORITY_WATCH)
        stats = self.governor.stats()
        self.assertEqual((stats["hourly_count"], stats["daily_count"], stats["hourly_by_kind"][PRIORITY_WATCH]),
                         (0, 0, 0))


class RefundWindowTests(unittest.TestCase):
    """A unit given back after its hour or day ended does not lower the new window's count."""

    def make(self, start):
        self.now = start.timestamp()
        return GoogleBudgetGovernor(hourly_limit=60, daily_limit=300, clock=lambda: self.now)

    def test_refund_in_the_same_windows_takes_the_unit_back(self):
        governor = self.make(datetime(2026, 11, 20, 10, 15, tzinfo=timezone.utc))
        taken = governor.take_at(PRIORITY_WATCH)
        self.assertIsNotNone(taken)
        governor.refund(PRIORITY_WATCH, taken_at=taken)
        stats = governor.stats()
        self.assertEqual((stats["hourly_count"], stats["daily_count"]), (0, 0))
        self.assertEqual(stats["hourly_by_kind"][PRIORITY_WATCH], 0)

    def test_hour_boundary(self):
        governor = self.make(datetime(2026, 11, 20, 10, 59, 59, tzinfo=timezone.utc))
        taken = governor.take_at(PRIORITY_WATCH)
        self.now = datetime(2026, 11, 20, 11, 0, 1, tzinfo=timezone.utc).timestamp()
        self.assertIsNotNone(governor.take_at(PRIORITY_INTERACTIVE))  # another search, new hour
        governor.refund(PRIORITY_WATCH, taken_at=taken)
        stats = governor.stats()
        self.assertEqual(stats["hourly_count"], 1, "the new hour keeps the other search's unit")
        self.assertEqual(stats["hourly_by_kind"][PRIORITY_INTERACTIVE], 1)
        self.assertEqual(stats["hourly_by_kind"][PRIORITY_WATCH], 0)
        self.assertEqual(stats["daily_count"], 1, "same day: the unit leaves the day count")
        self.assertEqual(stats["daily_by_kind"][PRIORITY_WATCH], 0)
        self.assertEqual(stats["daily_by_kind"][PRIORITY_INTERACTIVE], 1)

    def test_day_boundary(self):
        governor = self.make(datetime(2026, 11, 20, 23, 59, 59, tzinfo=timezone.utc))
        taken = governor.take_at(PRIORITY_WATCH)
        self.now = datetime(2026, 11, 21, 0, 0, 1, tzinfo=timezone.utc).timestamp()
        self.assertIsNotNone(governor.take_at(PRIORITY_WATCH))
        governor.refund(PRIORITY_WATCH, taken_at=taken)
        stats = governor.stats()
        self.assertEqual((stats["hourly_count"], stats["daily_count"]), (1, 1))
        self.assertEqual(stats["hourly_by_kind"][PRIORITY_WATCH], 1)
        self.assertEqual(stats["daily_by_kind"][PRIORITY_WATCH], 1)
        self.assertEqual(stats["total_refunded"], 1)

    def test_refused_take_at_is_none_and_take_still_returns_bools(self):
        governor = GoogleBudgetGovernor(hourly_limit=1, daily_limit=10, clock=lambda: 0.0)
        self.assertEqual(governor.take_at(PRIORITY_INTERACTIVE), 0.0, "time 0 is a grant, not a refusal")
        self.assertIsNone(governor.take_at(PRIORITY_INTERACTIVE))
        self.assertIs(governor.take(PRIORITY_INTERACTIVE), False)


class CacheFilledDuringSlotWaitTests(unittest.TestCase):
    """Another process (standalone tracker) cached the result while this search waited for its slot."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="slot_recheck_")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        cache_path = os.path.join(self.tmpdir, "flight_cache.db")
        patchers = [
            mock.patch.object(gfp, "PLAYWRIGHT_AVAILABLE", True),
            mock.patch.dict(os.environ, {"TRAVELPLAN_FLIGHT_CACHE": cache_path}),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        GoogleFlightsProvider.reset_shared_state()
        self.addCleanup(GoogleFlightsProvider.reset_shared_state)
        self.governor = reset_google_budget(hourly_limit=10, daily_limit=10)
        self.store = FlightCache(cache_path)
        self.provider = GoogleFlightsProvider(min_interval_secs=0.0, flight_cache=self.store)
        self.scrape = mock.Mock(side_effect=AssertionError("no page may be loaded"))
        self.provider._run_scrape = self.scrape

    def test_result_cached_meanwhile_is_used_and_the_unit_given_back(self):
        card = {"airline": "X", "times": "10:00 – 12:00", "total_price_try": 1000.0, "duration": "2 sa.",
                "airports": "IST ➔ BER", "is_direct": True, "stops": "Aktarmasız"}
        real_slots = gfp._browser_slots()
        store, route = self.store, route_key("IST", "BER", "oneway")

        class OtherProcessWritesDuringWait:
            capacity = real_slots.capacity

            def acquire(self, timeout=None, priority=None):
                store.put_results(route, DAY, "ok", [card])
                return real_slots.acquire(timeout=timeout, priority=priority)

            def release(self):
                real_slots.release()

        with mock.patch.object(gfp, "_browser_slots", return_value=OtherProcessWritesDuringWait()):
            result = self.provider.search_flights(origin="IST", destination="BER", departure_date=DAY,
                                                  return_date=None, trip_type="oneway")
        self.assertEqual(len(result), 1)
        self.scrape.assert_not_called()
        self.assertEqual(self.governor.stats()["hourly_count"], 0)
        self.assertEqual(real_slots.active, 0, "the slot was released")


if __name__ == "__main__":
    unittest.main()
