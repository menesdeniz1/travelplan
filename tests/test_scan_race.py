"""Overlapping scans of one watch while Telegram is failing.

Two scans of the same watch can overlap (the scheduled scan and scan-now, or the scan started when
a watch is added). Each one claims its alert in the watch's "last alerted price" state before it
sends, and gives the claim back when the Telegram send fails. These tests park the Telegram sends
of two real scan threads and finish them in a chosen order, so every interleaving is deterministic
(no sleeps). The rule they check: a price that never reached Telegram is never left behind as the
last alerted price, so the next scan sends it again.

The same scenarios run for the trip watch path (direct and side budget) and for the classic watch
path (direct flight claim and multimodal claim).
"""
import os
import shutil
import tempfile
import threading
import unittest
from unittest import mock

from tests.test_trip_watches import FakePlanner, OUTBOUND_QUERY
from travel_engine.daemon_tracker import DaemonTracker
from travel_engine.notifier import AlertNotifier
from travel_engine.tracker import PriceTracker

WAIT = 20.0          # upper bound for every cross-thread wait; never reached when the code works

BUDGET = 10000.0
OVER = 12000.0       # above the budget: re-arms the alert
TOP = 9800.0
MID = 9500.0
LOW = 9000.0


class _ParkedSend:
    """One Telegram send that is waiting for the test to decide its result."""

    def __init__(self):
        self._done = threading.Event()
        self._ok = False

    def finish(self, ok):
        self._ok = ok
        self._done.set()

    def result(self):
        if not self._done.wait(WAIT):
            raise AssertionError("parked Telegram send was never finished by the test")
        return self._ok, "" if self._ok else "HTTP 502"


class GatedTelegram:
    """Stand-in for AlertNotifier._post_telegram (no network).

    While parking (the default) every send blocks until the test finishes it, so the test decides
    in which order overlapping scans learn their Telegram result. After open(ok) sends return at once.
    """

    def __init__(self):
        self._cond = threading.Condition()
        self._parked = []
        self._handed_out = 0
        self._immediate = None      # None: park; True / False: answer at once
        self.immediate_calls = 0

    def __call__(self, text, disable_preview=True):
        with self._cond:
            if self._immediate is not None:
                self.immediate_calls += 1
                return self._immediate, "" if self._immediate else "HTTP 502"
            send = _ParkedSend()
            self._parked.append(send)
            self._cond.notify_all()
        return send.result()

    def next_parked(self):
        """Wait until one more scan is inside its Telegram send and return that send."""
        with self._cond:
            if not self._cond.wait_for(lambda: len(self._parked) > self._handed_out, WAIT):
                raise AssertionError("no scan reached its Telegram send")
            send = self._parked[self._handed_out]
            self._handed_out += 1
            return send

    def open(self, ok):
        with self._cond:
            self._immediate = ok


class _Scan:
    """A scan_watch call running in its own thread."""

    def __init__(self, daemon, watch):
        self.result = None
        self.error = None
        self._thread = threading.Thread(target=self._run, args=(daemon, watch), daemon=True)
        self._thread.start()

    def _run(self, daemon, watch):
        try:
            self.result = daemon.scan_watch(watch)
        except BaseException as e:      # reported by join()
            self.error = e

    def join(self):
        self._thread.join(WAIT)
        if self._thread.is_alive():
            raise AssertionError("scan thread did not finish")
        if self.error is not None:
            raise self.error
        return self.result


