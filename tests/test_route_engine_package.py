"""travel_engine.route_engine as a package (Faz 1): the split into submodules keeps every old name, has no
import cycle and keeps each submodule small."""

import ast
import os
import subprocess
import sys
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

import travel_engine.route_engine as route_engine  # noqa: E402

PACKAGE_DIR = os.path.join(ROOT, "travel_engine", "route_engine")

# Submodules in dependency order: a module imports only from modules before it.
SUBMODULES = ["constants", "timeutil", "helpers", "models", "candidates", "planning", "chains", "run",
              "options", "engine"]

MAX_LINES = 1000
# Deliberate exceptions to MAX_LINES (module -> reason). None today.
LINE_LIMIT_EXCEPTIONS = {}

# dir() of the single-file travel_engine/route_engine.py before the split (commit 068b47e), without dunder
# names and without plain stdlib imports (typing names, datetime, re, math, ...). ``inspect`` is kept: tests
# patch travel_engine.route_engine.inspect.signature.
NAMES_BEFORE_SPLIT = [
    'AIRPORT_BUFFER_MINS', 'Airport', 'AirportDB', 'BADGE_BEST', 'BADGE_CHEAPEST', 'BADGE_FASTEST',
    'BADGE_LOW_RISK', 'BUDGET_SHARE_FAR_SIDE', 'BUDGET_SHARE_LCC_DEST', 'BUDGET_SHARE_LCC_ORIGIN',
    'BUDGET_SHARE_SIDE_PAIRS', 'BUDGET_WARNING', 'CALENDAR_PRUNE_MARGIN', 'CATEGORY_NAMES', 'CITY_STOP_MINS',
    'DATETIME_FMT', 'DATE_FMT', 'DEDUPE_TOTAL_TOLERANCE', 'DEFAULT_MAPS_BUDGET',
    'DEFAULT_TIME_VALUE_TRY_PER_HOUR', 'DEST_SIDE_KEEP', 'EXTRA_SIDE_KEEP', 'FALLBACK_ISLAND_AIRPORTS',
    'FAR_ESTIMATE_MIN_BUDGET', 'FAR_PROBE_LIMIT', 'FAR_ROAD_KM', 'FAR_SIDE_KEEP', 'FlightProvider',
    'GROUND_MAX_RESULTS', 'GroundProvider', 'HUB_KEEP', 'KNOWN_GROUND_SOURCES', 'LATE_CATEGORIES',
    'LCC_HUBS', 'LCC_SIDE_KM', 'MAPS_BUDGET_WARNING', 'MAX_COMPLETE_CHAINS', 'MAX_DFS_STATES',
    'MAX_HUB_DETOUR', 'MAX_OPTIONS_PER_FLIGHT_SET', 'MAX_ROLL_DAYS', 'MAX_STOPS_LIMIT', 'MapsBudget',
    'Money', 'NEAR_MISS_CHAIN_CAP', 'NEAR_MISS_HOURS', 'NEAR_MISS_MAX', 'NEAR_MISS_SAVING',
    'NIGHT_WAIT_MIN_OVERLAP_MINS', 'NIGHT_WAIT_PENALTY_TRY', 'ORIGIN_SIDE_KEEP', 'OVERNIGHT_FROM_HM',
    'OWN_SIDE_KEEP', 'RANK_BAND_MINS', 'REAL_ONLY_EMPTY_WARNING', 'REASON_LABELS', 'RISK_PENALTY_TRY',
    'ROAD_LIMIT_KM', 'RouteEngine', 'SCHENGEN', 'SEARCH_LIMIT_WARNING', 'SEPARATE_TICKET_GAP_MINS',
    'SIDE_NEAR_FACTOR', 'SearchTrace', 'TRANSFER_FALLBACK_LABEL', 'UNKNOWN_RANK_TRY', 'UTC', 'VIA_CITY_ENDS',
    'VIA_COUNTRY_ENDS', 'VIA_ROAD_LIMIT_KM', 'VIA_SIDE_KEEP', 'VIA_SIDE_MAX_SEARCHES', '_BudgetStop',
    '_CODE_RE', '_FallbackCosts', '_Flight', '_HHMM_RE', '_Leg', '_Place', '_Run', '_SUPPORTS_KWARG_CACHE',
    '_State', '_TRANSFER_MODE_LABELS', '_airports', '_candidates', '_city_table_country', '_coord_for_place',
    '_estimated_ground_legs', '_far_tier', '_finish_trace', '_flight_card_price', '_flight_key', '_fmt',
    '_fmt_local', '_fmt_utc', '_ground_arrival', '_hhmm', '_hm_text', '_layover_codes', '_moment_key',
    '_next_day', '_night_overlap_mins', '_night_wait', '_parse_flight', '_place_at_or_after',
    '_provider_stats', '_real_only_violation', '_real_segment', '_segment_price', '_segment_price_from',
    '_serialise_leg', '_side_value', '_signature_accepts', '_sorted_airports', '_station_name',
    '_supports_kwarg', '_to_local', '_totals_close', '_transfer_label', '_transfer_price_is_estimated',
    '_violates_schengen', '_wall_to_utc', '_zone', 'add_try_money', 'departure_date_warning',
    'extract_flight_day_offset', 'extract_flight_times', 'get_operator_booking_url', 'haversine_km',
    'inspect', 'logger', 'original_price', 'price_field', 'try_money',
]


