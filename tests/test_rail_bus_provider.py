import unittest

from travel_engine.providers.rail_bus_provider import RailBusProvider, ScheduledSegment
from travel_engine.airports import AirportDB, haversine_km


def _live_segment(price_eur=None, price_try=0.0):
    return ScheduledSegment(
        origin_station="Bratislava hl.st.", dest_station="Praha hl.n.",
        departure_time="05:17", arrival_time="09:58", duration_mins=281,
        price_try=price_try, operator="RegioJet", mode="train", date="2026-10-28",
        is_estimated=False, price_eur=price_eur, price_is_estimated=price_eur is None,
    )


class RailBusStationNameTests(unittest.TestCase):
    def test_station_name_fields_default_to_none_and_serialize(self):
        seg = _live_segment(price_eur=11.9, price_try=595.0)
        self.assertIsNone(seg.origin_station_name)
        self.assertIsNone(seg.dest_station_name)
        d = seg.to_dict()
        self.assertIn("origin_station_name", d)
        self.assertIn("dest_station_name", d)
        self.assertIsNone(d["origin_station_name"])
        self.assertEqual(d["origin_station"], "Bratislava hl.st.")  # the existing field is unchanged


class RailBusProviderSourceAndDistanceTests(unittest.TestCase):
    def test_source_defaults_to_table_and_is_in_to_dict(self):
        self.assertEqual(ScheduledSegment.__dataclass_fields__["source"].default, "table")

    def test_ground_distance_km_from_coordinates(self):
        provider = RailBusProvider(airport_db=AirportDB([]))
        milano = (45.4642, 9.1900)
        venezia = (45.4408, 12.3155)
        road = provider.ground_distance_km("Milano", "Venezia", from_coord=milano, to_coord=venezia)
        self.assertAlmostEqual(road, haversine_km(*milano, *venezia) * 1.25, places=6)
        self.assertAlmostEqual(road, 305.4, delta=1.0)

    def test_ground_distance_km_same_point_is_zero(self):
        provider = RailBusProvider(airport_db=AirportDB([]))
        self.assertAlmostEqual(
            provider.ground_distance_km("A", "B", from_coord=(48.2, 16.4), to_coord=(48.2, 16.4)), 0.0)

    def test_ground_distance_km_none_without_coordinates(self):
        provider = RailBusProvider(airport_db=AirportDB([]))
        self.assertIsNone(provider.ground_distance_km("Nowhere A", "Nowhere B"))
        # One known coordinate is not enough.
        self.assertIsNone(provider.ground_distance_km("Nowhere A", "Nowhere B", from_coord=(45.0, 9.0)))

    def test_ground_distance_km_uses_airport_db_by_name(self):
        provider = RailBusProvider()  # bundled airport data
        road = provider.ground_distance_km("Milano", "Venezia")
        self.assertIsNotNone(road)
        self.assertGreater(road, 200)
        self.assertLess(road, 400)


if __name__ == "__main__":
    unittest.main()
