"""Next-day second flight (route_engine next_day_queue) into a region destination.

A region such as "Girit" (REGION_GROUPS: HER, CHQ, JSH) is searched by its own airport codes in the
direct category (RouteEngine endpoints, up to VIA_CITY_ENDS). The next-day pass must search the same
endpoints, not the region name. Other destinations keep exactly the searches they had before.
No network: fake flight/ground providers and costs, real AirportDB.
"""

import unittest

from test_route_engine import DAY, flight, make_engine

NEXT = "2026-10-29"


def next_day_calls(flights):
    return [call for call in flights.calls if call[2] == NEXT]


class RegionNextDayTests(unittest.TestCase):
    """Istanbul -> Girit: Istanbul -> ATH lands at 21:10, the second flight ATH -> Crete is the next day."""

    TABLE = {
        ("Istanbul", "ATH", DAY): [flight("Pegasus", "20:00 – 21:10", 1000, "SAW ➔ ATH")],
        ("ATH", "CHQ", NEXT): [flight("Aegean", "08:00 – 08:50", 800, "ATH ➔ CHQ")],
    }

    def search(self):
        engine, flights, _, _ = make_engine(self.TABLE)
        result = engine.search("Istanbul", "Girit", [DAY], max_stops=1, flight_search_budget=60)
        return result, flights

    def test_next_day_search_covers_each_region_airport(self):
        result, flights = self.search()
        self.assertIn("ATH", result["candidates"]["hubs"])
        calls = next_day_calls(flights)
        self.assertIn(("ATH", "HER", NEXT), calls)
        self.assertIn(("ATH", "CHQ", NEXT), calls)
        self.assertNotIn(("ATH", "Girit", NEXT), calls)

    def test_next_day_flight_to_the_second_region_airport_builds_a_chain(self):
        result, _ = self.search()
        legs = [[(l["from"], l["to"], l["depart_at"][:10]) for l in o["legs"] if l["type"] == "flight"]
                for o in result["options"]]
        self.assertIn([("SAW", "ATH", DAY), ("ATH", "CHQ", NEXT)], legs)


class NonRegionNextDayTests(unittest.TestCase):
    """Atina -> Prag (a single-airport city): the next-day searches are unchanged, one per landed hub,
    by the destination's single request."""

    TABLE = {
        ("Atina", "BUD", DAY): [flight("Wizz Air", "20:00 – 21:40", 1000, "ATH ➔ BUD")],
        ("Atina", "SOF", DAY): [flight("Wizz Air", "19:00 – 20:10", 700, "ATH ➔ SOF")],
        ("BUD", "Prag", NEXT): [flight("Wizz Air", "07:00 – 08:30", 900, "BUD ➔ PRG")],
    }

    def test_next_day_searches_are_unchanged(self):
        engine, flights, _, _ = make_engine(self.TABLE)
        result = engine.search("Atina", "Prag", [DAY], max_stops=1, flight_search_budget=30)
        hubs = result["candidates"]["hubs"]
        self.assertTrue({"BUD", "SOF"} <= set(hubs))
        expected = [(hub, "Prag", NEXT) for hub in hubs if hub in ("BUD", "SOF")]
        self.assertEqual(sorted(next_day_calls(flights)), sorted(expected))


if __name__ == "__main__":
    unittest.main()
