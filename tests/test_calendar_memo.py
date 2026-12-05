"""O-10: calendar prices memoised for one search (_Run._calendar_prices_memo).

An unknown ({}) calendar is asked of the provider once per (from, to, max_age_secs) between two flight batches;
a known one is read each time. The memo is per search and is dropped after every batch of flight searches,
because a search can fill a calendar.
"""

import os
import sys
import threading
import unittest
from collections import Counter
from contextlib import contextmanager
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from travel_engine.airports import AirportDB
from travel_engine.replay import RecordReplayFlightProvider, RecordReplayGroundProvider
from travel_engine.route_engine import RouteEngine, _Run
from travel_engine.route_engine.planning import _PlanningMixin

GOLDEN_DIR = os.path.join(os.path.dirname(__file__), "golden")
DATE = "2026-11-12"


class _FakeFlights:
    """Counts calendar calls per key. A flight search fills the calendar of its route (as Google does)."""

    def __init__(self, calendar: Optional[Dict[Tuple[str, str], Dict[str, float]]] = None,
                 fill_on_search: Optional[Dict[Tuple[str, str], Dict[str, float]]] = None,
                 aliases: Optional[Dict[str, str]] = None, concurrency: int = 1):
        self.calendar = dict(calendar or {})
        self.fill_on_search = dict(fill_on_search or {})
        self.aliases = dict(aliases or {})
        self.concurrency = concurrency
        self.calls: Counter = Counter()
        self.searches: List[Tuple[str, str, str]] = []
        self._lock = threading.Lock()

    def _norm(self, name: str) -> str:
        return self.aliases.get(name, name)

    def get_calendar_prices(self, origin: str, destination: str, trip_type: str = "oneway",
                            max_age_secs: Optional[float] = None) -> Dict[str, float]:
        with self._lock:
            self.calls[(origin, destination, trip_type, max_age_secs)] += 1
            return dict(self.calendar.get((self._norm(origin), self._norm(destination)), {}))

    def search_flights(self, origin: str, destination: str, departure_date: str,
                       return_date: Optional[str] = None, trip_type: str = "oneway", **kwargs: Any) -> List[Any]:
        with self._lock:
            self.searches.append((origin, destination, departure_date))
            route = (self._norm(origin), self._norm(destination))
            if route in self.fill_on_search:
                self.calendar[route] = dict(self.fill_on_search[route])
        return []

    def search_concurrency(self) -> int:
        return self.concurrency


class _NoGround:
    def find_ground(self, *args: Any, **kwargs: Any) -> List[Any]:
        return []

    def ground_distance_km(self, *args: Any, **kwargs: Any) -> float:
        return 100.0


@contextmanager
def _memo_disabled():
    """calendar_prices as it was before O-10: every lookup reaches the provider."""
    original = _PlanningMixin.calendar_prices

    def no_memo(self, *args, **kwargs):
        self.forget_calendar_prices()
        return original(self, *args, **kwargs)

    with mock.patch.object(_PlanningMixin, "calendar_prices", no_memo):
        yield


class CalendarMemoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = AirportDB.load_default()

    def _run(self, provider: Any) -> _Run:
        engine = RouteEngine(provider, _NoGround(), airport_db=self.db, max_parallel_searches=1)
        return _Run(engine=engine, origin="Atina", destination="Prag", dates=[DATE], arrive_by=None,
                    depart_after=None, max_stops=2, via_tokens=None, budget=10, time_value=150.0, min_stay={},
                    cabin_bag=True, checked_bag=False, costs=None, db=self.db, ground=_NoGround())

    def _search(self, provider: Any, parallel: int = 1, budget: int = 12) -> Dict[str, Any]:
        engine = RouteEngine(provider, _NoGround(), airport_db=self.db, max_parallel_searches=parallel)
        return engine.search(origin="Atina", destination="Prag", depart_dates=[DATE, "2026-11-13"],
                             max_stops=2, flight_search_budget=budget)

    # ------------------------------------------------------------ one search

    def test_search_calls_provider_at_most_once_per_key_between_batches(self):
        with _memo_disabled():
            plain = _FakeFlights()
            plain_result = self._search(plain)
        memo = _FakeFlights()
        memo_result = self._search(memo)

        self.assertEqual(set(memo.calls), set(plain.calls))
        # Without the memo the same keys are asked again and again; with it, each key at most once more
        # per flight batch that ran in between (a search may fill the calendar of its route).
        self.assertGreater(sum(plain.calls.values()), sum(memo.calls.values()))
        self.assertLessEqual(sum(memo.calls.values()), len(memo.calls) + len(memo.searches))
        self.assertEqual(memo.searches, plain.searches)
        self.assertEqual(memo_result["options"], plain_result["options"])

    def test_same_key_twice_hits_memo_without_flight_search(self):
        provider = _FakeFlights()
        run = self._run(provider)
        self.assertEqual(run.calendar_prices(("ATH", "ATH"), ("PRG", "PRG")), {})
        self.assertEqual(run.calendar_prices(("ATH", "ATH"), ("PRG", "PRG")), {})
        self.assertEqual(sum(provider.calls.values()), 1)
        # max_age_secs gives the provider a different question: its own key.
        run.calendar_prices(("ATH", "ATH"), ("PRG", "PRG"), max_age_secs=24 * 3600)
        run.calendar_prices(("ATH", "ATH"), ("PRG", "PRG"), max_age_secs=24 * 3600)
        self.assertEqual(sum(provider.calls.values()), 2)

    def test_known_calendar_is_read_from_the_provider_each_time(self):
        # Only unknown calendars are memoised: a known one follows the provider (whatever changes it).
        provider = _FakeFlights(calendar={("ATH", "PRG"): {DATE: 900.0}})
        run = self._run(provider)
        self.assertEqual(run.calendar_prices(("ATH", "ATH"), ("PRG", "PRG")), {DATE: 900.0})
        provider.calendar[("ATH", "PRG")] = {DATE: 800.0}
        self.assertEqual(run.calendar_prices(("ATH", "ATH"), ("PRG", "PRG")), {DATE: 800.0})
        self.assertEqual(sum(provider.calls.values()), 2)
        self.assertEqual(run._calendar_prices_memo, {})

    def test_failed_lookup_is_not_memoised(self):
        provider = _FakeFlights()
        run = self._run(provider)
        with mock.patch.object(provider, "get_calendar_prices", side_effect=RuntimeError("down")) as failing:
            self.assertEqual(run.calendar_prices(("ATH", "ATH"), ("PRG", "PRG")), {})
            self.assertEqual(run.calendar_prices(("ATH", "ATH"), ("PRG", "PRG")), {})
            self.assertEqual(failing.call_count, 2)

    # ------------------------------------------------------------ not shared between searches

    def test_two_searches_do_not_share_the_memo(self):
        provider = _FakeFlights()
        engine = RouteEngine(provider, _NoGround(), airport_db=self.db, max_parallel_searches=1)
        kwargs = dict(origin="Atina", destination="Prag", depart_dates=[DATE], max_stops=2, flight_search_budget=6)
        engine.search(**kwargs)
        first = Counter(provider.calls)
        provider.calls.clear()
        engine.search(**kwargs)
        self.assertTrue(first)
        self.assertEqual(provider.calls, first)

        run_a, run_b = self._run(provider), self._run(provider)
        run_a.calendar_prices(("ATH", "ATH"), ("PRG", "PRG"))
        self.assertIsNot(run_a._calendar_prices_memo, run_b._calendar_prices_memo)
        self.assertEqual(run_b._calendar_prices_memo, {})

    # ------------------------------------------------------------ a flight search fills the calendar

    def test_calendar_filled_by_flight_search_is_seen(self):
        provider = _FakeFlights(fill_on_search={("ATH", "PRG"): {DATE: 700.0}})
        run = self._run(provider)
        ath, prg = ("ATH", "ATH"), ("PRG", "PRG")
        self.assertEqual(run.calendar_prices(ath, prg), {})
        self.assertIsNone(run.calendar_price(ath, prg, DATE))
        run.search(ath, prg, DATE)
        self.assertEqual(run.calendar_prices(ath, prg), {DATE: 700.0})
        self.assertEqual(run.calendar_price(ath, prg, DATE), 700.0)

    def test_calendar_filled_by_flight_search_under_another_name_is_seen(self):
        # The provider resolves "Atina" and "ATH" to one route: a search of ATH -> PRG fills the calendar
        # asked as Atina -> PRG.
        provider = _FakeFlights(fill_on_search={("ATH", "PRG"): {DATE: 650.0}}, aliases={"Atina": "ATH"})
        run = self._run(provider)
        self.assertEqual(run.calendar_prices(("Atina", None), ("PRG", "PRG")), {})
        run.search(("ATH", "ATH"), ("PRG", "PRG"), DATE)
        self.assertEqual(run.calendar_prices(("Atina", None), ("PRG", "PRG")), {DATE: 650.0})

    def test_lookup_racing_a_flight_batch_is_not_stored(self):
        provider = _FakeFlights()
        run = self._run(provider)
        original = provider.get_calendar_prices

        def racing(*args, **kwargs):
            result = original(*args, **kwargs)
            run.forget_calendar_prices()  # a flight batch ends while the lookup runs
            return result

        with mock.patch.object(provider, "get_calendar_prices", side_effect=racing):
            run.calendar_prices(("ATH", "ATH"), ("PRG", "PRG"))
        self.assertEqual(run._calendar_prices_memo, {})

    # ------------------------------------------------------------ threads

    def test_parallel_search_matches_serial_and_memoises(self):
        serial = _FakeFlights()
        serial_result = self._search(serial, parallel=1)
        parallel = _FakeFlights(concurrency=4)
        parallel_result = self._search(parallel, parallel=4)
        self.assertEqual(set(parallel.calls), set(serial.calls))
        self.assertLessEqual(sum(parallel.calls.values()), len(parallel.calls) + len(parallel.searches))
        self.assertEqual(sorted(parallel.searches), sorted(serial.searches))
        self.assertEqual(parallel_result["options"], serial_result["options"])

    def test_concurrent_lookups_are_consistent(self):
        routes = [(f"A{i}", "PRG") for i in range(6)]
        # Half of the routes have a known calendar (never memoised), half an unknown one (memoised).
        provider = _FakeFlights(calendar={route: {DATE: 100.0 + i} for i, route in enumerate(routes) if i % 2})
        run = self._run(provider)
        errors: List[BaseException] = []
        start = threading.Barrier(8)

        def worker(index: int) -> None:
            try:
                start.wait()
                for step in range(200):
                    i = (index + step) % len(routes)
                    frm, to = routes[i]
                    if step % 50 == 49:
                        run.forget_calendar_prices()
                    expected = {DATE: 100.0 + i} if i % 2 else {}
                    self.assertEqual(run.calendar_prices((frm, frm), (to, to)), expected)
            except BaseException as exc:  # noqa: BLE001 - reported below
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        unknown_calls = sum(n for key, n in provider.calls.items() if int(key[0][1:]) % 2 == 0)
        self.assertLess(unknown_calls, 8 * 200 // 2)
        for key in run._calendar_prices_memo:
            self.assertNotIn((key[0], key[1]), provider.calendar)

    # ------------------------------------------------------------ recorded lon_vie cassette

    def test_lon_vie_cassette_calendar_calls(self):
        scenario_dir = os.path.join(GOLDEN_DIR, "lon_vie")
        if not os.path.isdir(scenario_dir):
            self.skipTest("lon_vie cassette missing")

        def run_once() -> Tuple[Counter, List[Tuple[str, str]], List[Any]]:
            fp = RecordReplayFlightProvider(provider=None, storage_dir=scenario_dir, mode="replay")
            gp = RecordReplayGroundProvider(provider=None, storage_dir=scenario_dir, mode="replay")
            calls: Counter = Counter()
            searched: List[Tuple[str, str]] = []
            calendar, flights = fp.get_calendar_prices, fp.search_flights

            def count_calendar(origin, destination, trip_type="oneway", **kwargs):
                calls[(origin, destination, trip_type, kwargs.get("max_age_secs"))] += 1
                return calendar(origin, destination, trip_type, **kwargs)

            def count_flights(**kwargs):
                searched.append((kwargs["origin"], kwargs["destination"]))
                return flights(**kwargs)

            fp.get_calendar_prices = count_calendar
            fp.search_flights = count_flights
            engine = RouteEngine(fp, gp, airport_db=self.db, max_parallel_searches=1)
            options = engine.search(origin="Londra", destination="Viyana", depart_dates=[DATE], max_stops=2,
                                    flight_search_budget=20)["options"]
            return calls, searched, options

        with _memo_disabled():
            plain_calls, plain_searched, plain_options = run_once()
        calls, searched, options = run_once()

        self.assertEqual(options, plain_options)
        self.assertEqual(searched, plain_searched)
        self.assertEqual(set(calls), set(plain_calls))
        self.assertEqual(sum(plain_calls.values()), 507)
        # (from, to, trip type) as the audit counted them; max_age_secs splits some into two provider questions.
        self.assertLessEqual(len({key[:3] for key in calls}), 212)
        # A key is asked again only after a flight search of its own route (which can fill its calendar).
        for key, count in calls.items():
            if count > 1:
                self.assertIn((key[0], key[1]), searched)
        self.assertLessEqual(sum(calls.values()), len(calls) + len(searched))
        self.assertLess(sum(calls.values()), sum(plain_calls.values()) // 2)


if __name__ == "__main__":
    unittest.main()
