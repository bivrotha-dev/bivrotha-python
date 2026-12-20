import json
import pathlib

import pytest

from bivrotha import money, units


def test_money_rounds_to_the_minor_unit():
    assert money(12.3, "eur") == {"amount": "12.30", "currency": "EUR"}
    assert money(1500, "JPY") == {"amount": "1500", "currency": "JPY"}
    assert money("-0.5", "usd") == {"amount": "-0.5", "currency": "USD"}


@pytest.mark.parametrize(
    "amount,currency", [("ten", "USD"), (1, "dollars"), (float("nan"), "USD"), (True, "USD")]
)
def test_money_rejects(amount, currency):
    with pytest.raises(ValueError):
        money(amount, currency)


# EV-54: the shared vectors every SDK's units() must reproduce.
_FIX = next(p for p in (pathlib.Path(__file__).parents[1] / "testdata/conformance.json",
                        pathlib.Path(__file__).parents[2] / "conformance.json") if p.exists())
_UNITS = json.loads(_FIX.read_text())["unitsHelper"]["cases"]


@pytest.mark.parametrize("c", _UNITS, ids=[c["name"] for c in _UNITS])
def test_units_conformance(c):
    if c.get("throws"):
        with pytest.raises(ValueError):
            units(c["amount"], c["unit"])
    else:
        assert units(c["amount"], c["unit"]) == c["expect"]


def test_units_rejects_a_bool_and_a_non_finite_number():
    for bad in (True, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            units(bad, "PTS")
    assert units(12.0, "pts") == {"amount": "12", "unit": "PTS"}
    assert units(7, " pts ") == {"amount": "7", "unit": "PTS"}
