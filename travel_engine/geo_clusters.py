import unicodedata
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from travel_engine.airports import CITY_NAMES, city_spellings, country_names

# Countries whose names (Turkish, English) and 2-letter codes the registry recognises (see is_country).
REGISTRY_COUNTRIES: Tuple[str, ...] = ("GR", "TR", "CZ", "AT", "SK", "HU", "DE")


@dataclass
class CatchmentAirport:
    airport_code: str
    city_name: str
    transfer_mode: str
    avg_duration_mins: int
    avg_price_try: float

@dataclass
class TransitConnection:
    from_id: str
    to_city: str
    mode: str  # "train" or "bus"
    duration_mins: int
    estimated_price_try: float
    primary_operator: str
    station_from: str
    station_to: str

@dataclass
class CityCluster:
    city_name: str
    primary_airport: str
    main_train_station: str
    catchment_airports: List[CatchmentAirport] = field(default_factory=list)
    transit_connections: List[TransitConnection] = field(default_factory=list)

class GeoClusterRegistry:
    """Registry of European City clusters, catchment secondary airports, and ground rail/bus links."""

    @staticmethod
    def _normalize_key(text: Optional[str]) -> str:
        if not text:
            return ""
        mapping = {
            'İ': 'i', 'I': 'i', 'ı': 'i', 'i': 'i',
            'Ğ': 'g', 'ğ': 'g',
            'Ü': 'u', 'ü': 'u',
            'Ş': 's', 'ş': 's',
            'Ö': 'o', 'ö': 'o',
            'Ç': 'c', 'ç': 'c',
        }
        return "".join(mapping.get(c, c.lower()) for c in str(text).strip())

    # Derived from airports.CITY_NAMES: folded spelling (Turkish, local, English) -> canonical English name.
    # Keyed by both ``_normalize_key`` and ``_fold_text``; get_cluster looks names up by ``_normalize_key``.
    CITY_ALIASES: Dict[str, str] = {}

    def __init__(self):
        self._clusters: Dict[str, CityCluster] = {}
        self._bootstrap_clusters()

    def _bootstrap_clusters(self):
        # 1. Prague Cluster
        self._clusters["Prague"] = CityCluster(
            city_name="Prague",
            primary_airport="PRG",
            main_train_station="Praha hlavní nádraží (hl.n.)",
            catchment_airports=[
                CatchmentAirport("VIE", "Vienna", "train", 250, 750.0),
                CatchmentAirport("BTS", "Bratislava", "train", 260, 650.0),
                CatchmentAirport("DRS", "Dresden", "train", 140, 550.0),
                CatchmentAirport("BER", "Berlin", "train", 270, 950.0),
                CatchmentAirport("BUD", "Budapest", "train", 410, 1100.0),
                CatchmentAirport("MUC", "Munich", "bus", 300, 800.0),
            ],
            transit_connections=[
                TransitConnection("VIE", "Prague", "train", 250, 750.0, "ÖBB Railjet / RegioJet", "Wien Hbf", "Praha hl.n."),
                TransitConnection("BTS", "Prague", "train", 260, 650.0, "ČD EuroCity / RegioJet", "Bratislava hl.st.", "Praha hl.n."),
                TransitConnection("DRS", "Prague", "train", 140, 550.0, "EuroCity", "Dresden Hbf", "Praha hl.n."),
                TransitConnection("BER", "Prague", "train", 270, 950.0, "EuroCity", "Berlin Hbf", "Praha hl.n."),
                # RegioJet Budapest-Prague trains leave from Kelenföld, not Keleti (verified via RegioJet API, 2026-10-19)
                TransitConnection("BUD", "Prague", "train", 420, 1100.0, "RegioJet", "Budapest Kelenföld", "Praha hl.n."),
                TransitConnection("MUC", "Prague", "bus", 300, 800.0, "FlixBus", "München ZOB", "Praha hl.n."),
            ]
        )

        # 2. Vienna Cluster
        self._clusters["Vienna"] = CityCluster(
            city_name="Vienna",
            primary_airport="VIE",
            main_train_station="Wien Hauptbahnhof (Hbf)",
            catchment_airports=[
                CatchmentAirport("BTS", "Bratislava", "train", 50, 380.0),
                CatchmentAirport("BUD", "Budapest", "train", 155, 650.0),
                CatchmentAirport("PRG", "Prague", "train", 250, 750.0),
            ],
            transit_connections=[
                TransitConnection("BTS", "Vienna", "train", 50, 380.0, "ÖBB / Slovak Rail", "Bratislava hl.st.", "Wien Hbf"),
                TransitConnection("BUD", "Vienna", "train", 155, 650.0, "ÖBB Railjet", "Budapest Keleti", "Wien Hbf"),
                TransitConnection("PRG", "Vienna", "train", 250, 750.0, "RegioJet / Railjet", "Praha hl.n.", "Wien Hbf"),
            ]
        )

        # 3. Bratislava Cluster
        self._clusters["Bratislava"] = CityCluster(
            city_name="Bratislava",
            primary_airport="BTS",
            main_train_station="Bratislava Hlavná Stanica",
            catchment_airports=[
                CatchmentAirport("VIE", "Vienna", "train", 50, 380.0),
                CatchmentAirport("BUD", "Budapest", "train", 140, 550.0),
            ],
            transit_connections=[
                TransitConnection("VIE", "Bratislava", "train", 50, 380.0, "ÖBB / Slovak Rail", "Wien Hbf", "Bratislava hl.st."),
                TransitConnection("BUD", "Bratislava", "train", 140, 550.0, "EuroCity", "Budapest Keleti", "Bratislava hl.st."),
            ]
        )

        # 4. Budapest Cluster
        self._clusters["Budapest"] = CityCluster(
            city_name="Budapest",
            primary_airport="BUD",
            main_train_station="Budapest Keleti",
            catchment_airports=[
                CatchmentAirport("VIE", "Vienna", "train", 155, 650.0),
                CatchmentAirport("BTS", "Bratislava", "train", 140, 550.0),
            ],
            transit_connections=[
                TransitConnection("VIE", "Budapest", "train", 155, 650.0, "ÖBB Railjet", "Wien Hbf", "Budapest Keleti"),
                TransitConnection("BTS", "Budapest", "train", 140, 550.0, "EuroCity", "Bratislava hl.st.", "Budapest Keleti"),
            ]
        )

        # 5. Munich Cluster
        self._clusters["Munich"] = CityCluster(
            city_name="Munich",
            primary_airport="MUC",
            main_train_station="München Hauptbahnhof",
            catchment_airports=[
                CatchmentAirport("NUE", "Nuremberg", "train", 65, 450.0),
                CatchmentAirport("STR", "Stuttgart", "train", 125, 650.0),
                CatchmentAirport("SZG", "Salzburg", "train", 95, 520.0),
            ],
            transit_connections=[
                TransitConnection("NUE", "Munich", "train", 65, 450.0, "DB ICE", "Nürnberg Hbf", "München Hbf"),
                TransitConnection("STR", "Munich", "train", 125, 650.0, "DB ICE", "Stuttgart Hbf", "München Hbf"),
                TransitConnection("SZG", "Munich", "train", 95, 520.0, "ÖBB Railjet", "Salzburg Hbf", "München Hbf"),
            ]
        )

        # 6. Berlin Cluster
        self._clusters["Berlin"] = CityCluster(
            city_name="Berlin",
            primary_airport="BER",
            main_train_station="Berlin Hauptbahnhof",
            catchment_airports=[
                CatchmentAirport("DRS", "Dresden", "train", 120, 500.0),
                CatchmentAirport("LEJ", "Leipzig", "train", 75, 420.0),
            ],
            transit_connections=[
                TransitConnection("DRS", "Berlin", "train", 120, 500.0, "DB EuroCity", "Dresden Hbf", "Berlin Hbf"),
                TransitConnection("LEJ", "Berlin", "train", 75, 420.0, "DB ICE", "Leipzig Hbf", "Berlin Hbf"),
            ]
        )

        # 7. Thessaloniki Cluster
        self._clusters["Thessaloniki"] = CityCluster(
            city_name="Thessaloniki",
            primary_airport="SKG",
            main_train_station="Thessaloniki Railway Station",
            catchment_airports=[
                CatchmentAirport("ATH", "Athens", "train", 260, 850.0),
                CatchmentAirport("SOF", "Sofia", "bus", 300, 750.0),
            ],
            transit_connections=[
                TransitConnection("ATH", "Thessaloniki", "train", 260, 850.0, "Hellenic Train", "Athens Larissis", "Thessaloniki"),
                TransitConnection("SOF", "Thessaloniki", "bus", 300, 750.0, "Arda Tur / FlixBus", "Sofia Central", "Thessaloniki"),
            ]
        )

        # 8. Athens Cluster
        self._clusters["Athens"] = CityCluster(
            city_name="Athens",
            primary_airport="ATH",
            main_train_station="Athens Larissis Station",
            catchment_airports=[
                CatchmentAirport("SKG", "Thessaloniki", "train", 260, 850.0),
            ],
            transit_connections=[
                TransitConnection("SKG", "Athens", "train", 260, 850.0, "Hellenic Train", "Thessaloniki", "Athens Larissis"),
            ]
        )

    def get_cluster(self, city_name_or_code: Optional[str]) -> Optional[CityCluster]:
        if not city_name_or_code:
            return None
        norm = self._normalize_key(city_name_or_code)
        target = self.CITY_ALIASES.get(norm, norm).lower()
        for name, cluster in self._clusters.items():
            if self._normalize_key(name) == target or self._normalize_key(cluster.primary_airport) == norm:
                return cluster
        return None

    def get_transit_connections(self, airport_code: Optional[str], to_city: Optional[str]) -> List[TransitConnection]:
        if not airport_code or not to_city:
            return []
        cluster = self.get_cluster(to_city)
        if not cluster:
            return []
        airport_upper = airport_code.strip().upper()
        return [c for c in cluster.transit_connections if c.from_id.upper() == airport_upper]

    def list_cities(self) -> List[str]:
        return list(self._clusters.keys())

    def all_clusters(self) -> List[CityCluster]:
        """Every registered city cluster, in registration order."""
        return list(self._clusters.values())

    def stations_for(self, place: Optional[str]) -> List[str]:
        """Rail/bus station names a cluster city or its airport stands for.

        Returns the cluster's main train station, the stations of its transit connections
        (e.g. "Praha hl.n." for Prague), and the stations that other clusters' links leave
        from this cluster's airport (e.g. "Budapest Kelenföld" for BUD). Names are unique and
        keep that order. Returns [] when ``place`` is not a cluster city or airport (a station
        name or an unknown place).
        """
        cluster = self.get_cluster(place)
        if cluster is None:
            return []
        names = [cluster.main_train_station]
        names.extend(conn.station_to for conn in cluster.transit_connections)
        for other in self.all_clusters():
            for conn in other.transit_connections:
                if conn.from_id == cluster.primary_airport:
                    names.append(conn.station_from)
        return list(dict.fromkeys(names))

    # Folded (ASCII, lowercase) country names -> ISO country code, for the countries of REGISTRY_COUNTRIES.
    # Derived from the country names in airports (filled in below the class).
    COUNTRY_NAMES: Dict[str, str] = {}

    @classmethod
    def _fold_text(cls, text: str) -> str:
        """Lowercase ASCII key: strips accents/diacritics, then applies the Turkish letter mapping."""
        decomposed = unicodedata.normalize("NFKD", text)
        stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
        return cls._normalize_key(stripped)

    def is_country(self, token: Optional[str]) -> bool:
        """True when the token is a country name or a 2-letter country code from this module's tables.

        Only the registry's own tables are checked (``COUNTRY_NAMES`` and ``REGISTRY_COUNTRIES``).
        Other countries are recognised by the airport data, see RailBusProvider.
        """
        raw = str(token or "").strip()
        if not raw:
            return False
        if len(raw) == 2 and raw.upper() in REGISTRY_COUNTRIES:
            return True
        return self._fold_text(raw) in self.COUNTRY_NAMES


def _derive_name_tables() -> None:
    """Fill CITY_ALIASES and COUNTRY_NAMES from the shared place-name tables in airports."""
    reg = GeoClusterRegistry
    for canonical in CITY_NAMES:
        for name in city_spellings(canonical):
            reg.CITY_ALIASES.setdefault(reg._normalize_key(name), canonical)
            reg.CITY_ALIASES.setdefault(reg._fold_text(name), canonical)
    for iso in REGISTRY_COUNTRIES:
        for name in country_names(iso):
            reg.COUNTRY_NAMES.setdefault(reg._fold_text(name), iso)


_derive_name_tables()
