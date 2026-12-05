"""Flight search planning of a run (_Run): budget, categories, calendar pruning, queues (plan_auto, plan_via,
next_day_queue)."""

from __future__ import annotations

import contextvars
import itertools
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from travel_engine import airports as _airports
from travel_engine.airports import Airport, haversine_km
from travel_engine.google_budget import get_current_priority

from .constants import (
    BUDGET_SHARE_FAR_SIDE,
    BUDGET_SHARE_LCC_DEST,
    BUDGET_SHARE_LCC_ORIGIN,
    BUDGET_SHARE_SIDE_PAIRS,
    BUDGET_NOTE_PREFIX,
    BUDGET_WARNING,
    CALENDAR_PRUNE_MARGIN,
    CATEGORY_NAMES,
    CITY_TAIL_ENDS,
    DATE_FMT,
    LATE_CATEGORIES,
    LCC_HUBS,
    MAX_ROLL_DAYS,
    REASON_LABELS,
    VIA_CITY_ENDS,
    VIA_COUNTRY_ENDS,
    VIA_SIDE_MAX_SEARCHES,
    logger,
)
from .helpers import _flight_card_price, _next_day, _real_only_violation, _supports_kwarg
from .models import _BudgetStop, _Flight, _Place, _parse_flight


class _QuotaStop(_BudgetStop):
    """The Google page quota refused a flight search: the plan stops, without the search budget warning.

    A _BudgetStop subclass, so a caller that only knows _BudgetStop still stops."""


def quota_refusals(provider: Any, priority: str) -> Optional[int]:
    """The provider's count of searches the Google page quota refused for `priority`, or None when unknown.

    The quota refuses per priority (google_budget: background priorities stop earlier than interactive),
    so a caller looks only at the priority it runs with: "budget_refused_by_priority"[priority]. A provider
    without the per-priority counts falls back to the total "budget_refused"; without that it reports none.
    """
    getter = getattr(provider, "stats", None)
    if not callable(getter):
        return None
    try:
        stats = getter()
    except Exception:
        return None
    if not isinstance(stats, dict):
        return None
    try:
        by_priority = stats.get("budget_refused_by_priority")
        if isinstance(by_priority, dict):
            return int(by_priority.get(priority, 0) or 0)
        if "budget_refused" in stats:
            return int(stats.get("budget_refused") or 0)
    except (TypeError, ValueError):
        return None
    return None


class _QueueBlocks(list):
    """A search queue made of ordered blocks: the items of all blocks, in block order.

    run_plan sorts by known price bound only inside each block, so an order between blocks (every
    connection airport gets its first destination endpoint before any gets its second) survives the sort.
    A plain list is one block.
    """

    def __init__(self, blocks: Sequence[Sequence[Tuple[Any, Any, str]]]):
        self.blocks: List[List[Tuple[Any, Any, str]]] = [list(block) for block in blocks if block]
        super().__init__(item for block in self.blocks for item in block)


def _end_code(end: Tuple[str, Optional[str]]) -> str:
    """The airport an endpoint (search_name, fallback_code) resolves to: its code, else its search name."""
    return (end[1] or end[0]).upper()


def _distinct_pairs(pairs: List[Tuple[Any, Any]]) -> List[Tuple[Any, Any]]:
    """pairs without the self searches (HER -> HER). A name end such as ("Istanbul", None) compares by its
    name, so it never equals a code end and is never dropped against one."""
    return [(a, b) for a, b in pairs if _end_code(a) != _end_code(b)]


