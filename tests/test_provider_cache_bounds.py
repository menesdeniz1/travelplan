"""Size limits of the providers' in-memory caches and RailBusProvider's per-key lock map.

No network, no browser, no sleeping: the request steps are replaced by stubs, and the thread tests wait only
on events (with a timeout as a safety net).
"""

import threading
import unittest
from unittest import mock

from travel_engine.providers import (
    bounded_cache,
    flixbus_provider,
    google_hotels_provider,
    live_rail_provider,
    obilet_schedule,
    trenitalia_provider,
)
from travel_engine.providers.rail_bus_provider import RailBusProvider

MANY = 2000
DAY = "2026-11-12"
WAIT = 5.0  # seconds; a safety net only, the events are set at once


class RememberTests(unittest.TestCase):
    def test_drops_the_entry_with_the_smallest_stamp(self):
        cache = {}
        for i in range(3):
            bounded_cache.remember(cache, i, (10 - i, "v"), max_entries=3)
        bounded_cache.remember(cache, "new", (100, "v"), max_entries=3)
        self.assertEqual(set(cache), {0, 1, "new"})  # key 2 had the smallest stamp (8)

    def test_replacing_a_key_in_a_full_cache_drops_nothing(self):
        cache = {i: (i, "v") for i in range(3)}
        bounded_cache.remember(cache, 0, (50, "w"), max_entries=3)
        self.assertEqual(cache, {0: (50, "w"), 1: (1, "v"), 2: (2, "v")})

    def test_an_overfull_cache_is_cut_to_the_limit(self):
        cache = {i: (i, "v") for i in range(10)}
        bounded_cache.remember(cache, "new", (99, "v"), max_entries=4)
        self.assertEqual(set(cache), {7, 8, 9, "new"})


class FlixBusSearchCacheTests(unittest.TestCase):
    def setUp(self):
        self.provider = flixbus_provider.FlixBusProvider(min_interval_secs=0)
        get = mock.patch.object(self.provider, "_get_json", return_value={})
        get.start()
        self.addCleanup(get.stop)
        # One distinct options list per search, so a read shows which write it came from.
        parse = mock.patch.object(flixbus_provider, "_parse_search", side_effect=lambda payload, date: [object()])
        parse.start()
        self.addCleanup(parse.stop)

    def search(self, i):
        return self.provider._search_options(f"from-{i}", f"to-{i}", DAY, "12.11.2026")

    def test_many_searches_stay_within_the_limit(self):
        for i in range(MANY):
            last = self.search(i)
        self.assertLessEqual(len(self.provider._search_cache), flixbus_provider.MAX_SEARCH_CACHE_ENTRIES)
        self.assertIs(self.search(MANY - 1), last)  # still cached: no new request

    def test_below_the_limit_every_search_is_kept(self):
        first = [self.search(i) for i in range(10)]
        self.assertEqual(len(self.provider._search_cache), 10)
        self.assertEqual([self.search(i) for i in range(10)], first)
        self.assertEqual(self.provider._get_json.call_count, 10)


class TrenitaliaSearchCacheTests(unittest.TestCase):
    def setUp(self):
        self.provider = trenitalia_provider.TrenitaliaProvider(min_interval_secs=0)
        stubs = {
            # "Roma 7" -> 7, "Milano 7" -> 100007: distinct station ids per search, origin != destination.
            "_resolve_station": lambda place: (int(place.split()[-1]) + (100000 if place.startswith("M") else 0),
                                               place),
            "_request": mock.Mock(return_value={}),
            "_parse_solutions": lambda *args: [object()],
        }
        for name, stub in stubs.items():
            patcher = mock.patch.object(self.provider, name, stub)
            patcher.start()
            self.addCleanup(patcher.stop)

    def search(self, i):
        return self.provider._search(f"Roma {i}", f"Milano {i}", DAY, "", 6, 1)

    def test_many_searches_stay_within_the_limit(self):
        for i in range(MANY):
            last = self.search(i)
        self.assertLessEqual(len(self.provider._search_cache), trenitalia_provider.MAX_SEARCH_CACHE_ENTRIES)
        self.assertEqual(self.search(MANY - 1), last)
        self.assertEqual(self.provider._request.call_count, MANY)  # the last search was answered from memory

    def test_below_the_limit_every_search_is_kept(self):
        first = [self.search(i) for i in range(10)]
        self.assertEqual(len(self.provider._search_cache), 10)
        self.assertEqual([self.search(i) for i in range(10)], first)
        self.assertEqual(self.provider._request.call_count, 10)


