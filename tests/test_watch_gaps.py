"""Watch / alert gaps closed after Faz 1.

A. A round-trip classic watch with a return date gets a multimodal check: the planner searches the
   return too and the multimodal price is the cheapest outbound + return combination total.
B. An alert send that raises releases its claim like a failed Telegram send (all four call sites).
C. Web alert dedupe works however many alerts are stored (the alerts table keeps only ALERT_LIMIT).

No network: the real RouteEngine and TripPlanner with fake flight/ground providers, the real
DaemonTracker and AlertNotifier with Telegram mocked.
"""

import json
import logging
import os
import shutil
import tempfile
import unittest
from unittest import mock

from tests.test_faz0_alert_rearm import _Base as _TripBase
from tests.test_multimodal_daemon import SIDE_SEGMENTS, SIDE_TABLE, DirectProvider, RecordingNotifier
from tests.test_route_engine import DAY, flight, make_engine
from travel_engine import daemon_tracker
from travel_engine.daemon_tracker import DaemonTracker
from travel_engine.notifier import ALERT_LIMIT, AlertNotifier
from travel_engine.tracker import PriceTracker
from travel_engine.trip_planner import TripPlanner

RET = "2026-11-04"
DEDUPE_META_PREFIX = "alert_dedupe:"   # travel_engine.notifier.DEDUPE_META_PREFIX
# Return: one direct flight Barcelona -> Milano (the engine's direct search uses the city names).
RETURN_TABLE = {("Barcelona", "Milano", RET): [flight("Vueling", "18:00 – 19:40", 2000, "BCN ➔ MXP")]}
SIDE_OUT = 1500.0       # BGY -> GRO 1200 + RegioJet Girona -> Barcelona 300 (transfers free)
COMBO = SIDE_OUT + 2000.0


def _real_notifier(tmpdir, telegram=True):
    n = AlertNotifier(alerts_file=os.path.join(tmpdir, "alerts.json"),
                      config_file=os.path.join(tmpdir, "config.json"))
    if telegram:
        n.save_config("123456:TEST-TOKEN", "987654", True)
    return n


class _Classic(unittest.TestCase):
    """Classic watch with the real route engine; the direct (Google) price comes from DirectProvider."""

    TABLE = {**SIDE_TABLE, **RETURN_TABLE}

    def setUp(self):
        env_patch = mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": ""})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.tmpdir = tempfile.mkdtemp(prefix="watch_gaps_")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.tracker = PriceTracker(storage_path=os.path.join(self.tmpdir, "watches.json"))
        self.direct = DirectProvider(9000.0)
        self.engine, self.engine_flights, _, _ = make_engine(self.TABLE, SIDE_SEGMENTS)
        self.planner = TripPlanner(self.engine_flights, route_engine=self.engine)
        self.plan_calls = []
        real_plan = self.planner.plan_trip

        def recording_plan(*args, **kwargs):
            self.plan_calls.append(kwargs)
            return real_plan(*args, **kwargs)

        self.planner.plan_trip = recording_plan

    def make(self, notifier, **overrides):
        daemon = DaemonTracker(tracker=self.tracker, notifier=notifier, provider=self.direct,
                               trip_planner=self.planner, rail_provider=object())
        kwargs = dict(origin="Milano", destination="Barcelona", target_budget_try=6000.0,
                      departure_date=DAY, include_multimodal=True)
        kwargs.update(overrides)
        return daemon, self.tracker.add_watch(**kwargs)


# ---------------------------------------------------------------- A: round-trip classic multimodal