class _PlanningMixin:
    """Flight search part of _Run (see travel_engine.route_engine.run). Holds no state of its own."""

    # ------------------------------------------------------------ flight searches

    def search(self, frm: Tuple[str, Optional[str]], to: Tuple[str, Optional[str]], date: str) -> List[_Flight]:
        key = (frm[0].upper(), to[0].upper(), date)
        if key in self.flight_cache:
            return self.flight_cache[key]
        if self.used >= self.budget:
            raise _BudgetStop()
        self.used += 1
        self.run_batch([(frm, to, date)])
        return self.flight_cache.get(key, [])

    def fetch(self, frm: Tuple[str, Optional[str]], to: Tuple[str, Optional[str]],
              date: str) -> Tuple[List[Any], Optional[str]]:
        """The provider call of one flight search. Touches no run state, so batches may call it in threads.

        Returns (raw cards, error text). A failing search must not abort the whole plan: it gives no cards.
        """
        try:
            with self.phase("flight_fetch"):
                raw = self.engine.flight_provider.search_flights(
                    origin=frm[0], destination=to[0], departure_date=date, trip_type="oneway") or []
            return list(raw), None
        except Exception as exc:
            logger.warning("Flight search %s->%s on %s failed: %s", frm[0], to[0], date, exc)
            return [], str(exc)

    def ingest(self, frm: Tuple[str, Optional[str]], to: Tuple[str, Optional[str]], date: str,
               raw: List[Any], error: Optional[str]) -> List[_Flight]:
        """Parse the cards of one search and index them. Always called from the planning thread, in plan order."""
        key = (frm[0].upper(), to[0].upper(), date)
        if error is not None:
            self.warnings.append(f"Uçuş araması başarısız: {frm[0]} ➔ {to[0]} ({date})")
        base = datetime.strptime(date, DATE_FMT)
        parsed: List[_Flight] = []
        skipped = 0
        unpriced = 0
        for item in raw:
            flight = _parse_flight(item, base, frm[1], to[1], self.airport_tz)
            if flight is None:
                if isinstance(item, dict) and _flight_card_price(item) is None:
                    unpriced += 1
                else:
                    skipped += 1
            elif not flight.is_direct and not self.via and self.max_stops == 0:
                # A non-stop search takes only flights confirmed non-stop; a connection (or a card whose stops
                # are unknown) is not a non-stop, even when it is sold as one ticket.
                continue
            else:
                parsed.append(flight)
        if skipped:
            # A card without airport codes is kept only when the searched endpoint is one airport (its code is
            # the fallback). Say so, instead of dropping the flights silently.
            self.warnings.append(f"{skipped} uçuş okunamadı (havalimanı ya da saat bilgisi eksik): "
                                 f"{frm[0]} ➔ {to[0]} ({date})")
        if unpriced:
            # A card without a readable fare is dropped: an unknown flight price is never used as 0 TRY.
            self.count("flight_price_unknown", unpriced)
            self.warnings.append(f"{unpriced} uçuşun fiyatı okunamadı, atlandı: {frm[0]} ➔ {to[0]} ({date})")
        self.flight_cache[key] = parsed
        for flight in parsed:
            self.flight_index.setdefault((date, flight.frm), []).append(flight)
        if parsed:
            self.flight_version += 1
        obs_store = getattr(self.engine, "observations", None)
        if obs_store is not None:
            pairs: Dict[Tuple[str, str], List[float]] = {}
            for flight in parsed:
                if flight.frm and flight.to:
                    pairs.setdefault((flight.frm.upper(), flight.to.upper()), []).append(flight.price)
            for (p_frm, p_to), prices in pairs.items():
                pos = [p for p in prices if p > 0]
                if not pos:
                    continue  # no known price for this pair: never record 0 as an observed price
                min_p = min(pos)
                card_count = len(prices)
                try:
                    obs_store.record(
                        origin=p_frm,
                        destination=p_to,
                        travel_date=date,
                        min_price=min_p,
                        card_count=card_count,
                    )
                except Exception as e:
                    logger.warning("Observation record failed for %s->%s (%s): %s", p_frm, p_to, date, e)
        return parsed

    def run_batch(self, items: List[Tuple[Any, Any, str]]) -> None:
        """Run already-budgeted searches: concurrently when there are several and the provider allows it.

        Results are ingested in the order of ``items`` whatever order the searches finish in, so the
        plan (and so the result) does not depend on timing.

        Searches the Google page quota refused for this run's priority (provider stats
        "budget_refused_by_priority", see quota_refusals) are given back to the run's budget, counted in
        quota_refused, and stop the plan (_QuotaStop) after this batch is ingested: every further search
        would be refused too. A provider without that counter keeps the old behaviour.
        """
        priority = get_current_priority()
        refused_before = quota_refusals(self.engine.flight_provider, priority)
        if len(items) > 1 and self.concurrency > 1:
            workers = min(self.concurrency, len(items))
            # One copy of the caller's context per search (a context cannot be entered by two threads at
            # once), taken here on the planning thread so the searches run with the caller's priority.
            contexts = [contextvars.copy_context() for _ in items]
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="route-flight") as pool:
                def _run_with_ctx(pair):
                    ctx, item = pair
                    return ctx.run(self.fetch, *item)
                fetched = list(pool.map(_run_with_ctx, zip(contexts, items)))
        else:
            fetched = [self.fetch(*item) for item in items]
        # The searches may have filled or changed calendars (see calendar_prices).
        self.forget_calendar_prices()
        refused = 0
        if refused_before is not None:
            refused_after = quota_refusals(self.engine.flight_provider, priority)
            if refused_after is not None and refused_after > refused_before:
                # Only refusals of this run's priority count: the quota refuses background priorities
                # (tracker) before interactive ones. The count is still process-wide per priority, so another
                # search of the same priority may fall into this window: only a search that came back empty
                # without an error can have been refused.
                empty = sum(1 for raw, error in fetched if not raw and error is None)
                refused = min(refused_after - refused_before, empty)
        for (frm, to, date), (raw, error) in zip(items, fetched):
            self.ingest(frm, to, date, raw, error)
        if refused:
            self.used = max(0, self.used - refused)
            self.quota_refused += refused
            logger.warning("Google page quota refused %d flight search(es); the flight plan stops", refused)
            raise _QuotaStop()

    @staticmethod
    def is_metro_city(place: _Place) -> bool:
        """True when the provider searches this city by its metro name (same test as its _normalize_city)."""
        metro = _airports._metro_name(place.airports[0].iata) if place.airports else None
        return bool(metro) and len(_airports.METRO_GROUPS.get(metro, ())) > 1

    @staticmethod
    def request(place: _Place) -> Tuple[str, Optional[str]]:
        fallback = place.codes[0] if len(place.codes) == 1 else None
        return place.search_name, fallback

    def endpoints(self, place: _Place) -> List[Tuple[str, Optional[str]]]:
        """Search endpoints of the origin or destination in the automatic mode.

        A metro city (METRO_GROUPS, the provider searches it by the metro name) and a single-airport city
        stay one request, and so does a name whose airports are in different countries. A non-metro city with
        several airports, all in one country (a region such as Crete), is searched by
        its own airport codes, ranked as in the fixed-stop mode, up to VIA_CITY_ENDS (see tail_ends)."""
        if self.is_region_city(place):
            return self.ranked_ends(place, self.end_centers(place), VIA_CITY_ENDS)
        if place.kind in ("city", "airport"):
            return [self.request(place)]
        return [(code, code) for code in place.codes[:3]]

    def is_region_city(self, place: _Place) -> bool:
        """True for a non-metro city with several airports, all in one country (a region such as Crete)."""
        # Same-named cities in different countries (Brest FR / BY) are not one place: they keep one request.
        return (place.kind == "city" and len(place.airports) > 1 and not self.is_metro_city(place)
                and len({ap.country for ap in place.airports}) == 1)

    def end_centers(self, place: _Place) -> List[Tuple[float, float]]:
        """Centers of the other end (origin or destination), used to rank the airports of ``place``."""
        return [p.center for p in self.places[:2] if p is not place and p.center is not None]

    def tail_ends(self, place: _Place) -> List[Tuple[str, Optional[str]]]:
        """Airports of a region city past its endpoints (VIA_CITY_ENDS), up to CITY_TAIL_ENDS in all: Crete's
        third airport (JSH). Same ranking as endpoints, so endpoints + tail_ends is one ranked list. They are
        searched only in the tail blocks of the hub_chains category (plan_auto); [] for every other place."""
        if not self.is_region_city(place):
            return []
        return self.ranked_ends(place, self.end_centers(place), CITY_TAIL_ENDS)[VIA_CITY_ENDS:]

    # ------------------------------------------------------------ calendar prices (no browser)

    def calendar_prices(self, frm: Tuple[str, Optional[str]], to: Tuple[str, Optional[str]],
                        max_age_secs: Optional[float] = None) -> Dict[str, float]:
        """Known Google calendar minimum per date for the one-way route frm -> to ({} when unknown).

        An unknown calendar ({}) is memoised for this search (_calendar_prices_memo, keyed by the exact
        provider call: from, to and max_age_secs when the provider takes it): it is the common answer (every
        lookup of the lon_vie cassette) and the costly one (Google reads it from SQLite after a memory miss).
        A known calendar is read from the provider each time, as before (its memory cache answers it).
        A flight search can fill the calendar of its route, under any name the provider resolves to the same
        route ("Viyana" / "VIE"), so run_batch drops the whole memo after every batch of flight searches
        (forget_calendar_prices). A failed lookup is not memoised.
        """
        getter = getattr(self.engine.flight_provider, "get_calendar_prices", None)
        if not callable(getter):
            return {}
        with_age = max_age_secs is not None and _supports_kwarg(getter, "max_age_secs")
        memo_key = (frm[0], to[0], max_age_secs if with_age else None)
        with self._calendar_lock:
            if memo_key in self._calendar_prices_memo:
                self.count("calendar_memo_hits")
                return {}
            generation = self._calendar_generation
        try:
            if with_age:
                prices = getter(frm[0], to[0], "oneway", max_age_secs=max_age_secs)
            else:
                prices = getter(frm[0], to[0], "oneway")
        except Exception:
            logger.debug("Calendar lookup %s->%s failed", frm[0], to[0], exc_info=True)
            return {}
        self.count("calendar_calls")
        result = prices if isinstance(prices, dict) else {}
        if not result:
            with self._calendar_lock:
                # A flight batch that ended while this lookup ran may have filled the calendar: keep it unstored.
                if generation == self._calendar_generation:
                    self._calendar_prices_memo[memo_key] = {}
        return result

    def forget_calendar_prices(self) -> None:
        """Drop the memoised calendars: called after flight searches, which can fill or change them."""
        with self._calendar_lock:
            self._calendar_prices_memo.clear()
            self._calendar_generation += 1

    def calendar_price(self, frm: Tuple[str, Optional[str]], to: Tuple[str, Optional[str]], date: str) -> Optional[float]:
        price = self.calendar_prices(frm, to).get(date)
        try:
            value = float(price)
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None

    def known_bound(self, frm: Any, to: Any, date: str) -> Optional[float]:
        """Lowest known price bound for (frm, to, date): min of calendar (up to 24h old)
        and observation store (when both frm and to resolve to a specific airport code).
        """
        f_req = frm[0] if isinstance(frm, (tuple, list)) else frm
        f_code = frm[1] if isinstance(frm, (tuple, list)) and len(frm) > 1 else (frm if isinstance(frm, str) else None)
        t_req = to[0] if isinstance(to, (tuple, list)) else to
        t_code = to[1] if isinstance(to, (tuple, list)) and len(to) > 1 else (to if isinstance(to, str) else None)

        cal_bound: Optional[float] = None
        cal_prices = self.calendar_prices((f_req, f_code), (t_req, t_code), max_age_secs=24 * 3600)
        if cal_prices and date in cal_prices:
            try:
                v = float(cal_prices[date])
                if v > 0:
                    cal_bound = v
            except (TypeError, ValueError):
                pass

        obs_bound: Optional[float] = None
        obs_store = getattr(self.engine, "observations", None)
        if obs_store is not None and bool(f_code) and bool(t_code):
            obs_key = (f_code.upper(), t_code.upper(), str(date))
            if obs_key in self._obs_min_price_memo:
                obs_bound = self._obs_min_price_memo[obs_key]
            else:
                getter_obs = getattr(obs_store, "min_price", None)
                if callable(getter_obs):
                    try:
                        p = getter_obs(f_code, t_code, date)
                        if p is not None:
                            v = float(p)
                            if v > 0:
                                obs_bound = v
                    except Exception as e:
                        logger.debug("Observation lookup %s->%s (%s) failed: %s", f_code, t_code, date, e)
                self._obs_min_price_memo[obs_key] = obs_bound

        knowns = [b for b in (cal_bound, obs_bound) if b is not None]
        return min(knowns) if knowns else None

    def order_by_known_bound(self, items: List[Tuple[Any, Any, str]]) -> List[Tuple[Any, Any, str]]:
        """Reorder search items so known-bound items are sorted ascending among themselves,
        while unknown-bound items remain in their original positions.
        Ties preserve their original relative order (stable sort).
        """
        if not items or len(items) <= 1:
            return list(items) if items else []

        bounds = [self.known_bound(item[0], item[1], item[2]) for item in items]
        known_entries = [(idx, item, b) for idx, (item, b) in enumerate(zip(items, bounds)) if b is not None]

        if len(known_entries) <= 1:
            return list(items)

        # Stable sort of known items by bound value ascending
        known_sorted = sorted(known_entries, key=lambda entry: entry[2])

        result = list(items)
        for (orig_idx, _, _), (_, sorted_item, _) in zip(known_entries, known_sorted):
            result[orig_idx] = sorted_item
        return result

    def order_queue(self, queue: List[Tuple[Any, Any, str]]) -> List[Tuple[Any, Any, str]]:
        """order_by_known_bound of a queue; a _QueueBlocks queue is sorted block by block."""
        if isinstance(queue, _QueueBlocks):
            return [item for block in queue.blocks for item in self.order_by_known_bound(block)]
        return self.order_by_known_bound(queue)

    def best_score(self) -> Optional[float]:
        """Lowest option score among the chains the flights found so far allow (None when there is none).

        Recomputed only when flights were added since the last call. The DFS is the same one the final
        result uses; its truncation flag is restored, so this call never changes the outcome.

        Chains whose legs all have known prices are cached in self.score_memo keyed by (legs, stays).
        Chains with unknown price legs are not cached because their rank penalties change as search progresses.
        """
        version, memo = self.best_score_memo
        if version == self.flight_version:
            return memo
        with self.phase("best_score"):
            self.count("best_score_recomputes")
            truncated = self.truncated
            best: Optional[float] = None
            for date in self.dates:
                for state in self.dfs(date):
                    if self.depart_after_utc is not None and state.legs[0].dep < self.depart_after_utc:
                        continue
                    if self.arrive_by_utc is not None and state.legs[-1].arr > self.arrive_by_utc:
                        continue

                    cacheable = all(leg.price is not None for leg in state.legs)
                    try:
                        key = (state.legs, state.stays) if cacheable else None
                        if key is not None and key in self.score_memo:
                            score = self.score_memo[key]
                        else:
                            option = self.engine._option(self, state)
                            score = None if (self.real_data_only and _real_only_violation(option)) else option["score"]
                            if key is not None:
                                self.score_memo[key] = score
                    except TypeError:
                        stays_key = tuple((s["place"], s["mins"]) if isinstance(s, dict) else s for s in state.stays)
                        key = (state.legs, stays_key) if cacheable else None
                        if key is not None and key in self.score_memo:
                            score = self.score_memo[key]
                        else:
                            option = self.engine._option(self, state)
                            score = None if (self.real_data_only and _real_only_violation(option)) else option["score"]
                            if key is not None:
                                self.score_memo[key] = score

                    if score is not None:
                        if best is None or score < best:
                            best = score
            self.truncated = truncated
            self.best_score_memo = (self.flight_version, best)
            return best

    def should_prune(self, label: str, frm: Tuple[str, Optional[str]], to: Tuple[str, Optional[str]], date: str) -> bool:
        """True when this flight search cannot change the result (calendar bound, conservative).

        Every chain that uses a flight of this search costs at least that flight's price, and its score is at
        least its cost. So when the calendar minimum of the route on the date is above CALENDAR_PRUNE_MARGIN x
        the best score found so far, the search cannot produce the best or the cheapest option. Never applied
        to the "direct" category (origin -> destination), and only when the calendar of the route is known.
        Limitation: a pruned connection could still be the fastest one (its duration is not bounded here).
        """
        if label == "direct":
            return False
        price = self.calendar_price(frm, to, date)
        if price is None:
            return False
        best = self.best_score()
        return best is not None and price > CALENDAR_PRUNE_MARGIN * best

    def round_robin(self, pairs: Sequence[Tuple[Any, Any]],
                    dates: Optional[Sequence[str]] = None) -> List[Tuple[Any, Any, str]]:
        """(pair, date) queue: in round c, pair i is searched on date (i + c) mod n_dates.

        Inside one round the pairs with a known price bound come cheapest first (the rest keep their order).
        """
        dates = list(self.dates if dates is None else dates)
        count = len(dates)
        out: List[Tuple[Any, Any, str]] = []
        if count == 0:
            return out
        seen = set()
        for cycle in range(count):
            block: List[Tuple[Any, Any, str]] = []
            for i, (frm, to) in enumerate(pairs):
                date = dates[(i + cycle) % count]
                key = (frm[0].upper(), to[0].upper(), date)
                if key in seen:
                    continue
                seen.add(key)
                block.append((frm, to, date))
            block = self.order_by_known_bound(block)
            out.extend(block)
        return out

    def run_categories(self, categories: List[Tuple[str, Optional[float], List[Tuple[Any, Any, str]]]],
                       capped: bool, defer: bool = False) -> None:
        """Run the queues in order. With capped=True a category with a share stops at share * budget.

        Searches are reserved against the budget in queue order and run in batches of ``concurrency``.
        A batch is run (and ingested) before the next one is reserved, so pruning sees the flights of
        every earlier batch. With concurrency 1 this is the one-at-a-time loop it always was.

        defer=True (deferred queue, see run_plan): a search that defer_search puts off is skipped here, takes
        no budget and no share, and runs in run_deferred.
        """
        width = max(1, int(self.concurrency))
        for label, share, queue in categories:
            if label == "via_side":
                limit = VIA_SIDE_MAX_SEARCHES
            else:
                limit = int(share * self.budget) if (capped and share is not None) else None
            spent = 0
            batch: List[Tuple[Any, Any, str]] = []
            batch_keys: Set[Tuple[str, str, str]] = set()

            def flush() -> None:
                if batch:
                    items = list(batch)
                    batch.clear()
                    batch_keys.clear()
                    self.run_batch(items)

            for frm, to, date in queue:
                key = (frm[0].upper(), to[0].upper(), date)
                if key in self.flight_cache or key in batch_keys:
                    continue
                if self.should_prune(label, frm, to, date):
                    self.pruned.add(key)
                    continue
                if defer and self.defer_search(label, frm, to, date, batch_keys, flush):
                    continue
                if self.used >= self.budget:
                    flush()
                    raise _BudgetStop()
                if limit is not None and spent >= limit:
                    break
                self.used += 1
                spent += 1
                batch.append((frm, to, date))
                batch_keys.add(key)
                if len(batch) >= width:
                    flush()
            flush()

    def run_plan(self, categories: List[Tuple[str, Optional[float], List[Tuple[Any, Any, str]]]],
                 next_day: bool) -> None:
        """Passes: capped, then uncapped, then next-day connections, then the LATE categories (extra near
        airports, searched only with budget left after every other category).

        Known price bounds reorder each queue (order_queue): a queue of blocks (_QueueBlocks) only inside each
        block, so the endpoint order of a multi-airport destination is kept.

        Deferred queue (self.defer, automatic mode only; off by default): in every pass above a search that
        defer_search puts off (no ground connection to a candidate, a connection's first leg empty or too
        expensive) is skipped, and a last pass (run_deferred) searches those with the budget that is left.
        Deferring is not pruning: with enough budget the same searches run, in another order (calendar
        pruning aside: see run_deferred)."""
        categories = [(label, share, self.order_queue(queue)) for label, share, queue in categories]
        main = [c for c in categories if c[0] not in LATE_CATEGORIES]
        late = [c for c in categories if c[0] in LATE_CATEGORIES]
        defer = bool(self.defer) and not self.via
        # Off: run_categories is called exactly as before (no extra argument), so nothing changes
        mode: Dict[str, Any] = {"defer": True} if defer else {}
        if defer:
            self.index_plan(categories)
        try:
            self.run_categories(main, capped=True, **mode)
            self.run_categories(main, capped=False, **mode)
            if next_day:
                self.run_categories([("next_day", None, self.order_queue(self.next_day_queue()))], capped=False,
                                    **mode)
            self.run_categories(late, capped=False, **mode)
            if defer:
                self.run_deferred(main, next_day)
        except _QuotaStop:
            # Not the run's own budget: options are still built from what was found, and the result gets
            # google_quota_warning instead of BUDGET_WARNING ("increase the budget" would not help).
            pass
        except _BudgetStop:
            self.exhausted = True
            self.warnings.append(BUDGET_WARNING)
            plan = list(main)
            if next_day:
                plan.append(("next_day", None, self.order_queue(self.next_day_queue())))
            plan.extend(late)
            note = self.unsearched_note(plan)
            if note:
                self.warnings.append(note)

    def run_deferred(self, main: List[Tuple[str, Optional[float], List[Tuple[Any, Any, str]]]],
                     next_day: bool) -> None:
        """Last pass of a deferred-queue plan: the searches defer_search put off, with whatever budget is left.

        They keep the order they were deferred in (their reasons are not asked again). Then the next-day queue
        once more, for the connection airports that only these searches reached. It counts the flights of the
        main categories alone, as the next-day pass of the undeferred plan does (it runs before the late
        categories), so with enough budget both plans make the same set of searches.

        One exception: calendar pruning (should_prune) applies here as in every pass, with the best score of
        this moment. A search the undeferred plan made in its own turn can be pruned here when the best score
        has dropped since; it then cannot give the best or the cheapest option (trace: deferred_pruned)."""
        for label, group in itertools.groupby(list(self.deferred), key=lambda item: item[0]):
            self.run_categories([(label, None, [item[1:] for item in group])], capped=False)
        if next_day:
            keys = {(frm[0].upper(), to[0].upper(), date) for _label, _share, queue in main
                    for frm, to, date in queue}
            self.run_categories([("next_day", None, self.order_queue(self.next_day_queue(keys)))], capped=False)

    def unsearched_note(self, plan: List[Tuple[str, Optional[float], List[Tuple[Any, Any, str]]]]) -> Optional[str]:
        """Turkish warning naming the categories and dates whose searches did not run (budget exhausted)."""
        pending: Dict[str, List[str]] = {}
        for label, _share, queue in plan:
            for frm, to, date in queue:
                key = (frm[0].upper(), to[0].upper(), date)
                if key in self.flight_cache or key in self.pruned:
                    continue
                dates = pending.setdefault(label, [])
                if date not in dates:
                    dates.append(date)
        if not pending:
            return None
        parts = [f"{CATEGORY_NAMES.get(label, label)} ({', '.join(sorted(dates))})"
                 for label, dates in pending.items()]
        return BUDGET_NOTE_PREFIX + "; ".join(parts)

    def no_option_reason(self) -> Optional[str]:
        """Turkish reason why no option was produced, from the flights that were found (P1)."""
        found = [flight for flights in self.flight_index.values() for flight in flights]
        counts = [(reason, c) for reason, c in self.reject_counts.items() if c > 0]
        top = sorted(counts, key=lambda kv: (-kv[1], kv[0]))[:3]
        details = f" ({', '.join(f'{REASON_LABELS.get(r, r)}: {c}' for r, c in top)})" if top else ""
        if not self.via:
            if not found:
                return f"Hiçbir uçuş bulunamadı ({self.used} arama yapıldı)"
            return (f"{len(found)} uçuş bulundu ama aktarma süresi / son varış saati "
                    f"kurallarına uymadı{details}")
        labels = " → ".join(self.via_tokens or [])
        prefix = f"{labels} üzerinden uygun bağlantı bulunamadı: "
        if not found:
            return prefix + f"hiçbir uçuş bulunamadı ({self.used} arama yapıldı)"
        for k in range(self.via_count - 1):
            a, b = self.places[k], self.places[k + 1]
            if not any(f.frm in a.codes and f.to in b.codes for f in found):
                return prefix + f"{a.label} ➔ {b.label} arasında uçuş bulunamadı"
        matched = [f for f in found if any(
            f.frm in self.places[k].codes and f.to in self.places[k + 1].codes
            for k in range(self.via_count - 1))]
        return prefix + (f"{len(matched)} uçuş bulundu ama aktarma süresi/son varış saati "
                         f"kurallarına uymadı{details}")

    def side_pairs(self, keep, origin_items=None, dest_items=None,
                   ) -> List[Tuple[Tuple[str, Optional[str]], Tuple[str, Optional[str]]]]:
        """Origin-side x dest-side pairs accepted by keep(a, own_a, b, own_b), ordered by side ranks."""
        origin_items = self.origin_side if origin_items is None else origin_items
        dest_items = self.dest_side if dest_items is None else dest_items
        ranked = []
        for i, (ap_a, _, own_a) in enumerate(origin_items):
            for j, (ap_b, _, own_b) in enumerate(dest_items):
                if ap_a.iata == ap_b.iata or not keep(ap_a, own_a, ap_b, own_b):
                    continue
                ranked.append((i + j, i, j, ap_a, ap_b))
        ranked.sort(key=lambda item: item[:3])
        ordered = self.history_order([(item[3], item[4]) for item in ranked])
        return [(self.request(self.airport_place(a)), self.request(self.airport_place(b))) for a, b in ordered]

    def far_pairs(self) -> List[Tuple[Any, Any]]:
        """Pairs of the far category (C4b): far origin -> destination end, and origin end -> far destination.

        Own airports of the other end come first (a far origin straight to the destination airport is the
        cheapest way to discover "ground, then flight"), then LCC ends. Inside each group the side ranks decide.
        """
        far_o = [(ap, km, False) for ap, km in self.origin_far]
        far_d = [(ap, km, False) for ap, km in self.dest_far]
        pairs: List[Tuple[Any, Any]] = []
        if far_o:
            pairs += self.side_pairs(lambda a, oa, b, ob: ob, origin_items=far_o)
            pairs += self.side_pairs(lambda a, oa, b, ob: not ob and b.iata in LCC_HUBS, origin_items=far_o)
        if far_d:
            pairs += self.side_pairs(lambda a, oa, b, ob: oa, dest_items=far_d)
            pairs += self.side_pairs(lambda a, oa, b, ob: not oa and a.iata in LCC_HUBS, dest_items=far_d)
        return pairs

    def next_day_queue(self, only_keys: Optional[Set[Tuple[str, str, str]]] = None) -> List[Tuple[Any, Any, str]]:
        """Second flights of separate-ticket chains: connection airport -> destination on the next day.

        Only for connection airports (hubs and the ranked destination-side candidates, dest_side, that are not
        the destination's own airports, LCC or not; dest_extra and dest_far are not) where a flight of the depart
        date landed, and only when arrive_by allows an arrival on the next day. The destination is searched
        by the same endpoints as the direct category, so a region (Crete: HER, CHQ) is searched by its own
        airport codes; a country destination keeps its single request.

        Inside one date the queue is round-robin over the destination endpoints: every connection airport
        (and far origin airport) gets its first endpoint before any gets its second, so a small budget is
        not spent on all ends of the first few airports. With a single endpoint the order is unchanged.
        The queue is a _QueueBlocks with one block per (date, endpoint) when there are several endpoints, so
        run_plan's known-bound sort keeps that order; with a single endpoint it is one block (sorted as a whole).

        only_keys (run_deferred only): count a landing only when it comes from one of these searches.
        """
        if self.via or self.max_stops < 1:
            return []
        dest = self.places[1]
        dest_reqs = [self.request(dest)] if dest.kind == "country" else self.endpoints(dest)
        dest_codes = set(dest.codes)
        connect = list(dict.fromkeys(list(self.hubs) + [ap.iata for ap, _, own in self.dest_side if not own]))
        blocks: List[List[Tuple[Any, Any, str]]] = []
        for date in self.dates:
            nxt = _next_day(date)
            if self.arrive_by is not None and self.arrive_by.date() < datetime.strptime(nxt, DATE_FMT).date():
                continue
            if only_keys is None:
                landed = {flight.to for (day, _frm), flights in self.flight_index.items() if day == date
                          for flight in flights}
            else:
                landed = {flight.to for key, flights in self.flight_cache.items()
                          if key[2] == date and key in only_keys for flight in flights}
            sources = [code for code in connect if code in landed and code not in dest_codes]
            # Overnight ground into a far origin candidate: its flights leave the next morning
            sources += [ap.iata for ap, _km in self.origin_far]
            for dest_req in dest_reqs:
                blocks.append([((code, code), dest_req, nxt) for code in sources])
        if len(dest_reqs) <= 1:
            blocks = [[item for block in blocks for item in block]]
        return _QueueBlocks(blocks)

    def plan_auto(self) -> None:
        """Plan the searches for the automatic (non fixed-stop) mode. Policy: see the module docstring, step 2."""
        origin, dest = self.places[0], self.places[1]
        o_ends, d_ends = self.endpoints(origin), self.endpoints(dest)
        # Overlapping ends (Yunanistan -> Girit, HER -> Girit, Girit -> Girit): no HER -> HER search
        direct = _distinct_pairs([(a, b) for a in o_ends for b in d_ends])
        categories: List[Tuple[str, Optional[float], List[Tuple[Any, Any, str]]]] = [
            ("direct", None, self.round_robin(direct)),
        ]
        if self.max_stops >= 1:
            lcc_dest = self.side_pairs(lambda a, oa, b, ob: oa and not ob and b.iata in LCC_HUBS)
            lcc_origin = self.side_pairs(lambda a, oa, b, ob: ob and not oa and a.iata in LCC_HUBS)

            def rest(a: Airport, oa: bool, b: Airport, ob: bool) -> bool:
                if oa and ob:
                    return False
                if not oa and not ob:
                    return self.max_stops >= 2
                if oa:
                    return b.iata not in LCC_HUBS
                return a.iata not in LCC_HUBS

            side_rest = self.side_pairs(rest)
            hub_pairs: List[Tuple[Any, Any]] = []
            for hub in self.hubs:
                hub_req = (hub, hub)
                hub_pairs.append((o_ends[0], hub_req))
                hub_pairs.append((hub_req, d_ends[0]))
            if self.max_stops >= 2:
                first_o = next((ap for ap, _, own in self.origin_side if not own), None)
                first_d = next((ap for ap, _, own in self.dest_side if not own), None)
                for hub in self.hubs:
                    if first_o is not None:
                        hub_pairs.append(((first_o.iata, first_o.iata), (hub, hub)))
                    if first_d is not None:
                        hub_pairs.append(((hub, hub), (first_d.iata, first_d.iata)))
            if self.max_stops >= 3:
                top = self.hubs[:3]
                hub_pairs += [((h1, h1), (h2, h2)) for h1 in top for h2 in top if h1 != h2]
            hub_queue: List[Tuple[Any, Any, str]] = self.round_robin(hub_pairs)
            tail_blocks = self.hub_tail_blocks(o_ends, d_ends)
            if tail_blocks:
                hub_queue = _QueueBlocks([hub_queue] + tail_blocks)
            # Extra near airports (no flight volume gate): only with budget left after everything else.
            extra_pairs = self.side_pairs(
                lambda a, oa, b, ob: not (oa and ob) and (oa or ob or self.max_stops >= 2),
                origin_items=self.origin_side + self.origin_extra,
                dest_items=self.dest_side + self.dest_extra)
            far_pairs = self.far_pairs()
            categories += [
                ("lcc_dest", BUDGET_SHARE_LCC_DEST, self.round_robin(lcc_dest)),
                ("lcc_origin", BUDGET_SHARE_LCC_ORIGIN, self.round_robin(lcc_origin)),
                ("side_pairs", BUDGET_SHARE_SIDE_PAIRS, self.round_robin(side_rest)),
                ("far_side", BUDGET_SHARE_FAR_SIDE, self.round_robin(far_pairs)),
                ("hub_chains", None, hub_queue),
                ("side_extra", None, self.round_robin(extra_pairs)),
            ]
        self.run_plan(categories, next_day=self.max_stops >= 1)

    def hub_tail_blocks(self, o_ends: List[Tuple[str, Optional[str]]],
                        d_ends: List[Tuple[str, Optional[str]]]) -> List[List[Tuple[Any, Any, str]]]:
        """Same-day blocks appended after the hub_chains queue of plan_auto, one block per endpoint, in order:

        1. hub -> every later destination endpoint (a region such as Crete: HER, CHQ);
        2. every later origin endpoint -> hub (the mirror image on the departure side);
        3. the tail airports of a region destination, then of a region origin (tail_ends; Crete: JSH): origin
           endpoints -> tail airport and hub -> tail airport; tail airport -> destination endpoints (and
           destination tail airports) and tail airport -> hub.
        Every hub gets the first endpoints (in the main queue) before any gets a later one, so a small budget
        is not spent on later endpoints, and run_plan's known-bound sort stays inside each block.
        [] when both ends are single endpoints without tail airports: their queue is unchanged.
        A tail airport is never searched to itself (JSH -> Girit, Girit -> Girit: no JSH -> JSH search)."""
        distinct = _distinct_pairs  # the same self-search filter as the direct category of plan_auto
        hubs = [(hub, hub) for hub in self.hubs]
        o_tail, d_tail = self.tail_ends(self.places[0]), self.tail_ends(self.places[1])
        blocks = [self.round_robin([(hub, end) for hub in hubs]) for end in d_ends[1:]]
        blocks += [self.round_robin([(end, hub) for hub in hubs]) for end in o_ends[1:]]
        blocks += [self.round_robin(distinct([(o_end, end) for o_end in o_ends] + [(hub, end) for hub in hubs]))
                   for end in d_tail]
        blocks += [self.round_robin(distinct([(end, d_end) for d_end in d_ends + d_tail]
                                             + [(end, hub) for hub in hubs]))
                   for end in o_tail]
        return [block for block in blocks if block]

    def ranked_ends(self, place: _Place, centers: List[Tuple[float, float]],
                    limit: int) -> List[Tuple[str, Optional[str]]]:
        """Airports of a multi-airport place to search, best first: mainland before islands (a small budget
        must reach the mainland), then LCC bases, large airports, and the nearest to the neighbouring
        waypoints. Each airport is searched by its own code, so the arrival/departure airport is always known."""
        def key(ap: Airport) -> Tuple[Any, ...]:
            near_others = sum(haversine_km(c[0], c[1], ap.lat, ap.lon) for c in centers)
            return (self.is_island_code(ap.iata), ap.size != "large", ap.iata not in LCC_HUBS, near_others, ap.iata)

        return [(ap.iata, ap.iata) for ap in sorted(place.airports, key=key)[:limit]]

    def via_ends(self, idx: int) -> List[Tuple[str, Optional[str]]]:
        """Search endpoints of fixed waypoint ``idx`` (0 = origin, last = destination)."""
        places = self.places
        place = places[idx]
        if len(place.airports) <= 1 and place.kind != "country":
            return [self.request(place)]
        centers = [places[k].center for k in (idx - 1, idx + 1)
                   if 0 <= k < self.via_count and places[k].center is not None]
        limit = VIA_COUNTRY_ENDS if place.kind == "country" else VIA_CITY_ENDS
        return self.ranked_ends(place, centers, limit)

    def plan_via(self) -> None:
        places = self.places
        o_req = self.request(places[0])
        d_req = self.request(places[self.last])
        ends: List[List[Tuple[str, Optional[str]]]] = [self.via_ends(idx) for idx in range(self.via_count)]
        # Airport codes searched per place (a city request is searched by its single airport's code)
        self.via_tried = [[fallback or place.codes[0] for _, fallback in group] if place.codes else []
                          for place, group in zip(places[:self.via_count], ends)]
        segment_tier = []
        for i in range(self.via_count - 1):
            for a in ends[i]:
                for b in ends[i + 1]:
                    segment_tier.append((a, b))
        # Segments after a waypoint also run on later days (a stay or an overnight ground leg moves the
        # traveller on): searched after every depart-date segment, so they never take its budget.
        rolled: List[Tuple[Any, Any, str]] = []
        for i in range(1, self.via_count - 1):
            pairs = [(a, b) for a in ends[i] for b in ends[i + 1]]
            rolled += self.round_robin(pairs, self.roll_dates(i))
        via_side_pairs: List[Tuple[Tuple[str, Optional[str]], Tuple[str, Optional[str]]]] = []
        for i in range(self.via_count - 1):
            exit_ends = [self.request(self.places[s]) for s in range(self.via_count, len(places))
                         if self.side_of.get(s) == i and self.side_role.get(s) == "out"]
            entry_ends = [self.request(self.places[s]) for s in range(self.via_count, len(places))
                          if self.side_of.get(s) == i + 1 and self.side_role.get(s) == "in"]
            all_a = exit_ends + ends[i]
            all_b = entry_ends + ends[i + 1]
            exit_set = set(exit_ends)
            entry_set = set(entry_ends)
            for a in all_a:
                for b in all_b:
                    if a in exit_set or b in entry_set:
                        if (a, b) not in via_side_pairs:
                            via_side_pairs.append((a, b))
        categories: List[Tuple[str, Optional[float], List[Tuple[Any, Any, str]]]] = [
            ("direct", None, self.round_robin([(o_req, d_req)])),
            ("segments", None, self.round_robin(segment_tier)),
            ("rolled", None, rolled),
            ("via_side", None, self.round_robin(via_side_pairs)),
        ]
        self.run_plan(categories, next_day=False)
        departing_codes = {dep_code for (_, dep_code), flist in self.flight_index.items() if flist}
        for i in range(self.via_count):
            if i in self.edges:
                self.edges[i] = [
                    (dest_idx, km) for dest_idx, km in self.edges[i]
                    if not (dest_idx in self.side_of and self.side_role.get(dest_idx) == "out")
                    or (set(self.places[dest_idx].codes) & departing_codes)
                ]

    def stay_before(self, idx: int) -> bool:
        """True when a stop at waypoint 1..idx has a minimum stay."""
        return any(self.stay_at_place(k) > 0 for k in range(1, idx + 1))

    def roll_dates(self, idx: int) -> List[str]:
        """Later dates (after the depart dates, within arrive_by) that the segment starting at waypoint ``idx``
        is searched on: the next day, and the day after when a stay before it can push the traveller on."""
        extra = MAX_ROLL_DAYS if self.stay_before(idx) else 1
        known = set(self.dates)
        out: List[str] = []
        for date in self.dates:
            day = datetime.strptime(date, DATE_FMT)
            for k in range(1, extra + 1):
                cand = (day + timedelta(days=k)).strftime(DATE_FMT)
                if cand in known or cand in out:
                    continue
                if self.arrive_by is not None and self.arrive_by.date() < datetime.strptime(cand, DATE_FMT).date():
                    continue
                out.append(cand)
        if self.via_on_date:
            for k in range(1, idx + 1):
                if k in self.via_on_date:
                    vod = self.via_on_date[k]
                    cand = vod.strftime(DATE_FMT)
                    if cand not in known and cand not in out:
                        if self.arrive_by is None or self.arrive_by.date() >= vod:
                            out.append(cand)
        return sorted(out)
