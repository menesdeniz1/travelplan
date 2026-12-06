"""Background Daemon Price Tracker for TravelPlan.

Monitors active trip watches, executes periodic or on-demand price scans
using GoogleFlightsProvider, and triggers Telegram / In-App alerts when
prices fall below target user budgets.
"""

from __future__ import annotations

import argparse
import contextlib
import inspect
import logging
import os
import re
import time
from datetime import datetime, timezone, timedelta
from typing import Dict, Any, List, Optional, Callable

from .models import TripWatch
from .roundtrip import option_price
from .tracker import PriceTracker
from .notifier import AlertNotifier
from .providers.google_flights_provider import GoogleFlightsProvider
from .geo_clusters import GeoClusterRegistry
from .providers.rail_bus_provider import RailBusProvider
from .providers.base import FlightProvider, GroundProvider
from .providers.live_rail_provider import LiveRailProvider
from .google_budget import get_current_priority
from .route_engine.constants import is_google_quota_warning
from .route_engine.planning import quota_refusals

logger = logging.getLogger("DaemonTracker")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Keys of TripWatch.trip_query that are passed to TripPlanner.plan_trip. The route engine keys are
# optional: a watch stored before they existed simply has none of them.
TRIP_QUERY_KEYS = (
    "depart_dates", "arrive_by", "depart_after", "via", "include_side_routes",
    "max_stops", "flight_search_budget", "min_stay_mins", "cabin_bag", "checked_bag", "flex_days",
    "return_dates", "return_arrive_by", "return_depart_after", "return_via", "min_stay_hours",
    "real_data_only", "schengen_single_entry", "via_on_date", "return_via_on_date",
)
TRIP_ICONS = {"flight": "✈️", "train": "🚆", "bus": "🚌"}

# Search limits of a classic watch's multimodal check (_scan_classic_multimodal). The planner defaults
# (20 flight searches, 2 stops) are for interactive searches; a background scan of every classic watch
# keeps the Google load near the old router's few searches. Trip watches (trip_query) are not affected.
CLASSIC_MM_FLIGHT_BUDGET = 6
CLASSIC_MM_MAX_STOPS = 1

# Scan status when the Google page quota (google_budget) refused the scan's searches: not "no_results".
STATUS_QUOTA = "quota"


def _quota_refusals(provider: Any) -> Optional[int]:
    """The flight provider's count of searches the Google page quota refused for this scan's priority
    (scan_watch runs with "watch"); None when not reported. Same rule as the route engine (quota_refusals)."""
    return quota_refusals(provider, get_current_priority())


# Process-wide: the "no trip planner" warning of the classic multimodal check is logged once.
_NO_PLANNER_MM_WARNED = False


def _warn_no_planner_mm_once() -> None:
    """Warn, once per process, that classic watches' multimodal checks are skipped without a planner."""
    global _NO_PLANNER_MM_WARNED
    if _NO_PLANNER_MM_WARNED:
        return
    _NO_PLANNER_MM_WARNED = True
    logger.warning("Multimodal check of classic watches skipped: no trip planner configured (logged once)")


_EXTRA_LABELS = {
    "transfers": "transfer",
    "transfer": "transfer",
    "baggage": "bagaj",
    "hotel": "otel",
}


def _extras_note(option: Any) -> str:
    """Note for unknown extras (transfers, baggage, hotel) in an option whose ticket prices are known."""
    if not isinstance(option, dict):
        return ""
    parts = option.get("unknown_price_parts")
    if not parts or not isinstance(parts, (list, tuple, set)):
        return ""
    seen = set()
    labels = []
    for p in parts:
        label = _EXTRA_LABELS.get(str(p).strip().lower())
        if label and label not in seen:
            seen.add(label)
            labels.append(label)
    if not labels:
        return ""
    return f"Ek masraflar dahil değil (fiyat yok): {', '.join(labels)}"


# "Ticket prices known" for watch budgets; shared with roundtrip.cheapest_side_combo.
_option_price = option_price


def _accepts_kwarg(func: Any, name: str) -> bool:
    """True when func takes the keyword argument name (declared, or through **kwargs)."""
    try:
        params = inspect.signature(func).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.kind is inspect.Parameter.VAR_KEYWORD
               or (p.name == name and p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD,
                                                 inspect.Parameter.KEYWORD_ONLY))
               for p in params)


def _option_kind(option: Any) -> str:
    """The planner option's kind ('' if unknown), passed to send_multimodal_alert as option_kind."""
    return str(option.get("kind") or "") if isinstance(option, dict) else ""


