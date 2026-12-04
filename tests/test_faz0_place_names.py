"""Faz 0: popular place names and countries that did not resolve to airports."""

import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from travel_engine.airports import (
    METRO_GROUPS,
    REGION_GROUPS,
    AirportDB,
    _CITY_ALIAS_KEYS,
    _metro_name,
    _norm,
)


def _codes(airports):
    return {a.iata for a in airports}


class Faz0PlaceNameTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = AirportDB.load_default()

    def test_reported_destinations_resolve(self):
        cases = {
            "Lyon": {"LYS"},
            "Kos": {"KGS"},
            "İstanköy": {"KGS"},
            "Santorini": {"JTR"},
            "Thira": {"JTR"},
            "Mallorca": {"PMI"},
            "Majorca": {"PMI"},
            "Palma": {"PMI"},
            "Palma de Mallorca": {"PMI"},
            "Mayorka": {"PMI"},
            "Alanya": {"GZP"},
            "Rodos": {"RHO"},
            "Rhodes": {"RHO"},
            "Malta": {"MLA"},
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(_codes(self.db.resolve(name)), expected)

    def test_other_island_and_town_destinations_resolve(self):
        cases = {
            "Mykonos": {"JMK"}, "Mikonos": {"JMK"},
            "Corfu": {"CFU"}, "Korfu": {"CFU"}, "Kerkira": {"CFU"},
            "Zakynthos": {"ZTH"}, "Zakintos": {"ZTH"}, "Zante": {"ZTH"},
            "Ibiza": {"IBZ"}, "İbiza": {"IBZ"}, "Eivissa": {"IBZ"},
            "Tenerife": {"TFS", "TFN"},
            "Nice": {"NCE"},
            "Karpathos": {"AOK"}, "Kerpe": {"AOK"},
            "Chios": {"JKH"}, "Sakız Adası": {"JKH"},
            "Samos": {"SMI"}, "Sisam": {"SMI"},
            "Kefalonia": {"EFL"}, "Kefalonya": {"EFL"},
            "Lesbos": {"MJT"}, "Midilli": {"MJT"},
            "Lanzarote": {"ACE"}, "Fuerteventura": {"FUE"}, "Gran Canaria": {"LPA"},
            "La Palma": {"SPC"}, "El Hierro": {"VDE"},
            "Menorca": {"MAH"}, "Minorka": {"MAH"},
            "Madeira": {"FNC"}, "Pico": {"PIX"},
            "Brač": {"BWK"}, "Elba": {"EBA"},
            "Alderney": {"ACI"}, "Guernsey": {"GCI"}, "Jersey": {"JER"}, "Isle of Man": {"IOM"},
            "Djerba": {"DJE"}, "Larnaka": {"LCA"}, "Baf": {"PFO"},
            "Newcastle": {"NCL"}, "Kerry": {"KIR"}, "Knock": {"NOC"},
            "Cluj": {"CLJ"}, "Köstence": {"CND"}, "Baia Mare": {"BAY"}, "Targu Mures": {"TGM"},
            "Liège": {"LGG"}, "Ostend": {"OST"}, "Lugano": {"LUG"}, "Olsztyn": {"SZY"},
            "San Sebastián": {"EAS"}, "A Coruña": {"LCG"}, "León": {"LEN"}, "Oviedo": {"OVD"},
            "Castellón": {"CDT"},
            "Nîmes": {"FNI"}, "Perpignan": {"PGF"}, "Pau": {"PUF"}, "Rennes": {"RNS"}, "Toulon": {"TLN"},
            "Paderborn": {"PAD"}, "Kassel": {"KSF"}, "Klagenfurt": {"KLU"},
            "Kuopio": {"KUO"}, "Oulu": {"OUL"}, "Jyväskylä": {"JYV"}, "Sundsvall": {"SDL"},
            "Hévíz": {"SOB"}, "Kutaisi": {"KUT"},
            "Hatay": {"HTY"}, "Adana": {"COV"}, "Mersin": {"COV"},
            "Marrakech": {"RAK"}, "Marakeş": {"RAK"}, "Kazablanka": {"CMN"}, "Giza": {"SPX"},
            "Pristina": {"PRN"}, "Priştine": {"PRN"}, "Kişinev": {"RMO"},
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(_codes(self.db.resolve(name)), expected)

    def test_added_country_names_resolve(self):
        cases = {
            ("Albania", "Arnavutluk", "AL"): {"TIA"},
            ("Bosnia and Herzegovina", "Bosna-Hersek", "BA"): {"SJJ", "BNX", "OMO", "TZL"},
            ("Belarus", "Beyaz Rusya", "BY"): {"MSQ"},
            ("Estonia", "Estonya", "EE"): {"TLL"},
            ("Iceland", "İzlanda", "IS"): {"KEF", "RKV"},
            ("Lithuania", "Litvanya", "LT"): {"VNO"},
            ("Luxembourg", "Lüksemburg", "LU"): {"LUX"},
            ("Latvia", "Letonya", "LV"): {"RIX"},
            ("Moldova", "MD"): {"RMO"},
            ("Montenegro", "Karadağ", "ME"): {"TGD", "TIV"},
            ("North Macedonia", "Kuzey Makedonya", "MK"): {"SKP", "OHD"},
            ("Malta", "MT"): {"MLA"},
            ("Kosovo", "Kosova", "XK"): {"PRN"},
            ("Faroe Islands", "Faroe Adaları", "FO"): {"FAE"},
            ("Cebelitarık", "GI"): {"GIB"},
            ("Man Adası", "IM"): {"IOM"},
        }
        for names, expected in cases.items():
            for name in names:
                with self.subTest(name=name):
                    got = _codes(self.db.resolve(name))
                    self.assertTrue(expected <= got, f"{name}: {sorted(got)}")
                    by_code = _codes(self.db.resolve(names[-1]))
                    self.assertEqual(got, by_code)

    def test_existing_results_unchanged(self):
        # Recorded before the Faz 0 change.
        cases = {
            "Londra": {"LGW", "LHR", "LTN", "STN", "LCY", "SEN"},
            "Paris": {"BVA", "CDG", "ORY"},
            "Milano": {"BGY", "LIN", "MXP"},
            "Atina": {"ATH"},
            "Prag": {"PRG"},
            "İstanbul": {"IST", "SAW"},
            "Antalya": {"AYT"},
            "Bodrum": {"BJV"},
            "Nis": {"INI"},  # Niš, Serbia (not Nice)
            "Luxembourg": {"LUX"},
            "Gibraltar": {"GIB"},
            "Yunanistan": {
                "ATH", "CFU", "CHQ", "EFL", "HER", "JTR", "KGS", "KVA", "RHO", "SKG", "ZTH", "AOK",
                "AXD", "GPA", "IOA", "JKH", "JMK", "JSH", "JSI", "KLX", "KZI", "MJT", "PVK", "SMI", "VOL",
            },
        }
        for name, expected in cases.items():
            with self.subTest(name=name):
                self.assertEqual(_codes(self.db.resolve(name)), expected)
        self.assertEqual(_codes(self.db.resolve("GR")), cases["Yunanistan"])

    def test_region_groups_resolve_to_all_their_airports(self):
        cases = {
            ("Girit", "Crete", "Kreta", "GİRİT", "girit"): {"HER", "CHQ", "JSH"},
            ("Sicilya", "Sicily", "Sicilia", "SICILYA"): {"CTA", "PMO", "TPS", "CIY"},
            ("Sardunya", "Sardinia", "Sardegna"): {"CAG", "OLB", "AHO"},
            ("Korsika", "Corsica", "Corse"): {"AJA", "BIA", "CLY", "FSC"},
            ("Kanarya Adaları", "Kanarya Adalari", "Canary Islands"):
                {"ACE", "FUE", "LPA", "SPC", "TFN", "TFS", "VDE"},
            ("Balear Adaları", "Balearic Islands"): {"PMI", "IBZ", "MAH"},
            ("Azorlar", "Azores", "Açores"): {"PDL", "TER", "HOR", "SMA", "FLW", "PIX", "GRW", "SJZ"},
        }
        for names, expected in cases.items():
            for name in names:
                with self.subTest(name=name):
                    self.assertEqual(_codes(self.db.resolve(name)), expected)
        self.assertTrue({"HER", "CHQ"} <= _codes(self.db.resolve("Girit")))

    def test_region_members_do_not_expand(self):
        for name, code in (("Heraklion", "HER"), ("HER", "HER"), ("Chania", "CHQ"), ("Hanya", "CHQ"),
                           ("CHQ", "CHQ"), ("Palermo", "PMO"), ("Catania", "CTA"), ("Cagliari", "CAG"),
                           ("Ajaccio", "AJA"), ("Tenerife", None), ("Ibiza", "IBZ")):
            with self.subTest(name=name):
                got = _codes(self.db.resolve(name))
                if code is None:
                    self.assertEqual(got, {"TFN", "TFS"})
                else:
                    self.assertEqual(got, {code})
        self.assertIsNone(_metro_name("HER"))
        self.assertIsNone(_metro_name("CHQ"))

    def test_region_codes_exist_and_names_are_not_cities(self):
        for region, (names, codes) in REGION_GROUPS.items():
            for code in codes:
                with self.subTest(region=region, code=code):
                    self.assertIsNotNone(self.db.get(code))
            for name in names:
                with self.subTest(region=region, name=name):
                    key = _norm(name)
                    self.assertNotIn(_CITY_ALIAS_KEYS.get(key, key), self.db._city_index)
                    self.assertNotIn(key, {_norm(m) for m in METRO_GROUPS})

    def test_city_centre_lookups_unchanged_for_table_cities(self):
        # Aliased names that are themselves in city_centres.csv keep their own centre.
        lat, lon = self.db.city_center("Lyon")
        self.assertAlmostEqual(lat, 45.7640, places=3)
        self.assertAlmostEqual(lon, 4.8357, places=3)
        self.assertEqual(self.db.timezone("Lyon"), "Europe/Paris")


if __name__ == "__main__":
    unittest.main()