class FlixBusCityCacheTests(unittest.TestCase):
    def setUp(self):
        self.provider = flixbus_provider.FlixBusProvider(min_interval_secs=0)
        get = mock.patch.object(self.provider, "_get_json",
                                side_effect=lambda url: [{"is_flixbus_city": True, "id": url, "name": "Town"}])
        get.start()
        self.addCleanup(get.stop)
        pick = mock.patch.object(flixbus_provider, "_pick_cities", side_effect=lambda cities, qkey, airport: cities)
        pick.start()
        self.addCleanup(pick.stop)

    def resolve(self, i):
        return self.provider._resolve_cities(f"Town {i}")

    def test_many_cities_stay_within_the_limit(self):
        for i in range(MANY):
            last = self.resolve(i)
        self.assertLessEqual(len(self.provider._city_cache), flixbus_provider.MAX_CITY_CACHE_ENTRIES)
        self.assertEqual(self.resolve(MANY - 1), last)
        self.assertEqual(self.provider._get_json.call_count, MANY)  # the last city was answered from memory

    def test_below_the_limit_every_city_is_kept(self):
        first = [self.resolve(i) for i in range(10)]
        self.assertEqual(len(self.provider._city_cache), 10)
        self.assertEqual([self.resolve(i) for i in range(10)], first)
        self.assertEqual(self.provider._get_json.call_count, 10)


class TrenitaliaLocationCacheTests(unittest.TestCase):
    def setUp(self):
        self.provider = trenitalia_provider.TrenitaliaProvider(min_interval_secs=0)
        request = mock.patch.object(self.provider, "_request", return_value={})
        request.start()
        self.addCleanup(request.stop)
        parse = mock.patch.object(trenitalia_provider, "_parse_locations",
                                  side_effect=lambda payload: [(self.provider._request.call_count, "Station")])
        parse.start()
        self.addCleanup(parse.stop)

    def candidates(self, i):
        return self.provider._location_candidates(f"Town {i}", f"town {i}")

    def test_many_locations_stay_within_the_limit(self):
        for i in range(MANY):
            last = self.candidates(i)
        self.assertLessEqual(len(self.provider._location_cache), trenitalia_provider.MAX_LOCATION_CACHE_ENTRIES)
        self.assertEqual(self.candidates(MANY - 1), last)
        self.assertEqual(self.provider._request.call_count, MANY)

    def test_below_the_limit_every_location_is_kept(self):
        first = [self.candidates(i) for i in range(10)]
        self.assertEqual(len(self.provider._location_cache), 10)
        self.assertEqual([self.candidates(i) for i in range(10)], first)
        self.assertEqual(self.provider._request.call_count, 10)


class TrenitaliaCanResolveCacheTests(unittest.TestCase):
    def setUp(self):
        self.provider = trenitalia_provider.TrenitaliaProvider(min_interval_secs=0)
        # Even towns resolve, odd ones do not: the answers differ, so a read shows which write it came from.
        resolve = mock.patch.object(self.provider, "_resolve_station",
                                    side_effect=lambda place: (1, place) if int(place.split()[-1]) % 2 == 0 else None)
        resolve.start()
        self.addCleanup(resolve.stop)

    def test_many_answers_stay_within_the_limit(self):
        for i in range(MANY):
            self.assertEqual(self.provider.can_resolve(f"Town {i}"), i % 2 == 0)
        self.assertLessEqual(len(self.provider._can_resolve_cache), trenitalia_provider.MAX_LOCATION_CACHE_ENTRIES)
        self.assertFalse(self.provider.can_resolve(f"Town {MANY - 1}"))
        self.assertTrue(self.provider.can_resolve(f"Town {MANY - 2}"))
        self.assertEqual(self.provider._resolve_station.call_count, MANY)  # both answered from memory

    def test_below_the_limit_every_answer_is_kept(self):
        for _ in range(2):
            for i in range(10):
                self.provider.can_resolve(f"Town {i}")
        self.assertEqual(len(self.provider._can_resolve_cache), 10)
        self.assertEqual(self.provider._resolve_station.call_count, 10)


