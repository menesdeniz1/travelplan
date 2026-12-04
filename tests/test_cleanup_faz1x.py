"""Faz 1 cleanup (ROADMAP_V3: Faz 0 gap 5, Faz 1 gaps 6 and 8).

A. Dead code of the removed engine is gone, and GET /api/clusters answers exactly as before.
B. RailBusProvider._country_of and the Google layover labels now come from travel_engine/airports.py:
   every key of the old hand-written tables gives the same answer as before (dumps below).
C. POST /api/watches include_multimodal has a strict contract: absent -> on; true/false, "true"/"false",
   "1"/"0", 1/0 accepted; null, "" and anything else -> 400.

The dumps were taken from the code before the change (see the comments above each constant).
"""

import json
import os
import tempfile
import unittest
from io import BytesIO
from unittest import mock

import server_v2
from server_v2 import TravelPlanAPIHandler
from travel_engine import airports as A
from travel_engine import geo_clusters as G
from travel_engine import replay
from travel_engine.airports import AirportDB
from travel_engine.providers import google_flights_provider as GF
from travel_engine.providers import live_rail_provider as LRP
from travel_engine.providers.rail_bus_provider import RailBusProvider
from travel_engine.tracker import PriceTracker

# GET /api/clusters before the cleanup (count, clusters), dumped from the server before any change.
CLUSTERS_BEFORE = {'count': 8,
 'clusters': [{'city': 'Prague',
               'primary_airport': 'PRG',
               'main_train_station': 'Praha hlavní nádraží (hl.n.)',
               'catchment_airports': [{'code': 'VIE',
                                       'city': 'Vienna',
                                       'transfer_mode': 'train',
                                       'avg_duration_mins': 250,
                                       'avg_price_try': 750.0,
                                       'avg_price': {'amount': 750.0, 'currency': 'TRY'}},
                                      {'code': 'BTS',
                                       'city': 'Bratislava',
                                       'transfer_mode': 'train',
                                       'avg_duration_mins': 260,
                                       'avg_price_try': 650.0,
                                       'avg_price': {'amount': 650.0, 'currency': 'TRY'}},
                                      {'code': 'DRS',
                                       'city': 'Dresden',
                                       'transfer_mode': 'train',
                                       'avg_duration_mins': 140,
                                       'avg_price_try': 550.0,
                                       'avg_price': {'amount': 550.0, 'currency': 'TRY'}},
                                      {'code': 'BER',
                                       'city': 'Berlin',
                                       'transfer_mode': 'train',
                                       'avg_duration_mins': 270,
                                       'avg_price_try': 950.0,
                                       'avg_price': {'amount': 950.0, 'currency': 'TRY'}},
                                      {'code': 'BUD',
                                       'city': 'Budapest',
                                       'transfer_mode': 'train',
                                       'avg_duration_mins': 410,
                                       'avg_price_try': 1100.0,
                                       'avg_price': {'amount': 1100.0, 'currency': 'TRY'}},
                                      {'code': 'MUC',
                                       'city': 'Munich',
                                       'transfer_mode': 'bus',
                                       'avg_duration_mins': 300,
                                       'avg_price_try': 800.0,
                                       'avg_price': {'amount': 800.0, 'currency': 'TRY'}}]},
              {'city': 'Vienna',
               'primary_airport': 'VIE',
               'main_train_station': 'Wien Hauptbahnhof (Hbf)',
               'catchment_airports': [{'code': 'BTS',
                                       'city': 'Bratislava',
                                       'transfer_mode': 'train',
                                       'avg_duration_mins': 50,
                                       'avg_price_try': 380.0,
                                       'avg_price': {'amount': 380.0, 'currency': 'TRY'}},
                                      {'code': 'BUD',
                                       'city': 'Budapest',
                                       'transfer_mode': 'train',
                                       'avg_duration_mins': 155,
                                       'avg_price_try': 650.0,
                                       'avg_price': {'amount': 650.0, 'currency': 'TRY'}},
                                      {'code': 'PRG',
                                       'city': 'Prague',
                                       'transfer_mode': 'train',
                                       'avg_duration_mins': 250,
                                       'avg_price_try': 750.0,
                                       'avg_price': {'amount': 750.0, 'currency': 'TRY'}}]},
              {'city': 'Bratislava',
               'primary_airport': 'BTS',
               'main_train_station': 'Bratislava Hlavná Stanica',
               'catchment_airports': [{'code': 'VIE',
                                       'city': 'Vienna',
                                       'transfer_mode': 'train',
                                       'avg_duration_mins': 50,
                                       'avg_price_try': 380.0,
                                       'avg_price': {'amount': 380.0, 'currency': 'TRY'}},
                                      {'code': 'BUD',
                                       'city': 'Budapest',
                                       'transfer_mode': 'train',
                                       'avg_duration_mins': 140,
                                       'avg_price_try': 550.0,
                                       'avg_price': {'amount': 550.0, 'currency': 'TRY'}}]},
              {'city': 'Budapest',
               'primary_airport': 'BUD',
               'main_train_station': 'Budapest Keleti',
               'catchment_airports': [{'code': 'VIE',
                                       'city': 'Vienna',
                                       'transfer_mode': 'train',
                                       'avg_duration_mins': 155,
                                       'avg_price_try': 650.0,
                                       'avg_price': {'amount': 650.0, 'currency': 'TRY'}},
                                      {'code': 'BTS',
                                       'city': 'Bratislava',
                                       'transfer_mode': 'train',
                                       'avg_duration_mins': 140,
                                       'avg_price_try': 550.0,
                                       'avg_price': {'amount': 550.0, 'currency': 'TRY'}}]},
              {'city': 'Munich',
               'primary_airport': 'MUC',
               'main_train_station': 'München Hauptbahnhof',
               'catchment_airports': [{'code': 'NUE',
                                       'city': 'Nuremberg',
                                       'transfer_mode': 'train',
                                       'avg_duration_mins': 65,
                                       'avg_price_try': 450.0,
                                       'avg_price': {'amount': 450.0, 'currency': 'TRY'}},
                                      {'code': 'STR',
                                       'city': 'Stuttgart',
                                       'transfer_mode': 'train',
                                       'avg_duration_mins': 125,
                                       'avg_price_try': 650.0,
                                       'avg_price': {'amount': 650.0, 'currency': 'TRY'}},
                                      {'code': 'SZG',
                                       'city': 'Salzburg',
                                       'transfer_mode': 'train',
                                       'avg_duration_mins': 95,
                                       'avg_price_try': 520.0,
                                       'avg_price': {'amount': 520.0, 'currency': 'TRY'}}]},
              {'city': 'Berlin',
               'primary_airport': 'BER',
               'main_train_station': 'Berlin Hauptbahnhof',
               'catchment_airports': [{'code': 'DRS',
                                       'city': 'Dresden',
                                       'transfer_mode': 'train',
                                       'avg_duration_mins': 120,
                                       'avg_price_try': 500.0,
                                       'avg_price': {'amount': 500.0, 'currency': 'TRY'}},
                                      {'code': 'LEJ',
                                       'city': 'Leipzig',
                                       'transfer_mode': 'train',
                                       'avg_duration_mins': 75,
                                       'avg_price_try': 420.0,
                                       'avg_price': {'amount': 420.0, 'currency': 'TRY'}}]},
              {'city': 'Thessaloniki',
               'primary_airport': 'SKG',
               'main_train_station': 'Thessaloniki Railway Station',
               'catchment_airports': [{'code': 'ATH',
                                       'city': 'Athens',
                                       'transfer_mode': 'train',
                                       'avg_duration_mins': 260,
                                       'avg_price_try': 850.0,
                                       'avg_price': {'amount': 850.0, 'currency': 'TRY'}},
                                      {'code': 'SOF',
                                       'city': 'Sofia',
                                       'transfer_mode': 'bus',
                                       'avg_duration_mins': 300,
                                       'avg_price_try': 750.0,
                                       'avg_price': {'amount': 750.0, 'currency': 'TRY'}}]},
              {'city': 'Athens',
               'primary_airport': 'ATH',
               'main_train_station': 'Athens Larissis Station',
               'catchment_airports': [{'code': 'SKG',
                                       'city': 'Thessaloniki',
                                       'transfer_mode': 'train',
                                       'avg_duration_mins': 260,
                                       'avg_price_try': 850.0,
                                       'avg_price': {'amount': 850.0, 'currency': 'TRY'}}]}]}

