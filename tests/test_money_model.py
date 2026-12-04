"""The money model end to end: sources, route engine + planner, /api/trip-search and stored records.

Every price keeps its old ``*_try`` float; next to it sits ``price`` (the fare in the source's own
currency) or an unsuffixed TRY Money twin for totals. No network: every source is served from the
fixtures in tests/fixtures, the rates are fixed, the flight/ground providers of the engine are fakes.
"""

import json
import os
import tempfile
import unittest
import urllib.parse
from dataclasses import replace
from io import BytesIO
from unittest import mock

from travel_engine import fx
from travel_engine.airports import AirportDB, haversine_km
from travel_engine.flight_cache import FlightCache
from travel_engine.ground_cache import GroundCache
from travel_engine.money import Money, record_currency
from travel_engine.notifier import AlertNotifier
from travel_engine.price_history import PriceHistoryManager
from travel_engine.providers import flixbus_provider as fp
from travel_engine.providers import trenitalia_provider as tp
from travel_engine.providers.flixbus_provider import FlixBusProvider
from travel_engine.providers.google_maps_transit_provider import parse_departures
from travel_engine.providers.live_rail_provider import LiveRailProvider
from travel_engine.providers.obilet_schedule import ObiletScheduleProvider
from travel_engine.providers.rail_bus_provider import RailBusProvider, ScheduledSegment, segment_from_dict
from travel_engine.providers.trenitalia_provider import TrenitaliaProvider
from travel_engine.replay import RecordReplayFlightProvider, RecordReplayGroundProvider
from travel_engine.route_engine import RouteEngine
from travel_engine.tracker import PriceTracker
from travel_engine.trip_planner import TripPlanner

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def _bytes(*parts):
    with open(os.path.join(FIXTURES, *parts), "rb") as f:
        return f.read()


def _text(*parts):
    return _bytes(*parts).decode("utf-8")


class _Response:
    def __init__(self, body: bytes):
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _money(amount, currency):
    return {"amount": amount, "currency": currency}


def _assert_segment_money(test, seg, amount, currency, price_try):
    """The segment's fare in its own currency, with price_try as the old tests expect it."""
    test.assertEqual(seg.price_try, price_try)
    test.assertEqual(seg.price, Money(amount, currency))
    data = seg.to_dict()
    test.assertEqual(data["price"], _money(amount, currency))
    test.assertEqual(data["price_try"], price_try)
    # The dict round-trips through caches and cassettes; price is derived again on read
    test.assertEqual(segment_from_dict(data).price, Money(amount, currency))


# ---------------------------------------------------------------- ground sources

