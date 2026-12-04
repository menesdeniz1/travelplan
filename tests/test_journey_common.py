"""travel_engine.journey_common: flight card times, night window and operator links.

Moved from the removed old-router test files (the helpers
moved out of the old multimodal router unchanged).
"""

import unittest

from travel_engine.journey_common import (
    DEFAULT_TIME_VALUE_TRY_PER_HOUR,
    NIGHT_WAIT_MIN_OVERLAP_MINS,
    NIGHT_WAIT_PENALTY_TRY,
    _night_overlap_mins,
    extract_flight_day_offset,
    extract_flight_times,
    get_operator_booking_url,
)


class FlightDayOffsetTests(unittest.TestCase):
    def test_plus_one_suffix_is_next_day(self):
        self.assertEqual(extract_flight_day_offset({"times": "23:50 – 01:05+1"}), 1)
        self.assertEqual(extract_flight_day_offset({"times": "23:10 – 01:35 + 2"}), 2)

    def test_no_suffix_is_same_day(self):
        self.assertEqual(extract_flight_day_offset({"times": "07:55 – 09:10"}), 0)

    def test_missing_or_unparsable_times_is_zero(self):
        self.assertEqual(extract_flight_day_offset({}), 0)
        self.assertEqual(extract_flight_day_offset({"times": "Bilinmiyor"}), 0)


class FlightTimesTests(unittest.TestCase):
    def test_google_times_string(self):
        self.assertEqual(extract_flight_times({"times": "19:30 – 21:45"}), ("19:30", "21:45"))
        self.assertEqual(extract_flight_times({"times": "7:05 – 9:40"}), ("07:05", "09:40"))
        self.assertEqual(extract_flight_times({"times": "23:10 – 01:35+1"}), ("23:10", "01:35"))

    def test_explicit_fields_win(self):
        flight = {"departure_time": " 06:00 ", "arrival_time": "08:15", "times": "10:00 – 12:00"}
        self.assertEqual(extract_flight_times(flight), ("06:00", "08:15"))

    def test_unparsable_times_are_none(self):
        self.assertIsNone(extract_flight_times({}))
        self.assertIsNone(extract_flight_times({"times": "Bilinmiyor"}))
        self.assertIsNone(extract_flight_times({"times": "25:00 – 26:10"}))


class NightWindowTests(unittest.TestCase):
    def test_constants_are_unchanged(self):
        self.assertEqual(DEFAULT_TIME_VALUE_TRY_PER_HOUR, 150.0)
        self.assertEqual(NIGHT_WAIT_MIN_OVERLAP_MINS, 180)
        self.assertEqual(NIGHT_WAIT_PENALTY_TRY, 1500.0)

    def test_overlap_with_the_00_06_window(self):
        # 22:00 -> 07:00 next day overlaps 00:00-06:00 for six hours
        self.assertEqual(_night_overlap_mins(22 * 60, 24 * 60 + 7 * 60), 360)
        # 01:00 -> 02:30 on the search day
        self.assertEqual(_night_overlap_mins(60, 150), 90)
        # day time only
        self.assertEqual(_night_overlap_mins(8 * 60, 20 * 60), 0)

    def test_empty_or_reversed_interval_is_zero(self):
        self.assertEqual(_night_overlap_mins(100, 100), 0)
        self.assertEqual(_night_overlap_mins(200, 100), 0)


class OperatorBookingUrlTests(unittest.TestCase):
    def test_known_operators(self):
        self.assertEqual(get_operator_booking_url("RegioJet"), "https://regiojet.com")
        self.assertEqual(get_operator_booking_url("ÖBB Railjet"), "https://www.oebb.at")
        self.assertEqual(get_operator_booking_url("FlixBus"), "https://www.flixbus.com")
        self.assertEqual(get_operator_booking_url("Hellenic Train"), "https://www.hellenictrain.gr")

    def test_unknown_operator_is_a_search_link(self):
        url = get_operator_booking_url("Arriva")
        self.assertTrue(url.startswith("https://www.google.com/search?q="))
        self.assertIn("Arriva", url)


if __name__ == "__main__":
    unittest.main()
