"""Google Flights transient results error page ("Maalesef bir sorun oluştu. | Yeniden yükle").

_scrape_page reloads such a page once; if it persists the search is an "error" (a failed read that is
never cached), not "no_flights". No network: sync_playwright is replaced by an in-memory fake."""

import json
import os
import shutil
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from travel_engine.flight_cache import FlightCache
from travel_engine.google_budget import (
    PRIORITY_WATCH,
    _current_priority,
    get_google_budget,
    reset_google_budget,
    set_current_priority,
)
from travel_engine.providers import google_flights_provider as gfp
from travel_engine.providers.google_flights_provider import (
    GoogleFlightsProvider,
    classify_page,
    is_google_error_page,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "google"
FLIGHTS_URL = "https://www.google.com/travel/flights?q=one-way%20flights%20from%20Athens%20to%20Prague&hl=tr&gl=tr&curr=TRY"

with open(FIXTURES / "ath_prg_oneway_cards.json", encoding="utf-8") as _fh:
    ATH_CARDS = json.load(_fh)["cards"]

# Text of the live error page as seen in the results section (hl=tr).
ERROR_BODY = "Arama sonuçları\nHiçbir sonuç yok.\nMaalesef bir sorun oluştu.\nYeniden yükle"
NO_RESULTS_BODY = "Arama sonuçları\nHiçbir sonuç yok.\nAramanızla eşleşen seçenek yok"


def error_load():
    return {"body": ERROR_BODY, "cards": []}


def cards_load():
    return {"body": "Arama sonuçları", "cards": ATH_CARDS[:5]}


def no_results_load():
    return {"body": NO_RESULTS_BODY, "cards": []}


class FakeTimeout(Exception):
    pass


class FakeElement:
    def __init__(self, text):
        self._text = text

    def inner_text(self):
        return self._text


class FakePage:
    """Each goto/reload serves the next load of the session; the last one repeats."""

    def __init__(self, session):
        self._session = session
        self.url = FLIGHTS_URL
        self._load = None

    def _next_load(self):
        loads = self._session.loads
        self._load = loads.pop(0) if len(loads) > 1 else loads[0]

    def route(self, *_args, **_kwargs):
        pass

    def goto(self, url, **_kwargs):
        self._session.gotos.append(url)
        self._next_load()

    def reload(self, **_kwargs):
        self._session.reloads += 1
        self._next_load()

    def query_selector(self, _selector):
        return None  # no consent button, no date input, no expand button

    def query_selector_all(self, selector):
        return [FakeElement(c) for c in self._load["cards"]] if selector == "li.pIav2d" else []

    def wait_for_selector(self, selector, **_kwargs):
        # Like Playwright: a selector that never appears ends in a timeout error.
        if selector == "li.pIav2d" and self._load["cards"]:
            return FakeElement(self._load["cards"][0])
        raise FakeTimeout(f"Timeout waiting for {selector}")

    def wait_for_timeout(self, _ms):
        pass

    def inner_text(self, selector):
        return self._load["body"] if selector == "body" else ""

    @property
    def keyboard(self):
        return SimpleNamespace(press=lambda _key: None)

    def close(self):
        pass


class FakeSession:
    def __init__(self):
        self.loads = [cards_load()]
        self.gotos = []
        self.reloads = 0

    def sync_playwright(self):
        session = self

        class _Ctx:
            def __enter__(self):
                return SimpleNamespace(chromium=SimpleNamespace(launch=lambda **_kw: _Browser()))

            def __exit__(self, *_exc):
                return False

        class _Browser:
            def new_context(self, **_kw):
                return SimpleNamespace(new_page=lambda: FakePage(session), close=lambda: None)

            def close(self):
                pass

        return _Ctx()


class ErrorPageSearchTests(unittest.TestCase):
    def setUp(self):
        GoogleFlightsProvider.reset_shared_state()
        self.addCleanup(GoogleFlightsProvider.reset_shared_state)
        self.dir = tempfile.mkdtemp(prefix="gf_error_page_")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.cache_path = os.path.join(self.dir, "flight_cache.db")
        self.session = FakeSession()
        patchers = [
            mock.patch.object(gfp, "PLAYWRIGHT_AVAILABLE", True),
            mock.patch.object(gfp, "sync_playwright", self.session.sync_playwright),
            mock.patch.dict(os.environ, {"TRAVELPLAN_BROWSER_REUSE": "0",
                                         "TRAVELPLAN_FLIGHT_CACHE": self.cache_path}),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def provider(self):
        return GoogleFlightsProvider(min_interval_secs=0.0, flight_cache=FlightCache(self.cache_path))

    def search(self, provider):
        return provider.search_flights(origin="Athens", destination="Prague", departure_date="2026-12-15",
                                       return_date=None, trip_type="oneway")

    def test_error_page_then_cards_after_one_reload_returns_flights(self):
        self.session.loads = [error_load(), cards_load()]
        provider = self.provider()
        results = self.search(provider)
        self.assertTrue(results, "the reloaded page had cards")
        self.assertEqual(self.session.reloads, 1)
        self.assertEqual(len(self.session.gotos), 1)
        self.assertEqual(provider.last_search_status["status"], "ok")

    def test_error_page_on_both_loads_is_error_and_not_cached(self):
        self.session.loads = [error_load()]
        provider = self.provider()
        self.assertEqual(self.search(provider), [])
        self.assertEqual(self.session.reloads, 1, "reloaded at most once")
        status = provider.last_search_status["status"]
        self.assertEqual(status, "error")
        self.assertNotEqual(status, "no_flights")
        health = provider.health_status()
        self.assertEqual(health["consecutive_failures"], 1)
        self.assertEqual(health["blocked_cooldown_remaining_secs"], 0.0, "an error page is not a block")
        self.assertEqual(GoogleFlightsProvider.stats()["blocked"], 0)
        # The reload is a real second Google request: two budget units, two counted page loads, one reload.
        stats = GoogleFlightsProvider.stats()
        self.assertEqual(stats["page_loads"], 2)
        self.assertEqual(stats["reloads"], 1)
        self.assertEqual(get_google_budget().stats()["total_granted"], 2)
        self.assertEqual(provider.health_status()["stats"]["reloads"], 1)
        self.assertEqual(FlightCache(self.cache_path).row_count(), 0)

        # Neither L1 (same provider) nor L2 (fresh provider) answers: the next search opens the page again.
        self.session.loads = [cards_load()]
        self.assertTrue(self.search(provider))
        self.assertEqual(len(self.session.gotos), 2)
        self.session.loads = [error_load()]
        self.search(self.provider())  # served from L2 now that a real "ok" was stored
        self.assertEqual(len(self.session.gotos), 2)

    def test_error_page_twice_on_fresh_provider_goes_to_the_page_again(self):
        self.session.loads = [error_load()]
        self.search(self.provider())
        self.search(self.provider())
        self.assertEqual(len(self.session.gotos), 2)
        self.assertEqual(self.session.reloads, 2)

    def test_reload_after_error_page_counts_page_load_reload_and_budget(self):
        self.session.loads = [error_load(), cards_load()]
        self.assertTrue(self.search(self.provider()))
        stats = GoogleFlightsProvider.stats()
        self.assertEqual(stats["page_loads"], 2)
        self.assertEqual(stats["reloads"], 1)
        budget = get_google_budget().stats()
        self.assertEqual(budget["total_granted"], 2)
        self.assertEqual(budget["daily_count"], 2)
        self.assertEqual(budget["hourly_by_kind"]["interactive"], 2)

    def test_error_page_with_one_budget_unit_left_does_not_reload(self):
        reset_google_budget(hourly_limit=1, daily_limit=1)
        self.session.loads = [error_load(), cards_load()]
        provider = self.provider()
        self.assertEqual(self.search(provider), [])
        self.assertEqual(self.session.reloads, 0, "no budget unit left for the reload")
        self.assertEqual(provider.last_search_status["status"], "error")
        stats = GoogleFlightsProvider.stats()
        self.assertEqual(stats["page_loads"], 1)
        self.assertEqual(stats["reloads"], 0)
        budget = get_google_budget().stats()
        self.assertEqual(budget["total_granted"], 1)
        self.assertEqual(budget["total_refused"], 1)
        self.assertEqual(FlightCache(self.cache_path).row_count(), 0)

    def test_reload_takes_budget_unit_with_caller_priority_on_shared_browser(self):
        """The shared browser runs the page on its own thread; the reload still uses the search's priority."""
        self.session.loads = [error_load(), cards_load()]
        provider = self.provider()
        seen = []

        class FakeWorker:
            def run(self, job, timeout):
                box = {}
                thread = threading.Thread(target=lambda: box.update(value=job(_Browser())))
                thread.start()
                thread.join()
                return box["value"]

        session = self.session

        class _Browser:
            def new_context(self, **_kw):
                return SimpleNamespace(new_page=lambda: FakePage(session), close=lambda: None)

        real_take = get_google_budget().take

        def take(kind=None):
            seen.append(kind)
            return real_take(kind)

        token = set_current_priority(PRIORITY_WATCH)
        try:
            with mock.patch.object(gfp, "_get_browser_worker", return_value=FakeWorker()), \
                    mock.patch.object(get_google_budget(), "take", side_effect=take):
                state = provider._scrape_persistent(FLIGHTS_URL, True, "k", 0.0, want_calendar=False)
        finally:
            _current_priority.reset(token)
        self.assertEqual(self.session.reloads, 1)
        self.assertEqual(seen, [PRIORITY_WATCH])
        self.assertEqual(state["card_count"], 5)
        self.assertEqual(GoogleFlightsProvider.stats()["reloads"], 1)

    def test_real_no_results_page_stays_no_flights_without_reload(self):
        self.session.loads = [no_results_load()]
        provider = self.provider()
        self.assertEqual(self.search(provider), [])
        self.assertEqual(self.session.reloads, 0)
        self.assertEqual(provider.last_search_status["status"], "no_flights")
        self.assertEqual(provider.health_status()["consecutive_failures"], 0)

    def test_cards_on_first_load_never_reload(self):
        self.session.loads = [cards_load()]
        self.assertTrue(self.search(self.provider()))
        self.assertEqual(self.session.reloads, 0)


class ClassifyErrorPageTests(unittest.TestCase):
    def test_live_error_page_text_is_error(self):
        self.assertEqual(classify_page(FLIGHTS_URL, ERROR_BODY, 0, 0), "error")

    def test_error_marker_is_case_and_turkish_letter_insensitive(self):
        self.assertEqual(classify_page(FLIGHTS_URL, "MAALESEF BİR SORUN OLUŞTU", 0, 0), "error")
        self.assertEqual(classify_page(FLIGHTS_URL, "maalesef bir sorun olustu", 0, 0), "error")

    def test_assumed_english_error_text_is_error(self):
        self.assertEqual(classify_page(FLIGHTS_URL, "No results. Something went wrong. Reload", 0, 0), "error")

    def test_no_results_without_error_marker_is_still_no_flights(self):
        self.assertEqual(classify_page(FLIGHTS_URL, NO_RESULTS_BODY, 0, 0), "no_flights")
        self.assertEqual(classify_page(FLIGHTS_URL, "Hiçbir sonuç yok.", 0, 0), "no_flights")

    def test_cards_win_over_the_error_text(self):
        self.assertEqual(classify_page(FLIGHTS_URL, ERROR_BODY, 5, 5), "ok")
        self.assertEqual(classify_page(FLIGHTS_URL, ERROR_BODY, 5, 0), "parse_error")

    def test_block_still_wins_over_the_error_text(self):
        self.assertEqual(classify_page(FLIGHTS_URL, ERROR_BODY + "\nunusual traffic", 0, 0), "blocked")

    def test_error_status_is_a_failure_and_not_cacheable(self):
        from travel_engine.flight_cache import CACHEABLE_STATUSES
        self.assertIn("error", gfp.FAILURE_STATUSES)
        self.assertNotIn("error", gfp.SUCCESS_STATUSES)
        self.assertNotIn("error", CACHEABLE_STATUSES)

    def test_is_google_error_page(self):
        self.assertTrue(is_google_error_page(ERROR_BODY))
        self.assertFalse(is_google_error_page(NO_RESULTS_BODY))
        self.assertFalse(is_google_error_page(""))


if __name__ == "__main__":
    unittest.main()
