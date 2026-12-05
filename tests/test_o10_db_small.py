"""O-10: WAL + busy timeout for SearchLog/ObservationStore, and one transaction per calendar save."""

import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime
from io import BytesIO
from unittest import mock

import server_v2
import travel_engine.price_history as price_history_module
from server_v2 import TravelPlanAPIHandler
from travel_engine.observations import ObservationStore
from travel_engine.price_history import PriceHistoryManager
from travel_engine.search_log import SearchLog

CALENDAR = {
    "2026-10-20": 4100.0,
    "2026-10-21": 3900.0,
    "2026-10-22": 0.0,  # skipped, as record_price skips non-positive prices
    "2026-10-23": 4550.5,
    "2026-10-24": 5020.0,
}


class _FixedDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 10, 1, 12, 34, 56)


def _temp_dir(test: unittest.TestCase) -> str:
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    return tmp.name


def _manager(test: unittest.TestCase) -> PriceHistoryManager:
    """Manager on its own database file, so two managers in one test never share rows."""
    tmp = _temp_dir(test)
    with mock.patch.dict(os.environ, {"TRAVELPLAN_DB": os.path.join(tmp, "travelplan.db")}):
        return PriceHistoryManager(storage_path=os.path.join(tmp, "price_history.json"))


def _count_commits(test: unittest.TestCase, mgr: PriceHistoryManager) -> list:
    """Wrap the store's connections so every COMMIT statement is recorded."""
    commits: list = []
    store = mgr._store
    real_open = store._open

    def counting_open():
        conn = real_open()
        conn.set_trace_callback(
            lambda sql: commits.append(sql) if sql.strip().upper().startswith("COMMIT") else None
        )
        return conn

    patcher = mock.patch.object(store, "_open", counting_open)
    patcher.start()
    test.addCleanup(patcher.stop)
    return commits


def _rows(mgr: PriceHistoryManager) -> list:
    return mgr._store.query("SELECT key, ts, price, airline, data FROM price_history ORDER BY rowid")


