"""One search engine: the old multimodal router and the legacy planner are gone for good.

This is the only file that may still spell the removed names; every other Python file in the repository
is scanned for them.
"""

import importlib
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REMOVED_MODULE = "multimodal_router"
REMOVED_NAMES = re.compile(r"multimodal_router|MultiModalRouter|_plan_legacy")
SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules", ".claude"}


def _python_files():
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            if name.endswith(".py"):
                yield os.path.join(dirpath, name)


class NoOldEngineTests(unittest.TestCase):
    def test_no_python_file_mentions_the_removed_engine(self):
        this_file = os.path.abspath(__file__)
        offenders = []
        for path in _python_files():
            if os.path.abspath(path) == this_file:
                continue
            with open(path, encoding="utf-8", errors="replace") as handle:
                for number, line in enumerate(handle, 1):
                    if REMOVED_NAMES.search(line):
                        offenders.append(f"{os.path.relpath(path, ROOT)}:{number}: {line.strip()}")
        self.assertEqual(offenders, [], "old engine still referenced:\n" + "\n".join(offenders))

    def test_the_module_is_gone(self):
        self.assertFalse(os.path.exists(os.path.join(ROOT, "travel_engine", REMOVED_MODULE + ".py")))
        with self.assertRaises(ImportError):
            importlib.import_module("travel_engine." + REMOVED_MODULE)

    def test_server_components_have_no_router(self):
        import server_v2
        self.assertFalse(hasattr(server_v2, "multimodal_router"))
        self.assertFalse(hasattr(server_v2.trip_planner, "router"))
        self.assertFalse(hasattr(server_v2.trip_planner, "_plan_legacy"))
        self.assertFalse(hasattr(server_v2.daemon_tracker, "multimodal_router"))
        self.assertIs(server_v2.trip_planner.route_engine, server_v2.route_engine)


if __name__ == "__main__":
    unittest.main()