class RoundTripClassicMultimodalTests(_Classic):
    def test_round_trip_watch_alerts_on_the_cheapest_combination_total(self):
        notifier = RecordingNotifier()
        daemon, watch = self.make(notifier, trip_type="roundtrip", return_date=RET)
        res = daemon.scan_watch(watch)

        self.assertEqual(len(self.plan_calls), 1)
        call = self.plan_calls[0]
        self.assertEqual(call["depart_dates"], [DAY])
        self.assertEqual(call["return_dates"], [RET])
        self.assertEqual(call["flight_search_budget"], daemon_tracker.CLASSIC_MM_FLIGHT_BUDGET)
        self.assertEqual(call["max_stops"], daemon_tracker.CLASSIC_MM_MAX_STOPS)
        # The budget limits each direction's search on its own: at most twice the budget in total
        self.assertLessEqual(len(self.engine_flights.calls), 2 * daemon_tracker.CLASSIC_MM_FLIGHT_BUDGET)

        self.assertTrue(res["triggered"])
        self.assertEqual(len(notifier.multimodal), 1)
        alert = notifier.multimodal[0]
        self.assertEqual(alert["multimodal_price"], COMBO)
        self.assertEqual(alert["savings_vs_direct"], 9000.0 - COMBO)   # vs the round-trip direct price
        self.assertEqual(alert["target_budget"], 6000.0)
        self.assertEqual(alert["departure_date"], DAY)
        summary = alert["segments_summary"]
        self.assertTrue(summary.startswith("Gidiş-dönüş (gidiş + dönüş toplamı)"), summary)
        self.assertIn("✈️ Ryanair BGY→GRO", summary)
        self.assertIn("🚆 RegioJet Girona→Barcelona-Sants", summary)
        self.assertIn("✈️ Vueling BCN→MXP", summary)
        self.assertLess(summary.index("BGY→GRO"), summary.index("BCN→MXP"))
        self.assertEqual(watch.last_mm_alert_price, COMBO)

    def test_combination_total_matches_the_trip_watch_helper(self):
        notifier = RecordingNotifier()
        daemon, watch = self.make(notifier, trip_type="roundtrip", return_date=RET)
        daemon.scan_watch(watch)
        plan = self.planner.plan_trip(origin="Milano", destination="Barcelona", depart_dates=[DAY],
                                      return_dates=[RET], flight_search_budget=6, max_stops=1)
        expected = daemon_tracker._cheapest_roundtrip_option(plan)["true_total_try"]
        self.assertEqual(notifier.multimodal[0]["multimodal_price"], expected)

    def test_no_combination_means_no_alert(self):
        notifier = RecordingNotifier()
        daemon, watch = self.make(notifier, trip_type="roundtrip", return_date="2026-11-05")  # no return
        res = daemon.scan_watch(watch)
        self.assertEqual(self.plan_calls[0]["return_dates"], ["2026-11-05"])
        self.assertEqual(notifier.multimodal, [])
        self.assertFalse(res["triggered"])
        self.assertIsNone(watch.last_mm_alert_price)

    def test_dedupe_key_and_repeat_rule_are_the_classic_ones(self):
        notifier = RecordingNotifier()
        daemon, watch = self.make(notifier, trip_type="roundtrip", return_date=RET)
        daemon.scan_watch(watch)
        daemon.scan_watch(watch)   # same price: no second alert
        self.assertEqual(len(notifier.multimodal), 1)

    def test_one_way_and_dateless_round_trip_watches_plan_one_way(self):
        for overrides in ({"trip_type": "oneway", "return_date": RET},
                          {"trip_type": "roundtrip", "return_date": None}):
            self.plan_calls.clear()
            notifier = RecordingNotifier()
            daemon, watch = self.make(notifier, **overrides)
            daemon.scan_watch(watch)
            self.assertNotIn("return_dates", self.plan_calls[0], overrides)
            self.assertEqual([a["multimodal_price"] for a in notifier.multimodal], [SIDE_OUT], overrides)
            self.assertFalse(notifier.multimodal[0]["segments_summary"].startswith("Gidiş-dönüş"))


# ---------------------------------------------------------------- B: a send that raises

class _Raising:
    """Wraps a notifier method: raises on the calls listed in fail_on (1-based), else calls it."""

    def __init__(self, real, fail_on=(1,)):
        self.real = real
        self.fail_on = set(fail_on)
        self.calls = 0

    def __call__(self, **kwargs):
        self.calls += 1
        if self.calls in self.fail_on:
            raise RuntimeError("notifier exploded")
        return self.real(**kwargs)