class LiveRailSearchCacheTests(unittest.TestCase):
    def setUp(self):
        self.provider = live_rail_provider.LiveRailProvider(eur_try_rate=40.0)
        fetch = mock.patch.object(self.provider, "_fetch_search", side_effect=lambda *args: [])
        fetch.start()
        self.addCleanup(fetch.stop)

    @staticmethod
    def key(i):
        return (f"Prague {i}", f"Vienna {i}", DAY, tuple(sorted(live_rail_provider.DEFAULT_TRANSFER_MODES)))

    def search(self, i):
        return self.provider.search(f"Prague {i}", f"Vienna {i}", DAY)

    def test_many_searches_stay_within_the_limit(self):
        for i in range(MANY):
            self.assertEqual(self.search(i), [])
        self.assertLessEqual(len(self.provider._search_cache), live_rail_provider.MAX_SEARCH_CACHE_ENTRIES)
        self.assertEqual(self.provider._search_cache_get(self.key(MANY - 1)), [])
        self.search(MANY - 1)
        self.assertEqual(self.provider._fetch_search.call_count, MANY)

    def test_below_the_limit_every_search_is_kept(self):
        for _ in range(2):
            for i in range(10):
                self.search(i)
        self.assertEqual(len(self.provider._search_cache), 10)
        self.assertEqual(self.provider._fetch_search.call_count, 10)


class ObiletScheduleCacheTests(unittest.TestCase):
    def setUp(self):
        self.provider = obilet_schedule.ObiletScheduleProvider(fetch_html=lambda url: "", min_interval_secs=0)

    @staticmethod
    def url(i):
        return f"https://www.obilet.com/otobus-bileti/a-{i}-b-{i}"

    def test_many_routes_stay_within_the_limit(self):
        for i in range(MANY):
            self.provider._cache_put(self.url(i), [])
        self.assertLessEqual(len(self.provider._cache), obilet_schedule.MAX_CACHE_ENTRIES)
        self.assertEqual(self.provider._cache_get(self.url(MANY - 1)), [])

    def test_below_the_limit_every_route_is_kept(self):
        for i in range(10):
            self.provider._cache_put(self.url(i), [])
        self.assertEqual(len(self.provider._cache), 10)
        self.assertTrue(all(self.provider._cache_get(self.url(i)) == [] for i in range(10)))


class GoogleHotelsMemCacheTests(unittest.TestCase):
    def setUp(self):
        self.provider = google_hotels_provider.GoogleHotelsProvider(db_path="")  # memory only

    @staticmethod
    def answer(i):
        return {"price_try": float(i), "hotel": f"Hotel {i}", "source": google_hotels_provider.SOURCE}

    def test_many_answers_stay_within_the_limit(self):
        for i in range(MANY):
            self.provider._cache_put((f"city {i}", DAY), self.answer(i))
        self.assertLessEqual(len(self.provider._mem_cache), google_hotels_provider.MAX_MEM_CACHE_ENTRIES)
        self.assertEqual(self.provider._cache_get((f"city {MANY - 1}", DAY)), self.answer(MANY - 1))

    def test_below_the_limit_every_answer_is_kept(self):
        for i in range(10):
            self.provider._cache_put((f"city {i}", DAY), self.answer(i))
        self.assertEqual(len(self.provider._mem_cache), 10)
        for i in range(10):
            self.assertEqual(self.provider._cache_get((f"city {i}", DAY)), self.answer(i))