class GroundSourceMoneyTests(unittest.TestCase):
    """Each ground source's segments: price in the source's currency, price_try as before."""

    def test_regiojet_fare_is_in_euro(self):
        provider = LiveRailProvider(eur_try_rate=50.0)
        body = _bytes("rail", "regiojet_bts_prg_2026-10-28.json")
        with mock.patch("travel_engine.providers.live_rail_provider.urllib.request.urlopen",
                        return_value=_Response(body)):
            segs = provider.get_schedules("Bratislava hl.st.", "Praha hl.n.", "2026-10-28")
        _assert_segment_money(self, segs[0], 11.9, "EUR", 595.0)  # 11.9 EUR * 50.0, as before

    def test_flixbus_fare_is_in_euro(self):
        milan = "40ddcc6e-8646-11e6-9066-549f350fcb0c"
        venice = "40dea03b-8646-11e6-9066-549f350fcb0c"
        autocomplete = {"Milan": _bytes("flixbus", "autocomplete_milan.json"),
                        "Venice": _bytes("flixbus", "autocomplete_venice.json")}
        search = _bytes("flixbus", "search_milan_venice_2026-11-05.json")

        def urlopen(request, timeout=None):
            url = request.full_url
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
            if "/autocomplete/cities" in url:
                return _Response(autocomplete.get(query["q"][0], b"[]"))
            if (query.get("from_city_id"), query.get("to_city_id")) == ([milan], [venice]):
                return _Response(search)
            return _Response(b'{"trips": []}')

        patches = [
            mock.patch.object(fp.urllib.request, "urlopen", side_effect=urlopen),
            mock.patch.object(fp, "_now", lambda: 1000.0),
            mock.patch.object(fp, "_sleep", lambda secs: None),
            mock.patch.object(fx, "get_eur_try_rate", return_value=(50.0, "test", True)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        fp._limiter.last = None
        self.addCleanup(setattr, fp._limiter, "last", None)

        segs = FlixBusProvider(min_interval_secs=0).search("Milan", "Venice", "2026-11-05",
                                                           max_results=10, max_transfers=1)
        _assert_segment_money(self, segs[0], 17.48, "EUR", 874.0)  # as in test_flixbus_provider

    def test_trenitalia_fare_is_in_euro(self):
        tp._reset_shared_state_for_tests()
        self.addCleanup(tp._reset_shared_state_for_tests)
        solutions = _bytes("trenitalia", "solutions_milano_venezia_2026-11-09.json")

        def urlopen(request, timeout=None):
            if "/ticket/solutions" in request.full_url:
                body = json.loads(request.data.decode("utf-8"))
                if (body["departureLocationId"], body["arrivalLocationId"]) == (830001700, 830002593):
                    return _Response(solutions)
                return _Response(b'{"solutions": []}')
            return _Response(b"[]")

        patches = [
            mock.patch.object(tp.urllib.request, "urlopen", side_effect=urlopen),
            mock.patch.object(tp, "_now", lambda: 1000.0),
            mock.patch.object(tp, "_sleep", lambda secs: None),
            mock.patch.object(fx, "convert_to_try",
                              side_effect=lambda amount, currency, timeout=6.0: round(float(amount) * 50.0, 2)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        segs = TrenitaliaProvider().search("Milano", "Venezia", "2026-11-09")
        _assert_segment_money(self, segs[0], 22.4, "EUR", 1120.0)  # as in test_trenitalia_provider

    def test_google_maps_euro_fare_and_missing_fare(self):
        with mock.patch("travel_engine.fx.get_eur_try_rate", return_value=(50.0, "test", False)):
            segs = parse_departures(_text("gmaps", "milano_venezia_en.txt"), date_str="2026-11-09",
                                    origin="Milano", dest="Venezia")
        _assert_segment_money(self, segs[0], 29.9, "EUR", 1495.0)
        unpriced = segs[1]
        self.assertIsNone(unpriced.price_try)
        self.assertIsNone(unpriced.price)
        self.assertIsNone(unpriced.to_dict()["price"])

    def test_static_table_fare_is_in_lira(self):
        with mock.patch("travel_engine.fx.get_eur_try_rate", return_value=(54.0, "test", False)):
            segs = RailBusProvider(airport_db=AirportDB.load_default()).find_ground(
                "Wien Hbf", "Praha hl.n.", "2026-10-28", max_results=10)
        self.assertEqual(segs[0].source, "table")
        _assert_segment_money(self, segs[0], 750.0, "TRY", 750.0)

    def test_distance_estimate_fare_is_in_euro(self):
        milano, venezia = (45.4642, 9.1900), (45.4408, 12.3155)
        with mock.patch("travel_engine.fx.get_eur_try_rate", return_value=(54.0, "test", False)):
            segs = RailBusProvider(airport_db=AirportDB.load_default()).find_ground(
                "Milano", "Venezia", "2026-10-28", from_coord=milano, to_coord=venezia, max_results=1)
        seg = segs[0]
        self.assertEqual(seg.source, "estimate")
        self.assertEqual(seg.price, Money(seg.price_eur, "EUR"))
        self.assertEqual(seg.price_try, round(seg.price_eur * 54.0, 2))  # unchanged formula

    def test_obilet_page_has_no_fare_but_a_lira_from_price(self):
        html = _text("obilet", "dedeagac-istanbul.html")
        segs = ObiletScheduleProvider(fetch_html=lambda url: html).departures(
            "Dedeağaç", "İstanbul", date_str="2026-10-25")
        first = segs[0]
        self.assertIsNone(first.price_try)
        self.assertIsNone(first.price)
        self.assertEqual(first.price_from_try, 840.0)
        self.assertEqual(first.price_from, Money(840.0, "TRY"))
        data = first.to_dict()
        self.assertIsNone(data["price"])
        self.assertEqual(data["price_from"], _money(840.0, "TRY"))

    def test_table_price_filled_into_a_live_segment_is_in_lira(self):
        """get_schedules: a live segment without a fare gets the table price (TRY), not a euro price."""
        live = [ScheduledSegment(origin_station="Wien Hbf", dest_station="Praha hl.n.", departure_time="08:00",
                                 arrival_time="12:00", duration_mins=240, price_try=None, operator="RegioJet",
                                 mode="train", date="2026-10-28", is_estimated=False, price_eur=None)]
        stub = mock.Mock()
        stub.get_schedules.return_value = live
        provider = RailBusProvider(live_provider=stub, airport_db=AirportDB.load_default())
        segs = provider.get_schedules("Wien Hbf", "Praha hl.n.", "2026-10-28")
        self.assertEqual(segs[0].source, "live")
        self.assertEqual(segs[0].price, Money(segs[0].price_try, "TRY"))


# ---------------------------------------------------------------- route engine + planner

DAY = "2026-10-28"


def _flight(airline, times, price, airports):
    return {"source": "test", "airline": airline, "times": times, "duration": "2 sa.", "airports": airports,
            "stops": "Aktarmasız", "stops_count": 0, "is_direct": True, "layover_info": "",
            "total_price_try": float(price), "currency": "TRY", "trip_type": "Tek yön", "badge": None,
            "google_flights_url": "https://www.google.com/travel/flights?q=test"}


def _seg(dep, mins, price_try, price_eur=None):
    return ScheduledSegment(
        origin_station="Girona", dest_station="Barcelona-Sants", departure_time=dep, arrival_time="",
        duration_mins=mins, price_try=price_try, operator="Renfe", mode="train", date="", is_estimated=False,
        price_eur=price_eur, price_is_estimated=False, source="live",
    )


class _Flights:
    def __init__(self, table):
        self.table = table

    def search_flights(self, origin="", destination="", departure_date="", return_date=None, trip_type="oneway"):
        return [dict(item) for item in self.table.get((origin, destination, departure_date), [])]


class _Ground:
    def __init__(self, segments):
        self.segments = segments

    def find_ground(self, from_place, to_place, date_str, earliest_dep_time=None, from_coord=None,
                    to_coord=None, max_results=6, max_road_km=700.0):
        out = [replace(item, date=date_str) for item in self.segments.get((from_place, to_place), [])
               if not earliest_dep_time or item.departure_time >= earliest_dep_time]
        return out[:max_results]

    def ground_distance_km(self, from_place, to_place, from_coord=None, to_coord=None):
        if from_coord and to_coord:
            return haversine_km(from_coord[0], from_coord[1], to_coord[0], to_coord[1]) * 1.2
        return None


class _Costs:
    def airport_transfer(self, iata, at_time=None):
        return {"duration_mins": 30, "price_try": 150.0, "mode": "bus", "is_estimated": False, "note": ""}

    def cost_breakdown(self, legs, hotel_nights=0, hotel_place=None, cabin_bag=True, checked_bag=False):
        tickets = sum(leg["price_try"] for leg in legs if leg["type"] != "transfer" and leg["price_try"] is not None)
        transfers = sum(leg["price_try"] for leg in legs if leg["type"] == "transfer")
        return {"tickets": tickets, "baggage": 0.0, "transfers": transfers, "hotel": 0.0,
                "total": tickets + transfers, "estimated_parts": []}

    def journey_risk(self, legs, separate_tickets):
        return {"level": "medium" if separate_tickets else "low", "score": 0, "reasons": [], "connections": 0}


TABLE = {
    ("Milano", "Barcelona", DAY): [_flight("Iberia", "08:00 – 10:10", 9000, "MXP ➔ BCN")],
    ("BGY", "GRO", DAY): [_flight("Ryanair", "07:00 – 08:20", 1200, "BGY ➔ GRO")],
}


def _planner(segments):
    flights = _Flights(TABLE)
    engine = RouteEngine(flights, _Ground(segments), airport_db=AirportDB.load_default(), costs=_Costs())
    return TripPlanner(flights, route_engine=engine)


def _all_options(result):
    seen = list(result["options"]) + list(result.get("near_misses") or [])
    for key in ("best", "cheapest", "fastest", "best_direct", "best_side_route"):
        if isinstance(result.get(key), dict):
            seen.append(result[key])
    return seen


class EngineAndPlannerMoneyTests(unittest.TestCase):
    def check_invariants(self, result):
        legs_checked = 0
        for option in _all_options(result):
            self.assertEqual(option["true_total"], _money(option["true_total_try"], "TRY"))
            self.assertEqual(option["total"], _money(option["total_try"], "TRY"))
            self.assertEqual(option["total_lower_bound"], _money(option["total_lower_bound_try"], "TRY"))
            for leg in option["legs"]:
                legs_checked += 1
                self.assertIn("price", leg)
                if leg["price_try"] is None:
                    self.assertIsNone(leg["price"])
                    continue
                self.assertIsInstance(leg["price"], dict)
                if leg["price"]["currency"] == "TRY":
                    self.assertEqual(leg["price"]["amount"], leg["price_try"])
        self.assertGreater(legs_checked, 0)

    def test_priced_legs_carry_price_in_the_source_currency(self):
        planner = _planner({("Girona", "Barcelona"): [_seg("10:00", 60, 645.0, price_eur=12.9)]})
        result = planner.plan_trip("Milano", "Barcelona", [DAY], max_stops=2, flight_search_budget=30)
        self.check_invariants(result)
        best = result["best"]
        self.assertEqual(best["kind"], "side_route")
        by_type = {leg["type"]: leg for leg in best["legs"]}
        self.assertEqual(by_type["train"]["price"], _money(12.9, "EUR"))
        self.assertEqual(by_type["train"]["price_try"], 645.0)
        self.assertEqual(by_type["flight"]["price"], _money(1200.0, "TRY"))
        self.assertEqual(by_type["transfer"]["price"], _money(150.0, "TRY"))
        self.assertEqual(best["true_total"], {"amount": best["true_total_try"], "currency": "TRY"})

    def test_money_fields_change_no_number(self):
        """Scores, totals and order are the same with or without the euro amount on the segment."""
        eur = _planner({("Girona", "Barcelona"): [_seg("10:00", 60, 645.0, price_eur=12.9)]})
        lira = _planner({("Girona", "Barcelona"): [_seg("10:00", 60, 645.0)]})
        a = eur.plan_trip("Milano", "Barcelona", [DAY], max_stops=2, flight_search_budget=30)
        b = lira.plan_trip("Milano", "Barcelona", [DAY], max_stops=2, flight_search_budget=30)
        key = lambda r: [(o["kind"], o["score"], o["true_total_try"], o["rank_total_try"]) for o in r["options"]]
        self.assertEqual(key(a), key(b))
        self.assertTrue(key(a))

    def test_unpriced_leg_has_no_price(self):
        planner = _planner({("Girona", "Barcelona"): [_seg("10:00", 60, None)]})
        result = planner.plan_trip("Milano", "Barcelona", [DAY], max_stops=2, flight_search_budget=30)
        self.check_invariants(result)
        unpriced = [leg for o in result["options"] for leg in o["legs"] if leg["type"] == "train"]
        self.assertTrue(unpriced)
        for leg in unpriced:
            self.assertIsNone(leg["price_try"])
            self.assertIsNone(leg["price"])

    def test_roundtrip_combos_and_flex_entries_carry_total_money(self):
        table = dict(TABLE)
        table[("Barcelona", "Milano", "2026-10-30")] = [_flight("Iberia", "12:00 – 14:00", 8000, "BCN ➔ MXP")]
        flights = _Flights(table)
        engine = RouteEngine(flights, _Ground({}), airport_db=AirportDB.load_default(), costs=_Costs())
        result = TripPlanner(flights, route_engine=engine).plan_trip(
            "Milano", "Barcelona", [DAY], max_stops=0, flight_search_budget=10, return_dates=["2026-10-30"])
        combos = result["roundtrip"]["combos"]
        self.assertTrue(combos)
        for combo in combos:
            self.assertEqual(combo["total"], _money(combo["total_try"], "TRY"))


# ---------------------------------------------------------------- HTTP API

class TripSearchApiMoneyTests(unittest.TestCase):
    def test_response_carries_old_and_new_fields_together(self):
        import server_v2
        from server_v2 import TravelPlanAPIHandler

        class Handler(TravelPlanAPIHandler):
            def __init__(self, request_bytes):
                self.client_address = ("127.0.0.1", 12345)
                self.rfile = BytesIO(request_bytes)
                self.wfile = BytesIO()
                self.raw_requestline = self.rfile.readline()
                self.parse_request()

            def log_message(self, format, *args):
                pass

        # The old request parameters (budget, ...) are accepted as before
        query = urllib.parse.urlencode({"origin": "Milano", "destination": "Barcelona", "depart_dates": "2030-10-28",
                                        "budget": "30"})
        handler = Handler(f"GET /api/trip-search?{query} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode("utf-8"))
        with mock.patch.object(server_v2, "trip_planner", _planner_for_day("2030-10-28")), \
                mock.patch.object(server_v2, "search_log", mock.Mock()):
            handler.do_GET()
        raw = handler.wfile.getvalue()
        header_blob, body = raw.split(b"\r\n\r\n", 1)
        self.assertIn(b" 200 ", header_blob.split(b"\r\n")[0] + b" ")
        data = json.loads(body.decode("utf-8"))
        self.assertTrue(data["options"])
        for option in data["options"]:
            self.assertIn("true_total_try", option)
            self.assertEqual(option["true_total"], {"amount": option["true_total_try"], "currency": "TRY"})
            for leg in option["legs"]:
                self.assertIn("price_try", leg)
                self.assertIn("price", leg)
                self.assertIn("price_from_try", leg)
                self.assertIn("price_from", leg)
        train = [leg for o in data["options"] for leg in o["legs"] if leg["type"] == "train"]
        self.assertTrue(train)
        self.assertEqual(train[0]["price"], {"amount": 12.9, "currency": "EUR"})
        self.assertEqual(train[0]["price_try"], 645.0)


def _planner_for_day(day):
    table = {(o, d, day): cards for (o, d, _old), cards in TABLE.items()}
    flights = _Flights(table)
    segments = {("Girona", "Barcelona"): [_seg("10:00", 60, 645.0, price_eur=12.9)]}
    engine = RouteEngine(flights, _Ground(segments), airport_db=AirportDB.load_default(), costs=_Costs())
    return TripPlanner(flights, route_engine=engine)


# ---------------------------------------------------------------- stored records and caches

OLD_SEGMENT = {  # a ground cache / cassette row written before the money model (no "price")
    "origin_station": "PRG", "dest_station": "VIE", "departure_time": "08:15", "arrival_time": "12:45",
    "duration_mins": 270, "price_try": 680.0, "operator": "RegioJet", "mode": "train", "date": DAY,
    "is_estimated": False, "price_eur": 18.5, "price_is_estimated": False, "source": "live",
    "origin_station_name": "Praha hl.n.", "dest_station_name": "Wien Hbf", "price_from_try": None,
}


class BackwardCompatibilityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def test_old_ground_cache_rows_get_price_from_the_stored_fields(self):
        cache = GroundCache(os.path.join(self.dir, "ground_cache.db"), clock=lambda: 1000.0)
        table_row = dict(OLD_SEGMENT, price_eur=None, price_try=750.0, source="table")
        self.assertTrue(cache.put("regiojet", "PRG", "VIE", DAY, [OLD_SEGMENT, table_row]))
        rows = cache.get("regiojet", "PRG", "VIE", DAY)
        segs = [segment_from_dict(row) for row in rows]
        self.assertEqual(segs[0].price, Money(18.5, "EUR"))
        self.assertEqual(segs[0].price_try, 680.0)  # never recomputed
        self.assertEqual(segs[1].price, Money(750.0, "TRY"))

    def test_old_replay_cassettes_are_read(self):
        replay_dir = os.path.join(FIXTURES, "replay")
        ground = RecordReplayGroundProvider(provider=None, storage_dir=replay_dir, mode="replay")
        segs = ground.find_ground("PRG", "VIE", "2026-10-28")
        self.assertEqual(segs[0].price, Money(18.5, "EUR"))
        self.assertEqual(segs[0].price_try, 680.0)
        flights = RecordReplayFlightProvider(provider=None, storage_dir=replay_dir, mode="replay")
        cards = flights.search_flights("SAW", "PRG", "2026-11-01", trip_type="oneway")
        self.assertEqual(cards[0]["total_price_try"], 2850.0)
        self.assertEqual(cards[0]["total_price"], {"amount": 2850.0, "currency": "TRY"})

    def test_old_flight_cache_rows_get_total_price(self):
        path = os.path.join(self.dir, "flight_cache.db")
        cache = FlightCache(path, clock=lambda: 1000.0)
        cache.put_results("SAW-PRG-oneway", DAY, "ok", [{"airline": "Pegasus", "total_price_try": 2850.0}])
        hit = cache.get_results("SAW-PRG-oneway", DAY)
        self.assertEqual(hit["results"][0]["total_price"], {"amount": 2850.0, "currency": "TRY"})
        self.assertEqual(hit["results"][0]["total_price_try"], 2850.0)

    def test_old_watch_without_currency_is_read_as_lira(self):
        tracker = PriceTracker(storage_path=os.path.join(self.dir, "watches.json"))
        old = {"id": "w_old", "origin": "IST", "destination": "PRG", "target_budget_try": 5000.0,
               "departure_date": "2030-10-28", "active": True, "created_at": "2026-10-01T10:00:00+00:00",
               "last_alert_price": 4800.0,
               "history": [{"timestamp": "2026-10-02T10:00:00+00:00", "price_try": 5200.0}]}
        with tracker._store.transaction() as conn:
            conn.execute("INSERT INTO watches (id, data, updated_at) VALUES (?, ?, ?)",
                         ("w_old", json.dumps(old), "2026-10-02T10:00:00+00:00"))
        tracker.load()
        watch = tracker.get_watch("w_old")
        self.assertEqual(watch.currency, "TRY")
        self.assertEqual(watch.target_budget_try, 5000.0)
        self.assertEqual(watch.history[-1].price_try, 5200.0)
        data = watch.to_dict()
        self.assertEqual(data["currency"], "TRY")
        self.assertEqual(data["latest_price"], 5200.0)
        self.assertEqual(data["target_budget_try"], 5000.0)

    def test_new_watches_are_written_with_their_currency(self):
        path = os.path.join(self.dir, "watches.json")
        tracker = PriceTracker(storage_path=path)
        watch = tracker.add_watch("IST", "PRG", 5000.0, departure_date="2030-10-28")
        stored = dict(tracker._store.query("SELECT id, data FROM watches"))
        self.assertEqual(json.loads(stored[watch.id])["currency"], "TRY")
        again = PriceTracker(storage_path=path)
        self.assertEqual(again.get_watch(watch.id).currency, "TRY")

    def test_price_history_points_old_and_new(self):
        path = os.path.join(self.dir, "price_history.json")
        mgr = PriceHistoryManager(storage_path=path)
        old_point = {"timestamp": "2026-10-01T10:00:00", "time_label": "10:00", "date_label": "01.10",
                     "price": 4100.0, "airline": "Pegasus"}
        key = mgr._get_key("IST", "PRG", "2030-10-28", "oneway")
        with mgr._store.transaction() as conn:
            conn.execute("INSERT INTO price_history (key, ts, price, airline, data) VALUES (?, ?, ?, ?, ?)",
                         (key, old_point["timestamp"], 4100.0, "Pegasus", json.dumps(old_point)))
        reloaded = PriceHistoryManager(storage_path=path)
        points = reloaded.history[key]
        self.assertEqual(points[0]["price"], 4100.0)
        self.assertEqual(record_currency(points[0]), "TRY")
        reloaded.record_price("IST", "PRG", "2030-10-28", "oneway", 3900.0, airline="AJet")
        newest = PriceHistoryManager(storage_path=path).history[key][-1]
        self.assertEqual(newest["price"], 3900.0)
        self.assertEqual(newest["currency"], "TRY")
        self.assertTrue(reloaded.get_history("IST", "PRG", "2030-10-28", "oneway"))

    def test_alerts_old_and_new(self):
        notifier = AlertNotifier(alerts_file=os.path.join(self.dir, "alerts.json"),
                                 config_file=os.path.join(self.dir, "config.json"))
        old = {"id": "alert_old", "timestamp": "2026-10-01T10:00:00+00:00", "origin": "IST",
               "destination": "PRG", "current_price": 4000.0, "target_budget": 5000.0, "saving": 1000.0,
               "read": False}
        with notifier._store.transaction() as conn:
            conn.execute("INSERT INTO alerts (id, ts, data) VALUES (?, ?, ?)",
                         ("alert_old", old["timestamp"], json.dumps(old)))
        with mock.patch.object(AlertNotifier, "_telegram_enabled", return_value=False):
            new = notifier.send_alert("IST", "PRG", 3500.0, 5000.0, "Pegasus", "3 sa.")
            mm = notifier.send_multimodal_alert("IST", "PRG", 3000.0, 5000.0, 500.0, "9 sa.", "uçak + tren")
        self.assertEqual(new["currency"], "TRY")
        self.assertEqual(mm["currency"], "TRY")
        alerts = {a["id"]: a for a in notifier.get_alerts()}
        self.assertEqual(record_currency(alerts["alert_old"]), "TRY")
        self.assertEqual(alerts["alert_old"]["current_price"], 4000.0)
        self.assertEqual(alerts[new["id"]]["currency"], "TRY")
        self.assertEqual(alerts[new["id"]]["current_price"], 3500.0)


if __name__ == "__main__":
    unittest.main()
