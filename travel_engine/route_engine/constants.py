"""Route engine constants: limits, budget shares, thresholds, badge and warning texts, category names."""

from __future__ import annotations

import logging
import re
import sys
from typing import Any, Tuple

# One logger for the whole package, under the name the single-file module had (log output is unchanged).
logger = logging.getLogger("travel_engine.route_engine")


def _package() -> Any:
    """The travel_engine.route_engine package module. Code that reads a name tests patch on the package
    (mock.patch("travel_engine.route_engine.MAX_DFS_STATES", ...)) reads it from here at call time, so the
    patch still takes effect after the split into submodules."""
    return sys.modules[__package__]


LCC_HUBS: Tuple[str, ...] = (
    "BGY", "STN", "BVA", "CRL", "BUD", "WAW", "KRK", "VIE", "BTS", "OTP", "SOF", "BCN", "MAD",
    "DUB", "LTN", "BER", "CPH", "SAW", "IST", "ATH", "MXP", "CIA", "GRO", "REU", "KTW", "WMI", "RIX", "VNO",
)

ROAD_LIMIT_KM = 700.0
SEPARATE_TICKET_GAP_MINS = 180
AIRPORT_BUFFER_MINS = 120
CITY_STOP_MINS = 30
ORIGIN_SIDE_KEEP = 4
DEST_SIDE_KEEP = 5
OWN_SIDE_KEEP = 6
EXTRA_SIDE_KEEP = 2          # near non-LCC airports without flight volume: searched only with spare budget
VIA_COUNTRY_ENDS = 3         # airports searched per fixed country waypoint
VIA_CITY_ENDS = 2            # airports searched per multi-airport city (origin, waypoint or destination)
CITY_TAIL_ENDS = 3           # auto mode: a multi-airport city's airports past VIA_CITY_ENDS, up to this many,
                             # are searched only in tail blocks of hub_chains (Crete: JSH)
VIA_SIDE_KEEP = 2            # side airports kept per waypoint end in via mode (T12)
VIA_SIDE_MAX_SEARCHES = 4    # maximum flight searches spent on via_side category (T12)
DEDUPE_TOTAL_TOLERANCE = 0.01  # options with the same flights and a true total within 1% are near-duplicates
LCC_SIDE_KM = 450.0
# Calendar pruning (see _Run.should_prune): a flight search is skipped only when the Google calendar minimum
# of its route on that date is above this multiple of the best option's score found so far. The score of
# any chain is at least the price of each of its flights, so the bound alone already needs a factor of 1.0.
CALENDAR_PRUNE_MARGIN = 1.3
# Deferred queue (O-9, off by default; see _Run.defer_reason). The switch: RouteEngine(defer_queue=...) or this
# environment variable. A connection's second leg is deferred (searched last, never dropped) when the lower
# bound of its chains is above this multiple of the best option's score found so far. The same factor as the
# calendar pruning: a chain above it cannot be the best or the cheapest option, and deferring is the weaker act.
DEFER_QUEUE_ENV = "TRAVELPLAN_DEFER_QUEUE"
DEFER_BOUND_MARGIN = 1.3
SIDE_NEAR_FACTOR = 1.3
BUDGET_SHARE_LCC_DEST = 0.40
BUDGET_SHARE_LCC_ORIGIN = 0.15
BUDGET_SHARE_SIDE_PAIRS = 0.15
BUDGET_SHARE_FAR_SIDE = 0.10     # far road-side candidates (auto mode), low priority
FAR_ROAD_KM = 650.0              # far candidates: LCC or large airports up to this road distance from an end
FAR_SIDE_KEEP = 12               # far candidates kept per end (the budget share limits the searches)
FAR_PROBE_LIMIT = 40             # far candidates whose ground connection is looked up (no flight budget used)
FAR_ESTIMATE_MIN_BUDGET = 20     # an estimate-only far candidate is used only when the flight budget is this big
KNOWN_GROUND_SOURCES = frozenset({"live", "flixbus", "table"})
VIA_ROAD_LIMIT_KM = 800.0        # fixed-stop segments; also the max_road_km of every ground query
GROUND_MAX_RESULTS = 12          # ground segments per query (6 cut off the evening departures)
OVERNIGHT_FROM_HM = "18:00"      # extra ground query from this time for a chain that starts at the origin
MAX_ROLL_DAYS = 2                # fixed mode: a segment after a stay is searched up to this many days later
NEAR_MISS_HOURS = 12
NEAR_MISS_SAVING = 0.15
NEAR_MISS_MAX = 3
NEAR_MISS_CHAIN_CAP = 300
HUB_KEEP = 4
MAX_HUB_DETOUR = 1.6
MAX_OPTIONS_PER_FLIGHT_SET = 2
MAX_DFS_STATES = 200_000
MAX_COMPLETE_CHAINS = 5_000
MAX_STOPS_LIMIT = 3
RISK_PENALTY_TRY = {"low": 0.0, "medium": 400.0, "high": 1200.0}

BADGE_BEST = "Önerilen"
BADGE_CHEAPEST = "En Ucuz"
BADGE_FASTEST = "En Hızlı"
BADGE_LOW_RISK = "Düşük Risk"

