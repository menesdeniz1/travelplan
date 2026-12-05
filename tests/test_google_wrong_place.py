"""Google showing another place than the airport code asked for ("ATH" read as a town in Belgium).

The provider checks the parsed cards: when most of them start or end at another airport than the code it
sent, the search is "wrong_place" (empty result, not cached, not a success, not a failure). No browser,
no network: the cards come from the recorded cassettes or are written here.
"""
import glob
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_best_first import DAY, FakeCosts, flight
from travel_engine.airports import AirportDB
from travel_engine.flight_cache import FlightCache
from travel_engine.providers import google_flights_provider as gfp
from travel_engine.providers.google_flights_provider import (
    FAILURE_STATUSES,
    SUCCESS_STATUSES,
    WRONG_PLACE_SHARE,
    GoogleFlightsProvider,
    wrong_place_side,
)
from travel_engine.route_engine import RouteEngine
from travel_engine.route_engine.constants import google_wrong_place_warning

GOLDEN = Path(__file__).resolve().parent / "golden"
WRONG_FILES = {
    "ist_prg/flights/search_flights_ATH_BER_2026-11-13_ac6818d2e490.json",
    "ath_prg/flights/search_flights_ATH_BER_2026-11-12_81e3ecd15208.json",
    "ist_prg/flights/search_flights__stanbul_ATH_2026-11-13_57cd8ee91469.json",
}


def _cassettes():
    for path in sorted(glob.glob(str(GOLDEN / "*" / "flights" / "search_flights_*.json"))):
        with open(path, encoding="utf-8") as fh:
            record = json.load(fh)
        cards = record.get("response") or []
        if cards:
            yield Path(path).relative_to(GOLDEN).as_posix(), record["params"], cards


class CassetteTests(unittest.TestCase):
    def setUp(self):
        self.provider = GoogleFlightsProvider(flight_cache=None)

    def check(self, params, cards):
        orig_query, _ = self.provider._normalize_city(params["origin"])
        dest_query, _ = self.provider._normalize_city(params["destination"])
        return wrong_place_side(orig_query, dest_query, cards)

    def test_the_three_wrong_answers_are_wrong_place(self):
        found = {name: self.check(params, cards) for name, params, cards in _cassettes() if name in WRONG_FILES}
        self.assertEqual(set(found), WRONG_FILES)
        for name, side in found.items():
            self.assertIsNotNone(side, name)

    def test_no_other_cassette_is_wrong_place(self):
        checked = 0
        ath = 0
        for name, params, cards in _cassettes():
            if name in WRONG_FILES:
                continue
            checked += 1
            if "ATH" in (self.provider._normalize_city(params["origin"])[0],
                         self.provider._normalize_city(params["destination"])[0]):
                ath += 1
            self.assertIsNone(self.check(params, cards), name)
        self.assertGreater(checked, 50)
        self.assertEqual(ath, 14, "the 14 correct ATH answers of the cassettes")


def card(airports):
    return {"airline": "X", "times": "10:00 – 12:00", "total_price_try": 1000.0, "duration": "2 sa.",
            "airports": airports, "is_direct": True, "stops": "Aktarmasız"}


class RuleTests(unittest.TestCase):
    def test_share_is_a_majority(self):
        self.assertEqual(WRONG_PLACE_SHARE, 0.5)
        self.assertIsNone(wrong_place_side("ATH", "BER", [card("BRU ➔ BER"), card("ATH ➔ BER")]))
        self.assertEqual(wrong_place_side("ATH", "BER", [card("BRU ➔ BER")] * 2 + [card("ATH ➔ BER")]), "origin")

    def test_destination_side(self):
        self.assertEqual(wrong_place_side("Istanbul", "ATH", [card("IST ➔ BRU")]), "destination")

    def test_names_are_not_checked(self):
        self.assertIsNone(wrong_place_side("Istanbul", "London", [card("BRU ➔ CRL")]))

    def test_unparsed_cards_do_not_count_and_no_cards_no_check(self):
        self.assertIsNone(wrong_place_side("ATH", "BER", []))
        self.assertIsNone(wrong_place_side("ATH", "BER", [card(""), card("")]))
        self.assertIsNone(wrong_place_side("ATH", "BER", [card(""), card(""), card("ATH ➔ BER")]))

    def test_other_airport_of_the_same_metro_is_not_wrong(self):
        self.assertIsNone(wrong_place_side("BRU", "PRG", [card("CRL ➔ PRG")]))
        self.assertIsNone(wrong_place_side("STN", "PRG", [card("LTN ➔ PRG")]))


