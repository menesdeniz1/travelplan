"""Trip watch alerts: retry after a failed Telegram send, and re-arm after the price goes over budget."""
import os
import shutil
import tempfile
import unittest
from unittest import mock

from tests.test_trip_watches import FakeNotifier, FakePlanner, OUTBOUND_QUERY, RecordingProvider
from travel_engine.daemon_tracker import DaemonTracker
from travel_engine.notifier import AlertNotifier
from travel_engine.tracker import PriceTracker


class _Base(unittest.TestCase):
    def setUp(self):
        env_patch = mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": ""})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.tmpdir = tempfile.mkdtemp(prefix="faz0_rearm_")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.tracker = PriceTracker(storage_path=os.path.join(self.tmpdir, "watches.json"))
        self.planner = FakePlanner()
        self.provider = RecordingProvider()

    def make_daemon(self, notifier):
        return DaemonTracker(tracker=self.tracker, notifier=notifier, provider=self.provider,
                             trip_planner=self.planner)

    def make_watch(self, **overrides):
        kwargs = dict(origin="ATH", destination="PRG", target_budget_try=7000.0, direct_budget_try=10000.0,
                      trip_query=dict(OUTBOUND_QUERY), include_multimodal=False)
        kwargs.update(overrides)
        return self.tracker.add_watch(**kwargs)


class TestTelegramFailureRetry(_Base):
    def make_notifier(self, telegram):
        n = AlertNotifier(alerts_file=os.path.join(self.tmpdir, "alerts.json"),
                          config_file=os.path.join(self.tmpdir, "config.json"))
        if telegram:
            n.save_config("123456:TEST-TOKEN", "987654", True)
        return n

    def test_failed_direct_send_is_retried_then_not_repeated(self):
        notifier = self.make_notifier(telegram=True)
        daemon = self.make_daemon(notifier)
        self.planner.direct_price = 9500.0   # direct under 10000
        self.planner.side_price = 8000.0     # side over 7000 -> no side alert
        watch = self.make_watch()

        with mock.patch.object(notifier, "_post_telegram",
                               side_effect=[(False, "HTTP 502"), (True, "")]) as post:
            first = daemon.scan_watch(watch)
            self.assertFalse(first["alerts"][0]["telegram_sent"])
            self.assertNotIn("direct", watch.last_trip_alert or {})

            second = daemon.scan_watch(watch)   # same price -> retried
            self.assertEqual(post.call_count, 2)
            self.assertTrue(second["alerts"][0]["telegram_sent"])
            self.assertEqual(watch.last_trip_alert, {"direct": 9500.0})

            third = daemon.scan_watch(watch)    # delivered -> not sent again
            self.assertEqual(post.call_count, 2)
            self.assertEqual(third["alerts"], [])

    def test_failed_side_send_is_retried_and_restores_previous_claim(self):
        notifier = self.make_notifier(telegram=True)
        daemon = self.make_daemon(notifier)
        self.planner.side_price = 6500.0
        watch = self.make_watch(direct_budget_try=None)

        with mock.patch.object(notifier, "_post_telegram",
                               side_effect=[(True, ""), (False, "timeout"), (True, ""), (True, "")]) as post:
            daemon.scan_watch(watch)                    # 6500 delivered
            self.planner.side_price = 6000.0
            daemon.scan_watch(watch)                    # 6000 fails -> back to 6500
            self.assertEqual(watch.last_trip_alert, {"side": 6500.0})
            daemon.scan_watch(watch)                    # 6000 retried, delivered
            self.assertEqual(watch.last_trip_alert, {"side": 6000.0})
            daemon.scan_watch(watch)                    # nothing new
            self.assertEqual(post.call_count, 3)

    def test_web_only_does_not_repeat_alert_at_same_price(self):
        notifier = self.make_notifier(telegram=False)
        daemon = self.make_daemon(notifier)
        self.planner.direct_price = 9500.0
        self.planner.side_price = 6500.0
        watch = self.make_watch()

        daemon.scan_watch(watch)
        res = daemon.scan_watch(watch)

        self.assertEqual(res["alerts"], [])
        self.assertEqual(len(notifier.get_alerts()), 2)   # one direct + one side, no repeats
        self.assertEqual(watch.last_trip_alert, {"direct": 9500.0, "side": 6500.0})

    def test_release_keeps_newer_claim(self):
        daemon = self.make_daemon(FakeNotifier())
        watch = self.make_watch()
        watch.last_trip_alert = {"direct": 4800.0}   # a concurrent scan already claimed a lower price

        daemon._release_trip_alert_claim(watch, "direct", 5000.0, None)

        self.assertEqual(watch.last_trip_alert, {"direct": 4800.0})


