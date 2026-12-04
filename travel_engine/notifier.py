"""Notification system for TravelPlan price drop alerts.

Supports:
1. Telegram Bot API (direct push notification to mobile phone)
2. In-App Web Alerts (saved to the SQLite alerts table for display in Web UI)
3. Console & System Logging
"""

import html
import json
import os
import sqlite3
import tempfile
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from typing import Dict, Any, Optional, List, Tuple

from .money import TRY
from .storage import get_store, import_legacy_json, resolve_db_path, set_meta

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Legacy alerts file. Alerts now live in the SQLite database next to it; the file is
# imported once and then renamed to alerts.json.migrated.bak.
ALERTS_FILE = os.path.join(BASE_DIR, "alerts.json")
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")

# Newest alerts kept for the web UI.
ALERT_LIMIT = 50

# Pending dedupe keys (a web alert whose Telegram send failed, waiting for a retry) are kept in the
# meta table, apart from the alerts table and its ALERT_LIMIT, as "alert_dedupe:<key>" -> JSON
# {"id": <web alert id>, "at": <ISO time of the last failed send>}. An entry is removed when a retry
# is delivered, and expires DEDUPE_TTL_DAYS after its last failed send.
DEDUPE_META_PREFIX = "alert_dedupe:"
DEDUPE_TTL_DAYS = 30

# Closing hint of the multimodal Telegram alert, by the planner option's kind. The kinds are the route
# engine's (route_engine/options.py: "ground", "side_route", "multi_flight") and the planner's
# via-mode name of a separate-ticket flight chain (trip_planner.py: "via_separate"). Any other kind,
# including the daemon's "roundtrip" combination, or none gets the kind-neutral hint.
MULTIMODAL_DEFAULT_HINT = "Aşamalar ayrı ayrı biletlenebilir; aktarma sürelerini kendiniz kontrol edin."
_MULTIMODAL_KIND_HINTS = {
    "ground": "Yolculuk yalnızca kara yolu aşamalarından oluşur; kalkış saatlerini kendiniz kontrol edin.",
    "multi_flight": "Uçuşlar ayrı biletlerle satılır; biri gecikirse sonraki uçuş korunmaz, "
                    "aktarma sürelerini kendiniz kontrol edin.",
    "via_separate": "Uçuşlar ayrı biletlerle satılır; biri gecikirse sonraki uçuş korunmaz, "
                    "aktarma sürelerini kendiniz kontrol edin.",
    # The engine calls every chain with a non-flight main stage "side_route": two rail stages with no
    # flight count too, so this text must not claim a flight or an airport.
    "side_route": "Aşamalar ayrı ayrı biletlenir; biri gecikirse sonraki korunmaz, "
                  "aşamalar arasındaki aktarma sürelerini kendiniz kontrol edin.",
}


def _multimodal_hint(option_kind: Any) -> str:
    """The multimodal alert's closing hint for option_kind (the kind-neutral one if empty or unknown)."""
    return _MULTIMODAL_KIND_HINTS.get(str(option_kind or "").strip(), MULTIMODAL_DEFAULT_HINT)


def _atomic_write_json(path: str, data: Any, indent: Optional[int] = None) -> None:
    """Write JSON to a temp file in the same directory, then atomically replace `path`."""
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=os.path.basename(path) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=indent)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _esc(value: Any) -> str:
    """Escape a dynamic value for Telegram HTML parse mode."""
    return html.escape(str(value))


def _new_alert_id(prefix: str) -> str:
    """Unique id: prefix + unix seconds + short random suffix (avoids same-second collisions)."""
    ts = int(datetime.now(timezone.utc).timestamp())
    return f"{prefix}{ts}_{uuid.uuid4().hex[:8]}"


def _validate_legacy_alerts(data: Any) -> List[Dict[str, Any]]:
    """Check a legacy alerts.json payload (newest first) and keep the newest ALERT_LIMIT."""
    if not isinstance(data, list):
        raise ValueError(f"expected a JSON list at top level, got {type(data).__name__}")
    return [a for a in data if isinstance(a, dict)][:ALERT_LIMIT]


def _insert_alert_rows(conn: sqlite3.Connection, alerts: List[Dict[str, Any]]) -> int:
    # The list is newest first. Insert oldest first so rowid order matches arrival order.
    seen = set()
    for alert in reversed(alerts):
        aid = str(alert.get("id") or "")
        if not aid or aid in seen:
            aid = _new_alert_id("alert_legacy_")
            alert = {**alert, "id": aid}
        seen.add(aid)
        conn.execute(
            "INSERT OR REPLACE INTO alerts (id, ts, data) VALUES (?, ?, ?)",
            (aid, alert.get("timestamp"), json.dumps(alert, ensure_ascii=False)),
        )
    return len(alerts)


