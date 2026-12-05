"""scripts/motis/motis_setup.py: the generated MOTIS config and the region list (no network, no MOTIS run)."""

import importlib.util
import os
import unittest

_SCRIPT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "motis",
                       "motis_setup.py")
_spec = importlib.util.spec_from_file_location("motis_setup", _SCRIPT)
motis_setup = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(motis_setup)


class RegionsFileTests(unittest.TestCase):
    def test_every_region_has_an_osm_extract_and_usable_feed_tags(self):
        regions = motis_setup.load_regions()
        self.assertIn("tr", regions)
        for name, spec in regions.items():
            self.assertTrue(spec["osm"].startswith("https://"), name)
            self.assertTrue(spec["feeds"], name)
            for tag, feed in spec["feeds"].items():
                self.assertNotIn("_", tag, "MOTIS uses '_' to separate the dataset tag from the stop id")
                self.assertTrue(feed["url"].startswith(("https://", "http://")), tag)
                self.assertIn("licence", feed, tag)


class BuildConfigTests(unittest.TestCase):
    SPEC = {"osm": "https://example.test/x.osm.pbf", "num_days": 90,
            "feeds": {"aa": {"url": "https://example.test/a.zip"}, "bb": {"url": "https://example.test/b.zip"}}}

    def test_config_listens_on_localhost_only_and_enables_what_the_provider_needs(self):
        text = motis_setup.build_config(os.path.join("work", "dir"), "xx", self.SPEC, port=8123)
        lines = text.splitlines()
        self.assertIn("  host: 127.0.0.1", lines)
        self.assertIn("  port: 8123", lines)
        self.assertIn("  num_days: 90", lines)
        self.assertIn("street_routing: true", lines)  # coordinates as fromPlace/toPlace
        self.assertIn("geocoding: true", lines)  # /api/v1/geocode
        self.assertNotIn("tiles:", lines)

    def test_paths_use_forward_slashes_and_every_feed_is_a_dataset(self):
        text = motis_setup.build_config(os.path.join("work", "dir"), "xx", self.SPEC)
        self.assertNotIn("\\", text)
        self.assertIn('osm: "work/dir/xx/input/xx.osm.pbf"', text)
        self.assertIn('    aa:\n      path: "work/dir/xx/input/aa.gtfs.zip"', text)
        self.assertIn('    bb:\n      path: "work/dir/xx/input/bb.gtfs.zip"', text)

    def test_a_feed_tag_with_an_underscore_is_refused(self):
        spec = {"osm": "https://example.test/x.osm.pbf", "feeds": {"a_b": {"url": "https://example.test/a.zip"}}}
        with self.assertRaises(SystemExit):
            motis_setup.build_config("work", "xx", spec)


if __name__ == "__main__":
    unittest.main()
