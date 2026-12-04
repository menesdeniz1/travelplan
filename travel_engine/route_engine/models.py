"""Route engine records (_Place, _Flight, _Leg, _State), flight card parsing, leg serialisation,
the fallback cost module and the budget stop signal."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, Optional, Tuple

from travel_engine.airports import Airport
from travel_engine.money import Money, price_field, try_money
from travel_engine.journey_common import extract_flight_day_offset, extract_flight_times

from .constants import _CODE_RE, _package
from .timeutil import TRANSFER_FALLBACK_LABEL, _fmt_local, _fmt_utc, _hhmm, _wall_to_utc
from .helpers import _flight_card_price, _layover_codes


def _parse_flight(raw: Dict[str, Any], base: datetime, fb_from: Optional[str],
                  fb_to: Optional[str], zone_of: Any = None) -> Optional["_Flight"]:
    """A flight card searched on ``base`` (naive local departure date). The card's times are local: the
    departure clock time is in the origin airport's zone, the arrival clock time in the destination's. The
    "+N" suffix counts days from the departure date; without it the arrival is moved to the next day only
    when it would not be after the departure (in UTC). ``zone_of(code)`` gives an airport's IANA zone."""
    times = extract_flight_times(raw)
    if times is None:
        return None
    dep_hm, arr_hm = _hhmm(times[0]), _hhmm(times[1])
    if dep_hm is None or arr_hm is None:
        return None
    codes = _CODE_RE.findall(str(raw.get("airports") or ""))
    frm = codes[0] if len(codes) >= 2 else fb_from
    to = codes[-1] if len(codes) >= 2 else fb_to
    if not frm or not to or frm == to:
        return None
    dep_zone = zone_of(frm) if zone_of is not None else "UTC"
    arr_zone = zone_of(to) if zone_of is not None else "UTC"
    dep = _wall_to_utc(base.replace(hour=dep_hm[0], minute=dep_hm[1], second=0, microsecond=0), dep_zone)
    day = extract_flight_day_offset(raw)
    arr_wall = base.replace(hour=arr_hm[0], minute=arr_hm[1], second=0, microsecond=0) + timedelta(days=day)
    arr = _wall_to_utc(arr_wall, arr_zone)
    while arr <= dep:
        arr_wall += timedelta(days=1)
        arr = _wall_to_utc(arr_wall, arr_zone)
    price = _flight_card_price(raw)
    if price is None:
        return None  # an unknown fare is never a 0 TRY known price (see the module docstring)
    layovers = () if raw.get("is_direct") else tuple(_layover_codes(raw, frm, to))
    return _Flight(
        frm=frm, to=to, dep=dep, arr=arr, price=price,
        dep_tz=dep_zone, arr_tz=arr_zone,
        operator=str(raw.get("airline") or "Havayolu"),
        url=str(raw.get("google_flights_url") or raw.get("booking_url") or ""),
        layovers=layovers,
        is_direct=bool(raw.get("is_direct")),
        stops=str(raw.get("stops") or "") or None,
        observed_at=raw.get("observed_at"),
    )


def _coord_for_place(db: Optional[Any], place: Any) -> Optional[Dict[str, float]]:
    """Coordinate for an airport code or city name, from AirportDB. None when unknown."""
    if db is None or not place:
        return None
    raw = str(place).strip()
    if not raw:
        return None
    # 1. Airport code (3 letters)
    if len(raw) == 3 and raw.isalpha():
        ap = db.get(raw)
        if ap is not None:
            return {"lat": round(float(ap.lat), 4), "lon": round(float(ap.lon), 4)}
    # 2. City name -> city_center
    centre = db.city_center(raw)
    if centre is not None:
        return {"lat": round(float(centre[0]), 4), "lon": round(float(centre[1]), 4)}
    # 3. Fallback: db.get
    ap = db.get(raw)
    if ap is not None:
        return {"lat": round(float(ap.lat), 4), "lon": round(float(ap.lon), 4)}
    return None


