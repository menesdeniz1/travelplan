"""Provider interfaces: what the route engine expects from flight and ground sources.

These are structural ``typing.Protocol`` types: a provider conforms by having the members, no base class is
needed (``isinstance`` works because they are ``runtime_checkable``; it checks that the members exist, not
their signatures). Test doubles keep working as long as they have the members the caller uses.

Roles:

* ``FlightProvider``: one flight search backend (``GoogleFlightsProvider``, ``replay.RecordReplayFlightProvider``).
* ``GroundSource``: one timetable source of the ground layer (RegioJet, FlixBus, Trenitalia, Transitous,
  Google Maps). ``name`` is the ``source`` value its segments carry.
* ``GroundProvider``: the merged ground face the route engine calls (``RailBusProvider``,
  ``replay.RecordReplayGroundProvider``).
* ``FareHintSource`` and ``RouteScheduleSource``: obilet add-ons. They are not timetable sources of their own
  (a fare hint has no departures; the route page schedule is asked only for TR <-> GR/BG pairs), so they have
  their own small interfaces.

Optional members are listed in each docstring. Callers look them up with ``getattr`` and work without them;
they are not part of the runtime check.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, List, Optional, Protocol, Tuple, runtime_checkable

if TYPE_CHECKING:
    from travel_engine.providers.rail_bus_provider import ScheduledSegment

Coord = Tuple[float, float]

# The ``source`` values of the five ground sources, as their segments carry them.
GROUND_SOURCE_NAMES = ("live", "flixbus", "trenitalia", "transitous", "google_maps")


@runtime_checkable
class FlightProvider(Protocol):
    """A flight search backend.

    ``search_flights`` returns flight cards (dicts with price, times, airline, ...), ``[]`` when there is
    nothing or the search failed; it may also raise, and callers treat that as a failed search. ``trip_type``
    is ``"oneway"`` or ``"roundtrip"``; the route engine always asks ``"oneway"``. ``health_status`` returns a
    JSON-friendly dict and makes no request.

    Optional members (looked up with ``getattr``):
      * ``search_concurrency() -> int``: how many searches may run at once (default 1);
      * ``stats() -> dict``: counters for the search trace;
      * ``get_calendar_prices(origin, destination, trip_type="oneway", max_age_secs=None) -> dict``:
        known calendar minimum per ISO date, without a page load.
    """

    def search_flights(
        self,
        origin: str,
        destination: str,
        departure_date: str,
        return_date: Optional[str] = None,
        trip_type: str = "roundtrip",
    ) -> List[Dict[str, Any]]: ...

    def health_status(self) -> Dict[str, Any]: ...


@runtime_checkable
class GroundSource(Protocol):
    """One ground timetable source.

    ``name`` is the ``source`` value of its segments ("live", "flixbus", "trenitalia", "transitous",
    "google_maps"). ``can_resolve(place)`` says whether the source knows the place by name; it never raises.

    ``search`` returns the departures on ``date_str`` (YYYY-MM-DD) from ``earliest_dep_time`` ("HH:MM", None
    for the whole day) on, sorted by departure. ``[]`` means the source answered and nothing runs; ``None``
    means no answer (a place cannot be resolved, malformed input, the service failed or is disabled). It never
    raises. Every source accepts the parameters below; the ones a source has no use for are ignored
    (``from_coord``/``to_coord`` by RegioJet, FlixBus and Trenitalia). ``max_results=None`` means no cap
    (RegioJet, FlixBus, Transitous, Google Maps), except in Trenitalia: its solutions endpoint is paged and
    None there means its default cap (6), see ``TrenitaliaProvider.search``.
    A source may take more keyword arguments of its own (``max_transfers``, RegioJet's ``modes``, Google
    Maps' ``budget``).

    ``health_status`` returns a JSON-friendly dict and makes no request.
    """

    name: str

    def can_resolve(self, place: str) -> bool: ...

    def search(
        self,
        from_place: str,
        to_place: str,
        date_str: str,
        earliest_dep_time: Optional[str] = None,
        *,
        from_coord: Optional[Coord] = None,
        to_coord: Optional[Coord] = None,
        max_results: Optional[int] = 6,
    ) -> Optional[List["ScheduledSegment"]]: ...

    def health_status(self) -> Dict[str, Any]: ...


@runtime_checkable
class GroundProvider(Protocol):
    """The merged ground layer the route engine calls.

    ``find_ground`` returns the train and bus options between two places on one day, sorted by departure and
    capped at ``max_results`` (``[]`` when there are none); it never raises for a source problem.
    ``ground_distance_km`` is the estimated road distance, None when a place has no coordinates.

    Optional members (looked up with ``getattr`` or ``_supports_kwarg`` by the route engine):
      * ``find_ground`` keywords ``allow_estimate`` and ``maps_budget``;
      * ``find_ground_live(...)``: the live sources only, no fallback;
      * ``maps_budget_limit: int``: Google Maps page loads per search;
      * ``stats() -> dict`` and ``sources_health() -> dict``.
    """

    def find_ground(
        self,
        from_place: str,
        to_place: str,
        date_str: str,
        earliest_dep_time: Optional[str] = None,
        from_coord: Optional[Coord] = None,
        to_coord: Optional[Coord] = None,
        max_results: int = 6,
    ) -> List["ScheduledSegment"]: ...

    def ground_distance_km(
        self,
        from_place: str,
        to_place: str,
        from_coord: Optional[Coord] = None,
        to_coord: Optional[Coord] = None,
    ) -> Optional[float]: ...


@runtime_checkable
class FareHintSource(Protocol):
    """Indicative "from" fares per bus operator for a route (obilet).

    ``from_prices`` returns ``{normalised operator: lowest fare in TRY}``, ``{}`` when unknown; it never
    raises. The fares are hints for unpriced bus segments (``price_from_try``), never a segment's fare.
    """

    name: str

    def from_prices(self, from_place: str, to_place: str) -> Dict[str, float]: ...

    def health_status(self) -> Dict[str, Any]: ...


@runtime_checkable
class RouteScheduleSource(Protocol):
    """Departures read from a route page (obilet), asked only for the routes it covers.

    ``departures`` returns the scheduled segments, ``[]`` when unknown or on any error; it never raises.
    """

    name: str

    def departures(
        self, from_place: str, to_place: str, date_str: Optional[str] = None,
    ) -> List["ScheduledSegment"]: ...

    def health_status(self) -> Dict[str, Any]: ...


__all__ = [
    "Coord",
    "FareHintSource",
    "FlightProvider",
    "GROUND_SOURCE_NAMES",
    "GroundProvider",
    "GroundSource",
    "RouteScheduleSource",
]