# RailBusProvider._country_of before the change, for every key of the old hand-written sets and
# spellings with diacritics: name -> [bundled airport data, empty AirportDB].
COUNTRY_OF_BEFORE = {'dedeagac': ['GR', 'GR'],
 'alexandroupoli': ['GR', 'GR'],
 'alexandroupolis': ['GR', 'GR'],
 'selanik': ['GR', 'GR'],
 'thessaloniki': ['GR', 'GR'],
 'atina': ['GR', 'GR'],
 'athens': ['GR', 'GR'],
 'gumulcine': ['GR', 'GR'],
 'komotini': ['GR', 'GR'],
 'iskece': ['GR', 'GR'],
 'xanthi': ['GR', 'GR'],
 'kavala': ['GR', 'GR'],
 'sofya': ['BG', 'BG'],
 'sofia': ['BG', 'BG'],
 'filibe': ['BG', 'BG'],
 'plovdiv': ['BG', 'BG'],
 'burgaz': ['BG', 'BG'],
 'burgas': ['BG', 'BG'],
 'varna': ['BG', 'BG'],
 'istanbul': ['TR', 'TR'],
 'esenler': ['TR', 'TR'],
 'ankara': ['TR', 'TR'],
 'izmir': ['TR', 'TR'],
 'edirne': ['TR', 'TR'],
 'canakkale': ['TR', 'TR'],
 'bursa': ['TR', 'TR'],
 'kesan': ['TR', 'TR'],
 'Dedeağaç': ['GR', 'GR'],
 'Alexandroupoli': ['GR', 'GR'],
 'Selanik': ['GR', 'GR'],
 'Atina': ['GR', 'GR'],
 'Gümülcine': ['GR', 'GR'],
 'Komotini': ['GR', 'GR'],
 'İskeçe': ['GR', 'GR'],
 'Xanthi': ['GR', 'GR'],
 'Kavala': ['GR', 'GR'],
 'Sofya': ['BG', 'BG'],
 'Filibe': ['BG', 'BG'],
 'Burgaz': ['BG', 'BG'],
 'Burgas': ['BG', 'BG'],
 'Varna': ['BG', 'BG'],
 'İstanbul': ['TR', 'TR'],
 'Esenler': ['TR', 'TR'],
 'Ankara': ['TR', 'TR'],
 'İzmir': ['TR', 'TR'],
 'Edirne': ['TR', 'TR'],
 'Çanakkale': ['TR', 'TR'],
 'Bursa': ['TR', 'TR'],
 'Keşan': ['TR', 'TR'],
 'KEŞAN': ['TR', 'TR'],
 'GÜMÜLCİNE': ['GR', 'GR'],
 '  esenler  ': ['TR', 'TR']}