class ProviderTests(unittest.TestCase):
    WRONG = [card("BRU ➔ BER"), card("BRU ➔ BER"), card("BRU ➔ BER")]

    def setUp(self):
        GoogleFlightsProvider.reset_shared_state()
        self.addCleanup(GoogleFlightsProvider.reset_shared_state)
        self.dir = tempfile.mkdtemp(prefix="gf_wrong_place_")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.cache_path = os.path.join(self.dir, "flight_cache.db")
        for patcher in (mock.patch.object(gfp, "PLAYWRIGHT_AVAILABLE", True),
                        mock.patch.dict(os.environ, {"TRAVELPLAN_FLIGHT_CACHE": self.cache_path})):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.log = mock.Mock()
        self.provider = GoogleFlightsProvider(min_interval_secs=0.0, flight_cache=FlightCache(self.cache_path),
                                              search_log=self.log)
        self.scrape = mock.Mock(side_effect=lambda *a, **k: self.state(self.WRONG))
        self.provider._run_scrape = self.scrape

    @staticmethod
    def state(cards):
        return {"raw_results": [dict(c) for c in cards], "page_read": True,
                "page_url": "https://www.google.com/travel/flights", "body_text": "Arama sonuçları",
                "card_count": len(cards), "error_detail": None, "calendar": None}

    def search(self):
        return self.provider.search_flights(origin="ATH", destination="BER", departure_date=DAY,
                                            return_date=None, trip_type="oneway")

    def test_wrong_place_is_empty_and_not_cached(self):
        self.assertEqual(self.search(), [])
        self.assertEqual(self.provider.last_search_status["status"], "wrong_place")
        self.assertEqual(FlightCache(self.cache_path).row_count(), 0)
        self.assertEqual(self.provider.cache, {})
        # The next search loads the page again (nothing was remembered)
        self.search()
        self.assertEqual(self.scrape.call_count, 2)

    def test_wrong_place_counter_log_and_health(self):
        self.search()
        self.assertEqual(GoogleFlightsProvider.stats()["wrong_place"], 1)
        health = self.provider.health_status()
        self.assertEqual(health["stats"]["wrong_place"], 1)
        self.assertEqual(health["consecutive_failures"], 0)
        self.assertIsNone(health["last_ok_at"], "not a success")
        self.assertTrue(health["healthy"])
        self.assertEqual(GoogleFlightsProvider.stats()["failed"], 0)
        self.assertNotIn("wrong_place", FAILURE_STATUSES | SUCCESS_STATUSES)
        self.assertEqual(self.log.record.call_args.args[3], "wrong_place")

    def test_many_wrong_places_never_make_the_provider_unhealthy(self):
        for _ in range(5):
            self.search()
        self.assertTrue(self.provider.health_status()["healthy"])

    def test_correct_place_is_still_ok(self):
        self.scrape.side_effect = lambda *a, **k: self.state([card("ATH ➔ BER")])
        self.assertEqual(len(self.search()), 1)
        self.assertEqual(self.provider.last_search_status["status"], "ok")
        self.assertEqual(FlightCache(self.cache_path).row_count(), 1)


class WrongPlaceFlights:
    """Engine stand-in provider that reports wrong-place searches in stats() like the Google provider."""

    def __init__(self, table, wrong):
        self.table = table
        self.wrong = set(wrong)
        self.wrong_place = 0

    def stats(self):
        return {"page_loads": 0, "blocked": 0, "refused": 0, "wrong_place": self.wrong_place}

    def search_flights(self, origin="", destination="", departure_date="", return_date=None, trip_type="oneway"):
        if (origin, destination) in self.wrong:
            self.wrong_place += 1
            return []
        return [dict(item) for item in self.table.get((origin, destination, departure_date), [])]


class EngineWarningTests(unittest.TestCase):
    def search(self, provider):
        engine = RouteEngine(provider, None, airport_db=AirportDB.load_default(), costs=FakeCosts())
        return engine.search("Istanbul", "Berlin", [DAY], flight_search_budget=6)

    def test_warning_text(self):
        text = google_wrong_place_warning(2)
        self.assertIn("2 uçuş aramasında", text)
        self.assertIn("başka bir yeri", text)

    def test_wrong_place_from_the_first_search_is_named_once(self):
        provider = WrongPlaceFlights({}, wrong={("Istanbul", "Berlin")})
        result = self.search(provider)
        self.assertEqual(provider.wrong_place, 1)
        found = [w for w in result["warnings"] if "başka bir yeri" in w]
        self.assertEqual(found, [google_wrong_place_warning(1)])

    def test_no_wrong_place_no_warning(self):
        table = {("Istanbul", "Berlin", DAY): [flight("Pegasus", "10:00 – 12:00", 5000, "IST ➔ BER")]}
        result = self.search(WrongPlaceFlights(table, wrong=()))
        self.assertFalse(any("başka bir yeri" in w for w in result["warnings"]))


if __name__ == "__main__":
    unittest.main()