class TestBudgetRearm(_Base):
    def setUp(self):
        super().setUp()
        self.notifier = FakeNotifier()
        self.daemon = self.make_daemon(self.notifier)

    def side_prices_alerted(self):
        return [a["multimodal_price"] for a in self.notifier.mm_alerts]

    def test_side_rearms_after_price_goes_over_budget(self):
        watch = self.make_watch(target_budget_try=6000.0, direct_budget_try=None)
        for price in (5000.0, 9000.0, 5500.0):
            self.planner.side_price = price
            self.daemon.scan_watch(watch)

        self.assertEqual(self.side_prices_alerted(), [5000.0, 5500.0])
        self.assertEqual(watch.last_trip_alert, {"side": 5500.0})

    def test_direct_rearms_after_price_goes_over_budget(self):
        watch = self.make_watch(direct_budget_try=6000.0)
        for price in (5000.0, 9000.0, 5500.0):
            self.planner.direct_price = price
            self.daemon.scan_watch(watch)

        self.assertEqual([a["current_price"] for a in self.notifier.alerts], [5000.0, 5500.0])

    def test_over_budget_clears_only_that_category(self):
        watch = self.make_watch(target_budget_try=6000.0, direct_budget_try=8000.0)
        self.planner.direct_price, self.planner.side_price = 7000.0, 5000.0
        self.daemon.scan_watch(watch)
        self.planner.direct_price, self.planner.side_price = 7000.0, 9000.0
        self.daemon.scan_watch(watch)

        self.assertEqual(watch.last_trip_alert, {"direct": 7000.0})

    def test_fluctuation_under_budget_alerts_only_new_low(self):
        watch = self.make_watch(target_budget_try=6000.0, direct_budget_try=None)
        for price in (5000.0, 5400.0, 5200.0, 4900.0):
            self.planner.side_price = price
            self.daemon.scan_watch(watch)

        self.assertEqual(self.side_prices_alerted(), [5000.0, 4900.0])

    def test_missing_price_does_not_rearm(self):
        watch = self.make_watch(target_budget_try=6000.0, direct_budget_try=None)
        self.planner.direct_price = 12000.0   # keeps the scan priced while side is missing
        self.planner.side_price = 5000.0
        self.daemon.scan_watch(watch)
        self.planner.side_price = None
        self.daemon.scan_watch(watch)
        self.planner.side_price = 5500.0
        self.daemon.scan_watch(watch)

        self.assertEqual(self.side_prices_alerted(), [5000.0])


def _make_real_notifier(tmpdir, telegram):
    n = AlertNotifier(alerts_file=os.path.join(tmpdir, "alerts.json"),
                      config_file=os.path.join(tmpdir, "config.json"))
    if telegram:
        n.save_config("123456:TEST-TOKEN", "987654", True)
    return n


class TestNoDuplicateWebAlertOnRetry(_Base):
    def test_trip_three_failed_sends_leave_one_web_alert(self):
        notifier = _make_real_notifier(self.tmpdir, telegram=True)
        daemon = self.make_daemon(notifier)
        self.planner.direct_price = 9500.0
        self.planner.side_price = 8000.0   # side over budget -> only the direct alert
        watch = self.make_watch()

        with mock.patch.object(notifier, "_post_telegram", return_value=(False, "HTTP 502")) as post:
            for _ in range(3):
                daemon.scan_watch(watch)

        self.assertEqual(post.call_count, 3)   # retried every scan
        alerts = notifier.get_alerts()
        self.assertEqual(len(alerts), 1)
        self.assertFalse(alerts[0]["telegram_sent"])

    def test_trip_price_wobble_while_failing_leaves_one_web_alert_with_last_price(self):
        notifier = _make_real_notifier(self.tmpdir, telegram=True)
        daemon = self.make_daemon(notifier)
        self.planner.side_price = 8000.0   # side over budget -> only the direct alert
        watch = self.make_watch()

        with mock.patch.object(notifier, "_post_telegram", return_value=(False, "down")) as post:
            for price in (4000.0, 4100.0, 4050.0):
                self.planner.direct_price = price
                daemon.scan_watch(watch)

        self.assertEqual(post.call_count, 3)
        alerts = notifier.get_alerts()
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["current_price"], 4050.0)
        self.assertEqual(alerts[0]["saving"], 10000.0 - 4050.0)

    def test_retry_success_updates_existing_web_alert(self):
        notifier = _make_real_notifier(self.tmpdir, telegram=True)
        daemon = self.make_daemon(notifier)
        self.planner.side_price = 6500.0
        watch = self.make_watch(direct_budget_try=None)

        with mock.patch.object(notifier, "_post_telegram", side_effect=[(False, "x"), (True, "")]):
            first = daemon.scan_watch(watch)
            second = daemon.scan_watch(watch)

        alerts = notifier.get_alerts()
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["id"], first["alerts"][0]["id"])
        self.assertEqual(second["alerts"][0]["id"], first["alerts"][0]["id"])
        self.assertTrue(alerts[0]["telegram_sent"])