class TripSendRaisesTests(_TripBase):
    def test_direct_send_that_raises_is_released_and_retried(self):
        notifier = _real_notifier(self.tmpdir)
        daemon = self.make_daemon(notifier)
        self.planner.direct_price = 9500.0
        self.planner.side_price = 8000.0        # side over 7000: direct alert only
        watch = self.make_watch()
        raising = _Raising(notifier.send_alert)
        with mock.patch.object(notifier, "send_alert", raising), \
                mock.patch.object(notifier, "_post_telegram", return_value=(True, "")):
            with self.assertLogs("DaemonTracker", level="ERROR") as logs:
                daemon.scan_watch(watch)
            self.assertNotIn("direct", watch.last_trip_alert or {})
            self.assertTrue(any("Traceback" in line for line in logs.output))   # logger.exception
            daemon.scan_watch(watch)            # same price: retried
            self.assertEqual(raising.calls, 2)
            self.assertEqual(watch.last_trip_alert, {"direct": 9500.0})

    def test_side_send_that_raises_restores_the_delivered_price(self):
        notifier = _real_notifier(self.tmpdir, telegram=False)   # web-only releases too
        daemon = self.make_daemon(notifier)
        self.planner.side_price = 6500.0
        watch = self.make_watch(direct_budget_try=None)
        raising = _Raising(notifier.send_multimodal_alert, fail_on=(2,))
        with mock.patch.object(notifier, "send_multimodal_alert", raising):
            daemon.scan_watch(watch)                    # 6500 delivered
            self.planner.side_price = 6000.0
            with self.assertLogs("DaemonTracker", level="ERROR"):
                daemon.scan_watch(watch)                # 6000 raises -> back to 6500
            self.assertEqual(watch.last_trip_alert, {"side": 6500.0})
            daemon.scan_watch(watch)                    # 6000 retried
        self.assertEqual(raising.calls, 3)
        self.assertEqual(watch.last_trip_alert, {"side": 6000.0})


class ClassicSendRaisesTests(_Classic):
    def test_flight_send_that_raises_does_not_abort_the_scan(self):
        notifier = RecordingNotifier()
        self.direct.price = 5000.0              # direct under the 6000 budget
        daemon, watch = self.make(notifier)
        raising = _Raising(notifier.send_alert)
        with mock.patch.object(notifier, "send_alert", raising):
            with self.assertLogs("DaemonTracker", level="ERROR") as logs:
                res = daemon.scan_watch(watch)
            self.assertTrue(any("Traceback" in line for line in logs.output))
            self.assertTrue(res["triggered"])
            self.assertIsNone(watch.last_alert_price)
            self.assertIsNone(watch.last_alert_at)
            # The scan went on: the multimodal check still ran and alerted
            self.assertEqual([a["multimodal_price"] for a in notifier.multimodal], [SIDE_OUT])
            daemon.scan_watch(watch)            # retried at the same price
        self.assertEqual(raising.calls, 2)
        self.assertEqual([a["current_price"] for a in notifier.direct], [5000.0])
        self.assertEqual(watch.last_alert_price, 5000.0)

    def test_multimodal_send_that_raises_is_released_and_retried(self):
        notifier = RecordingNotifier()
        daemon, watch = self.make(notifier)
        raising = _Raising(notifier.send_multimodal_alert)
        with mock.patch.object(notifier, "send_multimodal_alert", raising):
            with self.assertLogs("DaemonTracker", level="ERROR") as logs:
                res = daemon.scan_watch(watch)
            self.assertTrue(any("Traceback" in line for line in logs.output))
            self.assertTrue(res["triggered"])
            self.assertIsNone(watch.last_mm_alert_price)
            self.assertIsNone(watch.last_mm_alert_at)
            daemon.scan_watch(watch)
        self.assertEqual(raising.calls, 2)
        self.assertEqual([a["multimodal_price"] for a in notifier.multimodal], [SIDE_OUT])
        self.assertEqual(watch.last_mm_alert_price, SIDE_OUT)


# ---------------------------------------------------------------- C: dedupe beyond ALERT_LIMIT