# Names the bundled airport data did not place before and that the city-centre table places now.
NEWLY_PLACED_BUNDLED = {'Białystok': 'PL', 'Kiev': 'UA', 'Kyiv': 'UA', 'Lviv': 'UA', 'Odesa': 'UA', 'Kharkiv': 'UA'}

# With an empty AirportDB (tests only): TR/GR/BG names newly placed by the city-centre table.
NEWLY_PLACED_EMPTY_DB_TR_GR_BG = {'Athina': 'GR',
 'Heraklion': 'GR',
 'Adıyaman': 'TR',
 'Ağrı': 'TR',
 'Amasya': 'TR',
 'Antakya': 'TR',
 'Batman': 'TR',
 'Bingöl': 'TR',
 'Bodrum': 'TR',
 'Çorlu': 'TR',
 'Elazığ': 'TR',
 'Erzincan': 'TR',
 'Gazipaşa': 'TR',
 'Hakkari': 'TR',
 'Iğdır': 'TR',
 'Isparta': 'TR',
 'Kastamonu': 'TR',
 'Kars': 'TR',
 'Mardin': 'TR',
 'Muş': 'TR',
 'Ordu': 'TR',
 'Rize': 'TR',
 'Sinop': 'TR',
 'Şırnak': 'TR',
 'Tarsus': 'TR',
 'Tokat': 'TR',
 'Zonguldak': 'TR',
 'Patras': 'GR',
 'Ioannina': 'GR',
 'Kalamata': 'GR',
 'Larissa': 'GR',
 'Volos': 'GR',
 'Kozani': 'GR',
 'Corfu': 'GR',
 'Rhodes': 'GR',
 'Kos': 'GR',
 'Chios': 'GR',
 'Mytilene': 'GR',
 'Samos': 'GR',
 'Karpathos': 'GR',
 'Zakynthos': 'GR',
 'Argostoli': 'GR',
 'Skiathos': 'GR',
 'Mykonos': 'GR',
 'Fira': 'GR',
 'Chania': 'GR',
 'Kerkyra': 'GR',
 'Crete': 'GR',
 'Kefalonia': 'GR',
 'Lesbos': 'GR',
 'Hatay': 'TR',
 'Alanya': 'TR',
 'Rodos': 'GR',
 'Mikonos': 'GR',
 'Zakintos': 'GR',
 'Zante': 'GR',
 'Midilli': 'GR'}

