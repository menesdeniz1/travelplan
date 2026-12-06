"""Faz 0 server fixes: cross-site GET guard, obilet schedule wiring, scan-loop error storm, watch number checks."""

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from io import BytesIO
from types import SimpleNamespace
from unittest import mock

import server_v2
from server_v2 import TravelPlanAPIHandler, _run_daemon_worker
from travel_engine.providers.obilet_schedule import ObiletScheduleProvider
from travel_engine.storage import Store
from travel_engine.tracker import PriceTracker


class MockAPIHandler(TravelPlanAPIHandler):
    def __init__(self, request_bytes):
        self.client_address = ("127.0.0.1", 12345)
        self.rfile = BytesIO(request_bytes)
        self.wfile = BytesIO()
        self.raw_requestline = self.rfile.readline()
        self.parse_request()

    def log_message(self, format, *args):
        pass


class NoNetworkFlightProvider:
    def search_flights(self, *args, **kwargs):
        return []


def _run(request_bytes, method):
    handler = MockAPIHandler(request_bytes)
    getattr(handler, f"do_{method}")()
    raw = handler.wfile.getvalue()
    header_blob, body = raw.split(b"\r\n\r\n", 1)
    status = int(header_blob.decode("latin-1").split("\r\n")[0].split(" ")[1])
    return status, body


def _get(path, extra_headers=None):
    headers = f"GET {path} HTTP/1.1\r\nHost: localhost:{server_v2.PORT}\r\n"
    for name, value in (extra_headers or {}).items():
        headers += f"{name}: {value}\r\n"
    return (headers + "\r\n").encode("utf-8")


def _post_json(path, body_text):
    body = body_text.encode("utf-8")
    headers = (f"POST {path} HTTP/1.1\r\nHost: localhost:{server_v2.PORT}\r\n"
               f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n")
    return headers.encode("utf-8") + body


def _reject_constant(name):
    raise ValueError(f"non-standard JSON constant: {name}")


class _IsolatedServer(unittest.TestCase):
    def setUp(self):
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        self.tracker = PriceTracker(storage_path=os.path.join(tmp_dir.name, "watches.json"))
        patches = [
            mock.patch.object(server_v2.route_engine, "flight_provider", NoNetworkFlightProvider()),
            mock.patch.object(server_v2, "tracker", self.tracker),
            mock.patch.object(server_v2.daemon_tracker, "scan_watch", lambda watch: None),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)


class CrossSiteGetTests(_IsolatedServer):
    """1. API GETs from other websites and other local ports are refused; header-less and same-origin requests work."""

    def test_foreign_origin_api_get_is_403(self):
        status, body = _run(_get("/api/clusters", {"Origin": "https://evil.example"}), "GET")
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body)["status"], "error")

    def test_sec_fetch_site_cross_site_api_get_is_403(self):
        # What an <img src="http://127.0.0.1:8085/api/trip-search?..."> on another site sends (no Origin)
        status, _ = _run(_get("/api/trip-search?origin=IST&destination=PRG",
                              {"Sec-Fetch-Site": "cross-site"}), "GET")
        self.assertEqual(status, 403)

    def test_requests_without_origin_or_fetch_metadata_still_pass(self):
        status, _ = _run(_get("/api/clusters"), "GET")
        self.assertEqual(status, 200)

    def test_sec_fetch_site_same_site_api_get_is_403(self):
        # A page on another localhost port is "same-site": it must not start searches either
        status, _ = _run(_get("/api/trip-search?origin=IST&destination=PRG",
                              {"Sec-Fetch-Site": "same-site"}), "GET")
        self.assertEqual(status, 403)

    def test_same_origin_and_none_pass(self):
        for value in ("same-origin", "none"):
            with self.subTest(value=value):
                status, _ = _run(_get("/api/clusters", {"Sec-Fetch-Site": value}), "GET")
                self.assertEqual(status, 200)

    def test_allowed_origin_passes(self):
        status, _ = _run(_get("/api/clusters", {"Origin": f"http://localhost:{server_v2.PORT}",
                                                "Sec-Fetch-Site": "same-origin"}), "GET")
        self.assertEqual(status, 200)

    def test_static_files_are_not_affected(self):
        for path in ("/", "/static/css/app.css", "/static/js/app.js"):
            with self.subTest(path=path):
                status, _ = _run(_get(path, {"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example"}),
                                 "GET")
                self.assertEqual(status, 200)


