import json
import random
import time
import unittest
from datetime import datetime, timedelta

from travel_engine.roundtrip import (
    BADGE_BEST,
    BADGE_CHEAPEST,
    BADGE_FASTEST,
    SIDE_CANDIDATES,
    _all_pairs,
    cheapest_side_combo,
    combine_roundtrip,
    option_price,
)


def _opt(kind, depart, arrive, price, score=None, **extra):
    option = {
        "kind": kind,
        "depart_at": depart,
        "arrive_at": arrive,
        "true_total_try": price,
        "duration_mins": _minutes(depart, arrive),
    }
    if score is not None:
        option["score"] = score
    option.update(extra)
    return option


def _minutes(depart, arrive):
    d = datetime.fromisoformat(depart)
    a = datetime.fromisoformat(arrive)
    return int((a - d).total_seconds() // 60)


OUT = _opt("direct", "2026-10-20T08:00", "2026-10-20T10:00", 1000, score=1100)
RET_LATE = _opt("direct", "2026-10-23T18:00", "2026-10-23T20:00", 1000, score=1100)


class CombineRoundtripTests(unittest.TestCase):
    def test_basic_pair_fields_and_label(self):
        combos = combine_roundtrip([OUT], [RET_LATE])
        self.assertEqual(len(combos), 1)
        combo = combos[0]
        self.assertIs(combo["outbound"], OUT)
        self.assertIs(combo["return"], RET_LATE)
        self.assertEqual(combo["total_try"], 2000.0)
        self.assertEqual(combo["stay_hours"], 80.0)
        self.assertEqual(combo["score"], 2200.0)
        self.assertEqual(combo["label"], "Gidiş: Direkt uçuş + Dönüş: Direkt uçuş")
        self.assertIn(BADGE_BEST, combo["badges"])

    def test_return_before_outbound_arrival_is_excluded(self):
        early_return = _opt("direct", "2026-10-20T09:00", "2026-10-20T11:00", 900, score=900)
        self.assertEqual(combine_roundtrip([OUT], [early_return]), [])

    def test_min_stay_filter_with_boundary_included(self):
        short_stay = _opt("direct", "2026-10-20T20:00", "2026-10-20T22:00", 900, score=900)  # 10h after arrival
        exact_day = _opt("direct", "2026-10-21T10:00", "2026-10-21T12:00", 900, score=900)  # exactly 24h
        combos = combine_roundtrip([OUT], [short_stay, exact_day], min_stay_hours=24)
        self.assertEqual(len(combos), 1)
        self.assertIs(combos[0]["return"], exact_day)
        self.assertEqual(combos[0]["stay_hours"], 24.0)

    def test_max_stay_days_filter(self):
        # stay = 2026-10-20T10:00 -> 2026-10-23T18:00 = 3d8h = 80h
        self.assertEqual(combine_roundtrip([OUT], [RET_LATE], max_stay_days=3), [])
        self.assertEqual(len(combine_roundtrip([OUT], [RET_LATE], max_stay_days=4)), 1)

    def test_top_n_limits_results_and_zero_gives_empty(self):
        outs = [_opt("direct", f"2026-10-2{i}T08:00", f"2026-10-2{i}T09:00", 1000 + i, score=1000 + i)
                for i in range(1, 4)]
        rets = [_opt("direct", f"2026-11-0{i}T08:00", f"2026-11-0{i}T09:00", 900 + i, score=900 + i)
                for i in range(1, 5)]
        self.assertEqual(len(combine_roundtrip(outs, rets)), 10)
        self.assertEqual(len(combine_roundtrip(outs, rets, top_n=2)), 2)
        self.assertEqual(combine_roundtrip(outs, rets, top_n=0), [])

    def test_results_sorted_by_score(self):
        cheap_slow = _opt("ground", "2026-10-20T08:00", "2026-10-20T16:00", 300, score=900)
        pricey_fast = _opt("direct", "2026-10-20T08:00", "2026-10-20T09:00", 2000, score=2100)
        combos = combine_roundtrip([pricey_fast, cheap_slow], [RET_LATE])
        self.assertEqual([c["score"] for c in combos], sorted(c["score"] for c in combos))
        self.assertIs(combos[0]["outbound"], cheap_slow)

    def test_empty_inputs(self):
        self.assertEqual(combine_roundtrip([], []), [])
        self.assertEqual(combine_roundtrip([OUT], []), [])
        self.assertEqual(combine_roundtrip([], [RET_LATE]), [])

    def test_badges_assigned_to_correct_combinations(self):
        # A+R: score 2200, total 2000, travel 240 min -> Önerilen + En Hızlı
        # B+R: score 2500, total 1500, travel 720 min -> En Ucuz
        b_out = _opt("ground", "2026-10-20T08:00", "2026-10-20T20:00", 500, score=1400)
        combos = combine_roundtrip([OUT, b_out], [RET_LATE])
        by_outbound = {id(c["outbound"]): c for c in combos}
        best = by_outbound[id(OUT)]
        cheapest = by_outbound[id(b_out)]
        self.assertEqual(combos[0], best)
        self.assertEqual(best["badges"], [BADGE_BEST, BADGE_FASTEST])
        self.assertEqual(cheapest["badges"], [BADGE_CHEAPEST])
        self.assertEqual(combos[0]["badges"].count(BADGE_BEST), 1)

    def test_single_combo_gets_all_applicable_badges(self):
        combos = combine_roundtrip([OUT], [RET_LATE])
        self.assertEqual(combos[0]["badges"], [BADGE_BEST, BADGE_CHEAPEST, BADGE_FASTEST])

    def test_score_fallback_when_option_has_no_score(self):
        out = _opt("direct", "2026-10-20T08:00", "2026-10-20T09:00", 1000)  # 60 min
        ret = _opt("direct", "2026-10-21T08:00", "2026-10-21T09:00", 500)  # 60 min
        combos = combine_roundtrip([out], [ret], time_value_try_per_hour=150.0)
        # (1000 + 1h*150) + (500 + 1h*150)
        self.assertEqual(combos[0]["score"], 1800.0)

    def test_fallback_adds_night_wait_and_separate_ticket_penalties(self):
        out = _opt("via_separate", "2026-10-20T08:00", "2026-10-20T09:00", 1000, separate_tickets=True)
        ret = _opt("direct", "2026-10-21T08:00", "2026-10-21T09:00", 500, night_wait=True)
        combos = combine_roundtrip([out], [ret], time_value_try_per_hour=150.0)
        # out: 1000 + 150 + 500 (separate); ret: 500 + 150 + 1500 (night wait at tv 150)
        self.assertEqual(combos[0]["score"], 1000 + 150 + 500 + 500 + 150 + 1500)

    def test_unpriced_and_bad_timestamp_options_are_skipped(self):
        unpriced = _opt("direct", "2026-10-20T08:00", "2026-10-20T09:00", None, score=10)
        bad_time = {"kind": "direct", "depart_at": "soon", "arrive_at": "later", "true_total_try": 100}
        self.assertEqual(combine_roundtrip([unpriced, bad_time], [RET_LATE]), [])
        self.assertEqual(combine_roundtrip([OUT], [unpriced]), [])

    def test_mixed_naive_and_aware_timestamps_do_not_raise(self):
        aware_ret = _opt("direct", "2026-10-23T18:00+00:00", "2026-10-23T20:00+00:00", 900, score=900)
        self.assertEqual(combine_roundtrip([OUT], [aware_ret]), [])

    def test_only_top_side_candidates_are_paired(self):
        outs = [_opt("direct", "2026-10-20T08:00", "2026-10-20T09:00", 1000, score=float(i))
                for i in range(SIDE_CANDIDATES + 5)]
        rets = [RET_LATE]
        combos = combine_roundtrip(outs, rets, top_n=1000)
        self.assertEqual(len(combos), SIDE_CANDIDATES)
        kept_scores = {c["outbound"]["score"] for c in combos}
        self.assertNotIn(float(SIDE_CANDIDATES + 4), kept_scores)
        self.assertIn(0.0, kept_scores)

    def test_unknown_kind_label_falls_back_to_kind_string(self):
        weird = _opt("teleport", "2026-10-20T08:00", "2026-10-20T09:00", 1000, score=1100)
        combos = combine_roundtrip([weird], [RET_LATE])
        self.assertEqual(combos[0]["label"], "Gidiş: teleport + Dönüş: Direkt uçuş")

    def test_output_is_json_safe(self):
        combos = combine_roundtrip([OUT], [RET_LATE])
        json.dumps(combos, allow_nan=False)
        self.assertTrue(all(isinstance(c["badges"], list) for c in combos))

    def test_utc_aware_timestamps_pair_correctly(self):
        out = _opt("direct", "2026-10-20T08:00+00:00", "2026-10-20T10:00+00:00", 1000, score=1100)
        ret = _opt("direct", "2026-10-23T18:00+00:00", "2026-10-23T20:00+00:00", 1000, score=1100)
        combos = combine_roundtrip([out], [ret])
        self.assertEqual(combos[0]["stay_hours"], 80.0)


class CrossTimezoneTests(unittest.TestCase):
    """Stay hours use depart_utc / arrive_utc when both sides have them (Istanbul +03, London BST +01 here)."""

    def _out(self, **extra):
        # Istanbul 08:00 (05:00Z) -> London 10:00 local (09:00Z)
        return _opt("direct", "2026-10-20T08:00", "2026-10-20T10:00", 1000, score=1100,
                    depart_utc="2026-10-20T05:00:00Z", arrive_utc="2026-10-20T09:00:00Z",
                    depart_tz="Europe/Istanbul", arrive_tz="Europe/London", **extra)

    def test_return_from_london_at_10_local_next_day_is_24_hours(self):
        ret = _opt("direct", "2026-10-21T10:00", "2026-10-21T12:00", 900, score=900,
                   depart_utc="2026-10-21T09:00:00Z", arrive_utc="2026-10-21T11:00:00Z",
                   depart_tz="Europe/London", arrive_tz="Europe/London")
        combos = combine_roundtrip([self._out()], [ret])
        self.assertEqual(combos[0]["stay_hours"], 24.0)

    def test_return_from_istanbul_is_compared_on_the_instant_not_the_wall_clock(self):
        # Leaves Istanbul 12:00 local (09:00Z): 24 h after the London arrival. The local strings would
        # say 26 h (10:00 London vs 12:00 Istanbul), so the UTC instants decide.
        ret = _opt("direct", "2026-10-21T12:00", "2026-10-21T14:00", 900, score=900,
                   depart_utc="2026-10-21T09:00:00Z", arrive_utc="2026-10-21T11:00:00Z",
                   depart_tz="Europe/Istanbul", arrive_tz="Europe/London")
        combos = combine_roundtrip([self._out()], [ret], min_stay_hours=24)
        self.assertEqual([c["stay_hours"] for c in combos], [24.0])

    def test_min_stay_uses_the_utc_gap(self):
        # 22 h by instant (08:00Z next day), but the local strings read 24 h.
        ret = _opt("direct", "2026-10-21T10:00", "2026-10-21T12:00", 900, score=900,
                   depart_utc="2026-10-21T07:00:00Z", arrive_utc="2026-10-21T09:00:00Z",
                   depart_tz="Europe/Istanbul", arrive_tz="Europe/London")
        self.assertEqual(combine_roundtrip([self._out()], [ret], min_stay_hours=23), [])

    def test_max_stay_uses_the_utc_gap(self):
        ret = _opt("direct", "2026-10-21T12:00", "2026-10-21T14:00", 900, score=900,
                   depart_utc="2026-10-21T09:00:00Z", arrive_utc="2026-10-21T11:00:00Z")
        # The stay is exactly 24 h by instant: kept at 1 day (inclusive), dropped at 0.5 day.
        self.assertEqual(len(combine_roundtrip([self._out()], [ret], max_stay_days=1)), 1)
        self.assertEqual(combine_roundtrip([self._out()], [ret], max_stay_days=0.5), [])

    def test_legacy_side_without_utc_uses_the_local_strings(self):
        ret = _opt("direct", "2026-10-21T10:00", "2026-10-21T12:00", 900, score=900)  # no UTC fields
        combos = combine_roundtrip([self._out()], [ret])
        self.assertEqual(combos[0]["stay_hours"], 24.0)

    def test_half_a_utc_pair_is_ignored(self):
        ret = _opt("direct", "2026-10-21T12:00", "2026-10-21T14:00", 900, score=900,
                   depart_utc="2026-10-21T09:00:00Z")  # arrive_utc missing: local strings are used
        combos = combine_roundtrip([self._out()], [ret])
        self.assertEqual(combos[0]["stay_hours"], 26.0)

    def test_naive_utc_value_is_not_an_instant(self):
        ret = _opt("direct", "2026-10-21T12:00", "2026-10-21T14:00", 900, score=900,
                   depart_utc="2026-10-21T09:00:00", arrive_utc="2026-10-21T11:00:00")
        combos = combine_roundtrip([self._out()], [ret])
        self.assertEqual(combos[0]["stay_hours"], 26.0)

    def test_utc_pair_works_without_local_strings(self):
        ret = {"kind": "direct", "true_total_try": 900, "score": 900,
               "depart_utc": "2026-10-21T09:00:00Z", "arrive_utc": "2026-10-21T11:00:00Z"}
        combos = combine_roundtrip([self._out()], [ret])
        self.assertEqual(combos[0]["stay_hours"], 24.0)


SIDE_KINDS = ("side_route", "via_separate", "ground", "multi_flight")


class CheapestSideComboTests(unittest.TestCase):
    def test_chosen_before_the_top_n_cut_and_combos_unchanged(self):
        side = _opt("side_route", "2026-10-20T06:00", "2026-10-20T20:00", 500, score=9000)
        outs = [_opt("direct", "2026-10-20T08:00", "2026-10-20T10:00", 1000 + i, score=1100 + i) for i in range(4)]
        rets = [_opt("direct", "2026-10-23T18:00", "2026-10-23T20:00", 1000 + i, score=1100 + i) for i in range(4)]
        before = combine_roundtrip(outs + [side], rets)
        combo = cheapest_side_combo(outs + [side], rets, SIDE_KINDS)
        self.assertIs(combo["outbound"], side)
        self.assertEqual(combo["total_try"], 1500.0)
        self.assertEqual(combo["badges"], [])
        self.assertNotIn(side, [c["outbound"] for c in before])     # cut by top_n = 10
        self.assertEqual(combine_roundtrip(outs + [side], rets), before)

    def test_priced_side_routes_outside_the_side_candidates_cut_are_paired(self):
        # SIDE_CANDIDATES + 1 better-scored direct outbounds push the cheap, slow side route past the cut
        outs = [_opt("direct", "2026-10-20T08:00", "2026-10-20T10:00", 1000 + i, score=1100 + i)
                for i in range(SIDE_CANDIDATES + 1)]
        side = _opt("side_route", "2026-10-20T06:00", "2026-10-20T20:00", 500, score=9000, unknown_price_legs=0)
        unpriced = _opt("side_route", "2026-10-20T06:00", "2026-10-20T20:00", 400, score=9500,
                        unknown_price_legs=1)
        before = combine_roundtrip(outs, [RET_LATE], top_n=100)
        after = combine_roundtrip(outs + [side, unpriced], [RET_LATE], top_n=100)
        self.assertEqual(after, before)             # combine_roundtrip's candidates are not widened
        self.assertEqual(len(after), SIDE_CANDIDATES)
        combo = cheapest_side_combo(outs + [side, unpriced], [RET_LATE], SIDE_KINDS)
        self.assertIs(combo["outbound"], side)
        self.assertEqual(combo["total_try"], 1500.0)

    def test_needs_a_side_route_on_one_side(self):
        self.assertIsNone(cheapest_side_combo([OUT], [RET_LATE], SIDE_KINDS))
        side_return = _opt("ground", "2026-10-23T08:00", "2026-10-23T20:00", 300)
        self.assertIs(cheapest_side_combo([OUT], [RET_LATE, side_return], SIDE_KINDS)["return"], side_return)

    def test_unknown_ticket_prices_are_skipped(self):
        unpriced = _opt("side_route", "2026-10-20T06:00", "2026-10-20T12:00", 300, unknown_price_legs=1)
        legacy = _opt("side_route", "2026-10-20T06:00", "2026-10-20T12:00", 350, price_complete=False)
        priced = _opt("side_route", "2026-10-20T06:00", "2026-10-20T12:00", 700,
                      unknown_price_legs=0, unknown_price_parts=["transfers"])
        combo = cheapest_side_combo([unpriced, legacy, priced], [RET_LATE], SIDE_KINDS)
        self.assertIs(combo["outbound"], priced)

    def test_same_stay_rules_as_combine_roundtrip(self):
        side = _opt("side_route", "2026-10-20T06:00", "2026-10-20T12:00", 500)
        short_stay = _opt("direct", "2026-10-20T20:00", "2026-10-20T22:00", 100)
        self.assertIsNone(cheapest_side_combo([side], [short_stay], SIDE_KINDS, min_stay_hours=24))
        self.assertIsNotNone(cheapest_side_combo([side], [short_stay], SIDE_KINDS))
        self.assertIsNone(cheapest_side_combo([side], [RET_LATE], SIDE_KINDS, max_stay_days=1))


def _reference_cheapest_side_combo(outbound_options, return_options, side_kinds, min_stay_hours=0.0,
                                   max_stay_days=None, time_value_try_per_hour=150.0):
    """Build every pair, sort by (total_try, sort key) and take the first eligible one."""
    kinds = frozenset(side_kinds)
    for _, item in sorted(
            _all_pairs(outbound_options, return_options, min_stay_hours, max_stay_days,
                       time_value_try_per_hour, extra_kinds=kinds),
            key=lambda pair: (pair[1]["combo"]["total_try"], pair[0])):
        combo = item["combo"]
        out, ret = combo["outbound"], combo["return"]
        if out.get("kind") not in kinds and ret.get("kind") not in kinds:
            continue
        if option_price(out) is None or option_price(ret) is None:
            continue
        return combo
    return None


_RANDOM_KINDS = ("direct", "via_single_ticket", "side_route", "ground", "via_separate", "multi_flight")
_BASE = datetime(2026, 10, 20, 0, 0)


def _random_option(rng, day_offset):
    depart = _BASE + timedelta(days=day_offset, hours=rng.randrange(0, 48))
    arrive = depart + timedelta(minutes=rng.choice((60, 90, 120, 300, 720)))
    option = {
        "kind": rng.choice(_RANDOM_KINDS),
        "depart_at": depart.isoformat(),
        "arrive_at": arrive.isoformat(),
        # few distinct prices and scores, some with cents, so totals, scores, stays and labels tie often
        "true_total_try": rng.choice((100, 200, 250, 300, 0.1, 0.2, 100.005, 199.995, 300.3)),
        "duration_mins": rng.choice((60, 120, None)),
    }
    if rng.random() < 0.8:
        option["score"] = rng.choice((1000, 1500, 2000, 1000.004, 999.996))
    roll = rng.random()
    if roll < 0.15:
        option["unknown_price_legs"] = 1
    elif roll < 0.3:
        option["unknown_price_legs"] = 0
    elif roll < 0.4:
        option["price_complete"] = False
    if rng.random() < 0.3:  # an aware UTC pair three hours behind the local strings
        option["depart_utc"] = (depart - timedelta(hours=3)).isoformat() + "+00:00"
        option["arrive_utc"] = (arrive - timedelta(hours=3)).isoformat() + "+00:00"
    if rng.random() < 0.05:
        option["true_total_try"] = None
    return option


class CheapestSideComboReferenceTests(unittest.TestCase):
    def test_matches_building_and_sorting_every_pair(self):
        rng = random.Random(20261204)
        found = 0
        for case in range(400):
            outs = [_random_option(rng, 0) for _ in range(rng.randrange(0, 45))]
            rets = [_random_option(rng, rng.choice((0, 1, 2))) for _ in range(rng.randrange(0, 45))]
            if rng.random() < 0.3:
                rets.extend(rng.sample(rets, min(len(rets), 3)))  # the same dict twice on one side
            kinds = rng.choice((SIDE_KINDS, ("side_route",), ("ground", "via_separate"), ()))
            kwargs = {
                "min_stay_hours": rng.choice((0, 0, 5, 24, -3, None)),
                "max_stay_days": rng.choice((None, None, 1, 2.5)),
                "time_value_try_per_hour": rng.choice((150.0, 0.0, 333.3)),
            }
            expected = _reference_cheapest_side_combo(outs, rets, kinds, **kwargs)
            actual = cheapest_side_combo(outs, rets, kinds, **kwargs)
            with self.subTest(case=case):
                if expected is None:
                    self.assertIsNone(actual)
                    continue
                found += 1
                self.assertIs(actual["outbound"], expected["outbound"])
                self.assertIs(actual["return"], expected["return"])
                self.assertEqual(actual, expected)
        self.assertGreater(found, 100)  # the comparison is not vacuous

    def test_ties_go_to_the_reference_order(self):
        a = _opt("side_route", "2026-10-20T06:00", "2026-10-20T12:00", 500, score=900)
        b = _opt("side_route", "2026-10-20T06:00", "2026-10-20T12:00", 500, score=900)
        r1 = _opt("direct", "2026-10-23T18:00", "2026-10-23T20:00", 1000, score=1100)
        r2 = _opt("direct", "2026-10-23T18:00", "2026-10-23T20:00", 1000, score=1100)
        for outs, rets in (([a, b], [r1, r2]), ([b, a], [r2, r1])):
            combo = cheapest_side_combo(outs, rets, SIDE_KINDS)
            expected = _reference_cheapest_side_combo(outs, rets, SIDE_KINDS)
            self.assertIs(combo["outbound"], outs[0])
            self.assertIs(combo["return"], rets[0])
            self.assertEqual(combo, expected)

    def test_500_side_routes_per_side_is_fast(self):
        rng = random.Random(7)

        def side(day_offset):
            depart = _BASE + timedelta(days=day_offset, hours=rng.randrange(0, 72))
            return _opt(rng.choice(SIDE_KINDS), depart.isoformat(), (depart + timedelta(hours=8)).isoformat(),
                        round(rng.uniform(300, 5000), 2), score=round(rng.uniform(1000, 9000), 2),
                        unknown_price_legs=0)

        outs = [side(0) for _ in range(500)]
        rets = [side(2) for _ in range(500)]
        started = time.perf_counter()
        combo = cheapest_side_combo(outs, rets, SIDE_KINDS, min_stay_hours=24)
        elapsed = time.perf_counter() - started
        self.assertIsNotNone(combo)
        self.assertLess(elapsed, 0.5)
        self.assertEqual(combo, _reference_cheapest_side_combo(outs, rets, SIDE_KINDS, min_stay_hours=24))


if __name__ == "__main__":
    unittest.main()
