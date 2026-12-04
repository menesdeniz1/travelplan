"""Search setup of a run (_Run): place resolution, side / far candidate airports, hubs, fixed waypoints."""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Sequence, Tuple

from travel_engine.airports import Airport, haversine_km

from .constants import (
    DATE_FMT,
    DEST_SIDE_KEEP,
    EXTRA_SIDE_KEEP,
    FALLBACK_ISLAND_AIRPORTS,
    FAR_ESTIMATE_MIN_BUDGET,
    FAR_PROBE_LIMIT,
    FAR_ROAD_KM,
    FAR_SIDE_KEEP,
    HUB_KEEP,
    KNOWN_GROUND_SOURCES,
    LCC_HUBS,
    LCC_SIDE_KM,
    MAX_HUB_DETOUR,
    NEAR_MISS_HOURS,
    ORIGIN_SIDE_KEEP,
    OWN_SIDE_KEEP,
    ROAD_LIMIT_KM,
    SIDE_NEAR_FACTOR,
    VIA_ROAD_LIMIT_KM,
    VIA_SIDE_KEEP,
    logger,
)
from .timeutil import _station_name, _wall_to_utc
from .helpers import _far_tier, _side_value, _sorted_airports
from .models import _Place


class _CandidatesMixin:
    """Setup part of _Run (see travel_engine.route_engine.run). Holds no state of its own."""

    # ------------------------------------------------------------ setup

    @property
    def last(self) -> int:
        """Index of the destination place. Auto mode: place 1; fixed mode: the last waypoint."""
        if self.via and self.via_count > 0:
            return self.via_count - 1
        return len(self.places) - 1 if self.via else 1

    def airport_tz(self, code: str) -> str:
        """IANA zone of an airport code (cached; "UTC" for a code the database does not know)."""
        zone = self.tz_cache.get(code)
        if zone is None:
            zone = self.db.timezone(code)
            self.tz_cache[code] = zone
        return zone

    def bind_times(self) -> None:
        """arrive_by is a local time at the destination place and depart_after a local time at the origin:
        both become UTC instants here, once the places (and their zones) are known."""
        if self.arrive_by is not None:
            self.arrive_by_utc = _wall_to_utc(self.arrive_by, self.places[self.last].tz)
            self.arrival_limit_utc = self.arrive_by_utc + timedelta(hours=NEAR_MISS_HOURS)
        if self.depart_after is not None:
            self.depart_after_utc = _wall_to_utc(self.depart_after, self.places[0].tz)

    def resolve(self, text: str) -> Tuple[str, List[Airport]]:
        resolver = getattr(self.db, "_resolve_kind", None)
        if callable(resolver):
            kind, airports = resolver(text)
        else:
            airports = list(self.db.resolve(text))
            kind = "city" if airports else "none"
        if kind == "none" or not airports:
            return "none", []
        return kind, _sorted_airports(airports)

    def make_place(self, text: str, kind: str, airports: Sequence[Airport]) -> _Place:
        if kind == "airport":
            ap = airports[0]
            return _Place(ap.iata, "airport", (ap,), ap.iata, ap.city, (ap.lat, ap.lon),
                          self.airport_tz(ap.iata))
        center = self.db.city_center(text) if kind == "city" else None
        return _Place(text.strip(), kind, tuple(airports), text.strip(), text.strip(), center,
                      self.db.timezone(text))

    def airport_place(self, ap: Airport) -> _Place:
        return _Place(ap.iata, "city", (ap,), ap.iata, ap.city, (ap.lat, ap.lon), self.airport_tz(ap.iata))

    def airport_label(self, iata: str) -> Optional[str]:
        """"ATH - Athens ..." for a flight leg's airport; the bare IATA code if the name is unknown."""
        airport = self.db.get(iata) if callable(getattr(self.db, "get", None)) else None
        name = _station_name(getattr(airport, "name", None))
        if not name:
            return None
        return f"{iata} - {name}"

    def ground_km(self, a: _Place, b: _Place) -> Optional[float]:
        if self.ground is None:
            return None
        try:
            km = self.ground.ground_distance_km(
                from_place=a.ground_name, to_place=b.ground_name,
                from_coord=a.center, to_coord=b.center)
        except Exception as exc:  # a broken distance lookup must not abort the search
            logger.warning("ground_distance_km %s -> %s failed: %s", a.ground_name, b.ground_name, exc)
            return None
        return None if km is None else float(km)

    def is_island_code(self, code: str) -> bool:
        checker = getattr(self.db, "is_island", None)
        if callable(checker):
            try:
                return bool(checker(code))
            except Exception as exc:  # a broken lookup falls back to the static list
                logger.warning("is_island(%s) failed: %s", code, exc)
        return code in FALLBACK_ISLAND_AIRPORTS

    def reachable_from_own(self, cand: Airport, own: Sequence[Airport]) -> bool:
        checker = getattr(self.db, "ground_reachable", None)
        if callable(checker):
            try:
                return any(bool(checker(o.iata, cand.iata)) for o in own)
            except Exception as exc:
                logger.warning("ground_reachable(%s, %s) failed: %s", cand.iata, own[0].iata if own else "", exc)
        # Fallback without ground_reachable: an island is a candidate only for an island place.
        if self.is_island_code(cand.iata):
            return any(self.is_island_code(o.iata) for o in own)
        return True

    def history_codes(self, text: str, codes: Sequence[str], role: str = "origin") -> set:
        log = self.engine.search_log
        if log is None or not codes:
            return set()
        fn = getattr(log, "codes_with_history", None)
        if callable(fn):
            try:
                return set(fn(list(codes), role=role))
            except Exception as exc:
                logger.warning("search log lookup failed: %s", exc)
                return set()
        try:
            rows = log.cheapest_destinations(text, list(codes), days=90)
        except Exception as exc:
            logger.warning("search log lookup failed: %s", exc)
            return set()
        return {code for code, avg in rows if not math.isinf(avg)}

    def history_price(self, origin_code: str, dest_code: str) -> float:
        key = (origin_code, dest_code)
        if key not in self.price_cache:
            price = math.inf
            log = self.engine.search_log
            if log is not None:
                try:
                    rows = log.cheapest_destinations(origin_code, [dest_code], days=90)
                    if rows:
                        price = float(rows[0][1])
                except Exception as exc:
                    logger.warning("search log price lookup failed: %s", exc)
            self.price_cache[key] = price
        return self.price_cache[key]

    def history_order(self, pairs: List[Tuple[Airport, Airport]]) -> List[Tuple[Airport, Airport]]:
        """Pairs with a known cheapest historical price first (cheapest first); the rest keep their order."""
        priced: List[Tuple[float, int, Airport, Airport]] = []
        rest: List[Tuple[Airport, Airport]] = []
        for idx, (a, b) in enumerate(pairs):
            price = self.history_price(a.iata, b.iata)
            if math.isinf(price):
                rest.append((a, b))
            else:
                priced.append((price, idx, a, b))
        priced.sort(key=lambda item: (item[0], item[1]))
        return [(a, b) for _, _, a, b in priced] + rest

    @staticmethod
    def own_order_key(ap: Airport, other_center: Optional[Tuple[float, float]]) -> Tuple[float, float, str]:
        value = _side_value(ap, 0.0, True, True, False)
        dist = haversine_km(other_center[0], other_center[1], ap.lat, ap.lon) if other_center else 0.0
        return (-value, dist, ap.iata)

    def ordered_place(self, place: _Place, other_center: Optional[Tuple[float, float]]) -> _Place:
        """Country places: own airports ordered by score (size, LCC status, distance to the other end)."""
        if place.kind != "country" or not place.airports:
            return place
        ordered = sorted(place.airports, key=lambda ap: self.own_order_key(ap, other_center))
        return replace(place, airports=tuple(ordered))

    def rank_sides(self, place: _Place, text: str, radius: float, keep: int, extra_keep: int,
                   other_center: Optional[Tuple[float, float]],
                   role: str = "origin") -> Tuple[List[Tuple[Airport, float, bool]],
                                                  List[Tuple[Airport, float, bool]]]:
        """(side candidates, extra candidates). Extras are near non-LCC airports without SearchLog history:
        they fail the flight volume gate, so they are searched only with budget left over."""
        own = list(place.airports)
        items: List[Tuple[Airport, float, bool]] = [(ap, 0.0, True) for ap in own]
        near: Dict[str, bool] = {}
        if self.ground is not None and place.center is not None:
            for ap, straight in self.db.nearby_airports(text, radius_km=max(radius, LCC_SIDE_KM), limit=60):
                lcc = ap.iata in LCC_HUBS
                if not lcc and straight > radius:
                    continue
                if not self.reachable_from_own(ap, own):
                    continue
                km = self.ground_km(place, self.airport_place(ap))
                if km is None:
                    continue
                is_near = km <= radius * SIDE_NEAR_FACTOR
                if not is_near and not (lcc and km <= LCC_SIDE_KM):
                    continue
                items.append((ap, km, False))
                near[ap.iata] = is_near
        history = self.history_codes(text, [ap.iata for ap, _, flag in items if not flag], role=role)

        def key(item: Tuple[Airport, float, bool]) -> Tuple[float, float, str]:
            ap, km, flag = item
            value = _side_value(ap, km, flag, near.get(ap.iata, flag), ap.iata in history)
            dist = haversine_km(other_center[0], other_center[1], ap.lat, ap.lon) if other_center else 0.0
            return (-value, dist, ap.iata)

        def pick(candidates: List[Tuple[Airport, float, bool]], limit: int) -> List[Tuple[Airport, float, bool]]:
            out: List[Tuple[Airport, float, bool]] = []
            kept_own = kept_other = 0
            for item in sorted(candidates, key=key):
                if item[2]:
                    if kept_own >= OWN_SIDE_KEEP:
                        continue
                    kept_own += 1
                else:
                    if kept_other >= limit:
                        continue
                    kept_other += 1
                out.append(item)
            return out

        # Flight volume gate for non-own airports: LCC base or SearchLog history.
        gated = [item for item in items
                 if item[2] or item[0].iata in LCC_HUBS or item[0].iata in history]
        extra = [item for item in items
                 if not item[2] and item[0].iata not in LCC_HUBS and item[0].iata not in history
                 and near.get(item[0].iata)]
        return pick(gated, keep), pick(extra, extra_keep)

    def rank_side(self, place: _Place, text: str, radius: float, keep: int,
                  other_center: Optional[Tuple[float, float]],
                  role: str = "origin") -> List[Tuple[Airport, float, bool]]:
        return self.rank_sides(place, text, radius, keep, 0, other_center, role=role)[0]

    def far_candidates(self, place: _Place, text: str, listed: set, date: str,
                       inbound: bool, keep: int = FAR_SIDE_KEEP) -> List[Tuple[Airport, float]]:
        """Far candidates of one end (auto mode, low priority; see C4b in the module docstring).

        LCC or large airports within FAR_ROAD_KM by road, not listed already, reachable from the place's own
        airports, and with a known ground connection on ``date`` (live, FlixBus or table). An estimate-only
        connection counts only when the flight budget is at least FAR_ESTIMATE_MIN_BUDGET. Only ground
        lookups are made here, no flight searches. ``inbound``: the ground leg runs from the candidate to
        the place (destination end).
        """
        if self.ground is None or place.center is None:
            return []
        own = list(place.airports)
        own_codes = {ap.iata for ap in own}
        ranked: List[Tuple[Tuple[int, float, str], Airport, float]] = []
        for ap, _straight in self.db.nearby_airports(text, radius_km=FAR_ROAD_KM, limit=80):
            if ap.iata in listed or ap.iata in own_codes:
                continue
            if ap.iata not in LCC_HUBS and ap.size != "large":
                continue
            if not self.reachable_from_own(ap, own):
                continue
            km = self.ground_km(place, self.airport_place(ap))
            if km is None or km > FAR_ROAD_KM:
                continue
            ranked.append(((_far_tier(ap), km, ap.iata), ap, km))
        ranked.sort(key=lambda item: item[0])
        out: List[Tuple[Airport, float]] = []
        for _key, ap, km in ranked[:FAR_PROBE_LIMIT]:
            if len(out) >= keep:
                break
            other = self.airport_place(ap)
            if inbound:
                segments = self.ground_segments(other, place, date, None)
            else:
                segments = self.ground_segments(place, other, date, None)
            sources = {str(getattr(seg, "source", "") or "") for seg in segments}
            if sources & KNOWN_GROUND_SOURCES or (sources and self.budget >= FAR_ESTIMATE_MIN_BUDGET):
                out.append((ap, km))
        return out

    def pick_hubs(self, own_codes: set, side_codes: set) -> List[str]:
        origin, dest = self.places[0].center, self.places[1].center
        if origin is None or dest is None:
            return []
        direct = haversine_km(origin[0], origin[1], dest[0], dest[1])
        if direct < 50.0:
            return []
        ranked: List[Tuple[float, str]] = []
        for code in LCC_HUBS:
            ap = self.db.get(code)
            if ap is None or code in own_codes or code in side_codes:
                continue
            detour = (haversine_km(origin[0], origin[1], ap.lat, ap.lon)
                      + haversine_km(ap.lat, ap.lon, dest[0], dest[1])) / direct
            if detour <= MAX_HUB_DETOUR:
                ranked.append((detour, code))
        ranked.sort()
        return [code for _, code in ranked[:HUB_KEEP]]

    def setup_auto(self) -> bool:
        kind_o, own_o = self.resolve(self.origin)
        kind_d, own_d = self.resolve(self.destination)
        if not own_o:
            self.warnings.append(f"'{self.origin}' için havalimanı bulunamadı")
            return False
        if not own_d:
            self.warnings.append(f"'{self.destination}' için havalimanı bulunamadı")
            return False
        origin = self.make_place(self.origin, kind_o, own_o)
        dest = self.make_place(self.destination, kind_d, own_d)
        origin = self.ordered_place(origin, dest.center)
        dest = self.ordered_place(dest, origin.center)
        self.places = [origin, dest]
        self.via = False
        self.max_mains = self.max_stops + 1
        # Origin side candidate ranking (departure role)
        self.origin_side, self.origin_extra = self.rank_sides(
            origin, self.origin, self.engine.origin_radius_km, ORIGIN_SIDE_KEEP, EXTRA_SIDE_KEEP, dest.center, role="origin")
        # Destination side candidate ranking (destination role)
        self.dest_side, self.dest_extra = self.rank_sides(
            dest, self.destination, self.engine.dest_radius_km, DEST_SIDE_KEEP, EXTRA_SIDE_KEEP, origin.center, role="destination")
        for code in dest.codes:
            self.target_by_code[code] = [1]
        self.edges[0] = []
        self.edges[1] = []
        for ap, km, own in self.origin_side + self.origin_extra:
            if own:
                continue
            idx = len(self.places)
            self.places.append(self.airport_place(ap))
            self.edges.setdefault(0, []).append((idx, km))
            self.edges.setdefault(idx, [])
        for ap, km, own in self.dest_side + self.dest_extra:
            if own:
                continue
            idx = len(self.places)
            self.places.append(self.airport_place(ap))
            self.edges.setdefault(idx, []).append((1, km))
            self.target_by_code.setdefault(ap.iata, []).append(idx)
        listed = {ap.iata for ap, _, _ in self.origin_side + self.origin_extra + self.dest_side + self.dest_extra}
        if self.max_stops >= 1 and self.ground is not None:
            self.origin_far = self.far_candidates(origin, self.origin, listed, self.dates[0], inbound=False)
            listed |= {ap.iata for ap, _ in self.origin_far}
            self.dest_far = self.far_candidates(dest, self.destination, listed, self.dates[0], inbound=True)
        for ap, km in self.origin_far:
            idx = len(self.places)
            self.places.append(self.airport_place(ap))
            self.edges.setdefault(0, []).append((idx, km))
            self.edges.setdefault(idx, [])
        for ap, km in self.dest_far:
            idx = len(self.places)
            self.places.append(self.airport_place(ap))
            self.edges.setdefault(idx, []).append((1, km))
            self.target_by_code.setdefault(ap.iata, []).append(idx)
        if self.ground is not None and origin.center and dest.center:
            km = self.ground_km(origin, dest)
            if km is not None and km <= ROAD_LIMIT_KM:
                self.edges[0].append((1, km))
        else:
            if self.ground is None:
                self.warnings.append("Kara yolu sağlayıcısı yok; yalnızca uçuş seçenekleri hesaplandı")
        own_codes = set(origin.codes) | set(dest.codes)
        side_codes = listed | {ap.iata for ap, _ in self.origin_far + self.dest_far}
        self.hubs = self.pick_hubs(own_codes, side_codes) if self.max_stops >= 1 else []
        return True

    def setup_via(self) -> bool:
        origin_kind, origin_airports = self.resolve(self.origin)
        if not origin_airports:
            self.warnings.append(f"'{self.origin}' için havalimanı bulunamadı")
            return False
        dest_kind, dest_airports = self.resolve(self.destination)
        if not dest_airports:
            self.warnings.append(f"'{self.destination}' için havalimanı bulunamadı")
            return False
        places = [self.make_place(self.origin, origin_kind, origin_airports)]
        for token in self.via_tokens or []:
            kind, airports = self.resolve(token)
            if not airports:
                self.warnings.append(f"'{token}' hiçbir havalimanıyla eşleşmedi (zorunlu geçiş)")
                return False
            places.append(self.make_place(token, kind, airports))
        places.append(self.make_place(self.destination, dest_kind, dest_airports))
        self.places = places
        self.via = True
        self.via_count = len(places)
        self.max_mains = 10 ** 6
        self.via_on_date = {}
        if self.via_on_date_input:
            for raw_place, dt_val in self.via_on_date_input.items():
                try:
                    d_obj = datetime.strptime(str(dt_val).strip(), DATE_FMT).date()
                except ValueError:
                    continue
                p_text = str(raw_place).strip()
                p_case = p_text.casefold()
                matched = None
                for idx in range(1, self.via_count - 1):
                    p = places[idx]
                    p_label = getattr(p, "label", "").casefold()
                    p_text_attr = getattr(p, "text", "").casefold()
                    if p_case == p_label or (p_text_attr and p_case == p_text_attr) or p_text.upper() in p.codes:
                        matched = idx
                        break
                if matched is None:
                    kind, aps = self.resolve(p_text)
                    if aps:
                        overlapping = []
                        for idx in range(1, self.via_count - 1):
                            p = places[idx]
                            if any(ap.iata in p.codes for ap in aps):
                                overlapping.append((len(p.airports), idx))
                        if overlapping:
                            overlapping.sort(key=lambda item: (item[0], item[1]))
                            matched = overlapping[0][1]
                if matched is not None:
                    self.via_on_date[matched] = d_obj
                else:
                    self.warnings.append(f"'{raw_place}' ara durağı bulunamadı (via_on_date)")
        self.edges = {}
        for i in range(self.via_count - 1):
            a, b = places[i], places[i + 1]
            if self.ground is not None and a.transfer_city and b.transfer_city:
                km = self.ground_km(a, b)
                if km is not None and km <= VIA_ROAD_LIMIT_KM:
                    self.edges[i] = [(i + 1, km)]
        for idx in range(self.via_count):
            place = places[idx]
            for code in place.codes:
                self.target_by_code.setdefault(code, []).append(idx)
        if self.max_stops >= 1 and self.ground is not None and self.dates:
            own_codes = {ap.iata for p in places[:self.via_count] for ap in p.airports}
            listed = set(own_codes)
            last_stop = self.via_count - 1
            for i in range(self.via_count):
                p = self.places[i]
                if p.kind == "country":
                    continue
                if i < last_stop:
                    cands = self.far_candidates(p, p.label, listed, self.dates[0], inbound=False, keep=VIA_SIDE_KEEP)
                    for ap, km in cands[:VIA_SIDE_KEEP]:
                        s = len(self.places)
                        self.places.append(self.airport_place(ap))
                        self.side_of[s] = i
                        self.side_role[s] = "out"
                        self.edges.setdefault(i, []).append((s, km))
                        self.edges.setdefault(s, [])
                        listed.add(ap.iata)
                if i > 0:
                    cands = self.far_candidates(p, p.label, listed, self.dates[0], inbound=True, keep=VIA_SIDE_KEEP)
                    for ap, km in cands[:VIA_SIDE_KEEP]:
                        s = len(self.places)
                        self.places.append(self.airport_place(ap))
                        self.side_of[s] = i
                        self.side_role[s] = "in"
                        self.edges.setdefault(s, []).append((i, km))
                        self.target_by_code.setdefault(ap.iata, []).append(s)
                        listed.add(ap.iata)
        return True

    def setup_min_stay(self) -> None:
        for key, minutes in self.min_stay.items():
            kind, airports = self.resolve(str(key))
            if not airports:
                self.warnings.append(f"'{key}' için minimum kalış yeri bulunamadı")
                continue
            for ap in airports:
                self.min_stay_codes[ap.iata] = max(self.min_stay_codes.get(ap.iata, 0), int(minutes))
        self._stay_cache.clear()  # stay_at_place values depend on min_stay_codes
