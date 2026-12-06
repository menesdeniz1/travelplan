"""Frontend smoke tests: app.js is loaded in Node with a stub DOM and real render paths are executed.

Text searches cannot catch a call to a function that was never defined (the trip result cards
called ``formatObservedAt`` for every flight leg with ``observed_at`` and crashed with a
ReferenceError). These tests run the render code, so an undefined helper fails here.
"""

import json
import os
import shutil
import subprocess
import unittest

REPO_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
APP_JS = os.path.join(REPO_DIR, "static", "js", "app.js")

_HARNESS = r"""
const fs = require('fs');
const code = fs.readFileSync(process.argv[1], 'utf8');
const dummy = { value: '', innerHTML: '', classList: { add() {}, remove() {}, toggle() {} }, style: {},
  addEventListener() {}, setAttribute() {}, querySelectorAll: () => [], querySelector: () => null };
const mockDoc = { addEventListener() {}, getElementById: () => dummy, querySelector: () => dummy,
  querySelectorAll: () => [], body: dummy, documentElement: dummy };
const localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
const setInterval = () => {};
const window = { document: mockDoc, localStorage };
const document = mockDoc;
eval(code);
const out = {};
%s
console.log(JSON.stringify(out));
"""


def _run_js(body: str) -> dict:
    proc = subprocess.run(
        ["node", "-e", _HARNESS % body, APP_JS],
        capture_output=True, text=True, encoding="utf-8", cwd=REPO_DIR,
    )
    if proc.returncode != 0:
        raise AssertionError(f"Node script failed: {proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TestFrontendSmoke(unittest.TestCase):
    def test_ground_source_tag_names_transitous(self):
        out = _run_js(
            """
            out.transitous = groundSourceTag({ type: 'train', source: 'transitous' });
            out.upper = groundSourceTag({ type: 'bus', source: 'Transitous' });
            out.flixbus = groundSourceTag({ type: 'bus', source: 'flixbus' });
            out.none = groundSourceTag({ type: 'train' });
            """
        )
        self.assertIn('class="tp-source"', out["transitous"])
        self.assertIn(">Transitous<", out["transitous"])
        self.assertEqual(out["upper"], out["transitous"])
        self.assertIn(">FlixBus<", out["flixbus"])
        self.assertEqual(out["none"], "")

    def test_format_observed_at(self):
        out = _run_js(
            """
            const now = Date.parse('2026-11-12T12:00:00+00:00');
            out.just = formatObservedAt('2026-11-12T11:59:40+00:00', now);
            out.mins = formatObservedAt('2026-11-12T11:55:00+00:00', now);
            out.hours = formatObservedAt('2026-11-12T09:00:00+00:00', now);
            out.days = formatObservedAt('2026-11-10T09:00:00+00:00', now);
            out.future = formatObservedAt('2026-11-12T13:00:00+00:00', now);
            out.bad = formatObservedAt('not a date', now);
            out.empty = formatObservedAt(null, now);
            """
        )
        self.assertEqual(out["just"], "az önce")
        self.assertEqual(out["mins"], "5 dk önce")
        self.assertEqual(out["hours"], "3 sa önce")
        self.assertEqual(out["days"], "2 gün önce")
        self.assertEqual(out["future"], "")
        self.assertEqual(out["bad"], "")
        self.assertEqual(out["empty"], "")

    def test_trip_option_card_renders_flight_leg_with_observed_at(self):
        out = _run_js(
            """
            const opt = {
              kind: 'direct', depart_at: '2026-11-12T13:50', arrive_at: '2026-11-12T18:55',
              total_try: 5832, true_total_try: 5832, rank_total_try: 5832, price_complete: true,
              duration_mins: 305, badges: [], stops: [], risk: { level: 'low', reasons: [] },
              legs: [{
                type: 'flight', operator: 'LOT', from: 'ATH', to: 'PRG',
                depart_at: '2026-11-12T13:50', arrive_at: '2026-11-12T18:55',
                price_try: 5832, observed_at: '2026-11-12T11:55:00+00:00',
                booking_url: 'https://www.google.com/travel/flights',
              }],
            };
            out.html = renderTripOptionCard(opt, {});
            """
        )
        self.assertIn("LOT", out["html"])
        self.assertIn("2026-11-12T11:55:00+00:00", out["html"])


if __name__ == "__main__":
    unittest.main()