class AlertNotifier:
    def __init__(self, alerts_file: Optional[str] = None, config_file: Optional[str] = None):
        self.alerts_file = alerts_file or ALERTS_FILE
        self.config_file = config_file or CONFIG_FILE
        self._store = get_store(resolve_db_path(self.alerts_file))
        self.db_path = self._store.db_path
        import_legacy_json(
            self._store, "alerts", self.alerts_file, "alerts",
            _validate_legacy_alerts, _insert_alert_rows,
        )
        self.config = self._load_config()

    def _load_config(self) -> Dict[str, Any]:
        cfg = {
            "telegram_bot_token": os.environ.get("TELEGRAM_BOT_TOKEN", ""),
            "telegram_chat_id": os.environ.get("TELEGRAM_CHAT_ID", ""),
            "notifications_enabled": True,
        }
        if os.path.exists(self.config_file):
            try:
                with open(self.config_file, "r", encoding="utf-8") as f:
                    saved = json.load(f)
                    cfg.update(saved)
            except Exception:
                pass
        return cfg

    def save_config(self, bot_token: str, chat_id: str, enabled: bool = True) -> None:
        self.config["telegram_bot_token"] = bot_token.strip()
        self.config["telegram_chat_id"] = chat_id.strip()
        self.config["notifications_enabled"] = enabled
        try:
            _atomic_write_json(self.config_file, self.config, indent=2)
        except Exception as e:
            print(f"[Notifier] Error saving config: {e}")

    def _telegram_enabled(self) -> bool:
        return bool(
            self.config.get("notifications_enabled")
            and self.config.get("telegram_bot_token")
            and self.config.get("telegram_chat_id")
        )

    def telegram_enabled(self) -> bool:
        """True when Telegram notifications are switched on and a bot token + chat id are set."""
        return self._telegram_enabled()

    def _store_alert(self, alert: Dict[str, Any], dedupe_key: str) -> None:
        """Save a new web alert, or reuse an earlier one whose Telegram send failed.

        With a dedupe_key and Telegram on, an existing alert with the same key that was tried on
        Telegram and not delivered is reused instead of writing a second web alert: it keeps its id
        and read flag, and its content (price, texts, timestamp) is replaced with this alert's values
        by _record_telegram_result. Delivered alerts are never reused. Without a dedupe_key this is
        the plain save.

        The earlier alert is found through its pending dedupe entry in the meta table (see
        DEDUPE_META_PREFIX), so it is reused even after it has dropped out of the newest ALERT_LIMIT
        alerts; then no web alert is written at all (only Telegram is retried). An undelivered alert
        stored before these entries existed is still found among the stored alerts.
        """
        if dedupe_key:
            alert["dedupe_key"] = dedupe_key
            if self._telegram_enabled():
                pending_id = self._pending_dedupe_id(dedupe_key)
                if pending_id:
                    alert["id"] = pending_id
                    existing = self._get_alert_by_id(pending_id)
                    if existing is not None and "read" in existing:
                        alert["read"] = existing["read"]
                    return
                for existing in self.get_alerts():
                    if (existing.get("dedupe_key") == dedupe_key and existing.get("telegram_attempted")
                            and not existing.get("telegram_sent")):
                        for field in ("id", "read"):
                            if field in existing:
                                alert[field] = existing[field]
                        return
        self._save_to_alerts_file(alert)

    def _record_telegram_result(self, alert: Dict[str, Any], dedupe_key: str, sent: bool) -> None:
        """Set telegram_sent; with a dedupe_key and Telegram on, also store the outcome on the web alert.

        The key's pending dedupe entry follows the outcome: written (or refreshed) after a failed
        send, removed after a delivered one.
        """
        alert["telegram_sent"] = sent
        if dedupe_key and self._telegram_enabled():
            alert["telegram_attempted"] = True
            self._update_alert(alert)
            self._set_pending_dedupe(dedupe_key, None if sent else str(alert.get("id") or ""))

    @staticmethod
    def _dedupe_entry_id(value: Any, now: datetime) -> Optional[str]:
        """Alert id of a stored dedupe entry, or None when it is unreadable or expired."""
        try:
            entry = json.loads(value)
            at = datetime.fromisoformat(str(entry["at"]))
        except (TypeError, ValueError, KeyError):
            return None
        if at.tzinfo is None:
            at = at.replace(tzinfo=timezone.utc)
        if now - at > timedelta(days=DEDUPE_TTL_DAYS):
            return None
        return str(entry.get("id") or "") or None

    def _pending_dedupe_id(self, dedupe_key: str) -> Optional[str]:
        """Id of the undelivered web alert of a dedupe key (unexpired meta entry), or None."""
        try:
            rows = self._store.query("SELECT value FROM meta WHERE key = ?", (DEDUPE_META_PREFIX + dedupe_key,))
        except sqlite3.Error as e:
            print(f"[Notifier] Error reading alert dedupe entry from {self.db_path}: {e}")
            return None
        return self._dedupe_entry_id(rows[0][0], datetime.now(timezone.utc)) if rows else None

    def _set_pending_dedupe(self, dedupe_key: str, alert_id: Optional[str]) -> None:
        """Write a key's pending entry (alert_id) or remove it (None); expired entries are dropped too."""
        now = datetime.now(timezone.utc)
        meta_key = DEDUPE_META_PREFIX + dedupe_key
        try:
            with self._store.transaction() as conn:
                if alert_id:
                    set_meta(conn, meta_key, json.dumps({"id": alert_id, "at": now.isoformat()}))
                else:
                    conn.execute("DELETE FROM meta WHERE key = ?", (meta_key,))
                rows = conn.execute(
                    "SELECT key, value FROM meta WHERE substr(key, 1, ?) = ?",
                    (len(DEDUPE_META_PREFIX), DEDUPE_META_PREFIX),
                ).fetchall()
                for key, value in rows:
                    if self._dedupe_entry_id(value, now) is None:
                        conn.execute("DELETE FROM meta WHERE key = ?", (key,))
        except Exception as e:
            print(f"[Notifier] Error writing alert dedupe entry to {self.db_path}: {e}")

    def _get_alert_by_id(self, alert_id: str) -> Optional[Dict[str, Any]]:
        try:
            rows = self._store.query("SELECT data FROM alerts WHERE id = ?", (str(alert_id),))
        except sqlite3.Error as e:
            print(f"[Notifier] Error reading alert from {self.db_path}: {e}")
            return None
        return json.loads(rows[0][0]) if rows else None

    def _update_alert(self, alert: Dict[str, Any]) -> None:
        """Rewrite a stored alert in place (keeps its position in the list)."""
        try:
            with self._store.transaction() as conn:
                conn.execute(
                    "UPDATE alerts SET data = ? WHERE id = ?",
                    (json.dumps(alert, ensure_ascii=False), str(alert.get("id") or "")),
                )
        except Exception as e:
            print(f"[Notifier] Error updating alert in {self.db_path}: {e}")

    def _post_telegram(self, text: str, disable_preview: bool = True) -> Tuple[bool, str]:
        """Send an HTML-formatted message to the configured chat.

        Returns (success, error_message). On HTTP errors Telegram's response body
        is included so the failure reason (e.g. a parse error) is visible.
        """
        token = str(self.config.get("telegram_bot_token", "")).strip()
        chat_id = self.config.get("telegram_chat_id", "")
        if not token or not chat_id:
            return False, "Bot Token veya Chat ID eksik."

        api_url = f"https://api.telegram.org/bot{token}/sendMessage"
        payload = json.dumps({
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": disable_preview,
        }).encode("utf-8")

        try:
            req = urllib.request.Request(
                api_url,
                data=payload,
                headers={"Content-Type": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                if resp.status == 200:
                    return True, ""
                error = f"Beklenmeyen HTTP durumu: {resp.status}"
        except urllib.error.HTTPError as e:
            try:
                body = e.read().decode("utf-8", errors="replace").strip()
            except Exception:
                body = ""
            error = f"HTTP {e.code}: {body or e.reason}"
        except Exception as e:
            error = str(e)

        print(f"[Notifier] Telegram send failed: {error}")
        return False, error

    def send_alert(
        self,
        origin: str,
        destination: str,
        current_price: float,
        target_budget: float,
        airline: str,
        duration: str,
        google_url: str = "",
        trip_type: str = "Tek Yön",
        departure_date: str = "",
        times: str = "",
        note: str = "",
        dedupe_key: str = "",
    ) -> Dict[str, Any]:
        """Trigger alert across all enabled notification channels.

        dedupe_key: optional; a retry with the same key after a failed Telegram send reuses the
        earlier web alert instead of adding a second one (see _store_alert).
        """
        saving = round(target_budget - current_price, 2)
        discount_pct = round((saving / target_budget) * 100, 1) if target_budget > 0 else 0
        now = datetime.now(timezone.utc)

        alert_record = {
            "id": _new_alert_id("alert_"),
            "timestamp": now.isoformat(),
            "origin": origin,
            "destination": destination,
            "departure_date": departure_date,
            "times": times,
            "current_price": current_price,
            "target_budget": target_budget,
            "saving": saving,
            "currency": TRY,  # of current_price, target_budget and saving; absent in older alerts = TRY
            "discount_pct": discount_pct,
            "airline": airline,
            "duration": duration,
            "trip_type": trip_type,
            "google_url": google_url,
            "read": False,
            "note": note,
        }

        # 1. Save to in-app alerts storage
        self._store_alert(alert_record, dedupe_key)

        # 2. Send via Telegram Bot if configured
        telegram_status = False
        if self._telegram_enabled():
            telegram_status = self._send_telegram_message(alert_record)

        self._record_telegram_result(alert_record, dedupe_key, telegram_status)
        return alert_record

    def send_multimodal_alert(
        self,
        origin: str,
        destination: str,
        multimodal_price: float,
        target_budget: float,
        savings_vs_direct: float,
        journey_duration_str: str,
        segments_summary: str,
        departure_date: str = "",
        route_id: str = "",
        note: str = "",
        dedupe_key: str = "",
        option_kind: str = "",
    ) -> Dict[str, Any]:
        """Trigger multi-modal hybrid route opportunity alert across all notification channels.

        dedupe_key: optional; see send_alert.
        option_kind: optional; the planner option's kind. It picks the closing hint of the Telegram
        message (_MULTIMODAL_KIND_HINTS); empty or unknown kinds get the kind-neutral hint.
        """
        budget_saving = round(target_budget - multimodal_price, 2)
        alert_record = {
            "id": _new_alert_id("alert_mm_"),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "type": "multimodal",
            "origin": origin,
            "destination": destination,
            "departure_date": departure_date,
            "route_id": route_id,
            "current_price": multimodal_price,
            "target_budget": target_budget,
            "saving": budget_saving,
            "savings_vs_direct": savings_vs_direct,
            "currency": TRY,  # of every amount above; absent in older alerts = TRY
            "duration": journey_duration_str,
            "segments_summary": segments_summary,
            "read": False,
            "note": note,
        }

        self._store_alert(alert_record, dedupe_key)

        telegram_status = False
        if self._telegram_enabled():
            date_str = f" ({_esc(departure_date)})" if departure_date else ""
            direct_saving_str = (
                f"\n💡 <b>Doğrudan Uçuşa Göre Tasarruf:</b> <code>+{savings_vs_direct:,.0f} ₺</code>"
                if savings_vs_direct > 0 else ""
            )
            note_str = f"\n\nℹ️ <i>{_esc(note)}</i>" if note else ""

            text = (
                f"🚆 <b>AKILLI ÇOK MODLU ROTA FIRSATI!</b>\n\n"
                f"📍 <b>Rota:</b> {_esc(origin)} ➔ {_esc(destination)}{date_str}\n"
                f"⏱️ <b>Toplam Süre:</b> {_esc(journey_duration_str)}\n"
                f"🛣️ <b>Aşama Detayı:</b>\n{_esc(segments_summary)}\n\n"
                f"💰 <b>Toplam Fiyat:</b> <code>{multimodal_price:,.0f} ₺</code>\n"
                f"🎯 <b>Hedef Bütçeniz:</b> <code>{target_budget:,.0f} ₺</code>"
                f"{direct_saving_str}\n"
                f"🔥 <b>Bütçe Kazancı:</b> <code>+{budget_saving:,.0f} ₺</code>"
                f"{note_str}\n\n"
                f"✨ <i>{_multimodal_hint(option_kind)}</i>"
            )

            ok, _ = self._post_telegram(text)
            telegram_status = ok

        self._record_telegram_result(alert_record, dedupe_key, telegram_status)
        return alert_record

    def _send_telegram_message(self, alert: Dict[str, Any]) -> bool:
        date_str = f" ({_esc(alert['departure_date'])})" if alert.get("departure_date") else ""
        times_str = f"⏰ <b>Kalkış-Varış:</b> {_esc(alert['times'])}\n" if alert.get("times") else ""
        google_url = alert.get("google_url") or ""
        link_str = ""
        if google_url:
            href = html.escape(str(google_url), quote=True)
            link_str = f'\n\n🔗 <a href="{href}">Google Flights\'ta Bileti Gör</a>'

        note_str = f"\n\nℹ️ <i>{_esc(alert['note'])}</i>" if alert.get("note") else ""
        text = (
            f"🚨 <b>FIRSAT BİLETİ ALARMI!</b>\n\n"
            f"📍 <b>Rota:</b> {_esc(alert['origin'])} ➔ {_esc(alert['destination'])}{date_str}\n"
            f"✈️ <b>Havayolu:</b> {_esc(alert['airline'])}\n"
            f"{times_str}"
            f"⏱️ <b>Süre:</b> {_esc(alert['duration'])} ({_esc(alert['trip_type'])})\n\n"
            f"💰 <b>Yeni Fiyat:</b> <code>{alert['current_price']:,.0f} ₺</code>\n"
            f"🎯 <b>Hedef Bütçeniz:</b> <code>{alert['target_budget']:,.0f} ₺</code>\n"
            f"🔥 <b>Tasarruf:</b> <code>+{alert['saving']:,.0f} ₺</code> (%{alert['discount_pct']})"
            f"{note_str}"
            f"{link_str}"
        )

        ok, _ = self._post_telegram(text)
        if ok:
            print(f"[Notifier] Telegram message sent successfully to {self.config.get('telegram_chat_id')}!")
        return ok

    def test_telegram_connection(self) -> Dict[str, Any]:
        """Test sending a ping message to verify Telegram setup."""
        token = self.config.get("telegram_bot_token", "").strip()
        chat_id = self.config.get("telegram_chat_id", "").strip()

        if not token or not chat_id:
            return {"success": False, "message": "Bot Token veya Chat ID eksik."}

        text = "🔔 <b>TravelPlan Test Bildirimi:</b> Telegram bot entegrasyonu başarıyla bağlandı! Fırsat biletleri tespit edildiğinde buraya alarm mesajı gelecektir."
        ok, error = self._post_telegram(text)
        if ok:
            return {"success": True, "message": "Test mesajı başarıyla Telegram'a gönderildi!"}
        return {"success": False, "message": f"Telegram API hatası: {error}"}

    def send_system_message(self, text: str) -> bool:
        """Show a plain-text system notice (e.g. scraper health) in the web alerts and, if configured, on Telegram.

        `text` is plain text: it is HTML-escaped for Telegram and stored unescaped (the web UI escapes it).
        The alert is saved even when Telegram is off. Returns True only when Telegram delivered the message.
        """
        message = str(text or "").strip()
        if not message:
            return False

        # 1. Save to in-app alerts storage (type "system" so the UI can style it)
        self._save_to_alerts_file({
            "id": _new_alert_id("alert_sys_"),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "type": "system",
            "message": message,
            "read": False,
        })

        # 2. Send via Telegram Bot if configured
        if not self._telegram_enabled():
            return False
        ok, _ = self._post_telegram(_esc(message))
        return bool(ok)

    def _save_to_alerts_file(self, alert: Dict[str, Any]) -> None:
        """Store an alert as the newest one and keep only the newest ALERT_LIMIT."""
        try:
            with self._store.transaction() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO alerts (id, ts, data) VALUES (?, ?, ?)",
                    (str(alert.get("id") or _new_alert_id("alert_")),
                     alert.get("timestamp"),
                     json.dumps(alert, ensure_ascii=False)),
                )
                conn.execute(
                    "DELETE FROM alerts WHERE rowid NOT IN ("
                    "  SELECT rowid FROM alerts ORDER BY rowid DESC LIMIT ?)",
                    (ALERT_LIMIT,),
                )
        except Exception as e:
            print(f"[Notifier] Error writing alert to {self.db_path}: {e}")

    def get_alerts(self) -> List[Dict[str, Any]]:
        """Newest first, at most ALERT_LIMIT alerts."""
        try:
            rows = self._store.query(
                "SELECT data FROM alerts ORDER BY rowid DESC LIMIT ?", (ALERT_LIMIT,),
            )
        except sqlite3.Error as e:
            print(f"[Notifier] Error reading alerts from {self.db_path}: {e}")
            return []
        return [json.loads(data) for (data,) in rows]

    def clear_alerts(self) -> None:
        try:
            with self._store.transaction() as conn:
                conn.execute("DELETE FROM alerts")
                # Cleared alerts are not reused by a retry: the next alert with that key is a new one.
                conn.execute(
                    "DELETE FROM meta WHERE substr(key, 1, ?) = ?",
                    (len(DEDUPE_META_PREFIX), DEDUPE_META_PREFIX),
                )
        except Exception as e:
            print(f"[Notifier] Error clearing alerts in {self.db_path}: {e}")
