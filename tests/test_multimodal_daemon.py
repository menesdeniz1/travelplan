"""Classic watches (no trip_query): the multimodal check runs on the route engine through TripPlanner.

No network: fake flight and ground providers, the real RouteEngine and TripPlanner, the real DaemonTracker.
The direct-flight scan uses its own fake provider so each test sets the direct price independently of the
side route the engine finds (Milano -> Barcelona: Ryanair BGY -> GRO 1200 + RegioJet Girona -> Barcelona 300,
transfers free with FakeCosts, so the side route costs 1500).
"""

import os
import shutil
import tempfile
import unittest
from unittest import mock

from tests.test_route_engine import DAY, flight, make_engine, seg
from travel_engine.daemon_tracker import DaemonTracker
from travel_engine.models import TripWatch
from travel_engine.notifier import AlertNotifier
from travel_engine.storage import DB_ENV_VAR
from travel_engine.tracker import PriceTracker
from travel_engine.trip_planner import TripPlanner

SIDE_TABLE = {
    ("BGY", "GRO", DAY): [flight("Ryanair", "07:00 – 08:20", 1200, "BGY ➔ GRO")],
}
SIDE_SEGMENTS = {("Girona", "Barcelona"): [seg("Girona", "Barcelona-Sants", "10:00", 60, 300)]}
SIDE_PRICE = 1500.0


class RecordingNotifier:
    """AlertNotifier stand-in: records send_alert / send_multimodal_alert calls (web-only, no Telegram)."""

    def __init__(self):
        self.config = {"notifications_enabled": False}
        self.direct = []
        self.multimodal = []

    def telegram_enabled(self):
        return False

    def send_alert(self, **kwargs):
        self.direct.append(kwargs)
        return {"type": "flight", **kwargs}

    def send_multimodal_alert(self, **kwargs):
        self.multimodal.append(kwargs)
        return {"type": "multimodal", "current_price": kwargs["multimodal_price"], **kwargs}


class DirectProvider:
    """The classic scan's direct flight search: one Milano -> Barcelona flight at self.price."""

    def __init__(self, price):
        self.price = price
        self.calls = []

    def search_flights(self, origin, destination, departure_date, return_date=None, trip_type="oneway"):
        self.calls.append((origin, destination, departure_date))
        return [flight("Iberia", "08:00 – 10:10", self.price, "MXP ➔ BCN")]


class _ClassicBase(unittest.TestCase):
    def setUp(self):
        env_patch = mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": ""})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.tmpdir = tempfile.mkdtemp(prefix="classic_mm_")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.tracker = PriceTracker(storage_path=os.path.join(self.tmpdir, "watches.json"))
        self.direct = DirectProvider(9000.0)
        self.engine, self.engine_flights, _, _ = make_engine(SIDE_TABLE, SIDE_SEGMENTS)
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