class WalModeTests(unittest.TestCase):
    def test_search_log_file_database_uses_wal(self):
        log = SearchLog(os.path.join(_temp_dir(self), "search_log.db"))
        self.addCleanup(log.close)
        self.assertEqual(log._conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(log._conn.execute("PRAGMA busy_timeout").fetchone()[0], 10_000)

    def test_observation_store_file_database_uses_wal(self):
        store = ObservationStore(os.path.join(_temp_dir(self), "observations.db"))
        self.addCleanup(store.close)
        self.assertEqual(store._conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(store._conn.execute("PRAGMA busy_timeout").fetchone()[0], 10_000)

    def test_memory_databases_still_work(self):
        log = SearchLog(":memory:")
        self.addCleanup(log.close)
        log.record("ATH", "PRG", "2026-12-15", "ok", 1, 4830.0)
        self.assertEqual(len(log.recent()), 1)
        store = ObservationStore(":memory:")
        self.addCleanup(store.close)
        store.record("ATH", "PRG", "2026-12-15", 4830.0, 1)
        self.assertEqual(store.min_price("ATH", "PRG", "2026-12-15"), 4830.0)

    def test_unsupported_wal_does_not_raise(self):
        class NoWalConnection(sqlite3.Connection):
            def execute(self, sql, *args):
                if sql.replace(" ", "").upper() == "PRAGMAJOURNAL_MODE=WAL":
                    raise sqlite3.OperationalError("WAL not supported")
                return super().execute(sql, *args)

        real_connect = sqlite3.connect

        def connect(*args, **kwargs):
            return real_connect(*args, factory=NoWalConnection, **kwargs)

        tmp = _temp_dir(self)
        with mock.patch("sqlite3.connect", connect):
            log = SearchLog(os.path.join(tmp, "search_log.db"))
            store = ObservationStore(os.path.join(tmp, "observations.db"))
        self.addCleanup(log.close)
        self.addCleanup(store.close)
        self.assertNotEqual(log._conn.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        log.record("ATH", "PRG", "2026-12-15", "ok", 1, 4830.0)
        store.record("ATH", "PRG", "2026-12-15", 4830.0, 1)
        self.assertEqual(store.min_price("ATH", "PRG", "2026-12-15"), 4830.0)


class CalendarBatchTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(price_history_module, "datetime", _FixedDatetime)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_calendar_is_written_in_one_commit(self):
        mgr = _manager(self)
        commits = _count_commits(self, mgr)
        mgr.record_prices("Atina", "Prag", "oneway", CALENDAR, airline="Google Flights")
        self.assertEqual(len(commits), 1)
        self.assertEqual(len(_rows(mgr)), 4)

    def test_batch_rows_match_one_by_one_writes(self):
        single = _manager(self)
        single_commits = _count_commits(self, single)
        for c_date, c_price in CALENDAR.items():
            single.record_price(
                origin="Atina", destination="Prag", dep_date=c_date, trip_type="oneway",
                min_price=c_price, airline="Google Flights",
            )
        batch = _manager(self)
        batch.record_prices("Atina", "Prag", "oneway", CALENDAR, airline="Google Flights")

        self.assertNotEqual(batch.db_path, single.db_path)
        self.assertEqual(len(single_commits), 4)  # the old path: one commit per day
        self.assertEqual(_rows(batch), _rows(single))
        self.assertEqual(batch.history, single.history)

    def test_batch_keeps_route_cap_and_duplicate_skip(self):
        single = _manager(self)
        batch = _manager(self)
        for _ in range(2):  # second round repeats the same price in the same minute: skipped
            for c_date, c_price in CALENDAR.items():
                single.record_price("Atina", "Prag", c_date, "oneway", c_price, "Google Flights")
            batch.record_prices("Atina", "Prag", "oneway", CALENDAR, "Google Flights")
        self.assertEqual(_rows(batch), _rows(single))
        self.assertEqual(len(_rows(batch)), 4)

    def test_write_failure_is_logged_not_raised(self):
        mgr = _manager(self)
        with mock.patch.object(mgr._store, "transaction", side_effect=sqlite3.OperationalError("disk I/O error")):
            with self.assertLogs(price_history_module.logger, level="ERROR"):
                mgr.record_prices("Atina", "Prag", "oneway", CALENDAR, "Google Flights")
        self.assertEqual(_rows(mgr), [])


class _FakeFlightProvider:
    cache: dict = {}

    def search_flights(self, *args, **kwargs):
        return []

    def get_calendar_prices(self, origin, destination, trip_type):
        return dict(CALENDAR)


class _Handler(TravelPlanAPIHandler):
    def __init__(self, request_bytes):
        self.client_address = ("127.0.0.1", 12345)
        self.rfile = BytesIO(request_bytes)
        self.wfile = BytesIO()
        self.raw_requestline = self.rfile.readline()
        self.parse_request()


class LiveFlightsCalendarTests(unittest.TestCase):
    def setUp(self):
        self.mgr = _manager(self)
        for p in (
            mock.patch.object(server_v2, "google_flights_provider", _FakeFlightProvider()),
            mock.patch.object(server_v2, "price_history_mgr", self.mgr),
        ):
            p.start()
            self.addCleanup(p.stop)

    def _get(self):
        req = (
            b"GET /api/live-flights?origin=Atina&destination=Prag&departure_date=2026-10-21"
            b"&trip_type=oneway HTTP/1.1\r\nHost: localhost\r\n\r\n"
        )
        handler = _Handler(req)
        handler.do_GET()
        header, body = handler.wfile.getvalue().decode("utf-8").split("\r\n\r\n", 1)
        return int(header.split(" ")[1]), json.loads(body)

    def test_calendar_save_is_one_commit(self):
        commits = _count_commits(self, self.mgr)
        status, _ = self._get()
        self.assertEqual(status, 200)
        self.assertEqual(len(commits), 1)
        self.assertEqual(
            sorted(json.loads(row[4])["price"] for row in _rows(self.mgr)),
            sorted(p for p in CALENDAR.values() if p > 0),
        )

    def test_calendar_save_failure_does_not_fail_request(self):
        with mock.patch.object(self.mgr._store, "transaction", side_effect=sqlite3.OperationalError("locked")):
            status, body = self._get()
        self.assertEqual(status, 200)
        self.assertEqual(body["trip_type"], "oneway")


if __name__ == "__main__":
    unittest.main()
