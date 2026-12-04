"""A Google block during a search is reported as a block, not as "no flights found"."""
import unittest

from tests.test_best_first import DAY, FakeCosts, flight
from travel_engine.airports import AirportDB
from travel_engine.providers.google_flights_provider import classify_page
from travel_engine.route_engine import RouteEngine


class BlockingFlights:
    """Answers the first `ok_calls` searches, then behaves like a provider in its block cooldown."""

    def __init__(self, table, ok_calls):
        self.table = table
        self.ok_calls = ok_calls
        self.calls = 0
        self.blocked = 0
        self.refused = 0

    def stats(self):
        return {"page_loads": self.calls, "blocked": self.blocked, "refused": self.refused, "failed": self.blocked}

    def search_flights(self, origin="", destination="", departure_date="", return_date=None, trip_type="oneway"):
        self.calls += 1
        if self.calls <= self.ok_calls:
            return [dict(item) for item in self.table.get((origin, destination, departure_date), [])]
        if self.blocked == 0:
            self.blocked = 1
        else:
            self.refused += 1
        return []


def search(provider):
    engine = RouteEngine(provider, None, airport_db=AirportDB.load_default(), costs=FakeCosts())
    return engine.search("Istanbul", "Berlin", [DAY], flight_search_budget=6)


class GoogleBlockWarningTests(unittest.TestCase):
    def test_block_from_the_first_search_is_named_in_the_warnings(self):
        result = search(BlockingFlights({}, ok_calls=0))
        self.assertEqual(result["options"], [])
        block = [w for w in result["warnings"] if "engelledi" in w]
        self.assertEqual(len(block), 1, result["warnings"])
        self.assertIn("uçuş araması yapılamadı", block[0])
        # The block warning comes before the generic "no flight found" reason
        self.assertLess(result["warnings"].index(block[0]), len(result["warnings"]) - 1)

    def test_block_after_some_results_still_warns(self):
        table = {("Istanbul", "Berlin", DAY): [flight("Pegasus", "10:00 – 12:00", 5000, "IST ➔ BER")]}
        result = search(BlockingFlights(table, ok_calls=1))
        self.assertTrue(result["options"])
        self.assertTrue(any("engelledi" in w for w in result["warnings"]), result["warnings"])

    def test_no_block_no_warning(self):
        table = {("Istanbul", "Berlin", DAY): [flight("Pegasus", "10:00 – 12:00", 5000, "IST ➔ BER")]}
        result = search(BlockingFlights(table, ok_calls=10 ** 6))
        self.assertFalse(any("engelledi" in w for w in result["warnings"]), result["warnings"])


class AlternativesPageTests(unittest.TestCase):
    def test_alternatives_page_without_cards_is_no_flights(self):
        body = "Arama sonuçları | Bu arama sonuç vermedi ancak alternatif öneriler bulundu. | Dil Türkçe"
        url = "https://www.google.com/travel/flights?q=one-way%20flights%20from%20BTS%20to%20Istanbul"
        self.assertEqual(classify_page(url, body, 0, 0), "no_flights")


if __name__ == "__main__":
    unittest.main()