def _serialise_leg(
    leg: "_Leg",
    db: Optional[Any] = None,
    coord_cache: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """An output leg. depart_at / arrive_at are local wall-clock times of the leg's endpoints (the zones are
    depart_tz / arrive_tz); depart_utc / arrive_utc are the same instants in UTC ("...Z")."""
    if db is None:
        try:
            from travel_engine.airports import AirportDB
            db = AirportDB.load_default()
        except Exception:
            db = None

    # Read from the package, where tests patch it (see constants._package)
    coord_for_place = _package()._coord_for_place
    if coord_cache is not None:
        if leg.frm in coord_cache:
            from_coord = coord_cache[leg.frm]
        else:
            from_coord = coord_for_place(db, leg.frm)
            coord_cache[leg.frm] = from_coord

        if leg.to in coord_cache:
            to_coord = coord_cache[leg.to]
        else:
            to_coord = coord_for_place(db, leg.to)
            coord_cache[leg.to] = to_coord
    else:
        from_coord = coord_for_place(db, leg.frm)
        to_coord = coord_for_place(db, leg.to)

    price_try = None if leg.price is None else round(float(leg.price), 2)
    price_from_try = None if leg.price_from is None else round(float(leg.price_from), 2)
    return {
        "type": leg.kind,
        "operator": leg.operator,
        "from": leg.frm,
        "to": leg.to,
        "depart_at": _fmt_local(leg.dep, leg.dep_tz),
        "arrive_at": _fmt_local(leg.arr, leg.arr_tz),
        "depart_tz": leg.dep_tz,
        "arrive_tz": leg.arr_tz,
        "depart_utc": _fmt_utc(leg.dep),
        "arrive_utc": _fmt_utc(leg.arr),
        # None = unknown price (never a substitute); price_known is False exactly then
        "price_try": price_try,
        "price_known": leg.price is not None,
        "price_from_try": price_from_try,
        # Money beside the TRY floats: the fare in the source's currency, the "from" hint in TRY
        "price": price_field(price_try, leg.price_original),
        "price_from": try_money(price_from_try),
        "is_estimated": bool(leg.estimated),
        "booking_url": leg.url,
        "origin_station_name": leg.origin_station_name,
        "dest_station_name": leg.dest_station_name,
        "source": leg.source,
        "price_is_estimated": leg.price_is_estimated,
        "is_last_service": leg.is_last_service,
        "next_departure_at": _fmt_local(leg.next_dep, leg.dep_tz) if leg.next_dep is not None else None,
        "stops": leg.stops,
        "observed_at": leg.observed_at,
        "from_coord": from_coord,
        "to_coord": to_coord,
        "vehicle_types": list(getattr(leg, "vehicle_types", None) or ()),
        "layovers": list(getattr(leg, "layovers", None) or ()),
    }


class _FallbackCosts:
    """Used only when travel_engine.costs is not importable. Totals are plain sums."""

    def airport_transfer(self, iata: str, at_time: Optional[str] = None) -> Dict[str, Any]:
        return {"duration_mins": 60, "price_try": 0.0, "mode": "unknown", "label": TRANSFER_FALLBACK_LABEL,
                "is_estimated": True, "note": "tahmini"}

    def cost_breakdown(self, legs, hotel_nights=0, hotel_place=None, cabin_bag=True, checked_bag=False,
                       real_data_only=False, hotel_price_try=None, transfers_from_legs=False):
        tickets = sum(float(leg["price_try"]) for leg in legs
                      if leg["type"] != "transfer" and leg["price_try"] is not None)
        transfers = sum(float(leg["price_try"]) for leg in legs
                        if leg["type"] == "transfer" and leg["price_try"] is not None)
        hotel = float(hotel_price_try) if hotel_price_try is not None else (2500.0 * hotel_nights)
        return {"tickets": tickets, "baggage": 0.0, "transfers": transfers, "hotel": hotel,
                "total": tickets + transfers + hotel, "estimated_parts": []}

    def journey_risk(self, legs, separate_tickets):
        return {"level": "medium" if separate_tickets else "low", "score": 0, "reasons": [],
                "connections": 0}


# ---------------------------------------------------------------- internal records

@dataclass(frozen=True)
class _Place:
    label: str
    kind: str                       # "city" | "airport" | "country"
    airports: Tuple[Airport, ...]
    search_name: str                # text sent to the flight provider
    ground_name: str                # text sent to the ground provider
    center: Optional[Tuple[float, float]]
    tz: str = "UTC"                 # IANA zone of the place (its airport, or the city/country's main zone)

    @property
    def codes(self) -> Tuple[str, ...]:
        return tuple(a.iata for a in self.airports)

    @property
    def transfer_city(self) -> bool:
        return self.kind == "city"


@dataclass(frozen=True)
class _Flight:
    frm: str
    to: str
    dep: datetime
    arr: datetime
    price: float
    operator: str
    url: str
    layovers: Tuple[str, ...]
    is_direct: bool = True          # False for any connection, including a single-ticket one
    stops: Optional[str] = None     # the card's stop wording ("Aktarmasız", "1 aktarma", "bilinmiyor", ...)
    dep_tz: str = "UTC"             # zone of the departure airport
    arr_tz: str = "UTC"             # zone of the arrival airport
    observed_at: Optional[str] = None


@dataclass(frozen=True)
class _Leg:
    kind: str                       # "flight" | "train" | "bus" | "transfer"
    operator: str
    frm: str
    to: str
    dep: datetime
    arr: datetime
    price: Optional[float]          # None = unknown price (never a substitute value)
    estimated: bool
    url: str
    main: bool
    covers: Tuple[str, ...] = ()    # waypoint airports passed by a single-ticket layover
    # Real station names (ground: from the segment; flight: "ATH - Athens ..."; transfer: None)
    origin_station_name: Optional[str] = None
    dest_station_name: Optional[str] = None
    # Where the price and times come from: ground "live" (RegioJet) | "flixbus" | "table" | "estimate",
    # flight "google_flights", transfer "estimate". None when unknown.
    source: Optional[str] = None
    price_is_estimated: Optional[bool] = None
    stops: Optional[str] = None     # flight legs only: the card's stop wording (see _Flight.stops)
    dep_tz: str = "UTC"             # zone of the departure endpoint (dep is an aware UTC instant)
    arr_tz: str = "UTC"             # zone of the arrival endpoint
    price_from: Optional[float] = None  # indicative "from" price when the price is unknown (real, not dated)
    is_last_service: bool = False
    next_dep: Optional[datetime] = None
    observed_at: Optional[str] = None
    vehicle_types: Tuple[str, ...] = ()
    layovers: Tuple[str, ...] = ()
    is_direct: bool = True
    # The fare in the source's own currency (RegioJet EUR, ...); None means "price is in TRY" (flights,
    # transfers, lira sources). Display only: never compared, never part of a total or the score.
    price_original: Optional[Money] = field(default=None, compare=False)


@dataclass(frozen=True)
class _State:
    node: Tuple[Any, ...]           # ("p", place_index) | ("a", iata)
    time: Optional[datetime]        # place: when free to leave; airport: landing time; None at start
    legs: Tuple[_Leg, ...]
    mains: int
    wp: int
    done: bool
    stays: Tuple[Dict[str, Any], ...]   # {"place", "mins"} per stop with a minimum stay, in route order


class _BudgetStop(Exception):
    pass