class ObiletScheduleWiringTests(unittest.TestCase):
    """2. The production ground provider carries the obilet schedule provider."""

    def test_rail_provider_has_obilet_schedule_provider(self):
        self.assertIsInstance(server_v2.rail_provider.obilet_schedule_provider, ObiletScheduleProvider)


class ScanErrorStormTests(unittest.TestCase):
    """3. A failing scan waits a full scan_interval before the next try."""

    def setUp(self):
        self.tracker = SimpleNamespace(watches={"w": SimpleNamespace(active=True)})
        self.daemon = mock.MagicMock()
        self.daemon.scan_all_watches.side_effect = RuntimeError("scraper down")
        self.t0 = datetime(2026, 11, 20, 12, 0)

    def _run_ticks(self, times, state_store=None):
        clock = iter(times)
        with mock.patch.dict(os.environ, {"TRAVELPLAN_PREFETCH": "0"}):
            _run_daemon_worker(
                tracker_inst=self.tracker,
                daemon_inst=self.daemon,
                now_fn=lambda: next(clock),
                initial_delay=0,
                tick_secs=0,
                scan_interval=3600,
                max_ticks=len(times),
                sleep_fn=lambda _: None,
                state_store=state_store,
            )

    def test_failing_scan_is_not_retried_every_tick(self):
        times = [self.t0 + timedelta(seconds=30 * i) for i in range(5)]
        self._run_ticks(times)
        self.assertEqual(self.daemon.scan_all_watches.call_count, 1)

    def test_failing_scan_is_retried_after_scan_interval(self):
        times = [self.t0, self.t0 + timedelta(minutes=30), self.t0 + timedelta(hours=1, seconds=1)]
        self._run_ticks(times)
        self.assertEqual(self.daemon.scan_all_watches.call_count, 2)

    def test_failing_scan_does_not_write_last_scan_meta(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = Store(os.path.join(tmp.name, "test.db"))
        self._run_ticks([self.t0], state_store=store)
        self.assertIsNone(store.get_meta("daemon:last_scan_at"))


class WatchNumberValidationTests(_IsolatedServer):
    """4. Non-finite or negative numbers are refused, so GET /api/watches stays valid JSON."""

    BASE = '"origin": "Istanbul", "destination": "Prague", "departure_date": "2026-12-20"'

    def _post(self, extra):
        return _run(_post_json("/api/watches", "{" + self.BASE + ", " + extra + "}"), "POST")

    def test_non_finite_or_negative_target_budget_is_400(self):
        for value in ("NaN", "Infinity", "-Infinity", '"nan"', '"inf"', "-5"):
            with self.subTest(value=value):
                status, body = self._post(f'"target_budget_try": {value}')
                self.assertEqual(status, 400)
                self.assertIn("Hedef bütçe", json.loads(body)["message"])
        self.assertEqual(self.tracker.watches, {})

    def test_non_finite_or_negative_current_price_is_400(self):
        for value in ("NaN", "Infinity", '"nan"', "-1"):
            with self.subTest(value=value):
                status, body = self._post(f'"target_budget_try": 5000, "current_price": {value}')
                self.assertEqual(status, 400)
                self.assertIn("Güncel fiyat", json.loads(body)["message"])
        self.assertEqual(self.tracker.watches, {})

    def test_valid_watch_keeps_get_watches_strict_json(self):
        status, _ = self._post('"target_budget_try": 5000, "current_price": 6200')
        self.assertEqual(status, 201)
        status, body = _run(_get("/api/watches"), "GET")
        self.assertEqual(status, 200)
        json.loads(body, parse_constant=_reject_constant)

    def test_include_multimodal_false_string_turns_it_off(self):
        status, body = self._post('"target_budget_try": 5000, "include_multimodal": "false"')
        self.assertEqual(status, 201)
        self.assertFalse(json.loads(body)["watch"]["include_multimodal"])

    def test_include_multimodal_defaults_to_on(self):
        status, body = self._post('"target_budget_try": 5000')
        self.assertEqual(status, 201)
        self.assertTrue(json.loads(body)["watch"]["include_multimodal"])


if __name__ == "__main__":
    unittest.main()
