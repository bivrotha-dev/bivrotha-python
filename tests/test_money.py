import pytest

from bivrotha import money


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
