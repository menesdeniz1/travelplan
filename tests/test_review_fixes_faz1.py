"""Code-review fixes of the Faz 1 stack (review findings 1-7).

No network: the real RouteEngine and TripPlanner with fake flight/ground providers, the real DaemonTracker
and TelegramCommandBot, and each ground source with the fixtures of its own test module.
"""

import unittest
from types import SimpleNamespace
from unittest import mock

from tests.test_multimodal_daemon import (
    SIDE_PRICE,
    RecordingNotifier,
    _ClassicBase,
)
from tests.test_route_engine import DAY, flight, make_engine
from tests.test_telegram_ara import DAY as DAY_ARA
from tests.test_telegram_ara import DIRECT, ERROR_REPLY, SEGMENTS, SIDE, _Notifier, _update
from tests.test_telegram_bot import _side_option
from travel_engine import daemon_tracker
from travel_engine.daemon_tracker import DaemonTracker
from travel_engine.route_engine.planning import _PlanningMixin
from travel_engine.telegram_bot import TelegramCommandBot, format_results
from travel_engine.trip_planner import TripPlanner

# Ground-source test bases (no test methods of their own): fixtures, fake network, fixed rates.
from tests.test_flixbus_provider import DAY as FLIX_DAY, FlixBusTestCase
from tests.test_trenitalia_provider import DAY_VE, _Base as TrenitaliaBase
from tests.test_transitous_provider import _ProviderCase as TransitousBase
from tests.test_google_maps_transit import _DATE as GMAPS_DATE, _ProviderCase as GoogleMapsBase

NEXT = "2026-10-29"


# ---------------------------------------------------------------- 1, 2, 5: classic watch multimodal check

class ClassicMultimodalBudgetTests(_ClassicBase):
    """Finding 1: the classic multimodal check searches with a small flight budget and one stop."""

    def test_planner_gets_the_classic_budget_and_stops(self):
        daemon, watch = self.make(RecordingNotifier())
        daemon.scan_watch(watch)
        self.assertEqual(len(self.plan_calls), 1)
        self.assertEqual(self.plan_calls[0].get("flight_search_budget"), 6)
        self.assertEqual(self.plan_calls[0].get("max_stops"), 1)
        self.assertEqual(daemon_tracker.CLASSIC_MM_FLIGHT_BUDGET, 6)
        self.assertEqual(daemon_tracker.CLASSIC_MM_MAX_STOPS, 1)

    def test_one_classic_scan_stays_within_the_budget_plus_the_direct_search(self):
        notifier = RecordingNotifier()
        daemon, watch = self.make(notifier)
        daemon.scan_watch(watch)
        self.assertEqual(len(self.direct.calls), 1)                 # the direct search
        self.assertLessEqual(len(self.engine_flights.calls), 6)     # the route engine's searches
        # The side route is still found within that budget
        self.assertEqual([a["multimodal_price"] for a in notifier.multimodal], [SIDE_PRICE])


class ClassicMultimodalRoundTripTests(_ClassicBase):
    """Finding 2: a round-trip classic watch does not compare one-way side routes with its prices."""

    def test_round_trip_watch_compares_only_round_trip_combinations(self):
        # The planner also searches the return; there is no return here, so no outbound + return
        # combination and no alert, although the one-way side route (1500) is under the budget.
        notifier = RecordingNotifier()
        daemon, watch = self.make(notifier, trip_type="roundtrip", return_date="2026-11-04")
        res = daemon.scan_watch(watch)
        self.assertEqual(notifier.multimodal, [])
        self.assertEqual([c.get("return_dates") for c in self.plan_calls], [["2026-11-04"]])
        self.assertFalse(res["triggered"])        # direct 9000 is over the 6000 budget

    def test_round_trip_watch_without_a_return_date_keeps_the_check(self):
        # Such a watch is searched one way, so its prices are one-way prices
        notifier = RecordingNotifier()
        daemon, watch = self.make(notifier, trip_type="roundtrip", return_date=None)
        daemon.scan_watch(watch)
        self.assertEqual([a["multimodal_price"] for a in notifier.multimodal], [SIDE_PRICE])

    def test_one_way_watch_still_alerts(self):
        notifier = RecordingNotifier()
        daemon, watch = self.make(notifier, trip_type="oneway")
        daemon.scan_watch(watch)
        self.assertEqual([a["multimodal_price"] for a in notifier.multimodal], [SIDE_PRICE])


