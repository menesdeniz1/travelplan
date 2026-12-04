"""Ranking and data flags of the route engine through TripPlanner (no network: fake providers, real engine).

Moved from the removed old-router tests (the router ranking and router test files,
tests/test_estimated_data.py MultiModalEstimateTests): the behaviours still hold on the route engine path
and had no equivalent test there.
"""

import unittest

from tests.test_route_engine import DAY, flight, make_engine, seg
from travel_engine.trip_planner import TripPlanner

TABLE = {
    ("Milano", "Barcelona", DAY): [
        flight("Iberia", "08:00 – 10:10", 9000, "MXP ➔ BCN"),
        # No readable times: the connection cannot be checked, so it is never an option
        flight("Vueling", "Bilinmiyor", 100, "MXP ➔ BCN"),
    ],
    ("BGY", "GRO", DAY): [flight("Ryanair", "07:00 – 08:20", 1200, "BGY ➔ GRO")],
}
SEGMENTS = {("Girona", "Barcelona"): [seg("Girona", "Barcelona-Sants", "10:00", 60, 300, est=True)]}


def plan(time_value):
    engine = make_engine(TABLE, SEGMENTS)[0]
    planner = TripPlanner(None, route_engine=engine)
    return planner.plan_trip("Milano", "Barcelona", [DAY], time_value_try_per_hour=time_value,
                             flight_search_budget=30)


def operators(option):
    return [leg["operator"] for leg in option["legs"] if leg["type"] == "flight"]


class TimeValueRankingTests(unittest.TestCase):
    def test_time_value_zero_ranks_pure_price(self):
        options = plan(0)["options"]
        self.assertEqual(options[0]["true_total_try"], min(o["true_total_try"] for o in options))
        self.assertEqual(operators(options[0]), ["Ryanair"])

    def test_high_time_value_ranks_the_shortest_journey_first(self):
        options = plan(10000)["options"]
        self.assertEqual(options[0]["duration_mins"], min(o["duration_mins"] for o in options))
        self.assertEqual(options[0]["kind"], "direct")
        self.assertEqual(operators(options[0]), ["Iberia"])

    def test_default_time_value_keeps_the_much_cheaper_side_route_first(self):
        options = plan(150)["options"]
        self.assertEqual(options[0]["kind"], "side_route")
        self.assertEqual(operators(options[0]), ["Ryanair"])


class DataFlagTests(unittest.TestCase):
    def test_flight_without_readable_times_is_skipped(self):
        result = plan(150)
        flights = [op for option in result["options"] for op in operators(option)]
        self.assertNotIn("Vueling", flights)

    def test_estimated_ground_leg_flags_the_leg_and_the_option(self):
        result = plan(150)
        side = result["cheapest_side_route"]
        self.assertTrue(side["has_estimated_segments"])
        train = [leg for leg in side["legs"] if leg["type"] == "train"]
        self.assertEqual(len(train), 1)
        self.assertTrue(train[0]["is_estimated"])
        direct = result["cheapest_direct"]
        self.assertFalse(direct["has_estimated_segments"])
        self.assertTrue(all(not leg["is_estimated"] for leg in direct["legs"] if leg["type"] == "flight"))


if __name__ == "__main__":
    unittest.main()
