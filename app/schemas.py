from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class SignalStub(BaseModel):
    strategy: str | None = None
    symbol: str | None = None
    exchange: str | None = None
    action: str | None = None
    quantity: int | None = None
    price: float | None = None
    alert_id: str | None = None


class ParsedSignal(BaseModel):
    strategy: str
    symbol: str
    exchange: str
    action: Literal["BUY", "SELL", "EXIT"]
    quantity: int
    price: float | None = None
    time: str | None = None
    alert_id: str | None = None
    raw_payload: dict[str, Any]


class WebhookResponse(BaseModel):
    success: bool
    status: str
    message: str
    signal_id: int
    order_id: int | None = None
    broker_order_id: str | None = None


class ExitPositionRequest(BaseModel):
    symbol: str = Field(..., min_length=1)
    exchange: str = Field(default="MCX")
    price: float | None = None


class SignalRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    received_at: datetime
    alert_id: str | None
    strategy: str | None
    symbol: str | None
    exchange: str | None
    action: str | None
    price: float | None
    quantity: int | None
    status: str
    rejection_reason: str | None
    raw_payload: dict[str, Any]


class OrderRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    signal_id: int | None
    client_order_id: str
    broker: str
    mode: str
    symbol: str
    exchange: str
    action: str
    quantity: int
    filled_quantity: int
    remaining_quantity: int
    order_type: str
    requested_price: float | None
    average_fill_price: float | None
    slippage_pct: float | None
    broker_order_id: str | None
    broker_status: str | None
    status: str
    rejection_reason: str | None
    response_json: dict[str, Any]
    created_at: datetime
    last_update_at: datetime
    last_reconciled_at: datetime | None
    retry_count: int


class TradeRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    signal_id: int | None
    entry_order_id: int | None
    exit_order_id: int | None
    strategy: str | None
    symbol: str
    exchange: str
    side: str
    quantity: int
    filled_quantity: int
    broker_position_quantity: int
    status: str
    entry_price: float | None
    exit_price: float | None
    pnl: float
    broker_trade_id: str | None
    is_orphaned: bool
    origin: str
    reconciliation_note: str | None
    opened_at: datetime
    closed_at: datetime | None
    last_reconciled_at: datetime | None


class PositionRead(BaseModel):
    symbol: str
    exchange: str
    side: str
    quantity: int
    average_entry_price: float | None
    opened_trade_ids: list[int]
    source: str = "database"


class HealthResponse(BaseModel):
    status: str
    broker: str
    mode: str
    live_orders_enabled: bool
    database: str
    broker_heartbeat_healthy: bool
    circuit_breaker_state: str
    circuit_breaker_reason: str | None
    startup_recovery_complete: bool
    last_reconciliation_at: datetime | None
    order_feed_enabled: bool
    timestamp: datetime
