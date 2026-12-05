import pytest

from forever_economy.vendor import vendor_margin


@pytest.mark.parametrize(
    ("stack", "buyout", "unit", "reserve", "cap", "profit", "ceiling", "meets"),
    [
        (3, 60, 24, 0, 90, 12, 64, True),
        (1, 24, 24, 0, 100, 0, 24, False),
        (1, 25, 24, 0, 100, -1, 24, False),
        (3, 60, 24, 50, 90, 12, 0, False),
        (3, 299, 111, 0, 90, 34, 299, True),
        (3, 300, 111, 0, 90, 33, 299, False),
        (2, 100, 100, 50, 90, 100, 100, True),
        (2, 101, 100, 50, 90, 99, 100, False),
    ],
)
def test_exact_whole_lot_thresholds(stack, buyout, unit, reserve, cap, profit, ceiling, meets):
    margin = vendor_margin(stack, buyout, unit, reserve_per_unit=reserve, max_buy_percent=cap)
    assert margin.profit == profit
    assert margin.max_stack_buyout == ceiling
    assert margin.meets_margin is meets
