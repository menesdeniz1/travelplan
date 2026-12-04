"""The provider interfaces of travel_engine/providers/base.py: every real provider conforms, and a new
ground source that only follows the GroundSource protocol takes part in find_ground."""

import inspect
import unittest
from unittest import mock

from travel_engine.airports import AirportDB
from travel_engine.providers import base
from travel_engine.providers.base import (
    FareHintSource,
    FlightProvider,
    GroundProvider,
    GroundSource,
    RouteScheduleSource,
)
from travel_engine.providers.flixbus_provider import FlixBusProvider
from travel_engine.providers.google_flights_provider import GoogleFlightsProvider
from travel_engine.providers.google_maps_transit_provider import GoogleMapsTransitProvider
from travel_engine.providers.live_rail_provider import LiveRailProvider
from travel_engine.providers.obilet_fares import ObiletFromPrices
from travel_engine.providers.obilet_schedule import ObiletScheduleProvider
from travel_engine.providers.rail_bus_provider import _LIVE_SLOTS, RailBusProvider, ScheduledSegment
from travel_engine.providers.transitous_provider import TransitousProvider
from travel_engine.providers.trenitalia_provider import TrenitaliaProvider
from travel_engine.replay import RecordReplayFlightProvider, RecordReplayGroundProvider

_DATE = "2026-11-12"


def _no_network(*args, **kwargs):
    raise AssertionError("no network in this test")


def _ground_sources():
    """One instance of each real ground source, built without any request."""
    return {
        "live": LiveRailProvider(eur_try_rate=50.0),
        "flixbus": FlixBusProvider(),
        "trenitalia": TrenitaliaProvider(),
        "transitous": TransitousProvider(anchor_cache_path=None),
        "google_maps": GoogleMapsTransitProvider(fetch_page=_no_network),
    }


def _seg(dep, arr, *, price_try=900.0, source="table"):
    return ScheduledSegment(
        origin_station="Vienna", dest_station="Budapest", departure_time=dep, arrival_time=arr,
        duration_mins=120, price_try=price_try, operator="Night Owl Rail", mode="train", date=_DATE,
        is_estimated=False, price_is_estimated=False, source=source,
    )


class _OwlRail:
    """A minimal GroundSource: nothing but the protocol's members."""

    name = "owl_rail"

    def __init__(self, segments):
        self.segments = segments
        self.calls = []

    def can_resolve(self, place):
        return place in ("Vienna", "Budapest")

    def search(self, from_place, to_place, date_str, earliest_dep_time=None, *,
               from_coord=None, to_coord=None, max_results=6):
        self.calls.append(dict(from_place=from_place, to_place=to_place, date_str=date_str,
                               earliest_dep_time=earliest_dep_time, from_coord=from_coord,
                               to_coord=to_coord, max_results=max_results))
        return [ScheduledSegment(**{**seg.__dict__}) for seg in self.segments]

    def health_status(self):
        return {"source": self.name, "status": "ok"}


class ProtocolConformanceTests(unittest.TestCase):
    def test_flight_providers_conform(self):
        self.assertIsInstance(GoogleFlightsProvider(), FlightProvider)
        self.assertIsInstance(RecordReplayFlightProvider(mode="passthrough"), FlightProvider)

    def test_search_flights_takes_the_common_parameters(self):
        for cls in (GoogleFlightsProvider, RecordReplayFlightProvider):
            params = inspect.signature(cls.search_flights).parameters
            for name in ("origin", "destination", "departure_date", "return_date", "trip_type"):
                self.assertIn(name, params, f"{cls.__name__}.search_flights lacks {name}")

    def test_every_ground_source_conforms(self):
        for name, source in _ground_sources().items():
            with self.subTest(source=name):
                self.assertIsInstance(source, GroundSource)

    def test_ground_source_search_takes_the_common_parameters(self):
        common = list(inspect.signature(GroundSource.search).parameters)[1:]  # without self
        self.assertEqual(common, ["from_place", "to_place", "date_str", "earliest_dep_time",
                                  "from_coord", "to_coord", "max_results"])
        for name, source in _ground_sources().items():
            params = inspect.signature(source.search).parameters
            with self.subTest(source=name):
                for param in common:
                    self.assertIn(param, params)
                # The first four are positional, in this order, everywhere.
                self.assertEqual(list(params)[:4], common[:4])
                self.assertIsNone(params["earliest_dep_time"].default)
                self.assertIsNone(params["from_coord"].default)
                self.assertIsNone(params["to_coord"].default)
                self.assertNotEqual(params["max_results"].default, inspect.Parameter.empty)

    def test_names_match_the_segment_sources(self):
        sources = _ground_sources()
        self.assertEqual(tuple(sources), base.GROUND_SOURCE_NAMES)
        for name, source in sources.items():
            self.assertEqual(source.name, name)
        # The live slots of RailBusProvider tag their segments with the same values.
        rail = RailBusProvider(airport_db=AirportDB.load_default(),
                               **{slot.attr: sources[slot.tag] for slot in _LIVE_SLOTS})
        for slot in _LIVE_SLOTS:
            self.assertEqual(getattr(rail, slot.attr).name, slot.tag)

    def test_obilet_add_ons_have_their_own_roles(self):
        fares = ObiletFromPrices(fetch_html=_no_network)
        schedule = ObiletScheduleProvider(fetch_html=_no_network)
        self.assertIsInstance(fares, FareHintSource)
        self.assertNotIsInstance(fares, GroundSource)
        self.assertIsInstance(schedule, RouteScheduleSource)
        self.assertNotIsInstance(schedule, GroundSource)
        self.assertEqual(fares.name, "obilet")
        self.assertEqual(schedule.name, "obilet_page")

    def test_ground_providers_conform(self):
        self.assertIsInstance(RailBusProvider(airport_db=AirportDB.load_default()), GroundProvider)
        self.assertIsInstance(RecordReplayGroundProvider(mode="passthrough"), GroundProvider)
        params = inspect.signature(RailBusProvider.find_ground).parameters
        for name in inspect.signature(GroundProvider.find_ground).parameters:
            self.assertIn(name, params)

    def test_live_rail_search_keeps_its_answer_without_max_results(self):
        rail = LiveRailProvider(eur_try_rate=50.0)
        conns = [mock.Mock(transfers=0, segment=_seg(dep, "23:00")) for dep in ("12:00", "08:00", "10:00")]
        for conn in conns:
            conn.segment.price_eur = 10.0
        with mock.patch.object(rail, "_search_cache_get", return_value=conns):
            every = rail.search("Vienna", "Budapest", _DATE)
            capped = rail.search("Vienna", "Budapest", _DATE, max_results=2)
        self.assertEqual([s.departure_time for s in every], ["12:00", "08:00", "10:00"])
        self.assertEqual([s.departure_time for s in capped], ["08:00", "10:00"])


class PluggedGroundSourceTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch("travel_engine.fx.get_eur_try_rate", return_value=(50.0, "test", False))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.airports = AirportDB.load_default()

    def test_a_protocol_only_source_shows_up_in_find_ground(self):
        owl = _OwlRail([_seg("07:15", "09:40"), _seg("18:05", "20:30")])
        self.assertIsInstance(owl, GroundSource)
        rail = RailBusProvider(airport_db=self.airports, ground_sources=[owl])

        found = rail.find_ground("Vienna", "Budapest", _DATE, earliest_dep_time="08:00",
                                 from_coord=(48.2, 16.37), to_coord=(47.5, 19.04))

        self.assertEqual([(s.departure_time, s.source) for s in found], [("18:05", "owl_rail")])
        # One whole-day call through the common signature, with the coordinates.
        self.assertEqual(owl.calls, [dict(from_place="Vienna", to_place="Budapest", date_str=_DATE,
                                          earliest_dep_time=None, from_coord=(48.2, 16.37),
                                          to_coord=(47.5, 19.04), max_results=500)])
        self.assertEqual(rail.sources_health()["owl_rail"], {"source": "owl_rail", "status": "ok"})

        # The whole-day answer is reused for another earliest time of the same pair and day.
        again = rail.find_ground("Vienna", "Budapest", _DATE, from_coord=(48.2, 16.37), to_coord=(47.5, 19.04))
        self.assertEqual([s.departure_time for s in again], ["07:15", "18:05"])
        self.assertEqual(len(owl.calls), 1)

    def test_a_plugged_source_merges_with_the_built_in_ones(self):
        owl = _OwlRail([_seg("09:02", "11:05", price_try=700.0)])
        flix = _OwlRail([_seg("09:00", "11:00", price_try=1000.0)])
        flix.name = "flixbus"
        rail = RailBusProvider(airport_db=self.airports, bus_provider=flix, ground_sources=[owl])
        found = rail.find_ground("Vienna", "Budapest", _DATE)
        # Same service from two sources: the cheaper known fare stays (see _merge_ground).
        self.assertEqual([(s.source, s.price_try) for s in found], [("owl_rail", 700.0)])

    def test_a_source_that_cannot_resolve_is_skipped(self):
        owl = _OwlRail([_seg("07:15", "09:40")])
        rail = RailBusProvider(airport_db=self.airports, ground_sources=[owl])
        found = rail.find_ground("Vienna", "Atlantis", _DATE, allow_estimate=False)
        self.assertEqual(found, [])
        self.assertEqual(owl.calls, [])

    def test_names_of_built_in_sources_are_refused(self):
        for taken in ("flixbus", "live", "regiojet", "google_maps", "estimate"):
            owl = _OwlRail([])
            owl.name = taken
            with self.subTest(name=taken), self.assertRaises(ValueError):
                RailBusProvider(airport_db=self.airports, ground_sources=[owl])

    def test_default_health_keys_are_unchanged(self):
        rail = RailBusProvider(airport_db=self.airports)
        self.assertEqual(list(rail.sources_health()),
                         ["regiojet", "flixbus", "trenitalia", "transitous", "google_maps", "obilet"])


if __name__ == "__main__":
    unittest.main()