class ClassicMultimodalNoPlannerTests(_ClassicBase):
    """Finding 5: without a planner the skip is a warning, logged once per process."""

    def test_missing_planner_warns_once(self):
        patcher = mock.patch.object(daemon_tracker, "_NO_PLANNER_MM_WARNED", False, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        daemon = DaemonTracker(tracker=self.tracker, notifier=RecordingNotifier(), provider=self.direct,
                               rail_provider=object())
        first = self.tracker.add_watch(origin="Milano", destination="Barcelona", target_budget_try=6000.0,
                                       departure_date=DAY, include_multimodal=True)
        second = self.tracker.add_watch(origin="Milano", destination="Barcelona", target_budget_try=5000.0,
                                        departure_date=DAY, include_multimodal=True)
        with self.assertLogs("DaemonTracker", level="WARNING") as logs:
            daemon.scan_watch(first)
            daemon.scan_watch(second)
            daemon.scan_watch(first)
        warnings = [line for line in logs.output if "no trip planner" in line]
        self.assertEqual(len(warnings), 1, logs.output)
        self.assertTrue(warnings[0].startswith("WARNING:"))


# ---------------------------------------------------------------- 3: /ara planner failure

class AraPlannerFailureTests(unittest.TestCase):
    """Finding 3: a failed planner search is retried once without side routes."""

    def make_bot(self, table, segments=SEGMENTS):
        self.engine, self.flights, self.ground, _ = make_engine(table, segments)
        self.notifier = _Notifier()
        planner = TripPlanner(self.flights, route_engine=self.engine)
        return TelegramCommandBot(self.notifier, mock.Mock(), trip_planner=planner)

    def ara(self, bot):
        bot.handle_update(_update(f"/ara Milano Barcelona {DAY_ARA}"))
        return self.notifier.sent[-1]

    def _fail_side_routes(self, bot, *, always=False):
        planner = bot.trip_planner
        real_plan = planner.plan_trip
        self.plan_kwargs = []

        def plan(*args, **kwargs):
            self.plan_kwargs.append(kwargs)
            if always or kwargs.get("include_side_routes", True):
                raise RuntimeError("side routes down")
            return real_plan(*args, **kwargs)

        planner.plan_trip = plan

    def test_direct_result_is_sent_when_the_side_route_search_fails(self):
        bot = self.make_bot({**DIRECT, **SIDE})
        self._fail_side_routes(bot)
        with self.assertLogs("travel_engine.telegram_bot", level="ERROR") as logs:
            reply = self.ara(bot)
        self.assertNotEqual(reply, ERROR_REPLY)
        self.assertIn("✈️ <b>En ucuz direkt:</b> Iberia", reply)
        self.assertIn("🚆 Yan rota araması tamamlanamadı.", reply)
        self.assertNotIn("Yan rota önerileri", reply)
        self.assertNotIn("Yan rota bulunamadı", reply)
        self.assertEqual([k.get("include_side_routes") for k in self.plan_kwargs], [True, False])
        self.assertTrue(any("Traceback" in line for line in logs.output))
        self.assertFalse(bot.is_busy)

    def test_second_failure_sends_the_usual_error_and_frees_the_lock(self):
        bot = self.make_bot({**DIRECT, **SIDE})
        self._fail_side_routes(bot, always=True)
        reply = self.ara(bot)
        self.assertEqual(reply, ERROR_REPLY)
        self.assertEqual(len(self.plan_kwargs), 2)
        self.assertFalse(bot.is_busy)


# ---------------------------------------------------------------- 4: "more routes" line

class FormatResultsFooterTests(unittest.TestCase):
    """Finding 4: "(mesaj kısaltıldı)" only when the length guard cut the list."""

    @staticmethod
    def result(options):
        return {"options": options, "cheapest_direct": None}

    def test_display_limit_only(self):
        routes = [_side_option(true_total_try=1000.0 + i) for i in range(10)]
        text = format_results("Atina", "Prag", "2026-10-28", self.result(routes))
        self.assertIn("… 7 rota daha", text)
        self.assertNotIn("kısaltıldı", text)

    def test_length_guard_cut(self):
        long_name = "Z" * 300
        routes = []
        for i in range(50):
            side = _side_option(true_total_try=1000.0 + i)
            for leg in side["legs"]:
                leg.update(operator=long_name, to=long_name)
            routes.append(side)
        text = format_results("Atina", "Prag", "2026-10-28", self.result(routes), limit=50)
        self.assertLess(len(text), 4000)
        self.assertIn("rota daha (mesaj kısaltıldı)", text)

    def test_side_routes_failed_flag(self):
        text = format_results("Atina", "Prag", "2026-10-28", self.result([_side_option()]),
                              side_routes_failed=True)
        self.assertIn("🚆 Yan rota araması tamamlanamadı.", text)
        self.assertNotIn("Yan rota önerileri", text)


# ---------------------------------------------------------------- 6: next-day queue order

def _old_next_day_queue(run):
    """next_day_queue as it was before finding 6 (reference for single-endpoint destinations)."""
    from travel_engine.route_engine.helpers import _next_day
    from datetime import datetime
    if run.via or run.max_stops < 1:
        return []
    dest = run.places[1]
    dest_reqs = [run.request(dest)] if dest.kind == "country" else run.endpoints(dest)
    dest_codes = set(dest.codes)
    connect = list(dict.fromkeys(list(run.hubs) + [ap.iata for ap, _, own in run.dest_side if not own]))
    out = []
    for date in run.dates:
        nxt = _next_day(date)
        if run.arrive_by is not None and run.arrive_by.date() < datetime.strptime(nxt, "%Y-%m-%d").date():
            continue
        landed = {f.to for (day, _frm), flights in run.flight_index.items() if day == date for f in flights}
        for code in connect:
            if code in landed and code not in dest_codes:
                out.extend(((code, code), dest_req, nxt) for dest_req in dest_reqs)
        for ap, _km in run.origin_far:
            out.extend(((ap.iata, ap.iata), dest_req, nxt) for dest_req in dest_reqs)
    return out


class NextDayQueueOrderTests(unittest.TestCase):
    """Finding 6: the next-day queue is round-robin over the destination endpoints."""

    def capture_run(self, table, origin, destination):
        runs = []
        real = _PlanningMixin.next_day_queue

        def recording(run):
            runs.append(run)
            return real(run)

        engine, _, _, _ = make_engine(table)
        with mock.patch.object(_PlanningMixin, "next_day_queue", recording):
            engine.search(origin, destination, [DAY], max_stops=1, flight_search_budget=60)
        self.assertTrue(runs)
        run = runs[0]
        # Three landed connection airports and one far origin airport on the depart date
        run.hubs = ["ATH", "SOF", "BUD"]
        run.flight_index[(DAY, "TEST")] = [SimpleNamespace(to="ATH"), SimpleNamespace(to="SOF"),
                                           SimpleNamespace(to="BUD")]
        run.origin_far = [(SimpleNamespace(iata="VAR"), 400.0)]
        return run

    def test_region_destination_gives_every_airport_its_first_end_first(self):
        table = {("Istanbul", "ATH", DAY): [flight("Pegasus", "20:00 – 21:10", 1000, "SAW ➔ ATH")]}
        run = self.capture_run(table, "Istanbul", "Girit")
        queue = run.next_day_queue()
        ends = list(dict.fromkeys(item[1] for item in queue))
        self.assertGreaterEqual(len(ends), 2)
        sources = ["ATH", "SOF", "BUD", "VAR"]
        # Every source gets the first end before any source gets the second one
        self.assertEqual([(item[0][0], item[1]) for item in queue[:len(sources)]],
                         [(code, ends[0]) for code in sources])
        self.assertEqual([(item[0][0], item[1]) for item in queue[len(sources):2 * len(sources)]],
                         [(code, ends[1]) for code in sources])
        # Same items as before, only the order changed
        self.assertEqual(sorted(queue), sorted(_old_next_day_queue(run)))
        self.assertTrue(all(item[2] == NEXT for item in queue))

    def test_single_endpoint_destination_is_unchanged(self):
        table = {("Atina", "BUD", DAY): [flight("Wizz Air", "20:00 – 21:40", 1000, "ATH ➔ BUD")]}
        run = self.capture_run(table, "Atina", "Prag")
        run.dates = [DAY, NEXT]
        run.flight_index[(NEXT, "TEST")] = [SimpleNamespace(to="SOF")]
        queue = run.next_day_queue()
        self.assertTrue(queue)
        self.assertEqual(queue, _old_next_day_queue(run))


# ---------------------------------------------------------------- 7: max_results=None in ground sources

class FlixBusNoCapTests(FlixBusTestCase):
    def test_none_means_no_cap(self):
        prov = self.provider()
        uncapped = prov.search("Milan", "Venice", FLIX_DAY, max_results=None)
        self.assertEqual(len(uncapped), 5)
        self.assertEqual(uncapped, prov.search("Milan", "Venice", FLIX_DAY, max_results=10))
        self.assertEqual(len(prov.search("Milan", "Venice", FLIX_DAY, max_results=2)), 2)
        self.assertIsNone(prov.health_status()["last_error"])


class TrenitaliaNoneTests(TrenitaliaBase):
    def test_none_is_the_default_cap_with_the_same_request_and_cache_entry(self):
        segs = self.provider.search("Milano", "Venezia", DAY_VE, max_results=None)
        self.assertIsNotNone(segs)
        self.assertEqual(len(self.service.solution_calls()), 1)
        self.assertEqual(self.service.solution_calls()[0]["body"]["criteria"]["limit"], 10)
        # max_results=6 hits the same cache entry: no second request, the same segments
        self.assertEqual(self.provider.search("Milano", "Venezia", DAY_VE, max_results=6), segs)
        self.assertEqual(len(self.service.solution_calls()), 1)
        self.assertLessEqual(len(segs), 6)


class TransitousNoCapTests(TransitousBase):
    def test_none_means_no_cap(self):
        segs = self._search_fixture_day(max_results=None)
        self.assertEqual([s.departure_time for s in segs],
                         ["07:14", "07:44", "08:14", "08:44", "08:54", "09:44"])
        self.assertEqual(len(self._search_fixture_day(max_results=2)), 2)


class GoogleMapsNoCapTests(GoogleMapsBase):
    def test_none_means_no_cap(self):
        provider = self._provider()
        segs = provider.search("Milano", "Venezia", GMAPS_DATE, "07:00", max_results=None)
        self.assertEqual(len(segs), 6)
        self.assertEqual(len(self.pages), 1)
        # Same cache key: a numeric call loads no page
        self.assertEqual(len(provider.search("Milano", "Venezia", GMAPS_DATE, "07:00", max_results=2)), 2)
        self.assertEqual(len(self.pages), 1)


if __name__ == "__main__":
    unittest.main()
