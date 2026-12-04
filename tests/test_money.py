"""Money model (travel_engine/money.py): the Money type and its field helpers.

No network: ``fx`` lookups are patched with fixed rates.
"""

import math
import unittest
from unittest import mock

from travel_engine import fx
from travel_engine import money
from travel_engine.money import (
    Money,
    add_try_money,
    convert,
    ensure_flight_card_price,
    ensure_leg_price,
    original_price,
    price_field,
    record_currency,
    to_try,
    try_money,
)


class MoneyTypeTests(unittest.TestCase):
    def test_valid_money_keeps_amount_as_float_and_currency(self):
        m = Money(12, "EUR")
        self.assertEqual(m.amount, 12.0)
        self.assertIsInstance(m.amount, float)
        self.assertEqual(m.currency, "EUR")

    def test_currency_must_be_three_upper_case_letters(self):
        for bad in ("eur", "EU", "EURO", "", "E1R", None, 978):
            with self.subTest(currency=bad):
                with self.assertRaises(ValueError):
                    Money(1.0, bad)

    def test_amount_must_be_a_finite_number(self):
        for bad in (float("nan"), float("inf"), -float("inf"), "12", None, True):
            with self.subTest(amount=bad):
                with self.assertRaises(ValueError):
                    Money(bad, "TRY")

    def test_negative_and_zero_amounts_are_allowed(self):
        self.assertEqual(Money(-5.5, "TRY").amount, -5.5)  # e.g. a difference against a baseline
        self.assertEqual(Money(0, "TRY").amount, 0.0)

    def test_money_is_immutable_and_hashable(self):
        m = Money(1.0, "TRY")
        with self.assertRaises(Exception):
            m.amount = 2.0  # type: ignore[misc]
        self.assertEqual(len({Money(1.0, "TRY"), Money(1, "TRY")}), 1)

    def test_try_constructor(self):
        self.assertEqual(Money.try_(1250.5), Money(1250.5, "TRY"))

    def test_to_dict_and_from_dict_round_trip(self):
        m = Money(12.9, "EUR")
        self.assertEqual(m.to_dict(), {"amount": 12.9, "currency": "EUR"})
        self.assertEqual(Money.from_dict(m.to_dict()), m)

    def test_from_dict_rejects_malformed_mappings(self):
        for bad in ({"amount": 1.0}, {"currency": "TRY"}, {"amount": "x", "currency": "TRY"},
                    {"amount": 1.0, "currency": "try"}, [1.0, "TRY"], None):
            with self.subTest(data=bad):
                with self.assertRaises(ValueError):
                    Money.from_dict(bad)