class _RaceBase(unittest.TestCase):
    """Fixture shared by all paths; subclasses say how a price is produced and where the claim lives."""

    def setUp(self):
        env_patch = mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "", "TELEGRAM_CHAT_ID": ""})
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.tmpdir = tempfile.mkdtemp(prefix="scan_race_")
        self.addCleanup(shutil.rmtree, self.tmpdir, True)
        self.storage = os.path.join(self.tmpdir, "watches.json")
        self.tracker = PriceTracker(storage_path=self.storage)
        self.notifier = AlertNotifier(alerts_file=os.path.join(self.tmpdir, "alerts.json"),
                                      config_file=os.path.join(self.tmpdir, "config.json"))
        self.notifier.save_config("123456:TEST-TOKEN", "987654", True)
        self.telegram = GatedTelegram()
        post_patch = mock.patch.object(self.notifier, "_post_telegram", self.telegram)
        post_patch.start()
        self.addCleanup(post_patch.stop)
        # Parked sends left over by a failing test must not keep scan threads waiting.
        self.addCleanup(self.telegram.open, False)
        self.daemon = self.make_daemon()
        self.watch = self.make_watch()

    # -- provided by the path-specific subclasses ---------------------------------------------
    def make_daemon(self):
        raise NotImplementedError

    def make_watch(self):
        raise NotImplementedError

    def set_price(self, price):
        raise NotImplementedError

    def claim_state(self, watch):
        """(last alerted price, timestamp stored with it or None)."""
        raise NotImplementedError

    # -- helpers ------------------------------------------------------------------------------
    def alerted_price(self, watch=None):
        return self.claim_state(watch or self.watch)[0]

    def stored_alerted_price(self):
        """The last alerted price as saved in the database (what a restart would load)."""
        stored = PriceTracker(storage_path=self.storage).get_watch(self.watch.id)
        return self.claim_state(stored)[0]

    def scan(self, price):
        """A scan that does not overlap with another one (Telegram must be open)."""
        self.set_price(price)
        return self.daemon.scan_watch(self.watch)

    def overlap(self, first_price, second_price, second_daemon=None):
        """Scan A claims first_price and parks in its Telegram send, then scan B claims second_price
        and parks too. Returns ((scan A, send A), (scan B, send B))."""
        self.set_price(first_price)
        scan_a = _Scan(self.daemon, self.watch)
        send_a = self.telegram.next_parked()
        self.assertEqual(self.alerted_price(), first_price)
        self.set_price(second_price)
        scan_b = _Scan(second_daemon or self.daemon, self.watch)
        send_b = self.telegram.next_parked()
        self.assertEqual(self.alerted_price(), second_price)
        return (scan_a, send_a), (scan_b, send_b)

    @staticmethod
    def finish(scan_and_send, ok):
        scan, send = scan_and_send
        send.finish(ok)
        return scan.join()


