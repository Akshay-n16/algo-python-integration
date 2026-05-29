from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from app.config import Settings
from app.services.kotak_auth import KotakAuthError, KotakAuthService
from app.services.retry import retry_sync
from app.services.state_machine import ORDER_FILLED, map_broker_order_status
from app.utils.logging import get_logger

logger = get_logger(__name__)


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class KotakOrderError(Exception):
    """Raised when order placement or broker queries fail."""


@dataclass
class OrderResult:
    client_order_id: str
    broker_order_id: str
    status: str
    order_type: str
    response: dict[str, Any]
    broker_status: str | None
    filled_quantity: int
    remaining_quantity: int
    average_fill_price: float | None
    rejection_reason: str | None
    slippage_pct: float | None


class KotakOrderService:
    def __init__(self, settings: Settings, auth_service: KotakAuthService) -> None:
        self.settings = settings
        self.auth_service = auth_service

    def place_market_order(
        self,
        symbol: str,
        exchange: str,
        transaction_type: str,
        quantity: int,
        *,
        client_order_id: str,
        reference_price: float | None = None,
    ) -> OrderResult:
        if self.settings.trading_mode == "paper":
            return self._paper_result(symbol, exchange, transaction_type, quantity, "MKT", None, client_order_id=client_order_id)

        slippage_pct = self._validate_slippage(symbol, exchange, transaction_type, requested_price=reference_price)
        client = self._client()
        try:
            response = retry_sync(
                lambda: client.place_order(
                    exchange_segment=self._map_exchange_segment(exchange),
                    product=self.settings.kotak_product,
                    price="0",
                    order_type="MKT",
                    quantity=str(quantity),
                    validity=self.settings.kotak_validity,
                    trading_symbol=symbol,
                    transaction_type=transaction_type,
                    amo=self.settings.kotak_amo,
                    disclosed_quantity="0",
                    market_protection=str(self.settings.max_slippage_pct),
                    pf="N",
                    trigger_price="0",
                    tag=client_order_id,
                ),
                attempts=self.settings.max_retry_attempts,
                base_delay_seconds=self.settings.retry_base_delay_seconds,
                max_delay_seconds=self.settings.retry_max_delay_seconds,
            )
        except Exception as exc:  # pragma: no cover - broker runtime path
            raise KotakOrderError(f"Kotak market order failed: {exc}") from exc

        broker_status = self._extract_broker_status(response)
        filled_quantity = self._extract_filled_quantity(response)
        internal_status = map_broker_order_status(broker_status, filled_quantity=filled_quantity, requested_quantity=quantity)
        return OrderResult(
            client_order_id=client_order_id,
            broker_order_id=self._extract_broker_order_id(response),
            status=internal_status,
            order_type="MKT",
            response={"raw": _json_safe(response)},
            broker_status=broker_status,
            filled_quantity=filled_quantity,
            remaining_quantity=max(quantity - filled_quantity, 0),
            average_fill_price=self._extract_average_fill_price(response),
            rejection_reason=self._extract_rejection_reason(response),
            slippage_pct=slippage_pct,
        )

    def place_limit_order(
        self,
        symbol: str,
        exchange: str,
        transaction_type: str,
        quantity: int,
        price: float,
        *,
        client_order_id: str,
        reference_price: float | None = None,
    ) -> OrderResult:
        if self.settings.trading_mode == "paper":
            return self._paper_result(symbol, exchange, transaction_type, quantity, "L", price, client_order_id=client_order_id)

        slippage_pct = self._validate_slippage(symbol, exchange, transaction_type, requested_price=price if reference_price is None else reference_price, order_price=price)
        client = self._client()
        try:
            response = retry_sync(
                lambda: client.place_order(
                    exchange_segment=self._map_exchange_segment(exchange),
                    product=self.settings.kotak_product,
                    price=str(price),
                    order_type="L",
                    quantity=str(quantity),
                    validity=self.settings.kotak_validity,
                    trading_symbol=symbol,
                    transaction_type=transaction_type,
                    amo=self.settings.kotak_amo,
                    disclosed_quantity="0",
                    market_protection="0",
                    pf="N",
                    trigger_price="0",
                    tag=client_order_id,
                ),
                attempts=self.settings.max_retry_attempts,
                base_delay_seconds=self.settings.retry_base_delay_seconds,
                max_delay_seconds=self.settings.retry_max_delay_seconds,
            )
        except Exception as exc:  # pragma: no cover - broker runtime path
            raise KotakOrderError(f"Kotak limit order failed: {exc}") from exc

        broker_status = self._extract_broker_status(response)
        filled_quantity = self._extract_filled_quantity(response)
        return OrderResult(
            client_order_id=client_order_id,
            broker_order_id=self._extract_broker_order_id(response),
            status=map_broker_order_status(broker_status, filled_quantity=filled_quantity, requested_quantity=quantity),
            order_type="L",
            response={"raw": _json_safe(response)},
            broker_status=broker_status,
            filled_quantity=filled_quantity,
            remaining_quantity=max(quantity - filled_quantity, 0),
            average_fill_price=self._extract_average_fill_price(response),
            rejection_reason=self._extract_rejection_reason(response),
            slippage_pct=slippage_pct,
        )

    def place_stoploss_order(
        self,
        symbol: str,
        exchange: str,
        transaction_type: str,
        quantity: int,
        price: float,
        trigger_price: float,
        *,
        client_order_id: str,
        reference_price: float | None = None,
    ) -> OrderResult:
        if self.settings.trading_mode == "paper":
            return self._paper_result(
                symbol,
                exchange,
                transaction_type,
                quantity,
                "SL",
                price,
                client_order_id=client_order_id,
                trigger_price=trigger_price,
            )

        slippage_pct = self._validate_slippage(symbol, exchange, transaction_type, requested_price=price if reference_price is None else reference_price, order_price=price)
        client = self._client()
        try:
            response = retry_sync(
                lambda: client.place_order(
                    exchange_segment=self._map_exchange_segment(exchange),
                    product=self.settings.kotak_product,
                    price=str(price),
                    order_type="SL",
                    quantity=str(quantity),
                    validity=self.settings.kotak_validity,
                    trading_symbol=symbol,
                    transaction_type=transaction_type,
                    amo=self.settings.kotak_amo,
                    disclosed_quantity="0",
                    market_protection="0",
                    pf="N",
                    trigger_price=str(trigger_price),
                    tag=client_order_id,
                ),
                attempts=self.settings.max_retry_attempts,
                base_delay_seconds=self.settings.retry_base_delay_seconds,
                max_delay_seconds=self.settings.retry_max_delay_seconds,
            )
        except Exception as exc:  # pragma: no cover - broker runtime path
            raise KotakOrderError(f"Kotak stop-loss order failed: {exc}") from exc

        broker_status = self._extract_broker_status(response)
        filled_quantity = self._extract_filled_quantity(response)
        return OrderResult(
            client_order_id=client_order_id,
            broker_order_id=self._extract_broker_order_id(response),
            status=map_broker_order_status(broker_status, filled_quantity=filled_quantity, requested_quantity=quantity),
            order_type="SL",
            response={"raw": _json_safe(response)},
            broker_status=broker_status,
            filled_quantity=filled_quantity,
            remaining_quantity=max(quantity - filled_quantity, 0),
            average_fill_price=self._extract_average_fill_price(response),
            rejection_reason=self._extract_rejection_reason(response),
            slippage_pct=slippage_pct,
        )

    def get_order_status(self, order_id: str) -> dict[str, Any]:
        if self.settings.trading_mode == "paper":
            return {"broker_order_id": order_id, "status": "SIMULATED"}
        client = self._client()
        try:
            response = retry_sync(
                lambda: client.order_history(order_id=order_id),
                attempts=self.settings.max_retry_attempts,
                base_delay_seconds=self.settings.retry_base_delay_seconds,
                max_delay_seconds=self.settings.retry_max_delay_seconds,
            )
        except Exception as exc:  # pragma: no cover - broker runtime path
            raise KotakOrderError(f"Fetching order status failed: {exc}") from exc
        return {"raw": _json_safe(response)}

    def get_order_report(self) -> dict[str, Any]:
        if self.settings.trading_mode == "paper":
            return {"raw": []}
        client = self._client()
        try:
            response = retry_sync(
                lambda: client.order_report(),
                attempts=self.settings.max_retry_attempts,
                base_delay_seconds=self.settings.retry_base_delay_seconds,
                max_delay_seconds=self.settings.retry_max_delay_seconds,
            )
        except Exception as exc:  # pragma: no cover - broker runtime path
            raise KotakOrderError(f"Fetching order report failed: {exc}") from exc
        return {"raw": _json_safe(response)}

    def get_trade_report(self) -> dict[str, Any]:
        if self.settings.trading_mode == "paper":
            return {"raw": []}
        client = self._client()
        try:
            response = retry_sync(
                lambda: client.trade_report(),
                attempts=self.settings.max_retry_attempts,
                base_delay_seconds=self.settings.retry_base_delay_seconds,
                max_delay_seconds=self.settings.retry_max_delay_seconds,
            )
        except Exception as exc:  # pragma: no cover - broker runtime path
            raise KotakOrderError(f"Fetching trade report failed: {exc}") from exc
        return {"raw": _json_safe(response)}

    def get_positions(self) -> dict[str, Any]:
        if self.settings.trading_mode == "paper":
            return {"positions": []}
        client = self._client()
        try:
            response = retry_sync(
                lambda: client.positions(),
                attempts=self.settings.max_retry_attempts,
                base_delay_seconds=self.settings.retry_base_delay_seconds,
                max_delay_seconds=self.settings.retry_max_delay_seconds,
            )
        except Exception as exc:  # pragma: no cover - broker runtime path
            raise KotakOrderError(f"Fetching positions failed: {exc}") from exc
        return {"raw": _json_safe(response)}

    def exit_position(
        self,
        symbol: str,
        exchange: str,
        quantity: int,
        *,
        client_order_id: str,
        reference_price: float | None = None,
    ) -> OrderResult:
        reverse_side = "S"
        positions = self.get_positions()
        if self.settings.trading_mode != "paper":
            reverse_side = self._infer_exit_transaction_type(positions, symbol)
        return self.place_market_order(
            symbol,
            exchange,
            reverse_side,
            quantity,
            client_order_id=client_order_id,
            reference_price=reference_price,
        )

    def _infer_exit_transaction_type(self, positions_payload: dict[str, Any], symbol: str) -> str:
        raw = positions_payload.get("raw")
        if isinstance(raw, list):
            for row in raw:
                if str(row.get("trading_symbol", "")).upper() == symbol.upper():
                    net_qty = float(row.get("net_quantity", 0) or 0)
                    return "S" if net_qty > 0 else "B"
        return "S"

    def _paper_result(
        self,
        symbol: str,
        exchange: str,
        transaction_type: str,
        quantity: int,
        order_type: str,
        price: float | None,
        *,
        client_order_id: str,
        trigger_price: float | None = None,
    ) -> OrderResult:
        broker_order_id = f"PAPER-{utcnow().strftime('%Y%m%d%H%M%S')}-{uuid4().hex[:8]}"
        response = {
            "broker_order_id": broker_order_id,
            "symbol": symbol,
            "exchange": exchange,
            "transaction_type": transaction_type,
            "quantity": quantity,
            "order_type": order_type,
            "price": price,
            "trigger_price": trigger_price,
            "mode": "paper",
            "detail": "Paper trade simulated successfully",
            "broker_status": "completed",
        }
        logger.info("Paper order simulated", extra=response)
        return OrderResult(
            client_order_id=client_order_id,
            broker_order_id=broker_order_id,
            status=ORDER_FILLED,
            order_type=order_type,
            response=response,
            broker_status="completed",
            filled_quantity=quantity,
            remaining_quantity=0,
            average_fill_price=price,
            rejection_reason=None,
            slippage_pct=0.0,
        )

    def _client(self) -> Any:
        try:
            return self.auth_service.get_authenticated_client()
        except KotakAuthError as exc:  # pragma: no cover - broker runtime path
            raise KotakOrderError(str(exc)) from exc

    def _map_exchange_segment(self, exchange: str) -> str:
        mapping = {
            "MCX": "mcx_fo",
            "NSE": "nse_cm",
            "BSE": "bse_cm",
        }
        return mapping.get(exchange.upper(), self.settings.kotak_paper_exchange_segment)

    def _validate_slippage(
        self,
        symbol: str,
        exchange: str,
        transaction_type: str,
        *,
        requested_price: float | None,
        order_price: float | None = None,
    ) -> float | None:
        if self.settings.trading_mode == "paper" or not self.settings.enforce_slippage_protection:
            return 0.0 if self.settings.trading_mode == "paper" else None
        broker_price = self._get_reference_quote(symbol, exchange)
        if broker_price is None:
            if self.settings.require_quote_for_slippage:
                raise KotakOrderError("Broker quote unavailable; slippage protection blocked live order")
            return None
        baseline = requested_price if requested_price is not None else order_price
        if baseline is None:
            return None
        slippage_pct = abs((broker_price - baseline) / baseline) * 100
        if slippage_pct > self.settings.max_slippage_pct:
            raise KotakOrderError(
                f"Slippage protection blocked order: {slippage_pct:.3f}% exceeds {self.settings.max_slippage_pct:.3f}%"
            )
        return slippage_pct

    def _get_reference_quote(self, symbol: str, exchange: str) -> float | None:
        client = self._client()
        try:
            # TODO: Confirm the exact v2 search_scrip response keys from your Kotak documentation for your contract universe.
            search = retry_sync(
                lambda: client.search_scrip(
                    exchange_segment=self._map_exchange_segment(exchange),
                    symbol=symbol,
                    expiry="",
                    option_type="",
                    strike_price="",
                ),
                attempts=self.settings.max_retry_attempts,
                base_delay_seconds=self.settings.retry_base_delay_seconds,
                max_delay_seconds=self.settings.retry_max_delay_seconds,
            )
            search_payload = _json_safe(search)
            instrument_token = self._extract_instrument_token(search_payload)
            if not instrument_token:
                return None
            quotes = retry_sync(
                lambda: client.quotes(
                    instrument_tokens=[{"instrument_token": instrument_token, "exchange_segment": self._map_exchange_segment(exchange)}],
                    quote_type="ltp",
                ),
                attempts=self.settings.max_retry_attempts,
                base_delay_seconds=self.settings.retry_base_delay_seconds,
                max_delay_seconds=self.settings.retry_max_delay_seconds,
            )
            return self._extract_ltp(_json_safe(quotes))
        except Exception as exc:  # pragma: no cover - broker runtime path
            logger.warning("Quote lookup failed for slippage check", extra={"symbol": symbol, "error": str(exc)})
            return None

    @staticmethod
    def _extract_broker_order_id(response: Any) -> str:
        payload = _json_safe(response)
        if isinstance(payload, dict):
            for key in ("order_id", "orderId", "nOrdNo", "data"):
                value = payload.get(key)
                if isinstance(value, str) and value:
                    return value
                if isinstance(value, dict):
                    nested = value.get("order_id") or value.get("orderId") or value.get("nOrdNo")
                    if nested:
                        return str(nested)
        return f"LIVE-{uuid4().hex[:12]}"

    @staticmethod
    def _extract_broker_status(response: Any) -> str | None:
        payload = _json_safe(response)
        if isinstance(payload, dict):
            for key in ("order_status", "status", "ordSt", "stat"):
                value = payload.get(key)
                if isinstance(value, str) and value:
                    return value
                if isinstance(value, dict):
                    nested = value.get("order_status") or value.get("status")
                    if nested:
                        return str(nested)
        return None

    @staticmethod
    def _extract_filled_quantity(response: Any) -> int:
        payload = _json_safe(response)
        if isinstance(payload, dict):
            for key in ("filled_quantity", "traded_quantity", "fillShares", "trdQty"):
                value = payload.get(key)
                if value not in (None, ""):
                    try:
                        return int(float(value))
                    except (TypeError, ValueError):
                        continue
                if isinstance(value, dict):
                    nested = value.get("filled_quantity") or value.get("traded_quantity")
                    if nested not in (None, ""):
                        try:
                            return int(float(nested))
                        except (TypeError, ValueError):
                            continue
        return 0

    @staticmethod
    def _extract_average_fill_price(response: Any) -> float | None:
        payload = _json_safe(response)
        if isinstance(payload, dict):
            for key in ("average_price", "avg_fill_price", "traded_price", "avgPrc", "price"):
                value = payload.get(key)
                if value not in (None, ""):
                    try:
                        return float(value)
                    except (TypeError, ValueError):
                        continue
                if isinstance(value, dict):
                    nested = value.get("average_price") or value.get("avg_fill_price")
                    if nested not in (None, ""):
                        try:
                            return float(nested)
                        except (TypeError, ValueError):
                            continue
        return None

    @staticmethod
    def _extract_rejection_reason(response: Any) -> str | None:
        payload = _json_safe(response)
        if isinstance(payload, dict):
            for key in ("rejection_reason", "rejReason", "reason", "message", "error"):
                value = payload.get(key)
                if value not in (None, ""):
                    return str(value)
                if isinstance(value, dict):
                    nested = value.get("rejection_reason") or value.get("reason") or value.get("message")
                    if nested:
                        return str(nested)
        return None

    @staticmethod
    def _extract_instrument_token(payload: Any) -> str | None:
        # TODO: Confirm the exact token field returned by search_scrip for your MCX contract list in Kotak v2.
        rows = payload.get("data") if isinstance(payload, dict) else payload
        if isinstance(rows, dict):
            rows = rows.get("data") or rows.get("symbols") or rows.get("items") or []
        if not isinstance(rows, list):
            return None
        for row in rows:
            if not isinstance(row, dict):
                continue
            for key in ("instrument_token", "token", "pSymbol", "symbol_token"):
                value = row.get(key)
                if value not in (None, ""):
                    return str(value)
        return None

    @staticmethod
    def _extract_ltp(payload: Any) -> float | None:
        rows = payload.get("data") if isinstance(payload, dict) else payload
        if isinstance(rows, dict):
            rows = rows.get("data") or rows.get("quotes") or rows.get("items") or [rows]
        if not isinstance(rows, list):
            return None
        for row in rows:
            if not isinstance(row, dict):
                continue
            for key in ("ltp", "last_traded_price", "lastPrice", "lp"):
                value = row.get(key)
                if value not in (None, ""):
                    try:
                        return float(value)
                    except (TypeError, ValueError):
                        continue
        return None


def _json_safe(value: Any) -> Any:
    if isinstance(value, (dict, list, str, int, float, bool)) or value is None:
        return value
    if hasattr(value, "to_dict"):
        return value.to_dict()
    return str(value)