def _minutes(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _combo_sides(combo: Dict[str, Any]) -> tuple[Dict[str, Any], Dict[str, Any]]:
    outbound = combo.get("outbound") if isinstance(combo.get("outbound"), dict) else {}
    back = combo.get("return") if isinstance(combo.get("return"), dict) else {}
    return outbound, back


def _cheapest_roundtrip_option(
    plan: Dict[str, Any], *, require_side_route: bool = False, priced_sides_only: bool = False,
) -> Dict[str, Any] | None:
    """Cheapest outbound + return combination of a round-trip plan as one option-like dict.

    Built from plan["roundtrip"]["combos"] (see TripPlanner.plan_trip). Its true_total_try is the
    combination total; legs are the outbound legs followed by the return legs. None without combos.
    With both flags set and plan["roundtrip"] carrying "cheapest_side_combo" (chosen by the planner
    among all pairs, before the combos' top_n cut), that combination is the only candidate; plans
    without the key (older or hand-made ones) fall back to filtering the combos.

    The defaults count every combination (the trip watch's reported roundtrip_price). The classic
    watch's multimodal check and the trip watch's side budget set both flags:
    - require_side_route: only combinations with at least one side (outbound or return) of a
      ROUTE_SIDE_KINDS kind count (direct + direct is not a multimodal opportunity).
    - priced_sides_only: combinations with a side whose ticket prices are not all known
      (_option_price None) are skipped, and the result carries both sides' unknown_price_parts
      (merged) so that _extras_note can mention unknown extras.
    """
    from .trip_planner import ROUTE_SIDE_KINDS

    roundtrip = plan.get("roundtrip") if isinstance(plan.get("roundtrip"), dict) else {}
    best: tuple[float, Dict[str, Any]] | None = None
    if require_side_route and priced_sides_only and "cheapest_side_combo" in roundtrip:
        candidates = [roundtrip.get("cheapest_side_combo")]
    else:
        candidates = roundtrip.get("combos") or []
    for combo in candidates:
        if not isinstance(combo, dict):
            continue
        try:
            total = float(combo.get("total_try"))
        except (TypeError, ValueError):
            continue
        outbound, back = _combo_sides(combo)
        if require_side_route and not (outbound.get("kind") in ROUTE_SIDE_KINDS
                                       or back.get("kind") in ROUTE_SIDE_KINDS):
            continue
        if priced_sides_only and (_option_price(outbound) is None or _option_price(back) is None):
            continue
        if best is None or total < best[0]:
            best = (total, combo)
    if best is None:
        return None
    total, combo = best
    outbound, back = _combo_sides(combo)
    legs = [leg for leg in list(outbound.get("legs") or []) + list(back.get("legs") or []) if isinstance(leg, dict)]
    result = {
        "kind": "roundtrip",
        "legs": legs,
        "true_total_try": total,
        "duration_mins": _minutes(outbound.get("duration_mins")) + _minutes(back.get("duration_mins")),
        "depart_at": outbound.get("depart_at"),
        "arrive_at": back.get("arrive_at"),
        "stay_hours": combo.get("stay_hours"),
    }
    if priced_sides_only:
        parts: List[Any] = []
        for side in (outbound, back):
            side_parts = side.get("unknown_price_parts")
            if isinstance(side_parts, (list, tuple, set)):
                parts.extend(p for p in side_parts if p not in parts)
        result["unknown_price_parts"] = parts
    return result


def _iso_date(value: Any) -> str:
    """YYYY-MM-DD part of a YYYY-MM-DDTHH:MM string ('' if missing)."""
    text = str(value or "")
    return text[:10] if len(text) >= 10 else ""


def _iso_time(value: Any) -> str:
    """HH:MM part of a YYYY-MM-DDTHH:MM string ('' if missing)."""
    text = str(value or "")
    return text[11:16] if len(text) >= 16 else ""


def _format_duration(mins: Any) -> str:
    if mins is None:
        return "Bilinmiyor"
    mins = int(mins)
    return f"{mins // 60} sa. {mins % 60} dk."


def _segment_line(leg: Dict[str, Any]) -> str:
    """One leg as text, e.g. '✈️ Ryanair ATH→BTS 27.10 19:30–20:45'."""
    icon = TRIP_ICONS.get(str(leg.get("type", "")).lower(), "🔄")
    operator = leg.get("operator") or leg.get("type") or ""
    dep, arr = str(leg.get("depart_at") or ""), str(leg.get("arrive_at") or "")
    day = f"{dep[8:10]}.{dep[5:7]}" if len(dep) >= 10 else ""
    parts = [icon, operator, f"{leg.get('from', '')}→{leg.get('to', '')}", day,
             f"{_iso_time(dep)}–{_iso_time(arr)}"]
    line = " ".join(p for p in parts if p and p != "–")
    return line + (" (tahmini)" if leg.get("is_estimated") else "")


class _AlertClaim:
    """An alert claimed in a watch's last-alert state before it is sent (its send may still fail).

    previous is the (price, timestamp) the claim replaced. When that price was itself the claim of an
    overlapping scan whose send was not confirmed yet, parent is that claim: if both sends fail, the
    state has to go back past the parent's price as well, because it never reached Telegram either.
    sent is None while the send is running, then True (the claim stays) or False (the send failed).
    A send that raises counts as a failed send (sent False): the claim is released like one.
    """

    __slots__ = ("price", "previous", "parent", "sent")

    def __init__(self, price: float, previous: tuple, parent: "_AlertClaim | None"):
        self.price = price
        self.previous = previous
        self.parent = parent
        self.sent: bool | None = None


def _should_alert(price: float, last_price: float | None) -> bool:
    """Alert on the first sighting, then only when the price dropped further."""
    return last_price is None or price < last_price


def check_flight_time_match(
    flight_times: str,
    time_slot: str = "all",
    window_start: str | None = None,
    window_end: str | None = None,
) -> bool:
    """Check if flight departure matches requested slot or custom time window."""
    if not time_slot or time_slot == "all":
        return True
    if not flight_times:
        return True

    m = re.match(r'^(\d{1,2}):(\d{2})', flight_times.strip())
    if not m:
        return True

    h = int(m.group(1))
    mins = h * 60 + int(m.group(2))

    if time_slot == "morning":
        return 6 * 60 <= mins < 12 * 60
    elif time_slot == "afternoon":
        return 12 * 60 <= mins < 18 * 60
    elif time_slot == "evening":
        return 18 * 60 <= mins < 24 * 60
    elif time_slot == "night":
        return 0 <= mins < 6 * 60
    elif time_slot == "custom" and (window_start or window_end):
        def parse_str_mins(s: str | None, default_val: int) -> int:
            if not s:
                return default_val
            clean = s.strip().replace(".", ":")
            clean = re.sub(r'\s+', ':', clean)
            if ":" in clean:
                parts = clean.split(":")
                try:
                    ch = int(parts[0])
                    cm = int(parts[1]) if len(parts) > 1 and parts[1] else 0
                    if ch >= 24:
                        return 24 * 60
                    return ch * 60 + min(cm, 59)
                except Exception:
                    return default_val
            elif re.match(r'^\d{3,4}$', clean):
                try:
                    ch = int(clean[:-2])
                    cm = int(clean[-2:])
                    if ch >= 24:
                        return 24 * 60
                    return ch * 60 + min(cm, 59)
                except Exception:
                    return default_val
            else:
                try:
                    ch = int(clean)
                    if ch >= 24:
                        return 24 * 60
                    return ch * 60
                except Exception:
                    return default_val

        s_mins = parse_str_mins(window_start, 0)
        e_mins = parse_str_mins(window_end, 24 * 60)
        if s_mins <= e_mins:
            return s_mins <= mins <= e_mins
        else:
            return mins >= s_mins or mins <= e_mins

    return True


def parse_prefetch_window(window_str: str | None = None) -> tuple[int, int, int, int]:
    """Parse a prefetch window string like '03:00-05:00' into (start_h, start_m, end_h, end_m)."""
    default = (3, 0, 5, 0)
    if not window_str:
        return default
    text = window_str.strip()
    if "-" not in text:
        return default
    parts = text.split("-", 1)

    def parse_hm(s: str) -> tuple[int, int] | None:
        clean = s.strip()
        m = re.match(r"^(\d{1,2}):(\d{2})$", clean)
        if not m:
            return None
        h, mn = int(m.group(1)), int(m.group(2))
        if 0 <= h < 24 and 0 <= mn < 60:
            return h, mn
        return None

    p1 = parse_hm(parts[0])
    p2 = parse_hm(parts[1])
    if p1 is None or p2 is None:
        return default
    return (p1[0], p1[1], p2[0], p2[1])


def is_in_prefetch_window(now: datetime, window_str: str | None = None) -> bool:
    """Check if the given local datetime falls inside the nightly prefetch window."""
    sh, sm, eh, em = parse_prefetch_window(window_str or os.environ.get("TRAVELPLAN_PREFETCH_WINDOW", "03:00-05:00"))
    mins = now.hour * 60 + now.minute
    s_mins = sh * 60 + sm
    e_mins = eh * 60 + em
    if s_mins <= e_mins:
        return s_mins <= mins <= e_mins
    else:
        return mins >= s_mins or mins <= e_mins


def is_prefetch_enabled() -> bool:
    """Check whether nightly prefetch is enabled via TRAVELPLAN_PREFETCH (default 1)."""
    val = os.environ.get("TRAVELPLAN_PREFETCH", "1").strip().lower()
    return val not in ("0", "false", "no", "off")


def _watch_is_past(watch: Any, today: str) -> bool:
    """True when a watch's departure date(s) are strictly before ``today`` ("YYYY-MM-DD").

    - Trip watches (trip_query set): False if depart_dates is empty. Otherwise True if the latest depart
      date plus flex_days (or 0) is before today.
    - Flight watches: True if departure_date is set and before today.
    """
    trip_query = getattr(watch, "trip_query", None)
    if trip_query:
        dates = trip_query.get("depart_dates") or []
        if not dates:
            return False
        max_date = max(str(d) for d in dates)
        try:
            flex = int(trip_query.get("flex_days") or 0)
        except (TypeError, ValueError):
            flex = 0
        if flex > 0:
            try:
                dt = datetime.strptime(max_date, "%Y-%m-%d") + timedelta(days=flex)
                max_date = dt.strftime("%Y-%m-%d")
            except ValueError:
                pass
        return max_date < today

    dep = getattr(watch, "departure_date", None)
    if dep:
        return str(dep) < today
    return False


class DaemonTracker:
    def __init__(
        self,
        tracker: PriceTracker | None = None,
        notifier: AlertNotifier | None = None,
        provider: FlightProvider | None = None,
        trip_planner: Any | None = None,
        rail_provider: GroundProvider | None = None,
        now_fn: Optional[Callable[[], datetime]] = None,
    ):
        self._now = now_fn or datetime.now
        # Scan order of scan_all_watches (_fair_order / _update_scan_queue): watch ids, in memory only.
        self._scan_queue: List[str] = []
        self.tracker =tracker or PriceTracker(storage_path=os.path.join(BASE_DIR, "watches.json"))
        self.notifier = notifier or AlertNotifier()
        # Pass the server's provider in to share its flight cache.
        self.provider = provider if provider is not None else GoogleFlightsProvider()
        # TripPlanner used by trip watches (watches with a trip_query)
        self.trip_planner = trip_planner
        self.geo_registry = GeoClusterRegistry()
        # Pass the server's rail provider in to share its ground sources and their health state.
        if rail_provider is not None:
            self.rail_provider = rail_provider
        else:
            # Standalone runs (python -m travel_engine.daemon_tracker) use every ground source, the same set
            # server_v2 wires. The providers are imported here to keep module import light.
            from .providers.flixbus_provider import FlixBusProvider
            from .providers.google_maps_transit_provider import GoogleMapsTransitProvider
            from .providers.obilet_fares import ObiletFromPrices
            from .providers.trenitalia_provider import TrenitaliaProvider
            from .providers.transitous_provider import TransitousProvider
            self.rail_provider = RailBusProvider(
                self.geo_registry,
                live_provider=LiveRailProvider(),
                bus_provider=FlixBusProvider(),
                trenitalia_provider=TrenitaliaProvider(),
                timetable_provider=TransitousProvider(),
                timetable_maps_provider=GoogleMapsTransitProvider(),
                bus_from_price_provider=ObiletFromPrices(),
            )

    def _state_lock(self):
        """Lock guarding watch field mutations and saves (the tracker's RLock)."""
        lock = getattr(self.tracker, "_lock", None)
        return lock if lock is not None else contextlib.nullcontext()

    def _telegram_configured(self) -> bool:
        """True when the notifier reports Telegram as configured (False if it cannot tell)."""
        check = getattr(self.notifier, "telegram_enabled", None)
        if not callable(check):
            check = getattr(self.notifier, "_telegram_enabled", None)
        if not callable(check):
            return False
        try:
            return bool(check())
        except Exception:
            return False

    def _drop_unsupported_option_kind(self, kwargs: Dict[str, Any]) -> Dict[str, Any]:
        """Remove option_kind from send_multimodal_alert kwargs when the notifier does not take it.

        Like dedupe_key, it is passed only when it can be used: a notifier stand-in with a fixed
        signature keeps working.
        """
        if "option_kind" in kwargs and not _accepts_kwarg(
                getattr(self.notifier, "send_multimodal_alert", None), "option_kind"):
            kwargs.pop("option_kind")
        return kwargs

    @staticmethod
    def _telegram_failed(telegram_configured: bool, alert: Any) -> bool:
        """True when Telegram is configured but the alert's Telegram message did not go out."""
        return telegram_configured and isinstance(alert, dict) and alert.get("telegram_sent") is False

    @staticmethod
    def _unconfirmed_claims(watch: Any) -> Dict[str, _AlertClaim]:
        """The watch's unconfirmed alert claims: per slot, the claim that wrote the current value.

        Kept on the watch object (not stored) so that every scan of that watch sees the same claims.
        Read and change it only with the state lock held.
        """
        return watch.__dict__.setdefault("_open_alert_claims", {})

    def _register_claim(self, watch: Any, slot: str, price: float, previous_price: float | None,
                    previous_at: str | None = None) -> _AlertClaim:
        """Register the claim a scan is writing over previous_price. Call with the state lock held."""
        claims = self._unconfirmed_claims(watch)
        top = claims.get(slot)
        # The replaced price is an overlapping scan's unconfirmed claim only if that claim still
        # holds the slot (a re-arm in between cleared the value, so there is nothing to go back past).
        parent = top if top is not None and top.price == previous_price else None
        claim = claims[slot] = _AlertClaim(price, (previous_price, previous_at), parent)
        return claim

    def _confirm_claim(self, watch: Any, slot: str, claim: _AlertClaim) -> None:
        """The claimed alert went out (or there is nothing to retry): the claim stays for good."""
        with self._state_lock():
            claim.sent = True
            claim.parent = None
            claims = self._unconfirmed_claims(watch)
            if claims.get(slot) is claim:
                del claims[slot]

    def _failed_claim_restore(self, watch: Any, slot: str, claim: _AlertClaim | None, price: float,
                              current_price: float | None, previous: tuple) -> tuple | None:
        """State to put back after a failed send, or None when the claim is no longer the current value.

        Call with the state lock held. The state goes back to the newest price before the claim whose
        send did not fail: a replaced price that was an overlapping scan's failed claim is skipped, and
        one whose send is still running is kept (that scan releases it itself if it fails).
        """
        if claim is None:   # a claim that was not registered: compare by price only
            return previous if current_price == price else None
        claim.sent = False
        claims = self._unconfirmed_claims(watch)
        if claims.get(slot) is not claim:
            return None     # a newer scan has re-claimed it; that scan's release goes back past this claim
        if current_price != claim.price:
            del claims[slot]
            return None     # re-armed in the meantime; leave it alone
        previous, older = claim.previous, claim.parent
        while older is not None and older.sent is False:
            previous, older = older.previous, older.parent
        if older is not None and older.sent is None:
            claims[slot] = older    # still being sent: it holds the slot again
        else:
            del claims[slot]
        return previous

    def _release_watch_claim(self, watch: Any, price_attr: str, at_attr: str, price: float,
                             previous_price: float | None, previous_at: str | None,
                             claim: _AlertClaim | None = None) -> None:
        """Undo a classic watch's claimed alert if the claim we wrote is still the current value."""
        with self._state_lock():
            restore = self._failed_claim_restore(watch, price_attr, claim, price,
                                                 getattr(watch, price_attr, None), (previous_price, previous_at))
            if restore is None:
                return  # a newer scan has re-claimed or re-armed it; leave it alone
            setattr(watch, price_attr, restore[0])
            setattr(watch, at_attr, restore[1])

    def _release_trip_alert_claim(self, watch: TripWatch, kind: str, price: float, previous: float | None,
                                  claim: _AlertClaim | None = None) -> None:
        """Undo a claimed trip alert if the claim we wrote is still the current value."""
        with self._state_lock():
            current = dict(watch.last_trip_alert or {})
            restore = self._failed_claim_restore(watch, kind, claim, price, current.get(kind), (previous, None))
            if restore is None:
                return  # a newer scan has re-claimed or re-armed this category; leave it alone
            if restore[0] is None:
                current.pop(kind, None)
            else:
                current[kind] = restore[0]
            watch.last_trip_alert = current or None

    def _scan_trip_watch(self, watch: TripWatch) -> Dict[str, Any]:
        """Scan a trip watch with the TripPlanner and alert on its direct / side-route budgets.

        Direct budget: cheapest direct option. Side budget: cheapest side route, or for a round-trip
        watch (return_dates in trip_query) the cheapest outbound + return combination total among the
        combinations with at least one side route and both sides' ticket prices known (none: no side
        alert). The side alert then shows the combination's legs (outbound followed by return).
        """
        if self.trip_planner is None:
            logger.warning(f"Trip watch {watch.id} skipped: no trip planner configured")
            return {"watch_id": watch.id, "status": "no_trip_planner", "triggered": False}

        query = {k: v for k, v in dict(watch.trip_query or {}).items() if k in TRIP_QUERY_KEYS}
        logger.info(f"Scanning trip watch {watch.id}: {watch.origin} -> {watch.destination} ({query})")

        # Network search: the state lock must NOT be held here.
        try:
            plan = self.trip_planner.plan_trip(origin=watch.origin, destination=watch.destination, **query)
        except Exception as e:
            logger.error(f"Error planning trip for {watch.id}: {e}")
            return {"watch_id": watch.id, "status": "error", "error": str(e), "triggered": False}

        options = [o for o in (plan.get("options") or []) if isinstance(o, dict)]
        # Budget checks use the cheapest option per category (the best-scored one may be pricier)
        best_direct = plan.get("cheapest_direct_priced") or plan.get("cheapest_direct") or plan.get("best_direct")
        best_side = plan.get("cheapest_side_route_priced") or plan.get("cheapest_side_route") or plan.get("best_side_route")
        # Round-trip watch (return_dates set, so the plan has a "roundtrip" key): the side budget is
        # compared with the cheapest outbound + return combination total instead of a one-way side
        # route. Only combinations with at least one side route and both sides' ticket prices known
        # count (as in the classic watch's multimodal check); without one there is no side alert.
        # roundtrip_best (every combination) is only reported as roundtrip_price; the direct
        # budget never uses a combination.
        roundtrip_best = _cheapest_roundtrip_option(plan)
        if isinstance(plan.get("roundtrip"), dict):
            side_option = _cheapest_roundtrip_option(plan, require_side_route=True, priced_sides_only=True)
        else:
            side_option = best_side
        direct_price = _option_price(best_direct)
        side_price = _option_price(side_option)
        priced = [p for p in (_option_price(o) for o in options + [best_direct, best_side]) if p is not None]
        warnings = list(plan.get("warnings") or [])
        if not priced:
            if any(is_google_quota_warning(w) for w in warnings):
                # The Google page quota stopped the scan: not "no results", the next scan tries again
                logger.warning(f"Trip watch {watch.id} not scanned: Google page quota (hourly/daily) is full")
                return {"watch_id": watch.id, "status": STATUS_QUOTA, "triggered": False, "warnings": warnings}
            return {"watch_id": watch.id, "status": "no_results", "triggered": False, "warnings": warnings}
        overall_price = min(priced)

        direct_budget = watch.direct_budget_try
        side_budget = watch.target_budget_try
        direct_hit = direct_price is not None and direct_budget is not None and direct_price <= direct_budget
        side_hit = side_price is not None and side_price <= side_budget

        # Record the reading and claim each alert under the lock, then send outside it.
        # pending entries: (kind, option, price, previous last_trip_alert value for that kind, claim)
        pending: list[tuple[str, Dict[str, Any], float, float | None, _AlertClaim]] = []
        with self._state_lock():
            watch.add_reading(overall_price)
            last = dict(watch.last_trip_alert or {})
            changed = False
            # Re-arm: a price seen above its budget clears that category's last alert, so the next
            # drop under the budget alerts again even if it is higher than the earlier alerted price.
            # A missing price (category not found this scan) does not re-arm.
            if direct_price is not None and direct_budget is not None and direct_price > direct_budget:
                changed = last.pop("direct", None) is not None or changed
            if side_price is not None and side_budget is not None and side_price > side_budget:
                changed = last.pop("side", None) is not None or changed
            if direct_hit and _should_alert(direct_price, last.get("direct")):
                claim = self._register_claim(watch, "direct", direct_price, last.get("direct"))
                pending.append(("direct", best_direct, direct_price, last.get("direct"), claim))
                last["direct"] = direct_price
                changed = True
            if side_hit and _should_alert(side_price, last.get("side")):
                claim = self._register_claim(watch, "side", side_price, last.get("side"))
                pending.append(("side", side_option, side_price, last.get("side"), claim))
                last["side"] = side_price
                changed = True
            if changed:
                watch.last_trip_alert = last or None

        telegram_configured = self._telegram_configured() if pending else False
        alerts = []
        for kind, option, price, previous, claim in pending:
            note = _extras_note(option)
            extra = {"note": note} if note else {}
            if telegram_configured:
                # A retry after a failed Telegram send reuses the earlier web alert.
                extra["dedupe_key"] = f"trip:{watch.id}:{kind}"
            try:
                if kind == "direct":
                    kwargs = self._direct_alert_kwargs(watch, option, price, direct_budget)
                    kwargs.update(extra)
                    alert = self.notifier.send_alert(**kwargs)
                else:
                    kwargs = self._side_alert_kwargs(watch, option, price, side_budget, direct_price)
                    kwargs.update(extra)
                    alert = self.notifier.send_multimodal_alert(**self._drop_unsupported_option_kind(kwargs))
                alerts.append(alert)
            except Exception:
                # Same outcome as a failed Telegram send: release the claim so the next scan retries.
                logger.exception(f"Error sending {kind} trip alert for {watch.id}; will retry next scan")
                self._release_trip_alert_claim(watch, kind, price, previous, claim)
                continue
            # Telegram is configured but the message did not go out: release the claim so the next
            # scan retries at the same price. Web-only setups keep the claim (no repeated web alerts).
            if self._telegram_failed(telegram_configured, alert):
                logger.warning(f"Telegram send failed for {kind} trip alert of {watch.id}; will retry next scan")
                self._release_trip_alert_claim(watch, kind, price, previous, claim)
            else:
                self._confirm_claim(watch, kind, claim)

        with self._state_lock():
            if self.tracker:
                self.tracker.save()

        return {
            "watch_id": watch.id,
            "status": "ok",
            "origin": watch.origin,
            "destination": watch.destination,
            "departure_date": _iso_date(options[0].get("depart_at")) if options else None,
            "current_price": overall_price,
            "best_direct_price": direct_price,
            "best_side_price": side_price,
            "roundtrip_price": roundtrip_best["true_total_try"] if roundtrip_best is not None else None,
            "direct_budget": direct_budget,
            "target_budget": side_budget,
            "triggered": direct_hit or side_hit,
            "alerts": alerts,
            "alert": alerts[0] if alerts else None,
            "warnings": warnings,
            "flight_searches": plan.get("flight_searches", 0),
        }

    @staticmethod
    def _direct_alert_kwargs(watch: TripWatch, option: Dict[str, Any], price: float, budget: float) -> Dict[str, Any]:
        legs = [l for l in (option.get("legs") or []) if isinstance(l, dict)]
        operators = list(dict.fromkeys(str(l["operator"]) for l in legs if l.get("operator")))
        return dict(
            origin=watch.origin,
            destination=watch.destination,
            current_price=price,
            target_budget=budget,
            airline=", ".join(operators) or "Havayolu",
            duration=_format_duration(option.get("duration_mins")),
            google_url=(legs[0].get("booking_url") or "") if legs else "",
            trip_type="Tek Yön",
            departure_date=_iso_date(option.get("depart_at")),
            times=f"{_iso_time(option.get('depart_at'))} – {_iso_time(option.get('arrive_at'))}",
        )

    @staticmethod
    def _side_alert_kwargs(
        watch: TripWatch, option: Dict[str, Any], price: float, budget: float, direct_price: float | None,
    ) -> Dict[str, Any]:
        legs = [l for l in (option.get("legs") or []) if isinstance(l, dict)]
        lines = [f"  {_segment_line(l)}" for l in legs]
        if option.get("kind") == "roundtrip":
            # The combination carries the return legs after the outbound ones: say so in the alert
            lines.insert(0, "Gidiş-dönüş (gidiş + dönüş toplamı)")
        kwargs = dict(
            origin=watch.origin,
            destination=watch.destination,
            multimodal_price=price,
            target_budget=budget,
            savings_vs_direct=max(0.0, direct_price - price) if direct_price is not None else 0.0,
            journey_duration_str=_format_duration(option.get("duration_mins")),
            segments_summary="\n".join(lines),
            departure_date=_iso_date(option.get("depart_at")),
            route_id="",
        )
        kind = _option_kind(option)
        if kind:
            kwargs["option_kind"] = kind
        return kwargs

    def scan_watch(self, watch: TripWatch) -> Dict[str, Any]:
        """Perform a live scan for a single watch and evaluate target budget."""
        from travel_engine.google_budget import set_current_priority, PRIORITY_WATCH, _current_priority
        token = set_current_priority(PRIORITY_WATCH)
        try:
            return self._scan_watch_inner(watch)
        finally:
            _current_priority.reset(token)

    def _scan_watch_inner(self, watch: TripWatch) -> Dict[str, Any]:
        if getattr(watch, "trip_query", None):
            return self._scan_trip_watch(watch)

        dep_date = watch.departure_date or datetime.now().strftime("%Y-%m-%d")
        ret_date = watch.return_date if watch.trip_type != "oneway" else None

        logger.info(
            f"Scanning watch {watch.id}: {watch.origin} -> {watch.destination} "
            f"({dep_date} | Budget: {watch.target_budget_try:,.0f} TL)"
        )

        # Network search: the state lock must NOT be held here.
        refused_before = _quota_refusals(self.provider)
        try:
            flights = self.provider.search_flights(
                origin=watch.origin,
                destination=watch.destination,
                departure_date=dep_date,
                return_date=ret_date,
                trip_type=watch.trip_type,
            )
        except Exception as e:
            logger.error(f"Error scraping flights for {watch.id}: {e}")
            return {
                "watch_id": watch.id,
                "status": "error",
                "error": str(e),
                "triggered": False,
            }

        if not flights:
            refused_after = _quota_refusals(self.provider)
            if refused_before is not None and refused_after is not None and refused_after > refused_before:
                logger.warning(f"Watch {watch.id} not scanned: Google page quota (hourly/daily) is full "
                               f"({watch.origin} -> {watch.destination} on {dep_date})")
                return {
                    "watch_id": watch.id,
                    "status": STATUS_QUOTA,
                    "triggered": False,
                }
            logger.warning(f"No flights found for {watch.origin} -> {watch.destination} on {dep_date}")
            return {
                "watch_id": watch.id,
                "status": "no_results",
                "triggered": False,
            }

        # Filter valid prices and find cheapest
        def get_price(fl):
            return float(fl.get("total_price_try") or fl.get("price_try") or 0)

        valid_flights = [f for f in flights if get_price(f) > 0]
        if not valid_flights:
            return {
                "watch_id": watch.id,
                "status": "no_valid_prices",
                "triggered": False,
            }

        # Filter by departure time slot or custom window if specified
        time_slot = getattr(watch, "departure_time_slot", "all")
        win_start = getattr(watch, "time_window_start", None)
        win_end = getattr(watch, "time_window_end", None)

        if time_slot and time_slot != "all":
            slot_flights = [
                f for f in valid_flights
                if check_flight_time_match(f.get("times", ""), time_slot, win_start, win_end)
            ]
            if slot_flights:
                valid_flights = slot_flights
            else:
                return {
                    "watch_id": watch.id,
                    "status": "no_flights_in_time_slot",
                    "triggered": False,
                }

        # Filter by max transfers if specified. Never relax this filter: if no
        # flight satisfies it, report that instead of alerting on a non-matching flight.
        max_transfers = getattr(watch, "max_transfers", 3)
        if max_transfers is not None and max_transfers < 3:
            valid_flights = [f for f in valid_flights if f.get("stops_count", 0) <= max_transfers]
            if not valid_flights:
                logger.info(f"No flights for {watch.id} within {max_transfers} transfer(s); skipping")
                return {
                    "watch_id": watch.id,
                    "status": "no_flights_within_transfer_limit",
                    "triggered": False,
                }

        cheapest = min(valid_flights, key=get_price)
        current_price = get_price(cheapest)

        triggered = False
        alert_result = None

        # Record the reading and claim the alert under the lock (so two scans cannot both
        # send it), but send it after releasing the lock: Telegram may take up to 10s.
        pending_alert = None
        prev_alert_price = prev_alert_at = alert_claim = None
        with self._state_lock():
            watch.add_reading(current_price)

            if current_price > watch.target_budget_try and getattr(watch, "last_alert_price", None) is not None:
                # Re-arm: the price went over budget, so the next drop under it alerts again.
                setattr(watch, "last_alert_price", None)

            if current_price <= watch.target_budget_try:
                triggered = True
                logger.info(
                    f"🎯 TARGET REACHED for {watch.id}! Found {current_price:,.0f} TL <= Budget {watch.target_budget_try:,.0f} TL"
                )

                # Build URL for alert
                google_url = cheapest.get("google_flights_url") or self.provider._build_google_url(
                    watch.origin, watch.destination, dep_date, ret_date
                )

                airline_name = cheapest.get("airline") or cheapest.get("airline_name") or "Havayolu"
                duration = cheapest.get("duration") or "Bilinmiyor"
                trip_type_tr = "Gidiş - Dönüş" if watch.trip_type != "oneway" else "Tek Yön"

                # Check if we should notify (avoid duplicate alert if price hasn't dropped further)
                last_alert_price = getattr(watch, "last_alert_price", None)
                should_notify = (last_alert_price is None) or (current_price < last_alert_price)

                if should_notify:
                    pending_alert = dict(
                        origin=watch.origin,
                        destination=watch.destination,
                        current_price=current_price,
                        target_budget=watch.target_budget_try,
                        airline=airline_name,
                        duration=duration,
                        google_url=google_url,
                        trip_type=trip_type_tr,
                        departure_date=dep_date,
                        times=cheapest.get("times", ""),
                    )
                    prev_alert_price = last_alert_price
                    prev_alert_at = getattr(watch, "last_alert_at", None)
                    alert_claim = self._register_claim(watch, "last_alert_price", current_price,
                                                   prev_alert_price, prev_alert_at)
                    setattr(watch, "last_alert_price", current_price)
                    setattr(watch, "last_alert_at", datetime.now(timezone.utc).isoformat())
                else:
                    logger.info(f"Skipping duplicate alert for {watch.id} (already alerted at {last_alert_price} TL)")

        if pending_alert:
            telegram_configured = self._telegram_configured()
            if telegram_configured:
                pending_alert["dedupe_key"] = f"watch:{watch.id}:flight:{dep_date}"
            try:
                alert_result = self.notifier.send_alert(**pending_alert)
            except Exception:
                # Same outcome as a failed Telegram send; the scan goes on (multimodal check, save).
                logger.exception(f"Error sending flight alert for {watch.id}; will retry next scan")
                alert_result = None
                self._release_watch_claim(watch, "last_alert_price", "last_alert_at",
                                          current_price, prev_alert_price, prev_alert_at, alert_claim)
            else:
                if self._telegram_failed(telegram_configured, alert_result):
                    logger.warning(f"Telegram send failed for {watch.id}; will retry next scan")
                    self._release_watch_claim(watch, "last_alert_price", "last_alert_at",
                                              current_price, prev_alert_price, prev_alert_at, alert_claim)
                else:
                    self._confirm_claim(watch, "last_alert_price", alert_claim)

        # Check Multi-Modal opportunities if enabled for this watch: the route engine (through the
        # trip planner) on the departure date (and the return date of a round-trip watch).
        if getattr(watch, "include_multimodal", True):
            if self.trip_planner is None:
                _warn_no_planner_mm_once()
            else:
                try:
                    # A round-trip watch with a return date (ret_date set) compares its round-trip
                    # direct price with the cheapest outbound + return combination total. A "roundtrip"
                    # watch without a return date is searched one way, so it keeps the one-way check.
                    mm_triggered, mm_alert = self._scan_classic_multimodal(watch, dep_date, current_price,
                                                                           return_date=ret_date)
                    alert_result = alert_result or mm_alert
                    triggered = triggered or mm_triggered
                except Exception as e:
                    logger.error(f"Error checking multimodal for {watch.id}: {e}")

        with self._state_lock():
            if self.tracker:
                self.tracker.save()

        return {
            "watch_id": watch.id,
            "origin": watch.origin,
            "destination": watch.destination,
            "departure_date": dep_date,
            "current_price": current_price,
            "target_budget": watch.target_budget_try,
            "airline": cheapest.get("airline", "Bilinmiyor"),
            "duration": cheapest.get("duration", ""),
            "triggered": triggered,
            "alert": alert_result,
        }

    def _scan_classic_multimodal(
        self, watch: TripWatch, dep_date: str, current_price: float | None, return_date: str | None = None,
    ) -> tuple[bool, Dict[str, Any] | None]:
        """Multimodal opportunity of a classic watch (no trip_query). Returns (triggered, alert or None).

        Searches with the trip planner (route engine) on the departure date only, within
        CLASSIC_MM_FLIGHT_BUDGET flight searches and CLASSIC_MM_MAX_STOPS stops. The multimodal price
        is the one the trip-watch path uses for side routes: the cheapest side route, with the same
        handling of options whose prices are unknown (_option_price). With return_date (a round-trip
        watch with a return date, whose current_price is a round-trip price) the planner also searches
        the return on that date (the flight budget applies to each direction's search separately) and
        the multimodal price is the cheapest outbound + return combination total (_cheapest_roundtrip_option)
        among combinations with a side route on at least one side and known ticket prices on both
        sides; no such combination, no alert. Alert rule, re-arm, claim and
        dedupe are the classic ones (last_mm_alert_price / last_mm_alert_at).
        """
        # Network search: the state lock must NOT be held here.
        search = dict(
            origin=watch.origin,
            destination=watch.destination,
            depart_dates=[dep_date],
            flight_search_budget=CLASSIC_MM_FLIGHT_BUDGET,
            max_stops=CLASSIC_MM_MAX_STOPS,
        )
        if return_date:
            search["return_dates"] = [return_date]
        plan = self.trip_planner.plan_trip(**search) or {}
        if return_date:
            mm_option = _cheapest_roundtrip_option(plan, require_side_route=True, priced_sides_only=True)
        else:
            mm_option = (plan.get("cheapest_side_route_priced") or plan.get("cheapest_side_route")
                         or plan.get("best_side_route"))
        mm_price = _option_price(mm_option)
        if mm_price is None:
            return False, None
        mm_savings = (current_price - mm_price) if current_price is not None else 0.0

        mm_qualifies = mm_price <= watch.target_budget_try or (
            current_price is not None and mm_savings > 1000.0 and mm_price < current_price)
        if not mm_qualifies:
            # Re-arm: a multimodal price seen outside the alert condition clears the last
            # multimodal alert, so the next qualifying price alerts again.
            with self._state_lock():
                if getattr(watch, "last_mm_alert_price", None) is not None:
                    setattr(watch, "last_mm_alert_price", None)
            return False, None

        logger.info(
            f"🚆 MultiModal Opportunity found for {watch.id}: {mm_price:,.0f} TL (Savings: {mm_savings:,.0f} TL)"
        )
        with self._state_lock():
            last_mm_price = getattr(watch, "last_mm_alert_price", None)
            prev_mm_at = getattr(watch, "last_mm_alert_at", None)
            should_notify_mm = (last_mm_price is None) or (mm_price < last_mm_price)
            if should_notify_mm:
                mm_claim = self._register_claim(watch, "last_mm_alert_price", mm_price,
                                                last_mm_price, prev_mm_at)
                setattr(watch, "last_mm_alert_price", mm_price)
                setattr(watch, "last_mm_alert_at", datetime.now(timezone.utc).isoformat())

        if not should_notify_mm:
            logger.info(f"Skipping duplicate multimodal alert for {watch.id} (already alerted at {last_mm_price} TL)")
            return True, None

        telegram_configured = self._telegram_configured()
        try:
            mm_kwargs = self._classic_mm_alert_kwargs(watch, mm_option, mm_price, mm_savings, dep_date)
            if telegram_configured:
                mm_kwargs["dedupe_key"] = f"watch:{watch.id}:mm:{dep_date}"
            mm_alert = self.notifier.send_multimodal_alert(**self._drop_unsupported_option_kind(mm_kwargs))
        except Exception:
            # Same outcome as a failed Telegram send: release the claim so the next scan retries.
            logger.exception(f"Error sending multimodal alert for {watch.id}; will retry next scan")
            self._release_watch_claim(watch, "last_mm_alert_price", "last_mm_alert_at",
                                      mm_price, last_mm_price, prev_mm_at, mm_claim)
            return True, None
        if self._telegram_failed(telegram_configured, mm_alert):
            logger.warning(f"Telegram send failed for multimodal alert of {watch.id}; will retry next scan")
            self._release_watch_claim(watch, "last_mm_alert_price", "last_mm_alert_at",
                                      mm_price, last_mm_price, prev_mm_at, mm_claim)
        else:
            self._confirm_claim(watch, "last_mm_alert_price", mm_claim)
        return True, mm_alert

    @staticmethod
    def _classic_mm_alert_kwargs(
        watch: TripWatch, option: Dict[str, Any], price: float, savings: float, dep_date: str,
    ) -> Dict[str, Any]:
        """send_multimodal_alert arguments of a classic watch from a planner side-route option.

        A round-trip combination (_cheapest_roundtrip_option) lists the outbound then the return legs
        under the header the round-trip trip-watch alert uses (_side_alert_kwargs).
        """
        legs = [l for l in (option.get("legs") or []) if isinstance(l, dict)]
        lines = [f"  {_segment_line(l)}" for l in legs]
        if option.get("kind") == "roundtrip":
            lines.insert(0, "Gidiş-dönüş (gidiş + dönüş toplamı)")
        kwargs = dict(
            origin=watch.origin,
            destination=watch.destination,
            multimodal_price=price,
            target_budget=watch.target_budget_try,
            savings_vs_direct=savings,
            journey_duration_str=_format_duration(option.get("duration_mins")),
            segments_summary="\n".join(lines),
            departure_date=dep_date,
            route_id="",
        )
        note = _extras_note(option)
        if note:
            kwargs["note"] = note
        kind = _option_kind(option)
        if kind:
            kwargs["option_kind"] = kind
        return kwargs

    def _fair_order(self, watches: List[TripWatch]) -> List[TripWatch]:
        """The order of one full scan, so a Google quota that runs out mid-scan starves no watch.

        The order is a queue kept between full scans (_update_scan_queue): watches this process has not
        seen yet come first (in stored order), then the queue. Only the scan order changes: the stored
        watches, their ids and their order are untouched. In memory only: after a restart the first full
        scan follows the stored order.
        """
        present = {watch.id: watch for watch in watches}
        queued = [wid for wid in self._scan_queue if wid in present]
        known = set(queued)
        new = [watch.id for watch in watches if watch.id not in known]
        return [present[wid] for wid in new + queued]

    def _update_scan_queue(self, order: List[str], checked: List[str], first: Optional[str]) -> None:
        """The queue after a full scan in `order`: scanned watches to the back, the first one last of all.

        `checked` are the watches the scan really searched (not refused by the Google quota), in scan
        order; they move to the back, so refused and skipped watches stay ahead of them and come first
        next time. Then the first watch scanned moves to the very end, so two full scans in a row never
        start with the same watch (with 2 or more watches), even when every watch was scanned or none.
        Every scan moves the front watch behind the others, so each watch reaches the front within as many
        full scans as there are watches: nobody starves.
        """
        done = set(checked)
        queue = [wid for wid in order if wid not in done] + list(checked)
        if first is not None and first in queue:
            queue.remove(first)
            queue.append(first)
        self._scan_queue = queue

    def scan_all_watches(self) -> List[Dict[str, Any]]:
        """Scan all active watches and return scan summaries."""
        # prune=True drops watches deleted by another process (e.g. the server),
        # so a later save() here does not resurrect them.
        self.tracker.load(prune=True)
        with self._state_lock():
            active_watches = [w for w in self.tracker.watches.values() if w.active]
        logger.info(f"Starting scan for {len(active_watches)} active watches...")

        results = []
        today_str = self._now().strftime("%Y-%m-%d")
        ordered = self._fair_order(active_watches)
        checked: List[str] = []
        first: Optional[str] = None
        try:
            for watch in ordered:
                if _watch_is_past(watch, today_str):
                    logger.info(f"Watch {watch.id} skipped: departure date is in the past")
                    results.append({"watch_id": watch.id, "status": "past_dates", "triggered": False})
                    continue
                if first is None:
                    first = watch.id
                res = self.scan_watch(watch)
                results.append(res)
                if not (isinstance(res, dict) and res.get("status") == STATUS_QUOTA):
                    checked.append(watch.id)
                # Short sleep between queries to avoid high server strain
                time.sleep(1)
        finally:
            self._update_scan_queue([w.id for w in ordered], checked, first)

        logger.info(f"Scan completed. Checked {len(results)} watches.")
        return results

    def prefetch_watches(self, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """Warm route and ground/flight caches for active trip watches without sending alerts."""
        from travel_engine.google_budget import set_current_priority, PRIORITY_PREFETCH, _current_priority
        token = set_current_priority(PRIORITY_PREFETCH)
        try:
            return self._prefetch_watches_inner(now)
        finally:
            _current_priority.reset(token)

    def _prefetch_watches_inner(self, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
        """Inner implementation of prefetch_watches with prefetch priority active.

        Iterates active trip watches (watches with trip_query) and triggers plan_trip for each.
        At most one search is performed per watch (using all future departure dates).
        Does not send alerts or modify watch history.
        """
        if self.trip_planner is None:
            logger.warning("Trip prefetch skipped: no trip planner configured")
            return []

        self.tracker.load(prune=True)
        with self._state_lock():
            active_trip_watches = [
                w for w in self.tracker.watches.values()
                if w.active and getattr(w, "trip_query", None)
            ]

        logger.info(f"Starting prefetch for {len(active_trip_watches)} active trip watches...")
        results = []
        now_dt = now or datetime.now()
        today_str = now_dt.strftime("%Y-%m-%d")

        for watch in active_trip_watches:
            query = {k: v for k, v in dict(watch.trip_query or {}).items() if k in TRIP_QUERY_KEYS}
            dates = list(query.get("depart_dates") or [])
            if not dates and getattr(watch, "departure_date", None):
                dates = [watch.departure_date]

            future_dates = [d for d in dates if str(d) >= today_str] if dates else []
            if dates and not future_dates:
                logger.info(f"Skipping prefetch for {watch.id}: all depart dates in the past")
                results.append({"watch_id": watch.id, "status": "past_dates", "searched": False})
                continue

            # Limit to single plan_trip call per watch with all future dates
            if future_dates:
                query["depart_dates"] = list(future_dates)
            elif dates:
                query["depart_dates"] = list(dates)

            try:
                plan = self.trip_planner.plan_trip(
                    origin=watch.origin,
                    destination=watch.destination,
                    **query
                )
                results.append({
                    "watch_id": watch.id,
                    "status": "ok",
                    "origin": watch.origin,
                    "destination": watch.destination,
                    "searched": True,
                    "plan": plan,
                })
            except Exception as e:
                logger.error(f"Error prefetching trip for {watch.id}: {e}")
                results.append({
                    "watch_id": watch.id,
                    "status": "error",
                    "error": str(e),
                    "searched": False,
                })

        logger.info(f"Prefetch completed. Processed {len(results)} trip watches.")
        return results

    def run_loop(self, interval_hours: float = 6.0) -> None:
        """Run continuous daemon monitoring loop."""
        logger.info(f"Starting 7/24 Daemon Tracker (Interval: {interval_hours} hours)...")
        while True:
            try:
                self.scan_all_watches()
            except Exception as e:
                logger.error(f"Error in scan loop: {e}")

            sleep_seconds = int(interval_hours * 3600)
            logger.info(f"Sleeping for {interval_hours} hours ({sleep_seconds}s) until next scan...")
            time.sleep(sleep_seconds)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] [DaemonTracker] %(message)s"
    )

    parser = argparse.ArgumentParser(description="TravelPlan Daemon Price Tracker")
    parser.add_argument("--once", action="store_true", help="Perform single scan pass and exit")
    parser.add_argument("--loop", action="store_true", help="Run continuously in background")
    parser.add_argument("--interval", type=float, default=6.0, help="Interval in hours for loop mode (default: 6)")
    args = parser.parse_args()

    daemon = DaemonTracker()
    # Standalone runs build the planner the server would pass in: the route engine is the only search
    # engine, used by trip watches and by the multimodal check of classic watches.
    from .route_engine import RouteEngine
    from .trip_planner import TripPlanner
    daemon.trip_planner = TripPlanner(
        daemon.provider, route_engine=RouteEngine(daemon.provider, daemon.rail_provider))

    if args.once:
        print("[Daemon] Running single scan pass...")
        summaries = daemon.scan_all_watches()
        print(f"[Daemon] Done. Results: {len(summaries)}")
    elif args.loop:
        daemon.run_loop(interval_hours=args.interval)
    else:
        print("Usage: python daemon_tracker.py [--once | --loop [--interval HOURS]]")
