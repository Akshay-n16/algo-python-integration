from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.config import Settings
from app.schemas import ParsedSignal, SignalStub


@dataclass
class SignalParseError(Exception):
    reason: str
    stub: SignalStub

    def __str__(self) -> str:
        return self.reason


def extract_signal_stub(payload: dict[str, Any]) -> SignalStub:
    quantity_value = payload.get("quantity")
    quantity: int | None = None
    if quantity_value is not None:
        try:
            quantity = int(quantity_value)
        except (TypeError, ValueError):
            quantity = None

    price_value = payload.get("price")
    price: float | None = None
    if price_value not in (None, ""):
        try:
            price = float(price_value)
        except (TypeError, ValueError):
            price = None

    return SignalStub(
        strategy=_clean_string(payload.get("strategy")),
        symbol=_clean_string(payload.get("symbol"), uppercase=True),
        exchange=_clean_string(payload.get("exchange"), uppercase=True),
        action=_clean_string(payload.get("action"), uppercase=True),
        quantity=quantity,
        price=price,
        alert_id=_clean_string(payload.get("alert_id")),
    )


def parse_tradingview_payload(payload: dict[str, Any], settings: Settings) -> ParsedSignal:
    stub = extract_signal_stub(payload)

    if not isinstance(payload, dict):
        raise SignalParseError("Payload must be a JSON object", stub)

    secret = _clean_string(payload.get("secret"))
    if not secret or secret != settings.webhook_secret:
        raise SignalParseError("Invalid webhook secret", stub)

    if not stub.strategy:
        raise SignalParseError("Missing strategy", stub)
    if not stub.symbol:
        raise SignalParseError("Missing symbol", stub)
    if not stub.exchange:
        raise SignalParseError("Missing exchange", stub)

    if stub.action not in {"BUY", "SELL", "EXIT"}:
        raise SignalParseError("Unknown action", stub)

    if stub.quantity is None or stub.quantity <= 0:
        raise SignalParseError("Invalid quantity", stub)

    return ParsedSignal(
        strategy=stub.strategy,
        symbol=stub.symbol,
        exchange=stub.exchange,
        action=stub.action,
        quantity=stub.quantity,
        price=stub.price,
        time=_clean_string(payload.get("time")),
        alert_id=stub.alert_id,
        raw_payload=payload,
    )


def _clean_string(value: Any, uppercase: bool = False) -> str | None:
    if value is None:
        return None
    result = str(value).strip()
    if not result:
        return None
    return result.upper() if uppercase else result