# google_flights_provider.AIRPORT_CITIES before the change (code -> layover label).
AIRPORT_CITIES_BEFORE = {'IST': 'İstanbul',
 'SAW': 'Sabiha Gökçen',
 'ESB': 'Ankara',
 'ADB': 'İzmir',
 'AYT': 'Antalya',
 'BJV': 'Bodrum',
 'DLM': 'Dalaman',
 'TZX': 'Trabzon',
 'ADA': 'Adana',
 'GZT': 'Gaziantep',
 'GNY': 'Şanlıurfa',
 'ASR': 'Kayseri',
 'NAV': 'Nevşehir Kapadokya',
 'DIY': 'Diyarbakır',
 'CDG': 'Paris CDG',
 'ORY': 'Paris Orly',
 'BVA': 'Paris Beauvais',
 'LHR': 'Londra Heathrow',
 'LGW': 'Londra Gatwick',
 'STN': 'Londra Stansted',
 'LTN': 'Londra Luton',
 'MAN': 'Manchester',
 'EDI': 'Edinburgh',
 'BHX': 'Birmingham',
 'AMS': 'Amsterdam',
 'FRA': 'Frankfurt',
 'MUC': 'Münih',
 'BER': 'Berlin',
 'DUS': 'Düsseldorf',
 'HAM': 'Hamburg',
 'CGN': 'Köln',
 'STR': 'Stuttgart',
 'BRU': 'Brüksel',
 'CRL': 'Brüksel Charleroi',
 'ZRH': 'Zürih',
 'GVA': 'Cenevre',
 'BSL': 'Basel',
 'VIE': 'Viyana',
 'WAW': 'Varşova',
 'KRK': 'Krakow',
 'PRG': 'Prag',
 'BUD': 'Budapeşte',
 'FCO': 'Roma Fiumicino',
 'CIA': 'Roma Ciampino',
 'MXP': 'Milano Malpensa',
 'LIN': 'Milano Linate',
 'BGY': 'Bergamo',
 'VCE': 'Venedik',
 'BLQ': 'Bologna',
 'NAP': 'Napoli',
 'BCN': 'Barselona',
 'MAD': 'Madrid',
 'VLC': 'Valensiya',
 'AGP': 'Malaga',
 'SVQ': 'Sevilla',
 'LIS': 'Lizbon',
 'OPO': 'Porto',
 'ATH': 'Atina',
 'SKG': 'Selanik',
 'HER': 'Girit Kandiye',
 'RHO': 'Rodos',
 'BEG': 'Belgrad',
 'SOF': 'Sofya',
 'OTP': 'Bükreş',
 'ZAG': 'Zagreb',
 'SJJ': 'Saraybosna',
 'SKP': 'Üsküp',
 'TIA': 'Tiran',
 'LCA': 'Larnaka',
 'PFO': 'Baf',
 'CPH': 'Kopenhag',
 'ARN': 'Stockholm',
 'OSL': 'Oslo',
 'HEL': 'Helsinki',
 'DUB': 'Dublin',
 'DOH': 'Doha',
 'DXB': 'Dubai',
 'DWC': 'Dubai Al Maktoum',
 'AUH': 'Abu Dhabi',
 'SHJ': 'Şarika',
 'AMM': 'Amman',
 'KWI': 'Kuveyt',
 'BAH': 'Bahreyn',
 'JED': 'Cidde',
 'RUH': 'Riyad',
 'MED': 'Medine',
 'DMM': 'Dammam',
 'MCT': 'Maskat',
 'BEY': 'Beyrut',
 'GYD': 'Bakü',
 'TBS': 'Tiflis',
 'EVN': 'Erivan',
 'SVO': 'Moskova Şeremetyevo',
 'DME': 'Moskova Domodedovo',
 'VKO': 'Moskova Vnukovo',
 'LED': 'St. Petersburg',
 'TAS': 'Taşkent',
 'ALA': 'Almatı',
 'NQZ': 'Astana',
 'FRU': 'Bişkek',
 'DYU': 'Duşanbe',
 'BKK': 'Bangkok',
 'DMK': 'Bangkok Don Mueang',
 'HKT': 'Phuket',
 'CNX': 'Chiang Mai',
 'KUL': 'Kuala Lumpur',
 'SIN': 'Singapur',
 'DPS': 'Bali',
 'CGK': 'Cakarta',
 'MNL': 'Manila',
 'SGN': 'Ho Chi Minh',
 'HAN': 'Hanoi',
 'ICN': 'Seul Incheon',
 'GMP': 'Seul Gimpo',
 'PEK': 'Pekin Capital',
 'PKX': 'Pekin Daxing',
 'PVG': 'Şanghay Pudong',
 'SHA': 'Şanghay Hongqiao',
 'CAN': 'Guangzhou',
 'HKG': 'Hong Kong',
 'TPE': 'Taipei',
 'URC': 'Ürümçi',
 'TFU': 'Çengdu Tianfu',
 'CTU': 'Çengdu',
 'XIY': "Xi'an",
 'WUH': 'Vuhan',
 'KMG': 'Kunming',
 'XMN': 'Xiamen',
 'HND': 'Tokyo Haneda',
 'NRT': 'Tokyo Narita',
 'KIX': 'Osaka Kansai',
 'DEL': 'Yeni Delhi',
 'BOM': 'Mumbai',
 'MLE': 'Maldivler Male',
 'CMB': 'Kolombo',
 'SYD': 'Sidney',
 'MEL': 'Melbourne',
 'BNE': 'Brisbane',
 'AKL': 'Auckland',
 'JFK': 'New York JFK',
 'EWR': 'New York Newark',
 'LGA': 'New York LaGuardia',
 'LAX': 'Los Angeles',
 'SFO': 'San Francisco',
 'ORD': "Chicago O'Hare",
 'MIA': 'Miami',
 'MCO': 'Orlando',
 'BOS': 'Boston',
 'IAD': 'Washington Dulles',
 'DCA': 'Washington Reagan',
 'ATL': 'Atlanta',
 'DFW': 'Dallas',
 'IAH': 'Houston',
 'SEA': 'Seattle',
 'LAS': 'Las Vegas',
 'YYZ': 'Toronto',
 'YUL': 'Montreal',
 'YVR': 'Vancouver',
 'MEX': 'Mexico City',
 'CUN': 'Cancun',
 'CAI': 'Kahire',
 'HRG': 'Hurgada',
 'SSH': 'Şarm El Şeyh',
 'CMN': 'Kazablanka',
 'RAK': 'Marakeş',
 'TUN': 'Tunus',
 'ALG': 'Cezayir',
 'JNB': 'Johannesburg',
 'CPT': 'Cape Town',
 'NBO': 'Nairobi',
 'ADD': 'Addis Ababa',
 'GRU': 'Sao Paulo',
 'GIG': 'Rio de Janeiro',
 'EZE': 'Buenos Aires',
 'SCL': 'Santiago',
 'BOG': 'Bogota',
 'LIM': 'Lima'}