class RailBusKeyLockTests(unittest.TestCase):
    def setUp(self):
        self.provider = RailBusProvider()
        self.provider.ground_cache = None  # memory only: no persistent cache reads or writes

    def wait_for_users(self, key, users):
        """Wait (on an event, no sleep) until ``users`` threads hold or wait for the lock of ``key``."""
        never = threading.Event()
        for _ in range(int(WAIT * 100)):
            with self.provider._memo_lock:
                entry = self.provider._key_locks.get(key)
                if entry is not None and entry[1] == users:
                    return
            never.wait(0.01)
        self.fail(f"{users} users of {key!r} expected")

    def test_a_waiting_thread_keeps_the_lock_for_later_arrivals(self):
        key = ("flixbus", "a", "b", DAY, "", "")
        b_in, b_release, c_in = threading.Event(), threading.Event(), threading.Event()

        def b():
            with self.provider._key_lock(key):
                b_in.set()
                b_release.wait(WAIT)

        def c():
            with self.provider._key_lock(key):
                c_in.set()

        holder = self.provider._key_lock(key)
        holder.__enter__()  # A holds the lock
        first_lock = self.provider._key_locks[key][0]
        thread_b = threading.Thread(target=b)
        thread_b.start()
        self.wait_for_users(key, 2)  # B waits
        self.assertFalse(b_in.is_set())
        holder.__exit__(None, None, None)  # A lets go while B still waits: the entry must stay
        self.assertTrue(b_in.wait(WAIT))
        self.assertIs(self.provider._key_locks[key][0], first_lock)

        thread_c = threading.Thread(target=c)
        thread_c.start()
        self.wait_for_users(key, 2)  # C arrived while B holds: same lock, so C waits
        self.assertFalse(c_in.is_set())
        self.assertIs(self.provider._key_locks[key][0], first_lock)
        b_release.set()
        self.assertTrue(c_in.wait(WAIT))
        thread_b.join(WAIT)
        thread_c.join(WAIT)
        self.assertEqual(self.provider._key_locks, {})

    def test_concurrent_answers_for_one_key_ask_the_source_once(self):
        key_args = ("flixbus", "Prague", "Vienna", DAY, None, None)
        calls, inside, peak = [], [0], [0]
        counter_lock = threading.Lock()
        go = threading.Event()

        def call(*args):
            with counter_lock:
                calls.append(args)
                inside[0] += 1
                peak[0] = max(peak[0], inside[0])
            go.wait(WAIT)
            with counter_lock:
                inside[0] -= 1
            return [], True  # an empty, cacheable answer

        threads = [threading.Thread(target=self.provider._day_answer, args=key_args + (call,)) for _ in range(8)]
        for thread in threads:
            thread.start()
        key = self.provider._key("flixbus", "Prague", "Vienna", DAY, "", None, None)
        self.wait_for_users(key, 8)
        go.set()
        for thread in threads:
            thread.join(WAIT)
        self.assertEqual(len(calls), 1)
        self.assertEqual(peak[0], 1)
        self.assertEqual(self.provider._key_locks, {})

    def test_many_keys_leave_no_locks_behind(self):
        for i in range(MANY):
            answer = self.provider._day_answer("flixbus", f"from {i}", f"to {i}", DAY, None, None,
                                               lambda *args: (None, False))
            self.assertIsNone(answer)
            self.assertEqual(len(self.provider._key_locks), 0)
        self.assertEqual(self.provider._key_locks, {})

    def test_a_failing_block_releases_its_entry(self):
        key = ("flixbus", "x", "y", DAY, "", "")
        with self.assertRaises(RuntimeError):
            with self.provider._key_lock(key):
                raise RuntimeError("boom")
        self.assertEqual(self.provider._key_locks, {})


if __name__ == "__main__":
    unittest.main()
