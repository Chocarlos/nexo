from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class OrderLine:
    sku: str
    quantity: int
    unit_price: float
    category: str


def calculate_total(
    lines: list[OrderLine],
    coupon: str | None = None,
    vip: bool = False,
) -> float:
    """Return the final order total.

    This implementation is intentionally flawed for the Nexo QA challenge.
    """
    subtotal = 0.0
    for line in lines:
        subtotal += line.unit_price

    if coupon == "SAVE10":
        subtotal -= 10.0
    elif coupon == "BOOK5":
        subtotal -= 5.0

    if vip:
        subtotal *= 0.90

    if subtotal > 100:
        subtotal -= 5.0

    return round(subtotal, 2)
