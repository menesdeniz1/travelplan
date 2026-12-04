"""Faz 0 fixes: Google page metrics are recorded on the live path; unpriced flight cards never become 0 TRY."""

import unittest
from datetime import datetime
from unittest import mock

from travel_engine.providers import google_flights_provider as gfp
from travel_engine.providers.google_flights_provider import GoogleFlightsProvider
from travel_engine.route_engine import _parse_flight

from test_google_flights_health import PlaywrightFakeTestCase, blocked_scenario, empty_scenario
from test_route_engine import DAY, flight, make_engine


# ---------------------------------------------------------------- 1. Google page metrics

class PageMetricsOnLivePathTests(PlaywrightFakeTestCase):
    def _history(self):
        return list(GoogleFlightsProvider._page_history)

    def test_live_search_records_a_page_scrape(self):
        provider = self.make_provider()
        self.assertTrue(self.search(provider))
        history = self._history()
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["status"], "ok")
        self.assertGreaterEqual(history[0]["duration"], 0.0)
        self.assertEqual(GoogleFlightsProvider.window_metrics(3600)["page_count"], 1)

    def test_page_duration_is_the_measured_scrape_time_in_seconds(self):
        provider = self.make_provider()
        real_run = provider._run_scrape

        def slow_run(*args, **kwargs):
            self.clock.now += 2.5  # the fake monotonic clock: the page took 2.5 s
            return real_run(*args, **kwargs)

        with mock.patch.object(provider, "_run_scrape", side_effect=slow_run):
            self.search(provider)
        self.assertAlmostEqual(self._history()[0]["duration"], 2.5, places=3)

    def test_empty_and_blocked_pages_feed_the_rates(self):
        provider = self.make_provider()
        self.session.scenarios = [empty_scenario(), blocked_scenario()]
        self.search(provider, day=15)
        self.search(provider, day=16)
        m = GoogleFlightsProvider.window_metrics(3600)
        self.assertEqual(m["page_count"], 2)
        self.assertEqual(m["empty_page_count"], 1)
        self.assertEqual(m["blocked_count"], 1)

    def test_cooldown_refusal_records_no_page(self):
        provider = self.make_provider()
        self.session.scenarios = [blocked_scenario()]
        self.search(provider, day=15)
        self.assertEqual(self.search(provider, day=16), [])
        self.assertEqual(provider.last_search_status["status"], "blocked_cooldown")
        self.assertEqual(len(self._history()), 1)  # only the real blocked page

    def test_missing_playwright_records_no_page(self):
        provider = self.make_provider()
        with mock.patch.object(gfp, "PLAYWRIGHT_AVAILABLE", False), \
                mock.patch.object(gfp, "_warn_playwright_missing", lambda: None):
            self.assertEqual(self.search(provider), [])
        self.assertEqual(provider.last_search_status["status"], "unavailable")
        self.assertEqual(self._history(), [])

    def test_memory_cache_hit_records_no_page(self):
        provider = self.make_provider()
        self.search(provider, day=15)
        self.search(provider, day=15)  # served from L1
        self.assertEqual(len(self.session.launches), 1)
        self.assertEqual(len(self._history()), 1)


# ---------------------------------------------------------------- 2. unpriced flight cards

BASE = datetime.strptime(DAY, "%Y-%m-%d")


def _card(price):
    card = flight("Ryanair", "07:00 – 08:20", 1000, "BGY ➔ GRO")
    if price == "missing":
        card.pop("total_price_try")
    else:
        card["total_price_try"] = price
    return card


class ParseFlightPriceTests(unittest.TestCase):
    def test_unpriced_cards_are_not_flights(self):
        for price in ("missing", None, 0, 0.0, -5, "", "abc", float("nan")):
            with self.subTest(price=price):
                self.assertIsNone(_parse_flight(_card(price), BASE, "BGY", "GRO"))

    def test_priced_card_is_unchanged(self):
        parsed = _parse_flight(_card(1234.5), BASE, "BGY", "GRO")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed.price, 1234.5)
        self.assertEqual((parsed.frm, parsed.to), ("BGY", "GRO"))


class EngineUnpricedFlightTests(unittest.TestCase):
    ROUTE = ("Bergamo", "Girona")

    def _search(self, cards):
        table = {("BGY", "GRO", DAY): cards, (self.ROUTE[0], self.ROUTE[1], DAY): cards}
        engine, _, _, _ = make_engine(table)
        return engine.search(self.ROUTE[0], self.ROUTE[1], [DAY], max_stops=0, flight_search_budget=10)

    def _flight_prices(self, result):
        return [leg["price_try"] for o in result["options"] for leg in o["legs"] if leg["type"] == "flight"]

    def test_unpriced_flight_never_yields_a_zero_priced_option(self):
        for price in ("missing", None, 0):
            with self.subTest(price=price):
                result = self._search([_card(price)])
                prices = self._flight_prices(result)
                self.assertNotIn(0.0, prices)
                for option in result["options"]:
                    self.assertFalse(option.get("price_complete") and not option.get("true_total_try"))
                cheapest = result.get("cheapest")
                if cheapest is not None:
                    self.assertGreater(cheapest.get("true_total_try") or 0, 0)
                self.assertTrue(any("fiyat" in w for w in result["warnings"]), result["warnings"])

    def test_priced_flight_is_kept_next_to_an_unpriced_one(self):
        priced = flight("Vueling", "09:00 – 10:20", 1500, "BGY ➔ GRO")
        result = self._search([_card(None), priced])
        prices = self._flight_prices(result)
        self.assertTrue(prices)
        self.assertEqual(set(prices), {1500.0})
        self.assertEqual(result["cheapest"]["true_total_try"], 1500.0)


# ---------------------------------------------------------------- 3. non-metro multi-airport cities (auto mode)

class AutoModeCityEndpointTests(unittest.TestCase):
    def _calls(self, origin, destination):
        engine, flights, _, _ = make_engine({})
        engine.search(origin, destination, [DAY], max_stops=0, flight_search_budget=10)
        return flights.calls

    def test_region_destination_searches_each_airport_code(self):
        calls = self._calls("Istanbul", "Girit")
        destinations = {to for _frm, to, _day in calls}
        self.assertIn("HER", destinations)
        self.assertIn("CHQ", destinations)
        self.assertNotIn("Girit", destinations)
        self.assertLessEqual(len(destinations), 2)  # VIA_CITY_ENDS
        self.assertEqual({frm for frm, _to, _day in calls}, {"Istanbul"})  # metro origin: one request

    def test_region_origin_searches_each_airport_code(self):
        calls = self._calls("Girit", "Istanbul")
        self.assertEqual({frm for frm, _to, _day in calls}, {"HER", "CHQ"})

    def test_same_name_in_two_countries_keeps_a_single_named_request(self):
        # "Brest" resolves to BES (France) and BQT (Belarus): not one place, so no per-airport expansion.
        self.assertEqual(self._calls("Istanbul", "Brest"), [("Istanbul", "Brest", DAY)])

    def test_single_country_multi_airport_city_still_expands(self):
        calls = self._calls("Istanbul", "Tenerife")
        self.assertEqual({to for _frm, to, _day in calls}, {"TFN", "TFS"})

    def test_metro_city_keeps_a_single_named_request(self):
        self.assertEqual(self._calls("Istanbul", "London"), [("Istanbul", "London", DAY)])

    def test_single_airport_city_keeps_a_single_named_request(self):
        self.assertEqual(self._calls("Istanbul", "Viyana"), [("Istanbul", "Viyana", DAY)])


if __name__ == "__main__":
    unittest.main()