# ---------------------------------------------------------------- HTTP helpers (test_faz0_server_fixes pattern)

class _Handler(TravelPlanAPIHandler):
    def __init__(self, request_bytes):
        self.client_address = ("127.0.0.1", 12345)
        self.rfile = BytesIO(request_bytes)
        self.wfile = BytesIO()
        self.raw_requestline = self.rfile.readline()
        self.parse_request()

    def log_message(self, format, *args):
        pass


def _run(request_bytes, method):
    handler = _Handler(request_bytes)
    getattr(handler, f"do_{method}")()
    header_blob, body = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
    status = int(header_blob.decode("latin-1").split("\r\n")[0].split(" ")[1])
    return status, json.loads(body.decode("utf-8"))


def _get(path):
    return _run(f"GET {path} HTTP/1.1\r\nHost: localhost:{server_v2.PORT}\r\n\r\n".encode("utf-8"), "GET")


def _post_text(path, body_text):
    body = body_text.encode("utf-8")
    head = (f"POST {path} HTTP/1.1\r\nHost: localhost:{server_v2.PORT}\r\n"
            f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n").encode("utf-8")
    return _run(head + body, "POST")


class _NoNetworkFlights:
    def search_flights(self, *args, **kwargs):
        return []


# ---------------------------------------------------------------- A. dead code

class DeadCodeRemovedTests(unittest.TestCase):
    def test_rail_bus_provider_methods_are_gone(self):
        for name in ("get_hub_connections", "get_schedules", "find_ground_next", "_live_schedules"):
            with self.subTest(name=name):
                self.assertFalse(hasattr(RailBusProvider, name))

    def test_live_rail_provider_corridor_path_is_gone(self):
        for name in ("get_schedules", "supports", "_cache_get", "_fetch", "_build_url", "_parse"):
            with self.subTest(name=name):
                self.assertFalse(hasattr(LRP.LiveRailProvider, name))
        for name in ("LIVE_CORRIDORS", "REGIOJET_STATION_IDS", "CACHE_TTL_SECONDS", "CacheKey"):
            with self.subTest(name=name):
                self.assertFalse(hasattr(LRP, name))
        provider = LRP.LiveRailProvider(eur_try_rate=50.0)
        self.assertFalse(hasattr(provider, "_cache"))
        self.assertFalse(hasattr(provider, "cache_ttl"))
        # The live path the route engine uses is still there.
        for name in ("search", "can_resolve", "health_status"):
            self.assertTrue(callable(getattr(provider, name)), name)

    def test_replay_wrappers_are_gone(self):
        for name in ("find_ground_next", "get_hub_connections", "get_schedules"):
            with self.subTest(name=name):
                self.assertFalse(hasattr(replay.RecordReplayGroundProvider, name))
        for name in ("find_ground", "find_ground_live", "ground_distance_km"):
            self.assertTrue(hasattr(replay.RecordReplayGroundProvider, name), name)

    def test_geo_cluster_registry_leftovers_are_gone(self):
        reg = G.GeoClusterRegistry()
        for name in ("resolve_via", "get_transfer_buffer_mins", "get_coordinates", "_known_airport_codes",
                     "_airport_buffers", "CITY_COORDINATES", "CITY_AIRPORTS"):
            with self.subTest(name=name):
                self.assertFalse(hasattr(reg, name))
        self.assertFalse(hasattr(G, "COUNTRY_AIRPORTS"))
        self.assertNotIn("avg_hotel_try", G.CatchmentAirport.__dataclass_fields__)

    def test_geo_cluster_parts_the_ground_layer_uses_remain(self):
        reg = G.GeoClusterRegistry()
        self.assertEqual([c.station_from for c in reg.get_transit_connections("BUD", "Prague")],
                         ["Budapest Kelenföld"])
        self.assertEqual(reg.stations_for("BUD"), ["Budapest Keleti", "Budapest Kelenföld"])
        self.assertEqual(reg.get_cluster("Prag").city_name, "Prague")
        for token in ("GR", "Yunanistan", "Türkiye", "Germany", "sk"):
            self.assertTrue(reg.is_country(token), token)
        self.assertFalse(reg.is_country("Atina"))
        self.assertEqual(G.REGISTRY_COUNTRIES, ("GR", "TR", "CZ", "AT", "SK", "HU", "DE"))


class ClustersEndpointUnchangedTests(unittest.TestCase):
    def test_clusters_answer_is_byte_for_byte_the_old_json(self):
        status, body = _get("/api/clusters")
        self.assertEqual(status, 200)
        self.assertEqual(body, CLUSTERS_BEFORE)
        self.assertEqual(json.dumps(body, ensure_ascii=False), json.dumps(CLUSTERS_BEFORE, ensure_ascii=False))


# ---------------------------------------------------------------- B. place names from airports.py

class CountryOfCharacterisationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bundled = RailBusProvider()
        cls.empty = RailBusProvider(airport_db=AirportDB([]))

    def test_every_old_key_gives_the_old_country(self):
        for name, (bundled, empty) in COUNTRY_OF_BEFORE.items():
            with self.subTest(name=name):
                self.assertEqual(self.bundled._country_of(name, None), bundled)
                self.assertEqual(self.empty._country_of(name, None), empty)

    def test_hand_written_sets_are_reduced_to_the_local_exceptions(self):
        from travel_engine.providers import rail_bus_provider as RBP
        self.assertEqual(RBP._LOCAL_PLACE_COUNTRIES, {
            "gumulcine": "GR", "komotini": "GR", "iskece": "GR", "xanthi": "GR",
            "burgaz": "BG", "esenler": "TR", "kesan": "TR",
        })
        # Each exception is one the shared tables cannot give.
        for name in RBP._LOCAL_PLACE_COUNTRIES:
            with self.subTest(name=name):
                self.assertIsNone(A._city_table_country(name))
                self.assertEqual(self.bundled._place_airport(name, None), None)

    def test_newly_placed_names_with_bundled_airports(self):
        for name, country in NEWLY_PLACED_BUNDLED.items():
            with self.subTest(name=name):
                self.assertEqual(self.bundled._country_of(name, None), country)
                self.assertEqual(A._city_table_country(name), country)
        # None of them is TR, GR or BG, so the obilet route choice is unchanged in production.
        self.assertFalse({"TR", "GR", "BG"} & set(NEWLY_PLACED_BUNDLED.values()))

    def test_newly_placed_tr_gr_bg_names_with_an_empty_airport_db(self):
        for name, country in NEWLY_PLACED_EMPTY_DB_TR_GR_BG.items():
            with self.subTest(name=name):
                self.assertEqual(self.empty._country_of(name, None), country)
                self.assertEqual(A._city_table_country(name), country)

    def test_unknown_place_is_still_unknown(self):
        for provider in (self.bundled, self.empty):
            self.assertIsNone(provider._country_of("Atlantis", None))
            self.assertIsNone(provider._country_of("", None))

    def test_obilet_pair_choice_is_unchanged_for_the_old_keys(self):
        pairs = [("İstanbul", "Selanik"), ("Esenler", "Gümülcine"), ("Keşan", "Burgaz"), ("Edirne", "Sofya"),
                 ("Çanakkale", "Atina"), ("Sofya", "Selanik"), ("Ankara", "İzmir"), ("Kavala", "Varna")]
        expected = [True, True, True, True, True, False, False, False]
        for provider in (self.bundled, self.empty):
            for (a, b), want in zip(pairs, expected):
                with self.subTest(a=a, b=b):
                    self.assertEqual(provider._is_tr_gr_or_bg_pair(a, b), want)


class AirportCitiesCharacterisationTests(unittest.TestCase):
    def test_every_old_code_gives_the_old_label(self):
        for code, label in AIRPORT_CITIES_BEFORE.items():
            with self.subTest(code=code):
                self.assertEqual(GF.airport_city(code), label)

    def test_codes_outside_the_old_table_stay_unlabelled(self):
        for code in ("VAR", "BOJ", "KVA", "XXX", "", "TRY"):
            with self.subTest(code=code):
                self.assertEqual(GF.airport_city(code), "")

    def test_derived_and_exception_codes_cover_the_old_table_once(self):
        derived = set(GF._DERIVED_LAYOVER_AIRPORTS)
        exceptions = set(GF._LAYOVER_LABEL_EXCEPTIONS)
        self.assertEqual(len(derived), len(GF._DERIVED_LAYOVER_AIRPORTS))
        self.assertFalse(derived & exceptions)
        self.assertEqual(derived | exceptions, set(AIRPORT_CITIES_BEFORE))

    def test_derived_labels_come_from_the_shared_place_names(self):
        db = AirportDB.load_default()
        for code in GF._DERIVED_LAYOVER_AIRPORTS:
            with self.subTest(code=code):
                ap = db.get(code)
                self.assertIsNotNone(ap)
                self.assertEqual(A.airport_city_name(ap), AIRPORT_CITIES_BEFORE[code])

    def test_airport_city_name_helper(self):
        db = AirportDB.load_default()
        self.assertEqual(A.airport_city_name(db.get("VIE")), "Viyana")      # CITY_NAMES Turkish name
        self.assertEqual(A.airport_city_name(db.get("BER")), "Berlin")      # canonical, no Turkish name
        self.assertEqual(A.airport_city_name(db.get("BJV")), "Bodrum")      # not in CITY_NAMES: as written
        self.assertEqual(A.airport_city_name(db.get("MXP")), "Milano")      # "Ferno (VA)" -> Milan
        self.assertEqual(A.airport_city_name(db.get("SAW")), "İstanbul")    # "Pendik, Istanbul"


# ---------------------------------------------------------------- C. include_multimodal contract

class IncludeMultimodalContractTests(unittest.TestCase):
    BASE = '"origin": "Istanbul", "destination": "Prague", "departure_date": "2026-12-20", "target_budget_try": 5000'

    def setUp(self):
        tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(tmp_dir.cleanup)
        self.tracker = PriceTracker(storage_path=os.path.join(tmp_dir.name, "watches.json"))
        for p in (
            mock.patch.object(server_v2.route_engine, "flight_provider", _NoNetworkFlights()),
            mock.patch.object(server_v2, "tracker", self.tracker),
            mock.patch.object(server_v2.daemon_tracker, "scan_watch", lambda watch: None),
        ):
            p.start()
            self.addCleanup(p.stop)

    def _post(self, raw_value=None):
        extra = "" if raw_value is None else f', "include_multimodal": {raw_value}'
        return _post_text("/api/watches", "{" + self.BASE + extra + "}")

    def test_absent_field_means_on(self):
        status, body = self._post()
        self.assertEqual(status, 201)
        self.assertIs(body["watch"]["include_multimodal"], True)

    def test_accepted_values(self):
        table = [("true", True), ("false", False), ('"true"', True), ('"false"', False),
                 ('"1"', True), ('"0"', False), ("1", True), ("0", False)]
        for raw, expected in table:
            with self.subTest(raw=raw):
                status, body = self._post(raw)
                self.assertEqual(status, 201, body)
                self.assertIs(body["watch"]["include_multimodal"], expected)

    def test_rejected_values_are_400_with_a_turkish_message(self):
        for raw in ("null", '""', '"  "', '"yes"', '"no"', '"on"', '"off"', '"TRUE"', '" true"', '"2"', "2",
                    "-1", "1.0", "0.0", "[]", "{}", '"tru"'):
            with self.subTest(raw=raw):
                status, body = self._post(raw)
                self.assertEqual(status, 400)
                self.assertEqual(body["status"], "error")
                self.assertEqual(body["message"],
                                 "Geçersiz veri: Çok modlu arama için true, false, 1 veya 0 girin.")
        self.assertEqual(self.tracker.watches, {})

    def test_what_the_web_client_sends_is_accepted(self):
        # static/js/app.js sends a checkbox state (true/false) or !!f.sideRoutes, never null or "".
        for raw, expected in (("true", True), ("false", False)):
            status, body = self._post(raw)
            self.assertEqual(status, 201)
            self.assertIs(body["watch"]["include_multimodal"], expected)

    def test_other_flag_fields_keep_their_rules(self):
        # The trip flags still use _flag_field: blank means "not given", yes/on/no/off accepted.
        trip = server_v2._normalize_trip_query({"depart_dates": "2030-10-28", "cabin_bag": "",
                                                "checked_bag": "yes", "real_data_only": None,
                                                "schengen_single_entry": "off"})
        self.assertNotIn("cabin_bag", trip)
        self.assertNotIn("real_data_only", trip)
        self.assertIs(trip["checked_bag"], True)
        self.assertIs(trip["schengen_single_entry"], False)


if __name__ == "__main__":
    unittest.main()