class _RaceScenarios:
    """The interleavings; mixed into one TestCase per claim path."""

    # ---- the gap: red before the fix ----------------------------------------------------------
    def test_both_fail_older_first_leaves_no_undelivered_price(self):
        a, b = self.overlap(MID, LOW)

        self.finish(a, False)       # superseded by B's lower claim: nothing to give back itself
        self.finish(b, False)       # must not put A's undelivered MID back

        self.assertIsNone(self.alerted_price(),
                          "a price that never reached Telegram was left as the last alerted price")
        self.assertIsNone(self.stored_alerted_price())

    def test_both_fail_older_first_then_next_scan_retries_telegram(self):
        a, b = self.overlap(MID, LOW)
        self.finish(a, False)
        self.finish(b, False)
        web_before = self.notifier.get_alerts()
        self.assertEqual(len(web_before), 2)        # the web alerts of both scans are there
        self.assertFalse(any(al.get("telegram_sent") for al in web_before))

        # Telegram works again and the price is back at the level scan A never delivered.
        self.telegram.open(True)
        res = self.scan(MID)

        self.assertEqual(self.telegram.immediate_calls, 1, "Telegram was not retried on the next scan")
        self.assertTrue(res["alert"]["telegram_sent"])
        self.assertEqual(self.alerted_price(), MID)
        web_after = self.notifier.get_alerts()
        self.assertEqual(len(web_after), 2)         # the retry reused a failed web alert
        self.assertEqual(sum(1 for al in web_after if al.get("telegram_sent")), 1)

        self.scan(MID)                              # delivered: not sent again
        self.assertEqual(self.telegram.immediate_calls, 1)

    def test_both_fail_older_first_goes_back_to_the_delivered_price(self):
        self.telegram.open(True)
        self.scan(TOP)                              # TOP is delivered
        delivered = self.claim_state(self.watch)
        self.assertEqual(delivered[0], TOP)
        self.telegram.open(None)                    # park again

        a, b = self.overlap(MID, LOW)
        self.finish(a, False)
        self.finish(b, False)

        self.assertEqual(self.claim_state(self.watch), delivered)

    def test_both_fail_with_two_daemons_sharing_the_tracker(self):
        a, b = self.overlap(MID, LOW, second_daemon=self.make_daemon())
        self.finish(a, False)
        self.finish(b, False)

        self.assertIsNone(self.alerted_price())

    def test_three_overlapping_scans_all_fail(self):
        a, b = self.overlap(TOP, MID)
        self.set_price(LOW)
        c = (_Scan(self.daemon, self.watch), self.telegram.next_parked())

        self.finish(b, False)
        self.finish(a, False)
        self.finish(c, False)

        self.assertIsNone(self.alerted_price())

    def test_stale_release_keeps_a_later_claim_at_the_same_price(self):
        self.set_price(MID)
        a = (_Scan(self.daemon, self.watch), self.telegram.next_parked())    # claims MID, parked
        self.telegram.open(True)
        self.scan(OVER)                             # over budget: re-armed, no alert
        self.assertIsNone(self.alerted_price())
        self.telegram.open(None)
        self.set_price(MID)
        d = (_Scan(self.daemon, self.watch), self.telegram.next_parked())    # claims MID again

        self.finish(a, False)                       # A's MID is not the claim in place any more
        self.assertEqual(self.alerted_price(), MID)
        self.finish(d, True)                        # D's MID is delivered

        self.assertEqual(self.alerted_price(), MID)

    # ---- interleavings that already worked: must stay as they are -----------------------------
    def test_both_fail_newer_first(self):
        a, b = self.overlap(MID, LOW)

        self.finish(b, False)
        self.assertEqual(self.alerted_price(), MID)     # A is still sending MID: keep it claimed
        self.finish(a, False)

        self.assertIsNone(self.alerted_price())

    def test_older_delivered_then_newer_fails(self):
        a, b = self.overlap(MID, LOW)

        self.finish(a, True)
        self.finish(b, False)

        self.assertEqual(self.alerted_price(), MID)     # MID did reach Telegram
        self.telegram.open(True)
        self.scan(MID)
        self.assertEqual(self.telegram.immediate_calls, 0)     # so it is not sent twice
        self.scan(LOW)
        self.assertEqual(self.telegram.immediate_calls, 1)     # the failed LOW is retried
        self.assertEqual(self.alerted_price(), LOW)

    def test_newer_fails_then_older_delivered(self):
        a, b = self.overlap(MID, LOW)

        self.finish(b, False)
        self.finish(a, True)

        self.assertEqual(self.alerted_price(), MID)

    def test_older_fails_then_newer_delivered(self):
        a, b = self.overlap(MID, LOW)

        self.finish(a, False)
        self.finish(b, True)

        self.assertEqual(self.alerted_price(), LOW)
        self.assertEqual(self.stored_alerted_price(), LOW)

    def test_both_delivered(self):
        a, b = self.overlap(MID, LOW)

        self.finish(a, True)
        self.finish(b, True)

        self.assertEqual(self.alerted_price(), LOW)

    def test_same_price_is_claimed_by_one_scan_only(self):
        self.set_price(MID)
        scan_a = _Scan(self.daemon, self.watch)
        send_a = self.telegram.next_parked()

        res_b = self.daemon.scan_watch(self.watch)      # same price while A is sending: no second send
        self.assertIsNone(res_b["alert"])
        send_a.finish(False)
        scan_a.join()

        self.assertIsNone(self.alerted_price())

    def test_rearm_then_alert_again_after_a_failed_overlap(self):
        a, b = self.overlap(MID, LOW)
        self.finish(a, False)
        self.finish(b, False)

        self.telegram.open(True)
        self.scan(OVER)                             # over budget
        self.scan(TOP)                              # back under it: alerts although TOP > MID > LOW
        self.assertEqual(self.telegram.immediate_calls, 1)
        self.assertEqual(self.alerted_price(), TOP)


class _TripRace(_RaceBase):
    KIND = ""

    def make_daemon(self):
        return DaemonTracker(tracker=self.tracker, notifier=self.notifier, provider=mock.Mock(),
                             trip_planner=self.planner, rail_provider=mock.Mock())

    def setUp(self):
        self.planner = FakePlanner()
        super().setUp()

    def claim_state(self, watch):
        return (watch.last_trip_alert or {}).get(self.KIND), None


class TestTripDirectClaimRace(_RaceScenarios, _TripRace):
    """Trip watch, direct budget: last_trip_alert['direct'] (_release_trip_alert_claim)."""
    KIND = "direct"

    def make_watch(self):
        return self.tracker.add_watch(origin="ATH", destination="PRG", target_budget_try=7000.0,
                                      direct_budget_try=BUDGET, trip_query=dict(OUTBOUND_QUERY),
                                      include_multimodal=False)

    def set_price(self, price):
        self.planner.direct_price = price


