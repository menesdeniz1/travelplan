"""Fixes from the 6 December 2026 code review: watch rules, ids and validation, the trip-search lock,
same-site GETs, live-flight errors, Telegram flags, failed watch saves and malformed Host headers."""

import json
import os
import tempfile
import threading
import unittest
from io import BytesIO
from unittest import mock

import server_v2
from server_v2 import TravelPlanAPIHandler
from travel_engine import daemon_tracker as daemon_module
from travel_engine.tracker import PriceTracker


class _Handler(TravelPlanAPIHandler):
    def __init__(self, request_bytes):
        self.client_address = ("127.0.0.1", 12345)
        self.rfile = BytesIO(request_bytes)
        self.wfile = BytesIO()
        self.raw_requestline = self.rfile.readline()
        self.parse_request()


def _split(raw: bytes):
    header, body = raw.decode("utf-8").split("\r\n\r\n", 1)
    return int(header.split(" ")[1]), json.loads(body)


class _NoNetworkFlights:
    def search_flights(self, *args, **kwargs):
        return []


class _ServerCase(unittest.TestCase):
    def setUp(self):
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        self.tracker = PriceTracker(storage_path=os.path.join(tmp_dir.name, "watches.json"))
        patches = [
            mock.patch.object(server_v2, "tracker", self.tracker),
            mock.patch.object(server_v2, "google_flights_provider", _NoNetworkFlights()),
            mock.patch.object(server_v2.daemon_tracker, "scan_watch", lambda watch: None),
            mock.patch.object(server_v2.notifier, "save_config"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _get(self, path, headers=None, host="localhost"):
        extra = "".join(f"{k}: {v}\r\n" for k, v in (headers or {}).items())
        handler = _Handler(f"GET {path} HTTP/1.1\r\nHost: {host}\r\n{extra}\r\n".encode("utf-8"))
        handler.do_GET()
        return handler.wfile.getvalue()

    def _post(self, path, payload):
        body = json.dumps(payload).encode("utf-8")
        head = (f"POST {path} HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\n"
                f"Content-Length: {len(body)}\r\n\r\n").encode("utf-8")
        handler = _Handler(head + body)
        handler.do_POST()
        return _split(handler.wfile.getvalue())


class WatchRuleKeysTests(unittest.TestCase):
    def test_schengen_and_per_stop_dates_reach_the_planner(self):
        for key in ("schengen_single_entry", "via_on_date", "return_via_on_date"):
            with self.subTest(key=key):
                self.assertIn(key, daemon_module.TRIP_QUERY_KEYS)

    def test_trip_watch_scan_passes_the_schengen_rule(self):
        seen = {}

        class Planner:
            def plan_trip(self, **kwargs):
                seen.update(kwargs)
                return {"options": []}

        with tempfile.TemporaryDirectory() as tmp:
            tracker = PriceTracker(storage_path=os.path.join(tmp, "watches.json"))
            watch = tracker.add_watch("IST", "PRG", 0.0, trip_query={
                "depart_dates": ["2030-10-28"], "schengen_single_entry": True,
                "via_on_date": {"Selanik": "2030-10-28"},
            })
            daemon = daemon_module.DaemonTracker(tracker=tracker, notifier=mock.Mock(),
                                                 provider=_NoNetworkFlights(), trip_planner=Planner(),
                                                 rail_provider=mock.Mock())
            daemon.scan_watch(watch)
        self.assertIs(seen.get("schengen_single_entry"), True)
        self.assertEqual(seen.get("via_on_date"), {"Selanik": "2030-10-28"})


class WatchIdTests(unittest.TestCase):
    def test_two_watches_on_one_route_in_the_same_second_both_stay(self):
        with tempfile.TemporaryDirectory() as tmp:
            tracker = PriceTracker(storage_path=os.path.join(tmp, "watches.json"))
            with mock.patch("travel_engine.tracker.datetime") as dt:
                dt.now.return_value.timestamp.return_value = 1_800_000_000
                first = tracker.add_watch("IST", "PRG", 1000.0)
                second = tracker.add_watch("IST", "PRG", 2000.0)
            self.assertNotEqual(first.id, second.id)
            self.assertEqual(len(tracker.watches), 2)

    def test_failed_save_does_not_keep_the_watch(self):
        with tempfile.TemporaryDirectory() as tmp:
            tracker = PriceTracker(storage_path=os.path.join(tmp, "watches.json"))
            with mock.patch.object(tracker, "save", return_value=False):
                with self.assertRaises(RuntimeError):
                    tracker.add_watch("IST", "PRG", 1000.0)
            self.assertEqual(tracker.watches, {})

    def test_save_reports_success_and_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            tracker = PriceTracker(storage_path=os.path.join(tmp, "watches.json"))
            self.assertTrue(tracker.save())
            with mock.patch.object(tracker._store, "transaction", side_effect=OSError("locked")):
                self.assertFalse(tracker.save())


class WatchEndpointTests(_ServerCase):
    def _watch(self, **extra):
        payload = {"origin": "IST", "destination": "PRG", "target_budget_try": 5000.0}
        payload.update(extra)
        return self._post("/api/watches", payload)

    def test_malformed_departure_date_is_400(self):
        status, body = self._watch(departure_date="28.10.2026")
        self.assertEqual(status, 400)
        self.assertEqual(self.tracker.watches, {})
        self.assertIn("Tarih", body["message"])

    def test_malformed_return_date_is_400(self):
        status, _ = self._watch(departure_date="2030-10-28", return_date="2030-02-30", trip_type="roundtrip")
        self.assertEqual(status, 400)

    def test_unknown_trip_type_is_400(self):
        status, _ = self._watch(departure_date="2030-10-28", trip_type="multicity")
        self.assertEqual(status, 400)

    def test_valid_and_blank_dates_are_accepted(self):
        status, body = self._watch(departure_date="2030-10-28", return_date=None, trip_type="oneway")
        self.assertEqual(status, 201)
        self.assertEqual(body["watch"]["departure_date"], "2030-10-28")
        status, _ = self._watch(departure_date="", return_date="")
        self.assertEqual(status, 201)

    def test_watch_that_could_not_be_stored_is_500(self):
        with mock.patch.object(self.tracker, "save", return_value=False):
            status, body = self._watch(departure_date="2030-10-28")
        self.assertEqual(status, 500)
        self.assertEqual(body["status"], "error")
        self.assertEqual(self.tracker.watches, {})


class PriceHistoryDaysTests(_ServerCase):
    def _history(self, days):
        return _split(self._get(f"/api/price-history?origin=IST&destination=PRG&departure_date=2030-10-28&days={days}"))

    def test_out_of_range_days_is_400(self):
        for days in (0, -3, server_v2.PRICE_HISTORY_MAX_DAYS + 1, 1_000_000):
            with self.subTest(days=days):
                status, _ = self._history(days)
                self.assertEqual(status, 400)

    def test_days_in_range_pass(self):
        status, body = self._history(30)
        self.assertEqual(status, 200)
        self.assertEqual(body["days_range"], 30)


class TourExploreLockTests(_ServerCase):
    def test_tour_explore_answers_busy_while_a_trip_search_runs(self):
        self.assertTrue(server_v2._trip_search_lock.acquire(blocking=False))
        try:
            with mock.patch("travel_engine.tour_explore.explore_tour") as explore:
                status, body = _split(self._get("/api/tour-explore?origin=IST&destination=PRG&depart_dates=2030-10-28"))
            explore.assert_not_called()
        finally:
            server_v2._trip_search_lock.release()
        self.assertEqual(status, 429)
        self.assertEqual(body["error"], "busy")

    def test_tour_explore_holds_the_lock_and_releases_it(self):
        held = threading.Event()

        def explore(**kwargs):
            if server_v2._trip_search_lock.locked():
                held.set()
            raise RuntimeError("boom")

        with mock.patch("travel_engine.tour_explore.explore_tour", side_effect=explore):
            status, _ = _split(self._get("/api/tour-explore?origin=IST&destination=PRG&depart_dates=2030-10-28"))
        self.assertEqual(status, 500)
        self.assertTrue(held.is_set())
        self.assertFalse(server_v2._trip_search_lock.locked())


class LiveFlightsErrorTests(_ServerCase):
    def test_search_failure_is_a_json_500(self):
        provider = mock.Mock()
        provider.search_flights.side_effect = RuntimeError("browser failed")
        with mock.patch.object(server_v2, "google_flights_provider", provider):
            status, body = _split(self._get(
                "/api/live-flights?origin=IST&destination=PRG&departure_date=2030-10-28&trip_type=oneway"))
        self.assertEqual(status, 500)
        self.assertEqual(body["status"], "error")


class TelegramFlagTests(_ServerCase):
    def test_string_false_turns_notifications_off(self):
        status, _ = self._post("/api/settings/telegram", {"bot_token": "", "chat_id": "", "enabled": "false"})
        self.assertEqual(status, 200)
        self.assertIs(server_v2.notifier.save_config.call_args[0][2], False)

    def test_unknown_flag_value_is_400(self):
        status, _ = self._post("/api/settings/telegram", {"bot_token": "", "chat_id": "", "enabled": "maybe"})
        self.assertEqual(status, 400)
        server_v2.notifier.save_config.assert_not_called()

    def test_booleans_still_work(self):
        status, _ = self._post("/api/settings/telegram", {"bot_token": "", "chat_id": "", "enabled": True})
        self.assertEqual(status, 200)
        self.assertIs(server_v2.notifier.save_config.call_args[0][2], True)


class MalformedHostTests(_ServerCase):
    def test_unclosed_ipv6_bracket_is_403(self):
        status, _ = _split(self._get("/api/clusters", host="[::1"))
        self.assertEqual(status, 403)


if __name__ == "__main__":
    unittest.main()
