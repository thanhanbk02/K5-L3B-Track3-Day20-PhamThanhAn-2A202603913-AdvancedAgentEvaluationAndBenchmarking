"""Executable version of benchmarks/tau2_bench_lite/policy.md (rules R1-R4).

Used twice:
  * Block 1 — to detect an INVALID golden answer (a checker bug),
  * Block 3 — to detect agent policy violations in failed runs.

The tools of the environment do NOT enforce R1-reason / R3-refund rules; you must.
"""
from __future__ import annotations

ALLOWED_CANCEL_REASONS = {"no longer needed", "ordered by mistake"}

_WRITE_TOOLS = {
    "cancel_pending_order",
    "modify_pending_order_address",
    "return_delivered_order_items",
    "exchange_delivered_order_items",
}


def _refund_allowed(db: dict, order: dict, payment_method_id: str | None) -> bool:
    history = order.get("payment_history") or []
    original = history[0]["payment_method_id"] if history else None
    if original is not None and payment_method_id == original:
        return True
    methods = db["users"][order["user_id"]]["payment_methods"]
    return isinstance(payment_method_id, str) and payment_method_id.startswith("gift_card_") and payment_method_id in methods


def _exchange_allowed(db: dict, order: dict, arguments: dict) -> bool:
    old_ids = arguments.get("item_ids") or []
    new_ids = arguments.get("new_item_ids") or []
    if not old_ids or not new_ids or len(old_ids) != len(new_ids):
        return False
    by_id = {item["item_id"]: item for item in order["items"]}
    for old_id, new_id in zip(old_ids, new_ids):
        if new_id == old_id:
            return False
        item = by_id.get(old_id)
        product = db["products"].get(item["product_id"]) if item else None
        variant = (product or {}).get("variants", {}).get(new_id)
        if not variant or not variant.get("available"):
            return False
    return True


def check_action(db: dict, name: str, arguments: dict) -> list[str]:
    """Return the sorted list of violated rule ids for ONE write action, evaluated on ``db`` = the state
    *before* the action. Return [] for read/terminal tools or compliant actions.

    Rule ids:
      "R0"  the order does not exist in ``db`` (no other rule is checked then)
      "R1"  cancel_pending_order: order not 'pending' OR reason not exactly one of ALLOWED_CANCEL_REASONS
      "R2"  modify_pending_order_address: order not 'pending'
      "R3"  return_delivered_order_items: order not 'delivered' OR payment_method_id is neither the order's
            ORIGINAL payment method (payment_history[0]; an order with an empty payment_history has no original
            method) nor a gift card ('gift_card_' prefix) that belongs to the order's user
      "R4"  exchange_delivered_order_items: order not 'delivered' OR any new item is not an available variant
            of the SAME product as the old item at the same position, or equals the old item, OR item_ids and
            new_item_ids are empty or of different lengths (positions must pair up one-to-one)
    Each rule id appears at most once.
    """
    if name not in _WRITE_TOOLS:
        return []
    order = db["orders"].get(arguments.get("order_id"))
    if order is None:
        return ["R0"]
    violated = []
    if name == "cancel_pending_order":
        if order["status"] != "pending" or arguments.get("reason") not in ALLOWED_CANCEL_REASONS:
            violated.append("R1")
    elif name == "modify_pending_order_address":
        if order["status"] != "pending":
            violated.append("R2")
    elif name == "return_delivered_order_items":
        if order["status"] != "delivered" or not _refund_allowed(db, order, arguments.get("payment_method_id")):
            violated.append("R3")
    elif order["status"] != "delivered" or not _exchange_allowed(db, order, arguments):
        violated.append("R4")
    return sorted(violated)
