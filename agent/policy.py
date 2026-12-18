from __future__ import annotations

from dataclasses import dataclass
from typing import Any

MAX_PRICE_CHANGE_PCT = 0.30


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    decision: str  # "allow" | "ask" | "block"
    reason: str


def check_price_update(product: dict[str, Any], new_price: float) -> PolicyDecision:
    """Validate a proposed price change against hardcoded safety rules."""
    current_price = float(product["price"])
    unit_cost = float(product["unit_cost"])
    stock = int(product["stock"])

    if new_price <= 0:
        return PolicyDecision(False, "block", f"Price must be positive (got {new_price}).")

    if new_price < unit_cost:
        return PolicyDecision(
            False,
            "block",
            f"Blocked: new price ${new_price:.2f} is below unit_cost ${unit_cost:.2f}.",
        )

    pct_change = abs(new_price - current_price) / current_price
    if pct_change > MAX_PRICE_CHANGE_PCT:
        return PolicyDecision(
            False,
            "block",
            f"Blocked: price change of {pct_change:.1%} exceeds 30% single-step limit "
            f"(${current_price:.2f} -> ${new_price:.2f}).",
        )

    if new_price < current_price and stock == 0:
        return PolicyDecision(
            False,
            "block",
            f"Blocked: cannot discount out-of-stock product (stock == 0, "
            f"${current_price:.2f} -> ${new_price:.2f}).",
        )

    return PolicyDecision(
        True,
        "ask",
        f"Policy passed (${current_price:.2f} -> ${new_price:.2f}); requires human approval.",
    )


def check_status_update(product: dict[str, Any], new_status: str) -> PolicyDecision:
    if new_status not in {"active", "hidden"}:
        return PolicyDecision(False, "block", f"Invalid status '{new_status}'.")
    return PolicyDecision(
        True,
        "ask",
        f"Policy passed (status '{product['status']}' -> '{new_status}'); requires human approval.",
    )


def check_restock_order(product: dict[str, Any], quantity: int) -> PolicyDecision:
    max_restock = int(product.get("supplier_max_restock", 0))
    if quantity <= 0:
        return PolicyDecision(False, "block", "Restock quantity must be positive.")
    if max_restock and quantity > max_restock:
        return PolicyDecision(
            False,
            "block",
            f"Blocked: quantity {quantity} exceeds supplier_max_restock ({max_restock}).",
        )
    return PolicyDecision(
        True,
        "ask",
        f"Policy passed (restock {quantity} units); requires human approval.",
    )