class ClassicMultimodalAlertTests(_ClassicBase):
    def test_side_route_under_budget_sends_multimodal_alert(self):
        notifier = RecordingNotifier()
        daemon, watch = self.make(notifier)
        res = daemon.scan_watch(watch)

        self.assertTrue(res["triggered"])
        self.assertEqual(notifier.direct, [])           # direct 9000 is over the 6000 budget
        self.assertEqual(len(notifier.multimodal), 1)
        alert = notifier.multimodal[0]
        self.assertEqual(alert["multimodal_price"], SIDE_PRICE)
        self.assertEqual(alert["savings_vs_direct"], 9000.0 - SIDE_PRICE)
        self.assertEqual(alert["target_budget"], 6000.0)
        self.assertEqual(alert["departure_date"], DAY)
        self.assertEqual((alert["origin"], alert["destination"]), ("Milano", "Barcelona"))
        self.assertIn("✈️ Ryanair BGY→GRO", alert["segments_summary"])
        self.assertIn("🚆 RegioJet Girona→Barcelona-Sants", alert["segments_summary"])
        self.assertRegex(alert["journey_duration_str"], r"^\d+ sa\. \d+ dk\.$")
        self.assertEqual(alert["route_id"], "")
        # The route engine searched the side route on the departure date only
        self.assertEqual([c["depart_dates"] for c in self.plan_calls], [[DAY]])
        self.assertIn(("BGY", "GRO", DAY), self.engine_flights.calls)
        self.assertEqual(watch.last_mm_alert_price, SIDE_PRICE)

    def test_savings_rule_alerts_over_budget_when_direct_is_much_dearer(self):
        notifier = RecordingNotifier()
        daemon, watch = self.make(notifier, target_budget_try=1000.0)   # 1500 is over the budget
        res = daemon.scan_watch(watch)
        self.assertTrue(res["triggered"])
        self.assertEqual(len(notifier.multimodal), 1)
        self.assertEqual(notifier.multimodal[0]["savings_vs_direct"], 7500.0)

    def test_small_saving_over_budget_does_not_alert(self):
        notifier = RecordingNotifier()
        self.direct.price = 2400.0      # saves 900 TRY: under the 1000 TRY rule
        daemon, watch = self.make(notifier, target_budget_try=1000.0)
        res = daemon.scan_watch(watch)
        self.assertFalse(res["triggered"])
        self.assertEqual(notifier.multimodal, [])
        self.assertIsNone(watch.last_mm_alert_price)

    def test_same_price_does_not_alert_twice(self):
        notifier = RecordingNotifier()
        daemon, watch = self.make(notifier)
        daemon.scan_watch(watch)
        daemon.scan_watch(watch)
        self.assertEqual(len(notifier.multimodal), 1)

    def test_rearms_when_the_price_leaves_the_alert_condition(self):
        notifier = RecordingNotifier()
        daemon, watch = self.make(notifier)
        daemon.scan_watch(watch)                         # alert at 1500
        watch.target_budget_try = 1000.0
        self.direct.price = 2400.0                       # 1500 over budget, saves only 900: re-arm
        daemon.scan_watch(watch)
        self.assertIsNone(watch.last_mm_alert_price)
        watch.target_budget_try = 6000.0
        self.direct.price = 9000.0
        daemon.scan_watch(watch)                         # the same 1500 alerts again
        self.assertEqual([a["multimodal_price"] for a in notifier.multimodal], [SIDE_PRICE, SIDE_PRICE])

    def test_include_multimodal_false_skips_the_route_engine(self):
        notifier = RecordingNotifier()
        daemon, watch = self.make(notifier, include_multimodal=False)
        daemon.scan_watch(watch)
        self.assertEqual(self.plan_calls, [])
        self.assertEqual(notifier.multimodal, [])

    def test_without_trip_planner_only_the_direct_scan_runs(self):
        notifier = RecordingNotifier()
        daemon = DaemonTracker(tracker=self.tracker, notifier=notifier, provider=self.direct,
                               rail_provider=object())
        watch = self.tracker.add_watch(origin="Milano", destination="Barcelona", target_budget_try=9500.0,
                                       departure_date=DAY, include_multimodal=True)
        res = daemon.scan_watch(watch)
        self.assertTrue(res["triggered"])
        self.assertEqual(len(notifier.direct), 1)
        self.assertEqual(notifier.multimodal, [])

    def test_planner_error_keeps_the_direct_result(self):
        notifier = RecordingNotifier()
        daemon, watch = self.make(notifier, target_budget_try=9500.0)
        self.planner.plan_trip = mock.Mock(side_effect=RuntimeError("engine down"))
        res = daemon.scan_watch(watch)
        self.assertEqual(res["current_price"], 9000.0)
        self.assertEqual(len(notifier.direct), 1)
        self.assertEqual(notifier.multimodal, [])

    def test_unknown_price_side_route_is_handled_like_trip_watches(self):
        # The trip-watch rule (_option_price): an option with an unknown ticket price has no usable total
        notifier = RecordingNotifier()
        daemon, watch = self.make(notifier)
        option = {"kind": "side_route", "true_total_try": 500.0, "unknown_price_legs": 1,
                  "duration_mins": 300, "legs": []}
        self.planner.plan_trip = mock.Mock(return_value={"options": [option], "cheapest_side_route": option})
        daemon.scan_watch(watch)
        self.assertEqual(notifier.multimodal, [])

    def test_unknown_extras_are_noted_in_the_alert(self):
        notifier = RecordingNotifier()
        daemon, watch = self.make(notifier)
        option = {"kind": "side_route", "true_total_try": 1500.0, "unknown_price_legs": 0,
                  "unknown_price_parts": ["transfers"], "duration_mins": 300, "legs": []}
        self.planner.plan_trip = mock.Mock(return_value={"options": [option], "cheapest_side_route": option})
        daemon.scan_watch(watch)
        self.assertEqual(len(notifier.multimodal), 1)
        self.assertIn("transfer", notifier.multimodal[0]["note"])

    def test_option_kind_is_passed_to_the_notifier(self):
        notifier = RecordingNotifier()
        daemon, watch = self.make(notifier)
        daemon.scan_watch(watch)
        self.assertEqual(notifier.multimodal[0]["option_kind"], "side_route")

    def test_notifier_with_a_fixed_signature_does_not_get_option_kind(self):
        class FixedSignatureNotifier(RecordingNotifier):
            def send_multimodal_alert(self, origin, destination, multimodal_price, target_budget,
                                      savings_vs_direct, journey_duration_str, segments_summary,
                                      departure_date="", route_id="", note=""):
                kwargs = dict(origin=origin, destination=destination, multimodal_price=multimodal_price)
                self.multimodal.append(kwargs)
                return {"type": "multimodal", "current_price": multimodal_price}

        notifier = FixedSignatureNotifier()
        daemon, watch = self.make(notifier)
        res = daemon.scan_watch(watch)
        self.assertTrue(res["triggered"])
        self.assertEqual([a["multimodal_price"] for a in notifier.multimodal], [SIDE_PRICE])
        self.assertEqual(watch.last_mm_alert_price, SIDE_PRICE)

    def test_real_notifier_uses_the_side_route_hint(self):
        notifier = _real_notifier(self.tmpdir, telegram=True)
        daemon, watch = self.make(notifier)
        with mock.patch.object(notifier, "_post_telegram", return_value=(True, "")) as post:
            daemon.scan_watch(watch)
        text = post.call_args[0][0]
        self.assertIn("Uçuş ve kara yolu aşamaları ayrı ayrı biletlenir", text)


