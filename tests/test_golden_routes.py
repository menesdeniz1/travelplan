"""Offline replay test for golden routes benchmark (C04, C05)."""

import json
import os
import sys
import tempfile
import unittest
from typing import Any, Dict

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from travel_engine.airports import AirportDB
from travel_engine.observations import ObservationStore
from travel_engine.replay import RecordReplayFlightProvider, RecordReplayGroundProvider
from travel_engine.route_engine import RouteEngine

GOLDEN_DIR = os.path.join(os.path.dirname(__file__), "golden")
BASELINE_PATH = os.path.join(GOLDEN_DIR, "baseline.json")

# İki bütçe aynı kümeyle karşılaştırılır; iki ayrı ölçüt vardır:
#   puan isabeti  : bütçe 20'nin puana göre ilk TOP_N seçeneğinin en ucuzu, bütçe 40'ın
#                   ilk TOP_N seçeneğinin en ucuzuna TOLERANCE içinde yakın mı
#                   (sıralama, kısıtlı bütçede de aynı kalitede öneri çıkarıyor mu).
#   en ucuz isabeti: bütçe 20'nin TÜM seçeneklerinin en ucuzu, bütçe 40'ın tüm
#                   seçeneklerinin en ucuzuna TOLERANCE içinde yakın mı
#                   (kısıtlı bütçe en ucuz rotayı hiç buldu mu).
TOP_N = 3
TOLERANCE = 0.02

SCENARIOS = {
    "ath_prg": {
        "origin": "Atina",
        "destination": "Prag",
        "depart_dates": ["2026-11-12"],
        "max_stops": 2,
    },
    "ist_prg": {
        "origin": "İstanbul",
        "destination": "Prag",
        "depart_dates": ["2026-11-13"],
        "max_stops": 2,
    },
    "prg_ist_via": {
        "origin": "Prag",
        "destination": "İstanbul",
        "depart_dates": ["2026-11-14"],
        "via_fixed": ["Selanik"],
    },
    "lon_vie": {
        "origin": "Londra",
        "destination": "Viyana",
        "depart_dates": ["2026-11-12"],
        "max_stops": 2,
    },
}


def _cheapest(options):
    """En düşük true_total_try; fiyatı tam (price_complete) seçenekler varsa yalnız onlar."""
    complete = [o for o in options if o.get("price_complete") and o.get("true_total_try") is not None]
    pool = complete or [o for o in options if o.get("true_total_try") is not None]
    return min((o["true_total_try"] for o in pool), default=None)


def _within(candidate, reference):
    if candidate is None or reference is None:
        return False
    return candidate <= reference * (1 + TOLERANCE)


def _gap_pct(candidate, reference):
    if candidate is None or reference is None or not reference:
        return None
    return round((candidate - reference) / reference * 100, 2)