SCHENGEN = {
    "AT", "BE", "BG", "HR", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU",
    "IS", "IT", "LV", "LI", "LT", "LU", "MT", "NL", "NO", "PL", "PT", "RO",
    "SK", "SI", "ES", "SE", "CH"
}

REASON_LABELS = {
    "depart_after": "kalkış saati",
    "arrive_by": "son varış",
    "buffer": "aktarma süresi",
    "not_target": "farklı havalimanı",
    "date": "tarih",
    "schengen": "Schengen tek giriş",
}

BUDGET_WARNING = "Arama bütçesi doldu; daha fazla aday var (derin arama için bütçeyi artırın)"
# Start of the "which searches the budget left out" note (planning.py); callers order warnings by it
BUDGET_NOTE_PREFIX = "Bütçe nedeniyle tam taranamayan aramalar: "
SEARCH_LIMIT_WARNING = "Arama sınırına ulaşıldı; sonuçlar eksik olabilir"
REAL_ONLY_EMPTY_WARNING = ("Gerçek veriyle seçenek bulunamadı — butonu kapatarak tahmini rotaları "
                           "(etiketli) görebilirsin")
MAPS_BUDGET_WARNING = "Saat kaynağı sınırına ulaşıldı (Google Haritalar); bazı tren/otobüs bağlantıları denenmedi"
# Ranking only, never shown (see the module docstring): travel-time band width of the ground price pools, and
# the value used for an unknown leg price when no known ground price exists in the search at all.
RANK_BAND_MINS = 60
UNKNOWN_RANK_TRY = 0.0

# Categories that run only after all others (spare budget only)
LATE_CATEGORIES = frozenset({"side_extra", "via_side"})

# Turkish names of the search categories, used in the "not fully searched" warning (P7)
CATEGORY_NAMES = {
    "direct": "doğrudan uçuşlar",
    "segments": "ara duraklar",
    "lcc_dest": "ucuz havayolu varış havalimanları",
    "lcc_origin": "ucuz havayolu kalkış havalimanları",
    "side_pairs": "yan havalimanı çiftleri",
    "hub_chains": "aktarma merkezleri",
    "side_extra": "diğer yakın havalimanları",
    "next_day": "ertesi gün bağlantıları",
    "far_side": "uzak yakın şehirler (kara yolu bağlantılı)",
    "rolled": "kalış sonrası ertesi gün bağlantıları",
    "via_side": "ara durak yan havalimanları",
}

# Used only when AirportDB has no is_island(). Island airports that are not reachable by road.
FALLBACK_ISLAND_AIRPORTS = frozenset({
    # Greece
    "CHQ", "ZTH", "JTR", "CFU", "EFL", "RHO", "KGS", "HER", "JMK", "JSI", "JSH", "JNX", "PAS", "SMI",
    "LRS",
    # Italy (Sicily, Sardinia, Elba, Lampedusa, Pantelleria), Corsica
    "PMO", "CTA", "TPS", "CAG", "OLB", "AHO", "EBA", "LMP", "PNL", "AJA", "BIA", "FSC",
    # Spain (Balearics, Canaries), Portugal islands
    "PMI", "IBZ", "MAH", "LPA", "TFN", "TFS", "ACE", "FUE", "FNC", "PDL",
    # Ireland, Channel Islands, Isle of Man, Malta, Cyprus, Bornholm, Gotland, Aland
    "DUB", "ORK", "SNN", "KIR", "NOC", "WAT", "JER", "GCI", "IOM", "MLA", "LCA", "PFO", "RNN", "VBY",
    "MHQ",
})

DATE_FMT = "%Y-%m-%d"
DATETIME_FMT = "%Y-%m-%dT%H:%M"
_HHMM_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*$")
_CODE_RE = re.compile(r"\b([A-Z]{3})\b")


def google_blocked_warning(blocked: int, refused: int) -> str:
    """Google blocked the flight scraper during this search: results are incomplete, not 'no flights'."""
    missing = f"; {refused} uçuş araması yapılamadı" if refused else ""
    return ("Google uçuş aramalarını geçici olarak engelledi" + missing +
            ". Sonuçlar eksik olabilir; yaklaşık 15 dakika sonra yeniden deneyin.")


# Start of google_quota_warning; the tracker (daemon_tracker) and the Telegram bot recognise the warning by it
GOOGLE_QUOTA_WARNING_PREFIX = "Google sayfa kotası"


def google_quota_warning(refused: int) -> str:
    """The Google page quota (google_budget, hourly / daily) refused flight searches of this search: results
    are incomplete, not 'no flights', and a bigger search budget would not help."""
    return (f"{GOOGLE_QUOTA_WARNING_PREFIX} (saatlik/günlük) doldu; {refused} uçuş araması yapılamadı. "
            "Sonuçlar eksik olabilir; bir süre sonra yeniden deneyin.")


def google_wrong_place_warning(searches: int) -> str:
    """Google showed another place than the airport code sent (provider status "wrong_place")."""
    return (f"{searches} uçuş aramasında Google başka bir yeri gösterdi; "
            "o aktarmalar değerlendirilemedi.")


def is_google_quota_warning(text: object) -> bool:
    return str(text or "").startswith(GOOGLE_QUOTA_WARNING_PREFIX)