class TestNotifierDedupe(unittest.TestCase):
    def setUp(self):
        env_patch = mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": ""})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.tmpdir = tempfile.mkdtemp(prefix="faz0_dedupe_")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)

    def send(self, n, key):
        return n.send_alert(origin="ATH", destination="PRG", current_price=5000.0, target_budget=6000.0,
                            airline="Aegean", duration="2 sa.", dedupe_key=key)

    def test_public_telegram_enabled(self):
        self.assertFalse(_make_real_notifier(self.tmpdir, telegram=False).telegram_enabled())
        self.assertTrue(_make_real_notifier(self.tmpdir, telegram=True).telegram_enabled())

    def test_delivered_alert_is_not_reused(self):
        n = _make_real_notifier(self.tmpdir, telegram=True)
        with mock.patch.object(n, "_post_telegram", return_value=(True, "")):
            self.send(n, "k")
            self.send(n, "k")   # e.g. re-armed and back at the same price: a new alert
        self.assertEqual(len(n.get_alerts()), 2)

    def test_undelivered_alert_is_updated_keeping_id_and_read(self):
        n = _make_real_notifier(self.tmpdir, telegram=True)
        with mock.patch.object(n, "_post_telegram", return_value=(False, "x")):
            first = self.send(n, "k")
            # mark the stored alert as read, as the web UI would
            stored = n.get_alerts()[0]
            stored["read"] = True
            n._update_alert(stored)
            second = n.send_alert(origin="ATH", destination="PRG", current_price=4500.0, target_budget=6000.0,
                                  airline="Pegasus", duration="3 sa.", dedupe_key="k")
        alerts = n.get_alerts()
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["id"], first["id"])
        self.assertEqual(second["id"], first["id"])
        self.assertTrue(alerts[0]["read"])
        self.assertEqual(alerts[0]["current_price"], 4500.0)
        self.assertEqual(alerts[0]["airline"], "Pegasus")
        self.assertEqual(alerts[0]["saving"], 1500.0)

    def test_without_telegram_key_does_not_dedupe(self):
        n = _make_real_notifier(self.tmpdir, telegram=False)
        self.send(n, "k")
        self.send(n, "k")
        self.assertEqual(len(n.get_alerts()), 2)

    def test_without_key_behaviour_unchanged(self):
        n = _make_real_notifier(self.tmpdir, telegram=True)
        with mock.patch.object(n, "_post_telegram", return_value=(False, "x")):
            self.send(n, "")
            self.send(n, "")
        alerts = n.get_alerts()
        self.assertEqual(len(alerts), 2)
        self.assertNotIn("telegram_sent", alerts[0])   # stored record unchanged without a key


def _flight(price):
    return {"airline": "Aegean", "times": "09:00 – 11:30", "duration": "2h 30m", "stops_count": 0,
            "total_price_try": price, "google_flights_url": "https://example.test/f"}


class _ClassicProvider:
    def __init__(self):
        self.price = None

    def search_flights(self, origin, destination, departure_date, return_date=None, trip_type="oneway"):
        return [_flight(self.price)] if self.price is not None else []


