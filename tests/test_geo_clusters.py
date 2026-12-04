import unittest
from travel_engine.geo_clusters import (
    GeoClusterRegistry,
    CityCluster,
    CatchmentAirport,
    TransitConnection,
)

class TestGeoClusters(unittest.TestCase):
    def setUp(self):
        self.registry = GeoClusterRegistry()

    def test_prague_cluster_has_vienna_and_bratislava_catchment(self):
        cluster = self.registry.get_cluster("Prague")
        self.assertIsNotNone(cluster)
        self.assertEqual(cluster.primary_airport, "PRG")
        catchment_codes = [c.airport_code for c in cluster.catchment_airports]
        self.assertIn("VIE", catchment_codes)
        self.assertIn("BTS", catchment_codes)
        self.assertIn("DRS", catchment_codes)

    def test_turkish_city_aliases_resolve_clusters(self):
        self.assertEqual(self.registry.get_cluster("Prag").city_name, "Prague")
        self.assertEqual(self.registry.get_cluster("Viyana").city_name, "Vienna")
        self.assertEqual(self.registry.get_cluster("Atina").city_name, "Athens")
        self.assertEqual(self.registry.get_cluster("Selanik").city_name, "Thessaloniki")
        self.assertEqual(self.registry.get_cluster("Münih").city_name, "Munich")
        self.assertEqual(self.registry.get_cluster("Budapeşte").city_name, "Budapest")

    def test_transit_connection_between_vienna_and_prague(self):
        connections = self.registry.get_transit_connections("VIE", "Prague")
        self.assertTrue(len(connections) > 0)
        conn = connections[0]
        self.assertEqual(conn.mode, "train")
        self.assertGreater(conn.duration_mins, 180)  # ~4 hours
        self.assertLess(conn.duration_mins, 300)
        self.assertGreater(conn.estimated_price_try, 0)

    def test_all_major_european_cities_present(self):
        cities = self.registry.list_cities()
        expected = ["Prague", "Vienna", "Bratislava", "Budapest", "Munich", "Berlin", "Thessaloniki", "Athens"]
        for exp in expected:
            self.assertIn(exp, cities)

    def test_unknown_city_returns_none(self):
        self.assertIsNone(self.registry.get_cluster("Atlantis"))

    def test_prague_cluster_has_budapest_and_munich_catchment(self):
        cluster = self.registry.get_cluster("Prague")
        catchment_codes = [c.airport_code for c in cluster.catchment_airports]
        self.assertIn("BUD", catchment_codes)
        self.assertIn("MUC", catchment_codes)
        bud = next(c for c in cluster.catchment_airports if c.airport_code == "BUD")
        self.assertEqual(bud.city_name, "Budapest")
        self.assertEqual(bud.transfer_mode, "train")
        muc = next(c for c in cluster.catchment_airports if c.airport_code == "MUC")
        self.assertEqual(muc.city_name, "Munich")
        self.assertEqual(muc.transfer_mode, "bus")

    def test_prague_transit_connections_from_budapest_and_munich(self):
        bud_conns = self.registry.get_transit_connections("BUD", "Prague")
        self.assertEqual(len(bud_conns), 1)
        self.assertEqual(bud_conns[0].station_from, "Budapest Kelenföld")
        self.assertEqual(bud_conns[0].station_to, "Praha hl.n.")
        self.assertEqual(bud_conns[0].mode, "train")
        self.assertEqual(bud_conns[0].duration_mins, 420)

        muc_conns = self.registry.get_transit_connections("MUC", "Prague")
        self.assertEqual(len(muc_conns), 1)
        self.assertEqual(muc_conns[0].station_from, "München ZOB")
        self.assertEqual(muc_conns[0].station_to, "Praha hl.n.")
        self.assertEqual(muc_conns[0].mode, "bus")
        self.assertEqual(muc_conns[0].primary_operator, "FlixBus")

    def test_turkish_dotted_i_normalization(self):
        cluster_mun = self.registry.get_cluster("Münih")
        self.assertIsNotNone(cluster_mun)
        self.assertEqual(cluster_mun.city_name, "Munich")



class TestGeoClusterListing(unittest.TestCase):
    def setUp(self):
        self.registry = GeoClusterRegistry()

    def test_all_clusters_matches_list_cities(self):
        clusters = self.registry.all_clusters()
        self.assertIsInstance(clusters, list)
        self.assertEqual([c.city_name for c in clusters], self.registry.list_cities())
        self.assertTrue(all(isinstance(c, CityCluster) for c in clusters))

    def test_all_clusters_is_a_copy(self):
        self.registry.all_clusters().clear()
        self.assertEqual(len(self.registry.all_clusters()), len(self.registry.list_cities()))

    def test_stations_for_city_is_main_station_then_transit_stations(self):
        self.assertEqual(self.registry.stations_for("Vienna"), ["Wien Hauptbahnhof (Hbf)", "Wien Hbf"])
        self.assertEqual(self.registry.stations_for("Prague"),
                         ["Praha hlavní nádraží (hl.n.)", "Praha hl.n."])

    def test_stations_for_airport_adds_stations_of_links_leaving_it(self):
        # Budapest Kelenföld is where the RegioJet BUD -> Prague trains leave, not Keleti.
        self.assertEqual(self.registry.stations_for("BUD"), ["Budapest Keleti", "Budapest Kelenföld"])
        # Munich's airport is served by a bus link from Prague's cluster that leaves München ZOB.
        self.assertEqual(self.registry.stations_for("MUC"),
                         ["München Hauptbahnhof", "München Hbf", "München ZOB"])

    def test_stations_for_is_unique_and_follows_cluster_lookup(self):
        names = self.registry.stations_for("Prag")
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(names, self.registry.stations_for("PRG"))
        self.assertEqual(names, self.registry.stations_for("Prague"))

    def test_stations_for_non_cluster_is_empty(self):
        self.assertEqual(self.registry.stations_for("Wien Hbf"), [])  # a station, not a cluster
        self.assertEqual(self.registry.stations_for("Atlantis"), [])
        self.assertEqual(self.registry.stations_for(""), [])
        self.assertEqual(self.registry.stations_for(None), [])

    def test_is_country_for_registry_tables_only(self):
        for token in ["Greece", "Yunanistan", "Türkiye", "Germany", "GR", "sk", "Czechia"]:
            self.assertTrue(self.registry.is_country(token), token)
        for token in ["Athens", "Atina", "ATH", "Milano", "Prag", "", None]:
            self.assertFalse(self.registry.is_country(token), token)


if __name__ == "__main__":
    unittest.main()
