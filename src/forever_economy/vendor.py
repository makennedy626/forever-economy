"""Replay observed vendor trades and price exact stacks using integer copper."""

from dataclasses import dataclass

from .fields import integer


@dataclass(frozen=True)
class VendorMargin:
    cost: int
    proceeds: int
    profit: int
    max_stack_buyout: int
    meets_margin: bool


def vendor_margin(
    stack: int, buyout: int, sell_unit: int, *, reserve_per_unit: int, max_buy_percent: int
) -> VendorMargin:
    """Apply the two client vendorflip limits to a whole purchasable lot."""
    integer(stack, "stack size", 1)
    integer(buyout, "stack buyout", 1)
    integer(sell_unit, "NPC unit payout")
    integer(reserve_per_unit, "minimum unit profit")
    integer(max_buy_percent, "maximum percent of proceeds")
    if max_buy_percent > 100:
        raise ValueError("maximum buy percentage must be within 0–100")
    proceeds = stack * sell_unit
    ceiling = max(0, min(proceeds * max_buy_percent // 100, proceeds - stack * reserve_per_unit))
    return VendorMargin(
        buyout, proceeds, proceeds - buyout, ceiling, buyout <= ceiling and proceeds > buyout
    )
