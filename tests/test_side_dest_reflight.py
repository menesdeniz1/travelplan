"""Automatic mode: landing at a destination-side candidate airport and flying on from the same airport.

Prag -> Viyana: BTS is a destination-side candidate (a city place reached by the airport -> city transfer).
direct_connection skips the BTS -> Bratislava -> BTS round trip when there is no stay, so the chain needs the
airport node (arrivals) to fly on from BTS: a separate-ticket connection, at least SEPARATE_TICKET_GAP_MINS.
No network: fake flight/ground providers and costs, real AirportDB.
"""

import unittest

from test_route_engine import DAY, flight, make_engine, minutes_between, seg

from travel_engine.route_engine.constants import SEPARATE_TICKET_GAP_MINS

NEXT = "2026-10-29"
PRG_BTS = ("PRG", "BTS", DAY)
BTS_VIE_SAME_DAY = ("BTS", "VIE", DAY)      # lcc_origin: BTS is an origin-side candidate too
BTS_VIE_NEXT_DAY = ("BTS", "Viyana", NEXT)  # next_day_queue: connection airport -> destination

FIRST = [flight("Ryanair", "07:00 – 08:00", 500, "PRG ➔ BTS")]


def search(table, segments=None, **kwargs):
    engine, flights, _, _ = make_engine(table, segments)
    result = engine.search("Prag", "Viyana", [DAY], max_stops=1, flight_search_budget=60, **kwargs)
    return result, flights


def flight_legs(option):
    return [leg for leg in option["legs"] if leg["type"] == "flight"]


def signature(option):
    return tuple((leg["type"], leg["from"], leg["to"], leg["depart_at"]) for leg in option["legs"])


def reflights(result):
    """Options whose main legs are PRG -> BTS then BTS -> VIE by air."""
    out = []
    for option in result["options"]:
        legs = flight_legs(option)
        if [(leg["from"], leg["to"]) for leg in legs] == [("PRG", "BTS"), ("BTS", "VIE")]:
            out.append(option)
    return out


class SideDestReflightTests(unittest.TestCase):
    TABLE = {
        PRG_BTS: FIRST,
        BTS_VIE_SAME_DAY: [flight("TestAir", "13:00 – 13:40", 300, "BTS ➔ VIE")],
        BTS_VIE_NEXT_DAY: [flight("TestAir", "08:00 – 08:40", 300, "BTS ➔ VIE")],
    }

    def test_candidates(self):
        result, flights = search(self.TABLE)
        self.assertIn("BTS", result["candidates"]["dest_side"])
        self.assertNotIn("BTS", result["candidates"]["hubs"])
        self.assertIn(PRG_BTS, flights.calls)
        self.assertIn(BTS_VIE_SAME_DAY, flights.calls)
        self.assertIn(BTS_VIE_NEXT_DAY, flights.calls)

    def test_a_flight_then_flight_from_the_same_airport(self):
        result, _ = search(self.TABLE)
        options = reflights(result)
        departures = sorted(flight_legs(o)[1]["depart_at"] for o in options)
        self.assertEqual(departures, [f"{DAY}T13:00", f"{NEXT}T08:00"])
        for option in options:
            first, second = flight_legs(option)
            self.assertEqual(first["to"], second["from"])
            self.assertGreaterEqual(minutes_between(first["arrive_at"], second["depart_at"]),
                                    SEPARATE_TICKET_GAP_MINS)
            self.assertTrue(option["separate_tickets"])
            # Airport -> airport: no BTS -> Bratislava -> BTS round trip between the two flights
            self.assertEqual([leg["type"] for leg in option["legs"]],
                             ["transfer", "flight", "flight", "transfer"])

    def test_b_connection_shorter_than_the_separate_ticket_gap_is_not_built(self):
        table = {
            PRG_BTS: FIRST,
            BTS_VIE_SAME_DAY: [flight("TestAir", "09:30 – 10:10", 300, "BTS ➔ VIE")],
        }
        result, _ = search(table)
        self.assertEqual(reflights(result), [])
        self.assertEqual(result["options"], [])

    def test_c_ground_from_the_candidate_city_is_unchanged(self):
        segments = {("Bratislava", "Viyana"): [seg("Bratislava", "Wien Hbf", "10:00", 60, 200)]}
        result, _ = search({PRG_BTS: FIRST}, segments)
        self.assertEqual(sorted(signature(o) for o in result["options"]), sorted([
            (("transfer", "Prag", "PRG", f"{DAY}T04:30"), ("flight", "PRG", "BTS", f"{DAY}T07:00"),
             ("transfer", "BTS", "Bratislava", f"{DAY}T08:00"), ("train", "Bratislava", "Wien Hbf", f"{DAY}T10:00")),
            (("transfer", "Prag", "PRG", f"{DAY}T04:30"), ("flight", "PRG", "BTS", f"{DAY}T07:00"),
             ("transfer", "BTS", "Bratislava", f"{DAY}T08:00"), ("train", "Bratislava", "Wien Hbf", f"{NEXT}T10:00")),
        ]))

    def test_d_stay_at_the_candidate_keeps_the_city_round_trip(self):
        """With a 240 minute stay at BTS the traveller goes into the city and back, as before: landing 08:00,
        city 08:30, stay until 12:30, back at the airport 13:00 + 120 minute buffer. The 13:00 flight is too
        early; only the next morning's flight is taken, and no airport -> airport connection is offered."""
        result, _ = search(self.TABLE, min_stay_mins={"BTS": 240})
        self.assertEqual([signature(o) for o in result["options"]], [
            (("transfer", "Prag", "PRG", f"{DAY}T04:30"), ("flight", "PRG", "BTS", f"{DAY}T07:00"),
             ("transfer", "BTS", "Bratislava", f"{DAY}T08:00"), ("transfer", "Bratislava", "BTS", f"{DAY}T12:30"),
             ("flight", "BTS", "VIE", f"{NEXT}T08:00"), ("transfer", "VIE", "Viyana", f"{NEXT}T08:40")),
        ])
        self.assertEqual(result["options"][0]["stopover"], {"place": "BTS", "mins": 240})

    def test_e_each_flight_pair_is_offered_once(self):
        result, _ = search(self.TABLE)
        signatures = [signature(o) for o in result["options"]]
        self.assertEqual(len(signatures), len(set(signatures)))
        pairs = [tuple((leg["from"], leg["to"], leg["depart_at"]) for leg in flight_legs(o))
                 for o in result["options"]]
        self.assertEqual(len(pairs), len(set(pairs)))
        self.assertEqual(len(result["options"]), 2)


if __name__ == "__main__":
    unittest.main()
