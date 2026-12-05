"""Chain search of a run (_Run): transfers, stays, ground segments, ranking penalties and the best-first
search (dfs)."""

from __future__ import annotations

import heapq
import statistics
from bisect import bisect_right
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from travel_engine.money import original_price
from travel_engine.journey_common import get_operator_booking_url

from .constants import (
    AIRPORT_BUFFER_MINS,
    CITY_STOP_MINS,
    DATE_FMT,
    GROUND_MAX_RESULTS,
    OVERNIGHT_FROM_HM,
    RANK_BAND_MINS,
    SEPARATE_TICKET_GAP_MINS,
    UNKNOWN_RANK_TRY,
    VIA_ROAD_LIMIT_KM,
    _package,
    logger,
)
from .timeutil import (
    TRANSFER_FALLBACK_LABEL,
    _ground_arrival,
    _hhmm,
    _hm_text,
    _place_at_or_after,
    _station_name,
    _to_local,
    _transfer_label,
)
from .helpers import (
    _next_day,
    _real_segment,
    _segment_price,
    _segment_price_from,
    _supports_kwarg,
    _transfer_price_is_estimated,
)
from .models import _Flight, _Leg, _Place, _State


class _ChainsMixin:
    """Chain search part of _Run (see travel_engine.route_engine.run). Holds no state of its own."""

    # ------------------------------------------------------------ transfers, stays, ground

    def transfer(self, code: str, at: Optional[datetime] = None) -> Dict[str, Any]:
        """Airport <-> city transfer for ``code`` starting at ``at`` (the night rule depends on the time)."""
        if at is not None:
            cached = self._transfer_at_cache.get((code, at))
            if cached is not None:
                return cached
        hhmm = _hm_text(_to_local(at, self.airport_tz(code))) if at is not None else None
        key = (code, hhmm)
        if key not in self.transfer_cache:
            try:
                kwargs = {"at_time": hhmm} if hhmm is not None else {}
                info = dict(self.costs.airport_transfer(code, **kwargs))
            except Exception as exc:
                logger.warning("airport_transfer(%s) failed: %s", code, exc)
                self.warnings.append(f"{code} havalimanı transfer bilgisi alınamadı; tahmini değer kullanıldı")
                info = {"duration_mins": 60, "price_try": 0.0, "mode": "unknown", "label": TRANSFER_FALLBACK_LABEL,
                        "is_estimated": True, "note": "tahmini"}
            self.transfer_cache[key] = info
        res = self.transfer_cache[key]
        if at is not None:
            self._transfer_at_cache[(code, at)] = res
        return res

    def stay_at_place(self, idx: int) -> int:
        if idx == 0 or idx == self.last:
            return 0
        val = self._stay_cache.get(idx)
        if val is not None:
            return val
        val = max((self.min_stay_codes.get(code, 0) for code in self.places[idx].codes), default=0)
        self._stay_cache[idx] = val
        return val

    def stay_at_code(self, code: str) -> int:
        return self.min_stay_codes.get(code, 0)

    @staticmethod
    def add_stay(state: _State, label: str, stay: int) -> Tuple[Dict[str, Any], ...]:
        """The stays of a chain that leaves ``label`` now: every stop with a minimum stay is recorded."""
        if stay <= 0 or state.time is None:
            return state.stays
        return state.stays + ({"place": label, "mins": int(stay)},)

    @staticmethod
    def lookup_days(state: _State, date: str, zone: str) -> List[str]:
        """Flight dates a chain can take from where it stands (airport zone ``zone``): the start date, or (after
        arriving) the local day it stands on and the next one. Feasibility is checked on the times, so a flight
        on the next day is taken only when it leaves late enough."""
        if state.time is None:
            return [date]
        day = _to_local(state.time, zone).strftime(DATE_FMT)
        return [day, _next_day(day)]

    def ground_segments(self, src: _Place, dst: _Place, date_str: str, earliest_hm: Optional[str]) -> List[Any]:
        key = (src.ground_name, dst.ground_name, date_str, earliest_hm)
        if key in self.ground_cache:
            self.count("ground_query_cache_hits")
            return self.ground_cache[key]
        adopted = self._link_cache.pop(key, None)
        if adopted is not None:
            # A deferral lookup already asked the provider for this key (see ground_link; never without
            # _Run.defer): its answer moves into ground_cache now that the chain search asks for it too.
            self.ground_cache[key], dropped = adopted
            self.real_filtered += dropped
            return self.ground_cache[key]
        if self.ground is None:
            return []
        self.count("ground_queries")
        kwargs: Dict[str, Any] = {}
        if self.real_data_only and _supports_kwarg(self.ground.find_ground, "allow_estimate"):
            kwargs["allow_estimate"] = False  # the distance-estimate fallback is not run at all
        if self.maps_budget is not None and _supports_kwarg(self.ground.find_ground, "maps_budget"):
            kwargs["maps_budget"] = self.maps_budget  # one Google Maps page-load budget for the whole search
        try:
            with self.phase("ground_fetch"):
                segments: List[Any] = []
                live = getattr(self.ground, "find_ground_live", None)
                if callable(live):
                    # The priced live sources only: their whole-day answer is shared by every earliest time of this
                    # pair and day, so a repeated variant costs no source call. Only when they give nothing is
                    # find_ground asked (Maps, table, estimate), which reuses the same shared answer.
                    segments = list(live(
                        from_place=src.ground_name, to_place=dst.ground_name, date_str=date_str,
                        earliest_dep_time=earliest_hm, from_coord=src.center, to_coord=dst.center,
                        max_results=GROUND_MAX_RESULTS) or [])
                if not segments:
                    segments = self.ground.find_ground(
                        from_place=src.ground_name, to_place=dst.ground_name, date_str=date_str,
                        earliest_dep_time=earliest_hm, from_coord=src.center, to_coord=dst.center,
                        max_results=GROUND_MAX_RESULTS, max_road_km=VIA_ROAD_LIMIT_KM, **kwargs) or []
        except Exception as exc:
            logger.warning("find_ground %s -> %s failed: %s", src.ground_name, dst.ground_name, exc)
            self.warnings.append(f"Kara yolu araması başarısız: {src.ground_name} ➔ {dst.ground_name}")
            segments = []
        kept = list(segments)
        if self.real_data_only:
            # Providers that cannot skip their estimate still get it dropped here (same result)
            real = [seg for seg in kept if _real_segment(seg)]
            self.real_filtered += len(kept) - len(real)
            kept = real
        self.ground_cache[key] = kept
        return self.ground_cache[key]

    def cost_options(self) -> Dict[str, Any]:
        """Extra keyword arguments for costs.cost_breakdown: only when real_data_only (older cost objects keep
        their exact signature)."""
        return {"real_data_only": True} if self.real_data_only else {}

    def get_hotel_price(self, place: str, date_str: str) -> Optional[float]:
        provider = getattr(self.engine, "hotel_provider", None)
        if provider is None:
            return None
        city = place
        if hasattr(self.db, "get"):
            airport = self.db.get(place)
            if airport is None and hasattr(self.db, "resolve"):
                resolved = self.db.resolve(place)
                airport = resolved[0] if resolved else None
            if airport is not None and getattr(airport, "city", None):
                city = airport.city
        key = (city.casefold(), date_str)
        if key in self.hotel_cache:
            return self.hotel_cache[key]
        try:
            info = provider.cheapest_night(city, date_str, budget=self.hotels_budget)
            price = float(info["price_try"]) if info and "price_try" in info else None
        except Exception as exc:
            logger.warning("hotel provider lookup failed for %s on %s: %s", city, date_str, exc)
            price = None
        self.hotel_cache[key] = price
        return price

    def _rank_pools(self) -> Dict[Optional[int], float]:
        """Median known ground price per travel-time band (key: band index) and over all bands (key None),
        from the ground segments queried so far. Ranking only. Memoised on the size of ground_cache."""
        size = len(self.ground_cache)
        if self.rank_memo.get("size") == size:
            return self.rank_memo["pools"]
        by_band: Dict[int, List[float]] = {}
        everything: List[float] = []
        for segments in self.ground_cache.values():
            for seg in segments:
                price = _segment_price(seg)
                if price is None:
                    continue
                everything.append(price)
                try:
                    band = int(seg.duration_mins) // RANK_BAND_MINS
                except (TypeError, ValueError):
                    continue
                by_band.setdefault(band, []).append(price)
        pools: Dict[Optional[int], float] = {band: float(statistics.median(vals)) for band, vals in by_band.items()}
        pools[None] = float(statistics.median(everything)) if everything else UNKNOWN_RANK_TRY
        self.rank_memo = {"size": size, "pools": pools}
        return pools

    def rank_penalty(self, leg: "_Leg") -> float:
        """Ranking-only value of a leg with an unknown price. It is never shown and never summed into a total.

        price_from_try when the source gives one; else the median known ground price of the leg's travel-time
        band (see _rank_pools); else UNKNOWN_RANK_TRY. Transfers add 0: no real transfer price exists to
        compare with. A known price adds 0.
        """
        if leg.price is not None or leg.kind == "transfer":
            return 0.0
        if leg.price_from is not None:
            return float(leg.price_from)
        minutes = int((leg.arr - leg.dep).total_seconds() // 60)
        pools = self._rank_pools()
        return pools.get(minutes // RANK_BAND_MINS, pools[None])

    def transfer_price(self, info: Dict[str, Any]) -> Optional[float]:
        """A transfer leg's price: None (unknown) under real_data_only when the price is an estimate."""
        if self.real_data_only and _transfer_price_is_estimated(info):
            return None
        return float(info.get("price_try") or 0.0)

    # ------------------------------------------------------------ chain search (DFS)

    def can_move(self, state: _State) -> bool:
        return state.mains < self.max_mains

    def arrivals(self, flight: _Flight, wp: int) -> List[Tuple[Tuple[Any, ...], Optional[int], int, bool, Tuple[str, ...]]]:
        """(node, transfer_to_place_index or None, new_wp, done, covers) for a flight landing."""
        out = []
        if not self.via:
            # A separate-ticket connection at this airport: a hub, or a destination-side candidate city with no
            # stay (direct_connection skips its airport -> city -> airport round trip, so without this node the
            # chain could not fly on from the airport it landed at; next_day_queue searches those flights).
            reflight = flight.to in self.hubs
            for idx in self.target_by_code.get(flight.to, []):
                place = self.places[idx]
                done = idx == 1
                if place.transfer_city:
                    out.append((("p", idx), idx, 0, done, ()))
                    if not done and self.stay_at_place(idx) == 0:
                        reflight = True
                else:
                    out.append((("a", flight.to), None, 0, done, ()))
            if reflight:
                out.append((("a", flight.to), None, 0, False, ()))
            return out
        covers: List[str] = []
        for j in range(wp + 1, self.via_count):
            if j > wp + 1:
                middle = self.places[j - 1]
                hit = next((code for code in flight.layovers if code in middle.codes), None)
                if hit is None:
                    break
                covers.append(hit)
            place = self.places[j]
            if flight.to in place.codes:
                done = j == self.last
                if place.transfer_city:
                    out.append((("p", j), j, j, done, tuple(covers)))
                    # Passing through the airport with no stay: the chain may go on from this airport directly
                    # (airport -> airport, separate-ticket gap) instead of going out to the city and back.
                    if not done and self.stay_at_place(j) == 0:
                        out.append((("a", flight.to), None, j, False, tuple(covers)))
                else:
                    out.append((("a", flight.to), None, j, done, tuple(covers)))
        if wp + 1 < self.via_count:
            next_j = wp + 1
            for s in self.target_by_code.get(flight.to, []):
                if s in self.side_of and self.side_role.get(s) == "in" and self.side_of[s] == next_j:
                    out.append((("p", s), s, next_j - 1, False, ()))
        return out

    def take_flight(self, state: _State, legs_before: Tuple[_Leg, ...], flight: _Flight,
                    stays: Tuple[Dict[str, Any], ...], out: List[_State]) -> None:
        arrivals = self.arrivals(flight, state.wp)
        if not arrivals:
            self.reject("not_target", flight)
            return
        if self.revisits_after_reflight(legs_before, flight):
            self.count("reject_reflight_revisit")
            return
        for node, transfer_to, new_wp, done, covers in arrivals:
            flight_leg = _Leg("flight", flight.operator, flight.frm, flight.to, flight.dep, flight.arr,
                              flight.price, False, flight.url, True, covers,
                              self.airport_label(flight.frm), self.airport_label(flight.to),
                              source="google_flights", price_is_estimated=False, stops=flight.stops,
                              dep_tz=flight.dep_tz, arr_tz=flight.arr_tz,
                              observed_at=flight.observed_at,
                              layovers=flight.layovers, is_direct=flight.is_direct)
            if transfer_to is None:
                arrived = flight.arr
                legs = legs_before + (flight_leg,)
                if new_wp in self.via_on_date:
                    local_arr = _to_local(arrived, flight.arr_tz)
                    if local_arr.date() > self.via_on_date[new_wp]:
                        continue
            else:
                transfer = self.transfer(flight.to, flight.arr)
                minutes = int(transfer["duration_mins"])
                price = self.transfer_price(transfer)
                tr_leg = _Leg("transfer", _transfer_label(transfer),
                              flight.to, self.places[transfer_to].ground_name,
                              flight.arr, flight.arr + timedelta(minutes=minutes),
                              price, bool(transfer.get("is_estimated", True)), "", False,
                              origin_station_name=self.airport_label(flight.to),
                              dest_station_name=self.places[transfer_to].label,
                              source="estimate",
                              price_is_estimated=price is not None and _transfer_price_is_estimated(transfer),
                              dep_tz=flight.arr_tz, arr_tz=self.places[transfer_to].tz)
                arrived = flight.arr + timedelta(minutes=minutes)
                legs = legs_before + (flight_leg, tr_leg)
                if new_wp in self.via_on_date:
                    local_arr = _to_local(arrived, self.places[transfer_to].tz)
                    if local_arr.date() > self.via_on_date[new_wp]:
                        continue
            if self.arrival_limit_utc is not None and arrived > self.arrival_limit_utc:
                self.reject("arrive_by", flight)
                continue
            out.append(_State(node, arrived, legs, state.mains + 1, new_wp, done, stays))

    def revisits_after_reflight(self, legs_before: Tuple[_Leg, ...], flight: _Flight) -> bool:
        """Automatic mode: True when ``flight`` would land at an airport the chain already flew from or to, and
        the chain flies on from a destination-side candidate's airport (the airport node arrivals adds for a
        candidate with no stay: flight -> flight at an airport that is not a hub). Such a chain could loop
        (BTS -> KTW -> BTS). Only those chains are cut: hub, ground and fixed-mode chains are as before."""
        if self.via or not legs_before:
            return False
        flights = [leg for leg in legs_before if leg.kind == "flight"]
        if not flights:
            return False
        visited = {code for leg in flights for code in (leg.frm, leg.to)}
        if flight.to not in visited:
            return False
        chain = list(legs_before) + [None]
        for prev, nxt in zip(chain, chain[1:]):
            nxt_frm = flight.frm if nxt is None else (nxt.frm if nxt.kind == "flight" else None)
            if prev.kind == "flight" and nxt_frm == prev.to and prev.to not in self.hubs:
                return True
        return False

    def direct_connection(self, state: _State, idx: int, code: str) -> bool:
        """True when a chain that just landed at airport ``code`` and is now in the city of waypoint ``idx``
        (reached by the airport -> city transfer) would fly out of ``code`` again. Without a stay at an
        intermediate waypoint, arrive_airport -> depart_airport is connected directly (see arrivals), so
        the city round trip is skipped."""
        if idx == 0 or idx == self.last or not state.legs:
            return False
        last = state.legs[-1]
        if last.kind != "transfer" or last.frm != code:
            return False
        return self.stay_at_place(idx) <= 0

    def expand_place(self, state: _State, date: str, out: List[_State]) -> None:
        idx = state.node[1]
        place = self.places[idx]
        effective_wp = self.side_of[idx] if (self.via and idx in self.side_of) else idx
        stay = 0 if (self.via and idx in self.side_of) else self.stay_at_place(effective_wp)
        if self.can_move(state):
            for airport in place.airports:
                tz = self.airport_tz(airport.iata)
                days = self.lookup_days(state, date, tz)
                valid_days = set(days)
                if state.time is None:
                    key = (airport.iata, tuple(sorted(self.dates)))
                    if key not in self._date_checked:
                        self._date_checked.add(key)
                        for (f_day, f_code), flights in self.flight_index.items():
                            if f_code == airport.iata and f_day not in self.dates:
                                for f in flights:
                                    self.reject("date", f)
                else:
                    key = (airport.iata, tuple(sorted(valid_days)))
                    if key not in self._date_checked:
                        self._date_checked.add(key)
                        for (f_day, f_code), flights in self.flight_index.items():
                            if f_code == airport.iata and f_day not in valid_days:
                                for f in flights:
                                    self.reject("date", f)
                for day in days:
                    for flight in self.flight_index.get((day, airport.iata), []):
                        if effective_wp in self.via_on_date:
                            if _to_local(flight.dep, flight.dep_tz).date() < self.via_on_date[effective_wp]:
                                continue
                        if place.transfer_city:
                            if state.time is None:
                                # Start from the daytime estimate, then price the transfer at that start time
                                base_minutes = int(self.transfer(airport.iata)["duration_mins"])
                                start = flight.dep - timedelta(minutes=base_minutes + AIRPORT_BUFFER_MINS)
                                if self.depart_after_utc is not None and start < self.depart_after_utc:
                                    self.reject("depart_after", flight)
                                    continue
                                stays = state.stays
                            else:
                                if self.direct_connection(state, idx, airport.iata):
                                    continue
                                start = state.time + timedelta(minutes=stay)
                                stays = self.add_stay(state, self.places[effective_wp].label, stay)
                            transfer = self.transfer(airport.iata, start)
                            minutes = int(transfer["duration_mins"])
                            if state.time is not None and flight.dep < start + timedelta(minutes=minutes + AIRPORT_BUFFER_MINS):
                                self.reject("buffer", flight)
                                continue
                            price = self.transfer_price(transfer)
                            tr_leg = _Leg("transfer", _transfer_label(transfer),
                                          place.ground_name, airport.iata, start,
                                          start + timedelta(minutes=minutes),
                                          price, bool(transfer.get("is_estimated", True)), "", False,
                                          origin_station_name=place.label,
                                          dest_station_name=self.airport_label(airport.iata),
                                          source="estimate",
                                          price_is_estimated=price is not None
                                          and _transfer_price_is_estimated(transfer),
                                          dep_tz=place.tz, arr_tz=self.airport_tz(airport.iata))
                            self.take_flight(state, state.legs + (tr_leg,), flight, stays, out)
                        else:
                            stays = state.stays
                            if state.time is not None:
                                earliest = state.time + timedelta(minutes=max(SEPARATE_TICKET_GAP_MINS, stay))
                                if flight.dep < earliest:
                                    self.reject("buffer", flight)
                                    continue
                                stays = self.add_stay(state, self.places[effective_wp].label, stay)
                            else:
                                if self.depart_after_utc is not None and flight.dep < self.depart_after_utc:
                                    self.reject("depart_after", flight)
                                    continue
                            self.take_flight(state, state.legs, flight, stays, out)
        if self.ground is not None and self.can_move(state):
            for dest_idx, _km in self.edges.get(idx, []):
                self.take_ground(state, idx, dest_idx, date, out)

    def _append_ground_states(
        self,
        state: _State,
        raw_segs: List[Any],
        src: _Place,
        dst: _Place,
        query_date: str,
        not_before: Optional[datetime],
        dest_idx: int,
        dep_wp_idx: int,
        stay_label: str,
        stay_mins: int,
        prefix_legs: Tuple[_Leg, ...],
        seen: set,
        out: List[_State],
    ) -> int:
        if not raw_segs:
            return 0
        base = datetime(int(query_date[:4]), int(query_date[5:7]), int(query_date[8:10]))
        # Parse each departure clock once; the sorted unique minutes let the
        # next service be found by binary search instead of a full rescan.
        parsed = [(seg, _hhmm(seg.departure_time)) for seg in raw_segs]
        times: List[int] = sorted(set(
            hh[0] * 60 + hh[1] for _seg, hh in parsed if hh is not None
        ))
        n_times = len(times)
        added = 0
        for seg, hhmm in parsed:
            if hhmm is None:
                continue
            dep = _place_at_or_after(base, hhmm, src.tz, not_before)
            if (dep, seg.operator, seg.price_try) in seen:
                continue
            seen.add((dep, seg.operator, seg.price_try))
            if not_before is None and self.depart_after_utc is not None and dep < self.depart_after_utc:
                continue
            arr = _ground_arrival(seg, dep, src.tz, dst.tz)
            if arr is None:
                continue
            if dep_wp_idx in self.via_on_date:
                if _to_local(dep, src.tz).date() < self.via_on_date[dep_wp_idx]:
                    continue
            if dest_idx in self.via_on_date:
                if _to_local(arr, dst.tz).date() > self.via_on_date[dest_idx]:
                    continue
            if self.arrival_limit_utc is not None and arr > self.arrival_limit_utc:
                continue

            cur_m = hhmm[0] * 60 + hhmm[1]
            pos = bisect_right(times, cur_m)
            if pos < n_times:
                next_m = times[pos]
                diff_mins = next_m - cur_m
                next_dep = dep + timedelta(minutes=diff_mins)
                is_last_service = False
            else:
                next_dep = None
                is_last_service = bool(len(raw_segs) < GROUND_MAX_RESULTS)

            price = _segment_price(seg)
            leg = _Leg(
                str(seg.mode or "train"),
                str(seg.operator or ""),
                str(seg.origin_station),
                str(seg.dest_station),
                dep,
                arr,
                price,
                bool(seg.is_estimated or seg.price_is_estimated),
                get_operator_booking_url(str(seg.operator or "")),
                True,
                (),
                _station_name(getattr(seg, "origin_station_name", None)),
                _station_name(getattr(seg, "dest_station_name", None)),
                source=seg.source or None,
                price_is_estimated=bool(seg.price_is_estimated) and price is not None,
                dep_tz=src.tz,
                arr_tz=dst.tz,
                price_from=_segment_price_from(seg),
                is_last_service=is_last_service,
                next_dep=next_dep,
                vehicle_types=tuple(getattr(seg, "vehicle_types", None) or ()),
                price_original=original_price(getattr(seg, "price_try", None), getattr(seg, "price_eur", None)),
            )
            stays = self.add_stay(state, stay_label, stay_mins)
            if self.via:
                if dest_idx in self.side_of and self.side_role.get(dest_idx) == "out":
                    new_wp = self.side_of[dest_idx]
                else:
                    new_wp = dest_idx
            else:
                new_wp = 0
            out.append(_State(
                ("p", dest_idx),
                arr,
                state.legs + prefix_legs + (leg,),
                state.mains + 1,
                new_wp,
                dest_idx == self.last,
                stays,
            ))
            added += 1
        return added
    def take_ground(self, state: _State, idx: int, dest_idx: int, date: str, out: List[_State],
                    fetch: Any = None) -> None:
        """``fetch`` (deferred queue only, see candidates.origin_link) replaces ground_segments, so a deferral
        is decided by this very code: the same queries, the same departures and arrivals."""
        fetch = fetch or self.ground_segments
        src, dst = self.places[idx], self.places[dest_idx]
        stay = self.stay_at_place(idx)
        # Clock times and dates of the query are local to the departure place
        if state.time is None:
            if self.depart_after is not None:
                day = datetime.strptime(date, DATE_FMT).date()
                if self.depart_after.date() > day:
                    return
                earliest_hm = _hm_text(self.depart_after) if self.depart_after.date() == day else None
            else:
                earliest_hm = None
            not_before = None
            local_before = None
            date_str = date
        else:
            not_before = state.time + timedelta(minutes=max(CITY_STOP_MINS, stay))
            local_before = _to_local(not_before, src.tz)
            earliest_hm = _hm_text(local_before)
            date_str = local_before.strftime(DATE_FMT)
        # Queries: the start day from the earliest time, plus (after a wait) the next day from midnight,
        # so that an overnight wait can take the next morning's service.
        queries: List[Tuple[str, Optional[str]]] = [(date_str, earliest_hm)]
        is_side_transfer = (idx in self.side_of or dest_idx in self.side_of) if self.via else False
        if local_before is not None and not is_side_transfer:
            next_day = (local_before.date() + timedelta(days=1)).strftime(DATE_FMT)
            queries.append((next_day, None))
        elif earliest_hm is None or earliest_hm < OVERNIGHT_FROM_HM:
            # Evening departures (overnight legs that arrive next morning) even when the day has many earlier ones
            queries.append((date_str, OVERNIGHT_FROM_HM))
        seen = set()
        for query_date, query_hm in queries:
            raw_segs = fetch(src, dst, query_date, query_hm)
            self._append_ground_states(
                state, raw_segs, src, dst, query_date, not_before,
                dest_idx=dest_idx, dep_wp_idx=idx, stay_label=src.label, stay_mins=stay,
                prefix_legs=(), seen=seen, out=out,
            )

    def expand_airport(self, state: _State, date: str, out: List[_State]) -> None:
        code = state.node[1]
        if not self.can_move(state):
            return
        stay = self.stay_at_code(code)
        earliest = state.time + timedelta(minutes=max(SEPARATE_TICKET_GAP_MINS, stay))
        # A separate ticket may continue the next day; such flights exist only where next_day_queue or the
        # rolled searches of fixed mode found them (lookup_days: the day the chain stands on, and the next).
        tz = self.airport_tz(code)
        days = self.lookup_days(state, date, tz)
        valid_days = set(days)
        key = (code, tuple(sorted(valid_days)))
        if key not in self._date_checked:
            self._date_checked.add(key)
            for (f_day, f_code), flights in self.flight_index.items():
                if f_code == code and f_day not in valid_days:
                    for f in flights:
                        self.reject("date", f)
        for day in days:
            for flight in self.flight_index.get((day, code), []):
                if flight.dep < earliest:
                    self.reject("buffer", flight)
                    continue
                if state.wp in self.via_on_date:
                    if _to_local(flight.dep, flight.dep_tz).date() < self.via_on_date[state.wp]:
                        continue
                stays = self.add_stay(state, code, stay)
                self.take_flight(state, state.legs, flight, stays, out)
        if self.via and self.ground is not None and self.can_move(state):
            if 0 < state.wp < self.last and self.places[state.wp].kind == "country":
                next_idx = state.wp + 1
                next_place = self.places[next_idx]
                if next_place.transfer_city:
                    self.take_country_ground(state, code, next_idx, date, out)

    def take_country_ground(self, state: _State, code: str, dest_idx: int, date: str, out: List[_State]) -> None:
        dst = self.places[dest_idx]
        ap = None
        if callable(getattr(self.db, "get", None)):
            ap = self.db.get(code)
        if ap is None and callable(getattr(self.db, "resolve", None)):
            resolved = self.db.resolve(code)
            ap = resolved[0] if resolved else None
        if ap is None or not getattr(ap, "city", None):
            return

        city_name = ap.city
        center = self.db.city_center(city_name) if callable(getattr(self.db, "city_center", None)) else None
        if center is None and hasattr(ap, "lat") and hasattr(ap, "lon"):
            center = (ap.lat, ap.lon)
        tz = self.db.timezone(city_name) if callable(getattr(self.db, "timezone", None)) else None
        if not tz:
            tz = self.airport_tz(code)

        src = _Place(
            label=city_name,
            kind="city",
            airports=(ap,),
            search_name=city_name,
            ground_name=city_name,
            center=center,
            tz=tz,
        )

        km_key = (code, dest_idx)
        if km_key in self._country_ground_km:
            km = self._country_ground_km[km_key]
        else:
            km = self.ground_km(src, dst)
            self._country_ground_km[km_key] = km

        if km is None or km > VIA_ROAD_LIMIT_KM:
            return

        transfer = self.transfer(code, state.time)
        tr_mins = int(transfer.get("duration_mins", 60))
        tr_price = self.transfer_price(transfer)
        tr_dep = state.time
        tr_arr = tr_dep + timedelta(minutes=tr_mins)
        tr_leg = _Leg(
            "transfer",
            _transfer_label(transfer),
            code,
            src.ground_name,
            tr_dep,
            tr_arr,
            tr_price,
            bool(transfer.get("is_estimated", True)),
            "",
            False,
            origin_station_name=self.airport_label(code),
            dest_station_name=src.label,
            source="estimate",
            price_is_estimated=tr_price is not None and _transfer_price_is_estimated(transfer),
            dep_tz=self.airport_tz(code),
            arr_tz=src.tz,
        )

        stay = max(self.stay_at_code(code), self.stay_at_place(state.wp))
        not_before = tr_arr + timedelta(minutes=max(CITY_STOP_MINS, stay))
        local_before = _to_local(not_before, src.tz)
        earliest_hm = _hm_text(local_before)
        date_str = local_before.strftime(DATE_FMT)

        seen = set()
        raw_segs = self.ground_segments(src, dst, date_str, earliest_hm)
        added = self._append_ground_states(
            state, raw_segs, src, dst, date_str, not_before,
            dest_idx=dest_idx, dep_wp_idx=state.wp, stay_label=self.places[state.wp].label, stay_mins=stay,
            prefix_legs=(tr_leg,), seen=seen, out=out,
        )
        if added == 0:
            next_day = (local_before.date() + timedelta(days=1)).strftime(DATE_FMT)
            raw_segs_next = self.ground_segments(src, dst, next_day, None)
            self._append_ground_states(
                state, raw_segs_next, src, dst, next_day, not_before,
                dest_idx=dest_idx, dep_wp_idx=state.wp, stay_label=self.places[state.wp].label, stay_mins=stay,
                prefix_legs=(tr_leg,), seen=seen, out=out,
            )

    def dfs(self, date: str) -> List[_State]:
        # Best first: the key is a lower bound of the final score (hotel, bags, night and risk penalties are
        # added later and are all >= 0), so when a chain limit cuts the search the chains seen are the best ones.
        # The chain limits are read from the package, where tests patch them (see constants._package)
        pkg = _package()
        start = _State(("p", 0), None, (), 0, 0, False, ())
        seq = 0
        queue: List[Tuple[float, int, float, _State]] = [(0.0, seq, 0.0, start)]
        complete: List[_State] = []
        late: List[_State] = []
        steps = 0
        while queue:
            _key, _, parent_cost, state = heapq.heappop(queue)
            steps += 1
            if steps > pkg.MAX_DFS_STATES:
                logger.warning("Route search state limit reached on %s", date)
                self.truncated = True
                break
            if state.done:
                arr = state.legs[-1].arr if state.legs else state.time
                if self.arrive_by_utc is not None and arr is not None and arr > self.arrive_by_utc:
                    if len(late) < pkg.NEAR_MISS_CHAIN_CAP:
                        late.append(state)
                else:
                    complete.append(state)
                    if len(complete) >= pkg.MAX_COMPLETE_CHAINS:
                        self.truncated = True
                        break
                continue
            children: List[_State] = []
            if state.node[0] == "p":
                self.expand_place(state, date, children)
            else:
                self.expand_airport(state, date, children)
            for child in children:
                new_legs = child.legs[len(state.legs):]
                added = sum(leg.price if leg.price is not None else self.rank_penalty(leg) for leg in new_legs)
                child_cost = parent_cost + added
                if child.legs:
                    end = child.time if child.time is not None else child.legs[-1].arr
                    key = child_cost + ((end - child.legs[0].dep).total_seconds() / 3600.0) * self.time_value
                else:
                    key = child_cost
                seq += 1
                heapq.heappush(queue, (key, seq, child_cost, child))
        self.count("dfs_steps", steps)
        self.count("complete_chains", len(complete))
        return complete + late
