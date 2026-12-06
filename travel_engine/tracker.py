"""TravelPlan Price Watching & Alert Trigger System.

Monitors route prices, records historical fluctuations, and detects
when a travel combination drops below a user's target budget.

Watches are stored in the SQLite database next to the given path (see
``travel_engine.storage``). A legacy ``watches.json`` next to it is imported once.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from typing import Dict, Optional, Any, List
from .models import TripWatch
from .money import record_currency
from .storage import Store, get_meta, get_store, import_legacy_json, resolve_db_path, set_meta, utc_now_iso


logger = logging.getLogger(__name__)


def _watch_from_item(item: Any) -> TripWatch:
    """Build one TripWatch from its stored dict. Raises on malformed input."""
    w = TripWatch(
        id=item["id"],
        origin=item["origin"],
        destination=item["destination"],
        target_budget_try=item["target_budget_try"],
        departure_date=item.get("departure_date"),
        return_date=item.get("return_date"),
        trip_type=item.get("trip_type", "oneway"),
        max_transfers=item.get("max_transfers", 3),
        departure_time_slot=item.get("departure_time_slot", "all"),
        time_window_start=item.get("time_window_start"),
        time_window_end=item.get("time_window_end"),
        include_multimodal=item.get("include_multimodal", True),
        active=item.get("active", True),
        last_alert_price=item.get("last_alert_price"),
        last_alert_at=item.get("last_alert_at"),
        last_mm_alert_price=item.get("last_mm_alert_price"),
        last_mm_alert_at=item.get("last_mm_alert_at"),
        trip_query=item.get("trip_query"),
        direct_budget_try=item.get("direct_budget_try"),
        last_trip_alert=item.get("last_trip_alert"),
        currency=record_currency(item),
    )
    for r in item.get("history", []):
        w.add_reading(r["price_try"], datetime.fromisoformat(r["timestamp"]))
    return w


def _parse_watches(data: Any) -> Dict[str, TripWatch]:
    """Build TripWatch objects from a {id: watch dict} mapping. Raises on any malformed entry."""
    if not isinstance(data, dict):
        raise ValueError(f"expected a JSON object at top level, got {type(data).__name__}")
    return {wid: _watch_from_item(item) for wid, item in data.items()}


def _validate_legacy_watches(data: Any) -> Dict[str, Any]:
    """Check a legacy watches.json payload and return its raw items for import."""
    _parse_watches(data)
    return data


def _insert_watch_rows(conn: sqlite3.Connection, items: Dict[str, Any]) -> int:
    now = utc_now_iso()
    rows = [(wid, json.dumps(item, ensure_ascii=False), now) for wid, item in items.items()]
    conn.executemany("INSERT OR REPLACE INTO watches (id, data, updated_at) VALUES (?, ?, ?)", rows)
    return len(rows)


# One-time state migration (recorded in meta as "migrated:<name>", like import_legacy_json).
ROUNDTRIP_SIDE_RESET_MIGRATION = "roundtrip_side_alert_reset"


def reset_roundtrip_side_alerts(store: Store) -> List[str]:
    """Clear the "side" alert record of round-trip trip watches, once per database.

    Before the side budget of a round-trip trip watch (trip_query with return_dates) counted only
    combinations with a side route and known ticket prices, its last_trip_alert["side"] could hold a
    direct + direct or incomplete total. Such a lower value would suppress the first alert on the new
    price (_should_alert), so it is dropped. One-way watches, classic watches and the "direct" record
    are left alone. Rows that cannot be parsed are left as they are.

    Runs in one transaction that also records ``migrated:<name>`` in meta, so it runs at most once.
    Returns the ids of the watches changed (empty when it had already run).
    """
    meta_key = f"migrated:{ROUNDTRIP_SIDE_RESET_MIGRATION}"
    if store.get_meta(meta_key) is not None:
        return []
    with store.transaction() as conn:
        if get_meta(conn, meta_key) is not None:
            return []
        changed: List[str] = []
        now = utc_now_iso()
        for wid, data in conn.execute("SELECT id, data FROM watches").fetchall():
            try:
                item = json.loads(data)
            except (TypeError, ValueError):
                continue
            if not isinstance(item, dict):
                continue
            query = item.get("trip_query")
            alerts = item.get("last_trip_alert")
            if not (isinstance(query, dict) and query.get("return_dates")):
                continue
            if not (isinstance(alerts, dict) and "side" in alerts):
                continue
            alerts = {k: v for k, v in alerts.items() if k != "side"}
            item["last_trip_alert"] = alerts or None
            conn.execute("UPDATE watches SET data = ?, updated_at = ? WHERE id = ?",
                         (json.dumps(item, ensure_ascii=False), now, wid))
            changed.append(wid)
        set_meta(conn, meta_key, f"cleared {len(changed)} side alert record(s) at {now}")
    if changed:
        logger.info("Cleared the side alert record of %d round-trip trip watch(es)", len(changed))
    return changed


class PriceTracker:
    def __init__(self, storage_path: str = "watches.json"):
        self.storage_path = storage_path
        self._lock = threading.RLock()
        self._store = get_store(resolve_db_path(storage_path))
        self.db_path = self._store.db_path
        self.watches: Dict[str, TripWatch] = {}
        self.load()

    def add_watch(
        self,
        origin: str,
        destination: str,
        target_budget_try: float,
        departure_date: Optional[str] = None,
        return_date: Optional[str] = None,
        trip_type: str = "oneway",
        max_transfers: int = 3,
        departure_time_slot: str = "all",
        time_window_start: Optional[str] = None,
        time_window_end: Optional[str] = None,
        current_price: Optional[float] = None,
        watch_id: Optional[str] = None,
        include_multimodal: bool = True,
        trip_query: Optional[Dict[str, Any]] = None,
        direct_budget_try: Optional[float] = None,
    ) -> TripWatch:
        # The random suffix keeps two watches on one route created in the same second apart
        wid = watch_id or (f"watch_{origin.lower()}_{destination.lower()}_"
                           f"{int(datetime.now(timezone.utc).timestamp())}_{uuid.uuid4().hex[:6]}")
        trip_query = dict(trip_query) if trip_query else None
        if trip_query and trip_query.get("depart_dates"):
            # Trip watches are keyed by their first departure date for display and listings
            departure_date = trip_query["depart_dates"][0]
        watch = TripWatch(
            id=wid,
            origin=origin,
            destination=destination,
            target_budget_try=target_budget_try,
            departure_date=departure_date,
            return_date=return_date,
            trip_type=trip_type,
            max_transfers=max_transfers,
            departure_time_slot=departure_time_slot,
            time_window_start=time_window_start,
            time_window_end=time_window_end,
            include_multimodal=include_multimodal,
            trip_query=trip_query,
            direct_budget_try=direct_budget_try,
        )
        if current_price is not None:
            watch.add_reading(current_price)
        with self._lock:
            previous = self.watches.get(wid)
            self.watches[wid] = watch
            if not self.save():
                # Not stored: undo the in-memory change so the caller does not report a watch that a
                # restart would lose
                if previous is None:
                    del self.watches[wid]
                else:
                    self.watches[wid] = previous
                raise RuntimeError("Takip kaydedilemedi (veritabanına yazılamadı).")
        return watch

    def get_watch(self, watch_id: str) -> Optional[TripWatch]:
        with self._lock:
            return self.watches.get(watch_id)

    def delete_watch(self, watch_id: str) -> bool:
        with self._lock:
            if watch_id in self.watches:
                del self.watches[watch_id]
                self.save()
                return True
            return False

    def save(self) -> bool:
        """Replace the stored watches with the in-memory ones, in one transaction. False if it failed."""
        with self._lock:
            now = utc_now_iso()
            rows = [
                (wid, json.dumps(w.to_dict(), ensure_ascii=False), now)
                for wid, w in self.watches.items()
            ]
            try:
                with self._store.transaction() as conn:
                    conn.execute("DELETE FROM watches")
                    conn.executemany(
                        "INSERT INTO watches (id, data, updated_at) VALUES (?, ?, ?)", rows,
                    )
            except Exception:
                logger.exception("Failed to save watches to %s", self.db_path)
                return False
            return True

    def load(self, prune: bool = False) -> None:
        """Merge watches from the store into memory.

        TripWatch objects already in memory are kept as they are, so readings and
        alert state recorded by concurrent scans are never discarded. Ids that are
        only in the store are added. Ids missing from the store are removed only when
        prune=True. A stored row that cannot be parsed is logged and skipped, and an
        in-memory watch with that id is not pruned.
        """
        with self._lock:
            import_legacy_json(
                self._store, "watches", self.storage_path, "watches",
                _validate_legacy_watches, _insert_watch_rows,
            )
            try:
                cleared = reset_roundtrip_side_alerts(self._store)
            except Exception:
                # Nothing is recorded in meta, so the next load runs it again. Watches loaded in the
                # meantime keep their stored "side" record in memory until then (see below).
                cleared = []
                logger.exception("Could not clear round-trip side alert records in %s", self.db_path)
            # A watch already in memory (an earlier load ran while the reset failed) would write its
            # old "side" record back on the next save: drop it there too.
            for wid in cleared:
                watch = self.watches.get(wid)
                if watch is not None and isinstance(watch.last_trip_alert, dict) \
                        and "side" in watch.last_trip_alert:
                    rest = {k: v for k, v in watch.last_trip_alert.items() if k != "side"}
                    watch.last_trip_alert = rest or None
            try:
                rows = self._store.query("SELECT id, data FROM watches ORDER BY rowid")
            except sqlite3.Error as e:
                logger.warning(
                    "Could not read watches from %s, keeping %d in-memory watches: %s",
                    self.db_path, len(self.watches), e,
                )
                return

            parsed: Dict[str, TripWatch] = {}
            unreadable: List[str] = []
            for wid, data in rows:
                try:
                    parsed[wid] = _watch_from_item(json.loads(data))
                except Exception as e:
                    unreadable.append(wid)
                    logger.warning("Skipping unreadable watch %s in %s: %s", wid, self.db_path, e)

            for wid, w in parsed.items():
                if wid not in self.watches:
                    self.watches[wid] = w
            if prune:
                for wid in [wid for wid in self.watches if wid not in parsed and wid not in unreadable]:
                    del self.watches[wid]