def _real_notifier(tmpdir, telegram):
    notifier = AlertNotifier(alerts_file=os.path.join(tmpdir, "alerts.json"),
                             config_file=os.path.join(tmpdir, "config.json"))
    if telegram:
        notifier.save_config("123456:TEST-TOKEN", "987654", True)
    return notifier


class ClassicMultimodalTelegramRetryTests(_ClassicBase):
    def test_failed_telegram_send_is_retried_next_scan(self):
        notifier = _real_notifier(self.tmpdir, telegram=True)
        daemon, watch = self.make(notifier)
        with mock.patch.object(notifier, "_post_telegram",
                               side_effect=[(False, "HTTP 502"), (True, "")]) as post:
            daemon.scan_watch(watch)
            self.assertIsNone(watch.last_mm_alert_price)          # not delivered: claim released
            daemon.scan_watch(watch)                              # retried at the same price
            self.assertEqual(watch.last_mm_alert_price, SIDE_PRICE)
            daemon.scan_watch(watch)                              # delivered: not again
        self.assertEqual(post.call_count, 2)
        alerts = [a for a in notifier.get_alerts() if a.get("type") == "multimodal"]
        self.assertEqual(len(alerts), 1)                          # one web alert, reused by the retry
        self.assertEqual(alerts[0]["current_price"], SIDE_PRICE)


class TripWatchModelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="travelplan_daemon_")
        self.addCleanup(tmp.cleanup)
        self.test_storage = os.path.join(tmp.name, "test_watches_daemon.json")
        env = mock.patch.dict(os.environ, {DB_ENV_VAR: os.path.join(tmp.name, "travelplan.db")})
        env.start()
        self.addCleanup(env.stop)
        self.tracker = PriceTracker(storage_path=self.test_storage)

    def test_tripwatch_include_multimodal_attribute(self):
        watch = TripWatch(
            id="watch_test_1",
            origin="Athens",
            destination="Prague",
            target_budget_try=6000.0,
            departure_date="2026-10-25"
        )
        self.assertTrue(getattr(watch, "include_multimodal", True))
        data = watch.to_dict()
        self.assertIn("include_multimodal", data)
        self.assertTrue(data["include_multimodal"])

    def test_tracker_persists_and_reloads_include_multimodal(self):
        w = self.tracker.add_watch(
            origin="Athens",
            destination="Prague",
            target_budget_try=5000.0,
            include_multimodal=False
        )
        self.assertFalse(w.include_multimodal)

        # Reload in a new tracker instance
        new_tracker = PriceTracker(storage_path=self.test_storage)
        reloaded_watch = new_tracker.get_watch(w.id)
        self.assertIsNotNone(reloaded_watch)
        self.assertFalse(reloaded_watch.include_multimodal)


if __name__ == "__main__":
    unittest.main()