class TestClassicWatch(unittest.TestCase):
    def setUp(self):
        env_patch = mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": ""})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.tmpdir = tempfile.mkdtemp(prefix="faz0_classic_")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.tracker = PriceTracker(storage_path=os.path.join(self.tmpdir, "watches.json"))
        self.provider = _ClassicProvider()

    def make(self, notifier, **overrides):
        daemon = DaemonTracker(tracker=self.tracker, notifier=notifier, provider=self.provider,
                               rail_provider=object())
        kwargs = dict(origin="ATH", destination="PRG", target_budget_try=6000.0,
                      departure_date="2026-10-25", include_multimodal=False)
        kwargs.update(overrides)
        return daemon, self.tracker.add_watch(**kwargs)

    def scan_prices(self, daemon, watch, prices):
        for price in prices:
            self.provider.price = price
            daemon.scan_watch(watch)

    def test_rearms_after_price_goes_over_budget(self):
        notifier = FakeNotifier()
        daemon, watch = self.make(notifier)
        self.scan_prices(daemon, watch, (5000.0, 9000.0, 5500.0))
        self.assertEqual([a["current_price"] for a in notifier.alerts], [5000.0, 5500.0])
        self.assertEqual(watch.last_alert_price, 5500.0)

    def test_fluctuation_under_budget_alerts_only_new_low(self):
        notifier = FakeNotifier()
        daemon, watch = self.make(notifier)
        self.scan_prices(daemon, watch, (5000.0, 5400.0, 5200.0, 4900.0))
        self.assertEqual([a["current_price"] for a in notifier.alerts], [5000.0, 4900.0])

    def test_failed_telegram_is_retried_next_scan(self):
        notifier = _make_real_notifier(self.tmpdir, telegram=True)
        daemon, watch = self.make(notifier)
        with mock.patch.object(notifier, "_post_telegram",
                               side_effect=[(False, "HTTP 502"), (True, "")]) as post:
            self.scan_prices(daemon, watch, (5000.0,))
            self.assertIsNone(watch.last_alert_price)
            self.scan_prices(daemon, watch, (5000.0,))   # retried
            self.assertEqual(watch.last_alert_price, 5000.0)
            self.scan_prices(daemon, watch, (5000.0,))   # delivered -> not again
        self.assertEqual(post.call_count, 2)
        self.assertEqual(len(notifier.get_alerts()), 1)

    def test_three_failed_sends_leave_one_web_alert(self):
        notifier = _make_real_notifier(self.tmpdir, telegram=True)
        daemon, watch = self.make(notifier)
        with mock.patch.object(notifier, "_post_telegram", return_value=(False, "down")) as post:
            self.scan_prices(daemon, watch, (5000.0, 5000.0, 5000.0))
        self.assertEqual(post.call_count, 3)
        self.assertEqual(len(notifier.get_alerts()), 1)

    def test_price_wobble_while_failing_leaves_one_web_alert_with_last_price(self):
        notifier = _make_real_notifier(self.tmpdir, telegram=True)
        daemon, watch = self.make(notifier)
        with mock.patch.object(notifier, "_post_telegram", return_value=(False, "down")) as post:
            self.scan_prices(daemon, watch, (4000.0, 4100.0, 4050.0))
        self.assertEqual(post.call_count, 3)
        alerts = notifier.get_alerts()
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["current_price"], 4050.0)

    def test_web_only_does_not_repeat(self):
        notifier = _make_real_notifier(self.tmpdir, telegram=False)
        daemon, watch = self.make(notifier)
        self.scan_prices(daemon, watch, (5000.0, 5000.0))
        self.assertEqual(len(notifier.get_alerts()), 1)
        self.assertEqual(watch.last_alert_price, 5000.0)

    def _mm_result(self, price, savings=0.0):
        return {"has_multimodal": True, "multimodal_routes": [{
            "total_price_try": price, "savings_try": savings, "total_duration_mins": 300,
            "route_id": "r1", "segments": [],
        }]}

    def test_multimodal_rearm_and_retry(self):
        notifier = _make_real_notifier(self.tmpdir, telegram=True)
        daemon, watch = self.make(notifier, include_multimodal=True)
        self.provider.price = 9000.0   # direct over budget, no flight alert
        sent = []

        def post(text, disable_preview=True):
            sent.append(text)
            return (len(sent) != 2, "")   # the second Telegram send fails

        with mock.patch.object(notifier, "_post_telegram", side_effect=post), \
                mock.patch.object(daemon.multimodal_router, "search_multimodal") as mm:
            for price in (5000.0, 9500.0, 5500.0, 5500.0, 5500.0):
                mm.return_value = self._mm_result(price)
                daemon.scan_watch(watch)

        # 5000 sent; 9500 re-arms; 5500 fails; 5500 retried and sent; then nothing new
        self.assertEqual(len(sent), 3)
        self.assertEqual(watch.last_mm_alert_price, 5500.0)
        self.assertEqual(sorted(a["current_price"] for a in notifier.get_alerts()), [5000.0, 5500.0])


if __name__ == "__main__":
    unittest.main()