class PackageNamesTests(unittest.TestCase):
    def test_every_name_of_the_single_file_module_is_still_there(self):
        missing = [name for name in NAMES_BEFORE_SPLIT if not hasattr(route_engine, name)]
        self.assertEqual(missing, [])

    def test_package_names_are_the_submodule_objects(self):
        from travel_engine.route_engine import chains, engine, models, run
        self.assertIs(route_engine.RouteEngine, engine.RouteEngine)
        self.assertIs(route_engine._Run, run._Run)
        self.assertIs(route_engine._serialise_leg, models._serialise_leg)
        self.assertTrue(issubclass(route_engine._Run, chains._ChainsMixin))

    def test_logger_keeps_the_old_name(self):
        self.assertEqual(route_engine.logger.name, "travel_engine.route_engine")

    def test_patched_names_are_read_from_the_package(self):
        from unittest import mock
        from travel_engine.route_engine.constants import _package
        self.assertIs(_package(), route_engine)
        with mock.patch("travel_engine.route_engine.MAX_DFS_STATES", 7):
            self.assertEqual(_package().MAX_DFS_STATES, 7)


class SubmoduleImportTests(unittest.TestCase):
    def test_each_submodule_imports_in_a_clean_process(self):
        # Every submodule still gets its own clean interpreter; the processes are only started together
        # instead of one after another.
        procs = {
            name: subprocess.Popen(
                [sys.executable, "-c", f"import travel_engine.route_engine.{name}"],
                cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            for name in SUBMODULES
        }
        try:
            for name, proc in procs.items():
                with self.subTest(module=name):
                    _, stderr = proc.communicate(timeout=120)
                    self.assertEqual(proc.returncode, 0, f"travel_engine.route_engine.{name}:\n{stderr}")
        finally:
            for proc in procs.values():
                if proc.poll() is None:
                    proc.kill()
                    proc.communicate()

    def test_submodules_import_only_earlier_submodules(self):
        """One-way dependencies (constants -> ... -> engine); TYPE_CHECKING-only imports are not run."""
        for idx, name in enumerate(SUBMODULES):
            with self.subTest(module=name):
                path = os.path.join(PACKAGE_DIR, f"{name}.py")
                tree = ast.parse(open(path, encoding="utf-8").read())
                for node in tree.body:  # module level only; an `if TYPE_CHECKING:` block is an ast.If
                    if isinstance(node, ast.ImportFrom) and node.level == 1:
                        self.assertIn(node.module, SUBMODULES[:idx], f"{name} imports .{node.module}")
                    elif isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
                            "travel_engine.route_engine"):
                        self.fail(f"{name} imports {node.module} by absolute name")

    def test_submodules_stay_small(self):
        for name in SUBMODULES + ["__init__"]:
            with self.subTest(module=name):
                with open(os.path.join(PACKAGE_DIR, f"{name}.py"), encoding="utf-8") as fh:
                    count = sum(1 for _ in fh)
                limit = MAX_LINES if name not in LINE_LIMIT_EXCEPTIONS else float("inf")
                self.assertLessEqual(count, limit, f"{name}.py has {count} lines")

    def test_package_has_only_the_listed_submodules(self):
        found = sorted(f[:-3] for f in os.listdir(PACKAGE_DIR) if f.endswith(".py") and f != "__init__.py")
        self.assertEqual(found, sorted(SUBMODULES))


if __name__ == "__main__":
    unittest.main()
