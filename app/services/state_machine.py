from __future__ import annotations

ORDER_PENDING = "PENDING"
ORDER_PLACED = "PLACED"
ORDER_PARTIAL = "PARTIAL"
ORDER_FILLED = "FILLED"
ORDER_REJECTED = "REJECTED"

TRADE_PENDING = "PENDING"
TRADE_PLACED = "PLACED"
TRADE_FILLED = "FILLED"
TRADE_PARTIAL = "PARTIAL"
TRADE_CLOSED = "CLOSED"
TRADE_REJECTED = "REJECTED"

ACTIVE_ORDER_STATES = {ORDER_PENDING, ORDER_PLACED, ORDER_PARTIAL}
ACTIVE_ENTRY_ORDER_STATES = {ORDER_PENDING, ORDER_PLACED, ORDER_PARTIAL, ORDER_FILLED}
ACTIVE_TRADE_STATES = {TRADE_PENDING, TRADE_PLACED, TRADE_PARTIAL, TRADE_FILLED}
OPEN_POSITION_TRADE_STATES = {TRADE_PARTIAL, TRADE_FILLED}


def map_broker_order_status(raw_status: str | None, *, filled_quantity: int, requested_quantity: int) -> str:
    status = (raw_status or "").strip().lower()
    if status in {"rejected", "cancelled", "canceled", "failed"}:
        return ORDER_REJECTED
    if status in {"complete", "completed", "traded", "filled", "executed"}:
        if 0 < filled_quantity < requested_quantity:
            return ORDER_PARTIAL
        return ORDER_FILLED
    if status in {"partial", "partially traded", "partially_filled"}:
        return ORDER_PARTIAL
    if status in {"open", "pending", "placed", "trigger pending", "put order req received"}:
        return ORDER_PLACED
    if 0 < filled_quantity < requested_quantity:
        return ORDER_PARTIAL
    if filled_quantity >= requested_quantity and requested_quantity > 0:
        return ORDER_FILLED
    return ORDER_PENDING