class ConversionTests(unittest.TestCase):
    """to_try / convert use fx's current behaviour; the rates are fixed here (no network)."""

    def setUp(self):
        fx._reset_for_tests()
        self.addCleanup(fx._reset_for_tests)
        rates = {"TRY": 50.0, "CZK": 25.0, "HUF": 400.0, "PLN": 4.0}
        patches = [
            mock.patch.object(fx, "get_eur_try_rate", return_value=(50.0, "test", False)),
            mock.patch.object(fx, "_current_rates", return_value=(rates, "test", False)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_to_try_with_fixed_rate(self):
        self.assertEqual(to_try(Money(12.9, "EUR")), 12.9 * 50.0)
        self.assertEqual(to_try(Money(100.0, "CZK")), 100.0 / 25.0 * 50.0)
        self.assertEqual(to_try(Money(640.0, "TRY")), 640.0)

    def test_to_try_unknown_currency_is_none(self):
        self.assertIsNone(to_try(Money(10.0, "USD")))

    def test_convert(self):
        self.assertEqual(convert(Money(10.0, "EUR"), "TRY"), Money(500.0, "TRY"))
        self.assertEqual(convert(Money(500.0, "TRY"), "EUR"), Money(10.0, "EUR"))
        eur = Money(3.0, "EUR")
        self.assertIs(convert(eur, "eur"), eur)  # same currency: unchanged
        self.assertIsNone(convert(Money(10.0, "USD"), "TRY"))
        self.assertIsNone(convert(Money(10.0, "TRY"), "USD"))
        with self.assertRaises(ValueError):
            convert(Money(10.0, "TRY"), "lira")


class EnvRateTests(unittest.TestCase):
    def test_env_override_is_used_without_a_network_call(self):
        fx._reset_for_tests()
        self.addCleanup(fx._reset_for_tests)
        with mock.patch.dict("os.environ", {fx.ENV_VAR: "54"}), \
                mock.patch.object(fx, "_fetch", side_effect=AssertionError("network")):
            self.assertEqual(to_try(Money(2.0, "EUR")), 108.0)
            self.assertEqual(to_try(Money(7.0, "TRY")), 7.0)


class FieldHelperTests(unittest.TestCase):
    def test_try_money(self):
        self.assertEqual(try_money(1500), {"amount": 1500.0, "currency": "TRY"})
        self.assertEqual(try_money(-12.5), {"amount": -12.5, "currency": "TRY"})
        for unknown in (None, float("nan"), float("inf"), "x", True):
            with self.subTest(value=unknown):
                self.assertIsNone(try_money(unknown))

    def test_original_price_prefers_the_euro_fare(self):
        self.assertEqual(original_price(645.0, 12.9), Money(12.9, "EUR"))
        self.assertEqual(original_price(840.0, None), Money(840.0, "TRY"))
        self.assertIsNone(original_price(None, 12.9))  # unknown TRY price: unknown price

    def test_price_field_invariant(self):
        # Original in TRY (or none): amount is exactly price_try
        self.assertEqual(price_field(840.0), {"amount": 840.0, "currency": "TRY"})
        self.assertEqual(price_field(840.0, Money(840.0, "TRY")), {"amount": 840.0, "currency": "TRY"})
        # Original in EUR: kept as is, price_try is not recomputed
        self.assertEqual(price_field(645.0, Money(12.9, "EUR")), {"amount": 12.9, "currency": "EUR"})
        self.assertIsNone(price_field(None, Money(12.9, "EUR")))

    def test_add_try_money_adds_unsuffixed_twins(self):
        option = {"true_total_try": 4200.0, "total_try": None, "rank_total_try": 1.0}
        self.assertIs(add_try_money(option, "true_total_try", "total_try", "missing_try", "score"), option)
        self.assertEqual(option["true_total"], {"amount": 4200.0, "currency": "TRY"})
        self.assertIsNone(option["total"])
        self.assertNotIn("missing", option)
        self.assertNotIn("rank_total", option)
        self.assertEqual(option["true_total_try"], 4200.0)  # untouched

    def test_ensure_leg_price_for_legs_without_money(self):
        leg = ensure_leg_price({"price_try": 300.0, "price_from_try": None})
        self.assertEqual(leg["price"], {"amount": 300.0, "currency": "TRY"})
        self.assertIsNone(leg["price_from"])
        eur = ensure_leg_price({"price_try": 645.0, "price_eur": 12.9})
        self.assertEqual(eur["price"], {"amount": 12.9, "currency": "EUR"})
        self.assertIsNone(ensure_leg_price({"price_try": None})["price"])
        kept = ensure_leg_price({"price_try": 645.0, "price": {"amount": 12.9, "currency": "EUR"}})
        self.assertEqual(kept["price"], {"amount": 12.9, "currency": "EUR"})

    def test_ensure_flight_card_price(self):
        card = ensure_flight_card_price({"total_price_try": 2850.0})
        self.assertEqual(card["total_price"], {"amount": 2850.0, "currency": "TRY"})
        self.assertEqual(card["total_price_try"], 2850.0)
        self.assertNotIn("total_price", ensure_flight_card_price({"airline": "x"}))

    def test_record_currency_defaults_to_try(self):
        self.assertEqual(record_currency({}), "TRY")
        self.assertEqual(record_currency({"currency": None}), "TRY")
        self.assertEqual(record_currency({"currency": "EUR"}), "EUR")
        self.assertEqual(money.TRY, "TRY")
        self.assertTrue(math.isclose(Money.try_(1).amount, 1.0))


if __name__ == "__main__":
    unittest.main()