def evaluate_scenario(
    name: str, config: Dict[str, Any], golden_base: str = GOLDEN_DIR, with_memory: bool = False
) -> Dict[str, Any]:
    """Run a scenario in offline replay mode with budgets 40 and 20; return both hit metrics."""
    scenario_dir = os.path.join(golden_base, name)
    if not os.path.isdir(scenario_dir):
        raise FileNotFoundError(f"Recorded cassette directory not found: {scenario_dir}")

    fp = RecordReplayFlightProvider(provider=None, storage_dir=scenario_dir, mode="replay")
    gp = RecordReplayGroundProvider(provider=None, storage_dir=scenario_dir, mode="replay")
    db = AirportDB.load_default()

    store = None
    tmp_ctx = None
    if with_memory:
        tmp_ctx = tempfile.TemporaryDirectory()
        db_path = os.path.join(tmp_ctx.name, f"obs_{name}.db")
        store = ObservationStore(db_path)

    try:
        engine40 = RouteEngine(fp, gp, airport_db=db, max_parallel_searches=1, observations=store)
        kwargs40 = dict(config)
        kwargs40["flight_search_budget"] = 40
        options40 = engine40.search(**kwargs40).get("options", [])

        engine20 = RouteEngine(fp, gp, airport_db=db, max_parallel_searches=1, observations=store)
        kwargs20 = dict(config)
        kwargs20["flight_search_budget"] = 20
        options20 = engine20.search(**kwargs20).get("options", [])

        # Puan isabeti: iki bütçenin de ilk TOP_N seçeneği.
        top_b40 = _cheapest(options40[:TOP_N])
        top_b20 = _cheapest(options20[:TOP_N])
        hit = _within(top_b20, top_b40)

        # En ucuz isabeti: iki bütçenin de tüm seçenekleri.
        cheapest_b40 = _cheapest(options40)
        cheapest_b20 = _cheapest(options20)
        cheapest_hit = _within(cheapest_b20, cheapest_b40)

        # Kayıtta olmayan (kaçak) çağrı sayaçları. Varsayılan değer YOK: öznitelik adı
        # yanlış yazılırsa AttributeError ile patlasın, sessizce 0 okunmasın.
        flight_misses = fp.unrecorded_calls
        ground_misses = gp.unrecorded_calls
        misses = flight_misses + ground_misses
        return {
            "top_b40": top_b40,
            "top_b20": top_b20,
            "hit": hit,
            "cheapest_b40": cheapest_b40,
            "cheapest_b20": cheapest_b20,
            "cheapest_hit": cheapest_hit,
            "cheapest_gap_pct": _gap_pct(cheapest_b20, cheapest_b40),
            "misses": misses,
            "flight_misses": flight_misses,
            "ground_misses": ground_misses,
            "options_b40": len(options40),
            "options_b20": len(options20),
        }
    finally:
        if store is not None:
            store.close()
        if tmp_ctx is not None:
            try:
                tmp_ctx.cleanup()
            except Exception:
                pass


def evaluate_all(golden_base: str = GOLDEN_DIR, with_memory: bool = False) -> Dict[str, Any]:
    """Evaluate all scenarios and compute aggregate score."""
    scenario_results = {}
    hits = 0
    cheapest_hits = 0
    total_misses = 0
    for name, cfg in SCENARIOS.items():
        res = evaluate_scenario(name, cfg, golden_base=golden_base, with_memory=with_memory)
        scenario_results[name] = res
        if res["hit"]:
            hits += 1
        if res["cheapest_hit"]:
            cheapest_hits += 1
        total_misses += res["misses"]

    score = hits / len(SCENARIOS) if SCENARIOS else 0.0
    cheapest_score = cheapest_hits / len(SCENARIOS) if SCENARIOS else 0.0
    return {
        "score": round(score, 4),
        "cheapest_score": round(cheapest_score, 4),
        "total_misses": total_misses,
        "scenarios": scenario_results,
    }


def generate_baseline(out_path: str = BASELINE_PATH, golden_base: str = GOLDEN_DIR) -> Dict[str, Any]:
    """Generate baseline.json from current engine replay results."""
    eval_no_mem = evaluate_all(golden_base=golden_base, with_memory=False)
    eval_mem = evaluate_all(golden_base=golden_base, with_memory=True)
    fields = ("top_b40", "top_b20", "hit", "cheapest_b40", "cheapest_b20", "cheapest_hit", "cheapest_gap_pct", "misses")

    def pick(ev):
        return {name: {k: sc[k] for k in fields} for name, sc in ev["scenarios"].items()}

    baseline_payload = {
        "score": eval_no_mem["score"],
        "cheapest_score": eval_no_mem["cheapest_score"],
        "total_misses": eval_no_mem["total_misses"],
        "scenarios": pick(eval_no_mem),
        "score_with_memory": eval_mem["score"],
        "cheapest_score_with_memory": eval_mem["cheapest_score"],
        "total_misses_with_memory": eval_mem["total_misses"],
        "scenarios_with_memory": pick(eval_mem),
    }
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(baseline_payload, f, indent=2, ensure_ascii=False)
        f.write("\n")
    return baseline_payload