class DedupeWindowTests(unittest.TestCase):
    def setUp(self):
        env_patch = mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": ""})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.tmpdir = tempfile.mkdtemp(prefix="watch_gaps_dedupe_")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.n = _real_notifier(self.tmpdir)

    def send(self, key, price=5000.0):
        return self.n.send_alert(origin="ATH", destination="PRG", current_price=price, target_budget=6000.0,
                                 airline="Aegean", duration="2 sa.", dedupe_key=key)

    def fill(self, count=ALERT_LIMIT):
        for i in range(count):
            self.send("", price=4000.0 + i)

    def keyed(self, key):
        return [a for a in self.n.get_alerts() if a.get("dedupe_key") == key]

    def test_retry_after_more_than_alert_limit_alerts_writes_no_second_web_alert(self):
        with mock.patch.object(self.n, "_post_telegram", return_value=(False, "HTTP 502")):
            first = self.send("watch:w1:flight:2026-10-28")
            self.fill()                                         # pushes the first alert out
            self.assertEqual(self.keyed("watch:w1:flight:2026-10-28"), [])
            retry = self.send("watch:w1:flight:2026-10-28", price=4900.0)
        self.assertEqual(retry["id"], first["id"])
        self.assertEqual(self.keyed("watch:w1:flight:2026-10-28"), [])   # no second web record
        self.assertEqual(len(self.n.get_alerts()), ALERT_LIMIT)

    def test_alert_still_stored_is_reused_with_its_read_flag(self):
        with mock.patch.object(self.n, "_post_telegram", return_value=(False, "x")):
            first = self.send("k")
            stored = self.keyed("k")[0]
            stored["read"] = True
            self.n._update_alert(stored)
            self.fill(ALERT_LIMIT - 1)                          # first alert is the oldest kept one
            retry = self.send("k", price=4500.0)
        kept = self.keyed("k")
        self.assertEqual(len(kept), 1)
        self.assertEqual(retry["id"], first["id"])
        self.assertTrue(kept[0]["read"])
        self.assertEqual(kept[0]["current_price"], 4500.0)

    def test_delivered_retry_ends_the_dedupe(self):
        with mock.patch.object(self.n, "_post_telegram", side_effect=[(False, "x"), (True, ""), (False, "x")]):
            first = self.send("k")
            self.send("k")                                      # delivered
            again = self.send("k")                              # a new alert (e.g. re-armed)
        self.assertNotEqual(again["id"], first["id"])
        self.assertEqual(len(self.keyed("k")), 2)

    def test_entries_live_in_meta_and_expire(self):
        with mock.patch.object(self.n, "_post_telegram", return_value=(False, "x")):
            first = self.send("k")
        meta = self.n._store.query("SELECT value FROM meta WHERE key = ?", (DEDUPE_META_PREFIX + "k",))
        self.assertEqual(json.loads(meta[0][0])["id"], first["id"])
        # Make the entry older than the TTL: it no longer dedupes, and the next write drops it
        old = json.dumps({"id": first["id"], "at": "2000-01-01T00:00:00+00:00"})
        with self.n._store.transaction() as conn:
            conn.execute("UPDATE meta SET value = ? WHERE key = ?", (old, DEDUPE_META_PREFIX + "k"))
        with self.n._store.transaction() as conn:
            conn.execute("DELETE FROM alerts")
        with mock.patch.object(self.n, "_post_telegram", return_value=(False, "x")):
            again = self.send("k")
        self.assertNotEqual(again["id"], first["id"])
        self.assertEqual(len(self.keyed("k")), 1)

    def test_clear_alerts_drops_the_entries(self):
        with mock.patch.object(self.n, "_post_telegram", return_value=(False, "x")):
            self.send("k")
            self.n.clear_alerts()
            self.send("k")
        self.assertEqual(len(self.keyed("k")), 1)
        rows = self.n._store.query("SELECT key FROM meta WHERE key LIKE ?", (DEDUPE_META_PREFIX + "%",))
        self.assertEqual(len(rows), 1)

    def test_alert_stored_before_the_entries_existed_is_still_reused(self):
        # An older database: an undelivered keyed alert in the alerts table and no meta entry
        legacy = {"id": "alert_legacy_1", "timestamp": "2026-10-01T00:00:00+00:00", "current_price": 5000.0,
                  "dedupe_key": "k", "telegram_attempted": True, "telegram_sent": False, "read": True}
        self.n._save_to_alerts_file(legacy)
        with mock.patch.object(self.n, "_post_telegram", return_value=(False, "x")):
            retry = self.send("k", price=4800.0)
        self.assertEqual(retry["id"], "alert_legacy_1")
        kept = self.keyed("k")
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["current_price"], 4800.0)
        self.assertTrue(kept[0]["read"])


if __name__ == "__main__":
    logging.basicConfig()
    unittest.main()
