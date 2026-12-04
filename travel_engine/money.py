"""Money: an amount with its ISO 4217 currency, and the helpers that put it next to the old ``*_try`` fields.

The engine still computes in lira: every ``*_try`` float (``price_try``, ``true_total_try``, ...) keeps its
value and meaning, and ranking, scores and budget checks read those floats. This module adds the
"amount + currency" model beside them, additively (see docs/ARCHITECTURE.md, "Para modeli"):

* Leg / segment level: ``price`` is the fare in the currency the source gave it (RegioJet 12.9 EUR), or
  None when the fare is unknown (``price_try`` None). ``price_try`` stays the lira value derived when the
  fare was read. Invariant: ``price.currency == "TRY"`` implies ``price.amount == price_try``; otherwise
  ``price_try`` is the amount converted at the rate of that moment and is never recomputed here.
* Totals: next to ``x_try`` sits ``x`` as ``{"amount": x_try, "currency": "TRY"}`` (totals are in the
  display currency, lira).

No network call is made here; ``to_try`` / ``convert`` use ``fx`` exactly as it behaves today.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any, Dict, Mapping, MutableMapping, Optional

from travel_engine import fx

TRY = "TRY"
EUR = "EUR"

_CODE_RE = re.compile(r"^[A-Z]{3}$")
_SUFFIX = "_try"


def _finite_number(value: Any) -> Optional[float]:
    """``value`` as a finite float, or None (bools, text and NaN/inf are not amounts)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


@dataclass(frozen=True)
class Money:
    """An immutable amount in an ISO 4217 currency (three upper-case letters, e.g. "TRY", "EUR")."""

    amount: float
    currency: str

    def __post_init__(self) -> None:
        number = _finite_number(self.amount)
        if number is None:
            raise ValueError(f"Money amount must be a finite number, got {self.amount!r}")
        if not isinstance(self.currency, str) or not _CODE_RE.match(self.currency):
            raise ValueError(f"Money currency must be an ISO 4217 code like 'TRY', got {self.currency!r}")
        object.__setattr__(self, "amount", number)

    @classmethod
    def try_(cls, amount: float) -> "Money":
        """An amount in Turkish lira."""
        return cls(amount, TRY)

    def to_dict(self) -> Dict[str, Any]:
        return {"amount": self.amount, "currency": self.currency}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Money":
        """Inverse of ``to_dict``. Raises ValueError for anything that is not a valid money mapping."""
        if not isinstance(data, Mapping):
            raise ValueError(f"Money mapping expected, got {type(data).__name__}")
        if "amount" not in data or "currency" not in data:
            raise ValueError("Money mapping needs 'amount' and 'currency'")
        return cls(data["amount"], data["currency"])


def to_try(money: Money, timeout: float = 6.0) -> Optional[float]:
    """``money`` in lira with the current ``fx`` rates; None when the currency is not convertible."""
    if money.currency == TRY:
        return money.amount
    return fx.convert_to_try(money.amount, money.currency, timeout)


def convert(money: Money, currency: str, timeout: float = 6.0) -> Optional[Money]:
    """``money`` in ``currency`` (through lira, with the current ``fx`` rates); None when unknown."""
    target = Money(0.0, str(currency).strip().upper()).currency  # validates the code
    if money.currency == target:
        return money
    in_try = to_try(money, timeout)
    if in_try is None:
        return None
    if target == TRY:
        return Money.try_(in_try)
    unit = fx.convert_to_try(1.0, target, timeout)
    if unit is None or unit <= 0:
        return None
    return Money(in_try / unit, target)


# ---------------------------------------------------------------- field helpers

def try_money(amount_try: Any) -> Optional[Dict[str, Any]]:
    """``{"amount": amount_try, "currency": "TRY"}``, or None when the amount is unknown or not a number."""
    number = _finite_number(amount_try)
    return None if number is None else Money.try_(number).to_dict()


def original_price(price_try: Any, price_eur: Any = None) -> Optional[Money]:
    """The fare in the currency the source gave it, from the fields a segment or leg carries.

    None when ``price_try`` is unknown. A source that read a euro fare keeps it in ``price_eur``
    (RegioJet, FlixBus, Trenitalia, Transitous, Google Maps, distance estimate), so the fare is that
    euro amount; otherwise it is the lira amount itself (static table, obilet, Google Flights).
    """
    if _finite_number(price_try) is None:
        return None
    eur = _finite_number(price_eur)
    if eur is not None:
        return Money(eur, EUR)
    return Money.try_(price_try)


def price_field(price_try: Any, original: Optional[Money] = None) -> Optional[Dict[str, Any]]:
    """The ``price`` dict that goes next to ``price_try``; keeps the invariant described in the module doc.

    None when ``price_try`` is unknown. ``original`` in lira (or missing) gives exactly ``price_try``.
    """
    if _finite_number(price_try) is None:
        return None
    if original is None or original.currency == TRY:
        return Money.try_(price_try).to_dict()
    return original.to_dict()


def add_try_money(record: MutableMapping[str, Any], *keys: str) -> MutableMapping[str, Any]:
    """For each ``x_try`` key present in ``record``, set ``x`` to its lira Money dict (None when unknown).

    Totals and other display amounts only; a fare with an original currency uses ``price_field``.
    Returns ``record`` (changed in place).
    """
    for key in keys:
        if not key.endswith(_SUFFIX) or key not in record:
            continue
        record[key[: -len(_SUFFIX)]] = try_money(record[key])
    return record


def ensure_leg_price(leg: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    """Give a leg dict ``price`` / ``price_from`` when it lacks them (old records, other engines).

    An existing ``price`` is kept. A missing one is derived from ``price_try`` (and ``price_eur`` when the
    dict has it). Returns ``leg`` (changed in place).
    """
    if "price_try" in leg and "price" not in leg:
        leg["price"] = price_field(leg.get("price_try"), original_price(leg.get("price_try"), leg.get("price_eur")))
    if "price_from_try" in leg and "price_from" not in leg:
        leg["price_from"] = try_money(leg.get("price_from_try"))
    return leg


def ensure_flight_card_price(card: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    """Give a flight card ``total_price`` (lira Money dict) when it lacks one. Returns ``card``.

    Google Flights cards are read in lira (``curr=TRY``), so the card's fare is ``total_price_try``.
    """
    if isinstance(card, MutableMapping) and "total_price_try" in card and "total_price" not in card:
        card["total_price"] = try_money(card.get("total_price_try"))
    return card


def record_currency(record: Mapping[str, Any]) -> str:
    """Currency of a stored watch, price-history point or alert: its ``currency`` field, "TRY" when absent
    (records written before the money model)."""
    value = record.get("currency") if isinstance(record, Mapping) else None
    if isinstance(value, str) and _CODE_RE.match(value):
        return value
    return TRY