class GoldenRoutesTests(unittest.TestCase):
    def _assert_misses_within_baseline(self, eval_res, baseline, total_key, scenarios_key):
        """Kaçak (kayıtta olmayan) çağrı sayısı baseline'daki değeri aşmamalı.

        Baseline'daki misses > 0 değerleri kasetlerin eksik olduğunu gösterir; yeniden
        kayıt yapılana kadar en azından artmamaları kilitlenir.
        """
        self.assertIn(total_key, baseline, f"Baseline missing {total_key}")
        base_scenarios = baseline.get(scenarios_key) or {}
        for name, s in eval_res["scenarios"].items():
            self.assertIn(name, base_scenarios, f"Baseline missing scenario {name} in {scenarios_key}")
            base_misses = int(base_scenarios[name]["misses"])
            self.assertLessEqual(
                s["misses"],
                base_misses,
                f"{name}: replay misses {s['misses']} (flight={s['flight_misses']}, "
                f"ground={s['ground_misses']}) exceed baseline {base_misses}",
            )
        self.assertLessEqual(
            eval_res["total_misses"],
            int(baseline[total_key]),
            f"Total replay misses {eval_res['total_misses']} exceed baseline {baseline[total_key]}",
        )

    def _report(self, label, eval_res, base_score):
        print(
            f"\n[Golden Routes - {label}] Score: {eval_res['score']:.2f} (baseline: {base_score:.2f}), "
            f"cheapest score: {eval_res['cheapest_score']:.2f}, misses: {eval_res['total_misses']}"
        )
        for name, s in eval_res["scenarios"].items():
            print(
                f"  - {name}: hit={s['hit']} (top b20={s['top_b20']}, b40={s['top_b40']}), "
                f"cheapest_hit={s['cheapest_hit']} (b20={s['cheapest_b20']}, b40={s['cheapest_b40']}, "
                f"gap={s['cheapest_gap_pct']}%), misses={s['misses']} "
                f"(flight={s['flight_misses']}, ground={s['ground_misses']})"
            )

    def _assert_cheapest_score(self, eval_res, baseline, key):
        self.assertIn(key, baseline, f"Baseline missing {key}. Run --update-baseline.")
        self.assertGreaterEqual(
            eval_res["cheapest_score"],
            float(baseline[key]),
            f"Golden cheapest score {eval_res['cheapest_score']:.2f} fell below baseline {baseline[key]}",
        )

    def test_golden_routes_replay_matches_baseline(self):
        if not os.path.exists(BASELINE_PATH):
            self.fail(f"Baseline file missing: {BASELINE_PATH}. Generate with scripts/golden_record.py.")

        with open(BASELINE_PATH, "r", encoding="utf-8") as f:
            baseline = json.load(f)

        eval_res = evaluate_all(golden_base=GOLDEN_DIR, with_memory=False)
        score = eval_res["score"]
        base_score = float(baseline.get("score", 0.0))

        self._report("No Memory", eval_res, base_score)
        self._assert_cheapest_score(eval_res, baseline, "cheapest_score")

        self.assertGreaterEqual(
            score,
            base_score,
            f"Golden route score {score:.2f} fell below baseline {base_score:.2f}",
        )
        self._assert_misses_within_baseline(eval_res, baseline, "total_misses", "scenarios")

    def test_golden_routes_with_memory_matches_baseline(self):
        if not os.path.exists(BASELINE_PATH):
            self.fail(f"Baseline file missing: {BASELINE_PATH}. Generate with scripts/golden_record.py.")

        with open(BASELINE_PATH, "r", encoding="utf-8") as f:
            baseline = json.load(f)

        if "score_with_memory" not in baseline:
            self.fail(f"Baseline missing score_with_memory in {BASELINE_PATH}. Run --update-baseline.")

        eval_res = evaluate_all(golden_base=GOLDEN_DIR, with_memory=True)
        score = eval_res["score"]
        base_score = float(baseline.get("score_with_memory", 0.0))

        self._report("With Memory", eval_res, base_score)
        self._assert_cheapest_score(eval_res, baseline, "cheapest_score_with_memory")

        self.assertGreaterEqual(
            score,
            base_score,
            f"Golden route with-memory score {score:.2f} fell below baseline {base_score:.2f}",
        )
        self._assert_misses_within_baseline(
            eval_res, baseline, "total_misses_with_memory", "scenarios_with_memory"
        )


if __name__ == "__main__":
    if "--update-baseline" in sys.argv:
        payload = generate_baseline()
        print("Generated baseline.json:")
        print(json.dumps(payload, indent=2, ensure_ascii=False))
    else:
        unittest.main()