class TestTripSideClaimRace(_RaceScenarios, _TripRace):
    """Trip watch, side-route budget: last_trip_alert['side'] (_release_trip_alert_claim)."""
    KIND = "side"

    def make_watch(self):
        return self.tracker.add_watch(origin="ATH", destination="PRG", target_budget_try=BUDGET,
                                      direct_budget_try=None, trip_query=dict(OUTBOUND_QUERY),
                                      include_multimodal=False)

    def set_price(self, price):
        self.planner.side_price = price


class _FlightProvider:
    """Flight provider stand-in: one flight at the current price."""

    def __init__(self, price):
        self.price = price

    def search_flights(self, origin, destination, departure_date, return_date=None, trip_type="oneway"):
        return [{
            "airline": "Aegean", "origin": origin, "destination": destination, "times": "09:00 - 11:30",
            "duration": "2 sa. 30 dk.", "total_price_try": self.price, "stops_count": 0,
            "google_flights_url": "https://example.test/flight",
        }]


class _SideRoutePlanner:
    """TripPlanner stand-in for a classic watch's multimodal check: one flight + train side route at the
    current price, in the planner's option shape."""

    def __init__(self):
        self.price = None

    def plan_trip(self, origin, destination, depart_dates, **kwargs):
        day = depart_dates[0]
        option = {
            "kind": "side_route", "true_total_try": self.price, "unknown_price_legs": 0,
            "price_complete": True, "duration_mins": 420,
            "depart_at": f"{day}T09:00", "arrive_at": f"{day}T17:00",
            "legs": [
                {"type": "flight", "operator": "Ryanair", "from": "ATH", "to": "VIE",
                 "depart_at": f"{day}T09:00", "arrive_at": f"{day}T11:15"},
                {"type": "train", "operator": "RegioJet", "from": "VIE", "to": "PRG",
                 "depart_at": f"{day}T13:00", "arrive_at": f"{day}T17:00"},
            ],
        }
        return {"options": [option], "cheapest_side_route_priced": option, "cheapest_side_route": option,
                "best_side_route": option}


class TestClassicDirectClaimRace(_RaceScenarios, _RaceBase):
    """Classic watch, direct flight: last_alert_price / last_alert_at (_release_watch_claim)."""

    def make_daemon(self):
        return DaemonTracker(tracker=self.tracker, notifier=self.notifier, provider=self.provider,
                             rail_provider=mock.Mock())

    def setUp(self):
        self.provider = _FlightProvider(MID)
        super().setUp()

    def make_watch(self):
        return self.tracker.add_watch(origin="ATH", destination="PRG", target_budget_try=BUDGET,
                                      departure_date="2027-03-10", include_multimodal=False)

    def set_price(self, price):
        self.provider.price = price

    def claim_state(self, watch):
        return watch.last_alert_price, watch.last_alert_at


class TestClassicMultimodalClaimRace(_RaceScenarios, _RaceBase):
    """Classic watch, multimodal route: last_mm_alert_price / last_mm_alert_at (_release_watch_claim)."""

    def make_daemon(self):
        return DaemonTracker(tracker=self.tracker, notifier=self.notifier, provider=self.provider,
                             rail_provider=mock.Mock(), trip_planner=self.planner)

    def setUp(self):
        # The direct flight stays over the budget, and close enough to OVER that an OVER side route
        # saves less than 1000 TRY (so OVER re-arms, as with the earlier zero-savings router stand-in).
        self.provider = _FlightProvider(12500.0)
        self.planner = _SideRoutePlanner()
        super().setUp()

    def make_watch(self):
        return self.tracker.add_watch(origin="ATH", destination="PRG", target_budget_try=BUDGET,
                                      departure_date="2027-03-10", include_multimodal=True)

    def set_price(self, price):
        self.planner.price = price

    def claim_state(self, watch):
        return watch.last_mm_alert_price, watch.last_mm_alert_at

    def test_direct_claim_is_untouched_by_the_multimodal_race(self):
        a, b = self.overlap(MID, LOW)
        self.finish(a, False)
        self.finish(b, False)

        self.assertIsNone(self.watch.last_alert_price)
        self.assertIsNone(self.watch.last_alert_at)


if __name__ == "__main__":
    unittest.main()
