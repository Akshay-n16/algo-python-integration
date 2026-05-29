from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.models import Order, Trade
from app.schemas import PositionRead
from app.services.circuit_breaker import CircuitBreakerService
from app.services.kotak_auth import KotakAuthService
from app.services.state_machine import (
    ACTIVE_ORDER_STATES,
    OPEN_POSITION_TRADE_STATES,
    ORDER_FILLED,
    ORDER_PARTIAL,
    ORDER_PLACED,
    ORDER_REJECTED,
    TRADE_CLOSED,
    TRADE_FILLED,
    TRADE_PARTIAL,
    TRADE_PENDING,
    TRADE_PLACED,
    TRADE_REJECTED,
    map_broker_order_status,
)
from app.services.trade_logger import TradeLogger
from app.utils.logging import get_logger

logger = get_logger(__name__)


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@dataclass
class BrokerOrderSnapshot:
    broker_order_id: str
    client_order_id: str | None
    symbol: str
    exchange: str
    action: str
    requested_quantity: int
    filled_quantity: int
    average_fill_price: float | None
    broker_status: str | None
    rejection_reason: str | None
    raw: dict[str, Any]


@dataclass
class BrokerPositionSnapshot:
    symbol: str
    exchange: str
    quantity: int
    side: str
    average_price: float | None
    raw: dict[str, Any]


class BrokerReconciliationService:
    def __init__(
        self,
        settings: Settings,
        session_factory: sessionmaker[Session],
        order_service: Any,
        trade_logger: TradeLogger,
        circuit_breaker: CircuitBreakerService,
    ) -> None:
        self.settings = settings
        self.session_factory = session_factory
        self.order_service = order_service
        self.trade_logger = trade_logger
        self.circuit_breaker = circuit_breaker
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._order_feed_thread: threading.Thread | None = None
        self._order_feed_stop = threading.Event()
        self._order_feed_auth = KotakAuthService(settings)
        self._position_cache: dict[tuple[str, str], BrokerPositionSnapshot] = {}
        self._last_reconciliation_at: datetime | None = None
        self._last_error: str | None = None
        self._order_feed_enabled = False

    async def start(self) -> None:
        if not self.settings.is_live_mode:
            self.circuit_breaker.mark_startup_recovery_complete()
            return

        self.circuit_breaker.mark_startup_recovery_pending()
        try:
            await self.reconcile_once(source="startup")
        except Exception as exc:
            self.circuit_breaker.trip(f"Startup recovery failed: {exc}")
            logger.exception("Startup reconciliation failed; live orders remain blocked")
        if self.settings.enable_background_tasks:
            self._stop_event.clear()
            self._task = asyncio.create_task(self._poll_loop())
            self._start_order_feed_thread()

    async def stop(self) -> None:
        self._stop_event.set()
        self._order_feed_stop.set()
        if self._task:
            await asyncio.wait([self._task], timeout=2)
        if self._order_feed_thread and self._order_feed_thread.is_alive():
            self._order_feed_thread.join(timeout=2)

    async def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.reconcile_once(source="poll")
            except Exception:
                logger.exception("Reconciliation loop iteration failed")
            await asyncio.sleep(self.settings.reconciliation_poll_interval_seconds)

    async def reconcile_once(self, *, source: str) -> None:
        if not self.settings.live_orders_enabled:
            return
        try:
            broker_orders = self.normalize_order_snapshots(self.order_service.get_order_report())
            broker_positions = self.normalize_position_snapshots(self.order_service.get_positions())
            with self.session_factory() as db:
                self.apply_reconciliation_snapshot(
                    db,
                    broker_orders=broker_orders,
                    broker_positions=broker_positions,
                    source=source,
                )
            self._last_reconciliation_at = utcnow()
            self._last_error = None
            self.circuit_breaker.record_heartbeat_success()
            self.circuit_breaker.mark_startup_recovery_complete()
        except Exception as exc:
            self._last_error = str(exc)
            self.circuit_breaker.record_heartbeat_failure(str(exc))
            raise

    def apply_reconciliation_snapshot(
        self,
        db: Session,
        *,
        broker_orders: list[BrokerOrderSnapshot],
        broker_positions: list[BrokerPositionSnapshot],
        source: str,
    ) -> None:
        now = utcnow()
        self._position_cache = {(item.symbol, item.exchange): item for item in broker_positions}

        local_open_trades = db.execute(
            select(Trade).where(Trade.status.in_(tuple(OPEN_POSITION_TRADE_STATES | {TRADE_PARTIAL, TRADE_FILLED})))
        ).scalars().all()
        by_symbol: dict[tuple[str, str], list[Trade]] = {}
        for trade in local_open_trades:
            by_symbol.setdefault((trade.symbol, trade.exchange), []).append(trade)

        for key, trades in by_symbol.items():
            if len(trades) > 1:
                self.circuit_breaker.trip(f"Duplicate live trades detected for {key[0]} on {key[1]}")
                for trade in trades:
                    trade.is_orphaned = True
                    trade.reconciliation_note = "Duplicate live trades detected during reconciliation"
                    trade.last_reconciled_at = now
                    db.add(trade)

        for snapshot in broker_orders:
            order = self._match_order(db, snapshot)
            if order is None:
                continue
            internal_status = map_broker_order_status(
                snapshot.broker_status,
                filled_quantity=snapshot.filled_quantity,
                requested_quantity=max(order.quantity, 1),
            )
            order.status = internal_status
            order.filled_quantity = snapshot.filled_quantity
            order.remaining_quantity = max(order.quantity - snapshot.filled_quantity, 0)
            order.average_fill_price = snapshot.average_fill_price
            order.broker_status = snapshot.broker_status
            order.rejection_reason = snapshot.rejection_reason
            order.response_json = {"latest": snapshot.raw, "previous": order.response_json}
            order.last_update_at = now
            order.last_reconciled_at = now
            db.add(order)

            related_trade = self._match_trade_for_order(db, order)
            if related_trade is not None:
                self._sync_trade_from_order(db, related_trade, order, snapshot)

        for position in broker_positions:
            open_trade = self._single_active_trade(db, position.symbol, position.exchange)
            if open_trade is None:
                recovered = self.trade_logger.create_trade(
                    db,
                    signal_id=None,
                    entry_order_id=None,
                    strategy="RECOVERED_FROM_BROKER",
                    symbol=position.symbol,
                    exchange=position.exchange,
                    side=position.side,
                    quantity=abs(position.quantity),
                    status=TRADE_FILLED,
                    origin="broker_recovery",
                    is_orphaned=True,
                    entry_price=position.average_price,
                )
                recovered.filled_quantity = abs(position.quantity)
                recovered.broker_position_quantity = abs(position.quantity)
                recovered.reconciliation_note = f"Recovered from broker positions via {source}"
                recovered.last_reconciled_at = now
                db.add(recovered)
                continue

            open_trade.filled_quantity = max(open_trade.filled_quantity, abs(position.quantity))
            open_trade.broker_position_quantity = abs(position.quantity)
            open_trade.entry_price = open_trade.entry_price or position.average_price
            open_trade.status = TRADE_FILLED if abs(position.quantity) == open_trade.filled_quantity else TRADE_PARTIAL
            open_trade.is_orphaned = open_trade.is_orphaned or open_trade.origin == "broker_recovery"
            open_trade.last_reconciled_at = now
            db.add(open_trade)

        for trade in local_open_trades:
            broker_position = self._position_cache.get((trade.symbol, trade.exchange))
            if broker_position is None and trade.broker_position_quantity > 0:
                trade.is_orphaned = True
                trade.reconciliation_note = "Broker reports no live position; local trade closed by reconciliation"
                trade.status = TRADE_CLOSED
                trade.broker_position_quantity = 0
                trade.closed_at = trade.closed_at or now
                trade.last_reconciled_at = now
                db.add(trade)

        db.commit()

    def normalize_order_snapshots(self, payload: dict[str, Any]) -> list[BrokerOrderSnapshot]:
        raw_rows = payload.get("raw") if isinstance(payload, dict) else payload
        if isinstance(raw_rows, dict):
            raw_rows = raw_rows.get("data") or raw_rows.get("orders") or []
        if not isinstance(raw_rows, list):
            return []

        snapshots: list[BrokerOrderSnapshot] = []
        for row in raw_rows:
            if not isinstance(row, dict):
                continue
            requested_quantity = int(_find_first(row, ["quantity", "order_quantity", "qty"], default=0) or 0)
            filled_quantity = int(_find_first(row, ["filled_quantity", "traded_quantity", "fillShares", "trdQty"], default=0) or 0)
            snapshots.append(
                BrokerOrderSnapshot(
                    broker_order_id=str(_find_first(row, ["order_id", "orderId", "nOrdNo"], default="") or ""),
                    client_order_id=_string_or_none(_find_first(row, ["tag", "client_order_id", "clientOrderId"])),
                    symbol=str(_find_first(row, ["trading_symbol", "symbol", "tsym"], default="") or "").upper(),
                    exchange=_canonical_exchange(_find_first(row, ["exchange_segment", "exchange", "exch"], default="MCX")),
                    action=_normalize_action(_find_first(row, ["transaction_type", "transactionType", "side"], default="")),
                    requested_quantity=requested_quantity,
                    filled_quantity=filled_quantity,
                    average_fill_price=_float_or_none(_find_first(row, ["average_price", "avg_fill_price", "traded_price", "avgPrc"])),
                    broker_status=_string_or_none(_find_first(row, ["order_status", "status", "ordSt", "stat"])),
                    rejection_reason=_string_or_none(_find_first(row, ["rejection_reason", "rejReason", "reason"])),
                    raw=row,
                )
            )
        return [snapshot for snapshot in snapshots if snapshot.broker_order_id]

    def normalize_position_snapshots(self, payload: dict[str, Any]) -> list[BrokerPositionSnapshot]:
        raw_rows = payload.get("raw") if isinstance(payload, dict) else payload
        if isinstance(raw_rows, dict):
            raw_rows = raw_rows.get("data") or raw_rows.get("positions") or []
        if not isinstance(raw_rows, list):
            return []

        snapshots: list[BrokerPositionSnapshot] = []
        for row in raw_rows:
            if not isinstance(row, dict):
                continue
            quantity = int(float(_find_first(row, ["net_quantity", "netQty", "quantity", "qty"], default=0) or 0))
            if quantity == 0:
                continue
            snapshots.append(
                BrokerPositionSnapshot(
                    symbol=str(_find_first(row, ["trading_symbol", "symbol", "tsym"], default="") or "").upper(),
                    exchange=_canonical_exchange(_find_first(row, ["exchange_segment", "exchange", "exch"], default="MCX")),
                    quantity=abs(quantity),
                    side="LONG" if quantity > 0 else "SHORT",
                    average_price=_float_or_none(_find_first(row, ["average_price", "avg_price", "net_avg", "price"])),
                    raw=row,
                )
            )
        return [snapshot for snapshot in snapshots if snapshot.symbol]

    def get_position_reads(self) -> list[PositionRead]:
        positions: list[PositionRead] = []
        for snapshot in self._position_cache.values():
            positions.append(
                PositionRead(
                    symbol=snapshot.symbol,
                    exchange=snapshot.exchange,
                    side=snapshot.side,
                    quantity=snapshot.quantity,
                    average_entry_price=snapshot.average_price,
                    opened_trade_ids=[],
                    source="broker",
                )
            )
        return positions

    def has_live_position(self, symbol: str, exchange: str) -> bool:
        snapshot = self._position_cache.get((symbol.upper(), exchange.upper()))
        return snapshot is not None and snapshot.quantity > 0

    def has_pending_live_order(self, db: Session, symbol: str, exchange: str) -> bool:
        order = db.execute(
            select(Order).where(
                Order.mode == "live",
                Order.symbol == symbol.upper(),
                Order.exchange == exchange.upper(),
                Order.status.in_(tuple(ACTIVE_ORDER_STATES)),
                Order.action.in_(("BUY", "SELL", "EXIT")),
            )
        ).scalar_one_or_none()
        return order is not None

    def snapshot(self) -> dict[str, Any]:
        return {
            "last_reconciliation_at": self._last_reconciliation_at,
            "last_error": self._last_error,
            "order_feed_enabled": self._order_feed_enabled,
            "position_cache_size": len(self._position_cache),
        }

    def _single_active_trade(self, db: Session, symbol: str, exchange: str) -> Trade | None:
        trades = db.execute(
            select(Trade).where(
                Trade.symbol == symbol.upper(),
                Trade.exchange == exchange.upper(),
                Trade.status.in_(tuple({TRADE_PENDING, TRADE_PLACED, TRADE_PARTIAL, TRADE_FILLED})),
            )
        ).scalars().all()
        if len(trades) > 1:
            return trades[0]
        return trades[0] if trades else None

    def _match_order(self, db: Session, snapshot: BrokerOrderSnapshot) -> Order | None:
        order = db.execute(
            select(Order).where(Order.broker_order_id == snapshot.broker_order_id)
        ).scalar_one_or_none()
        if order is None and snapshot.client_order_id:
            order = db.execute(
                select(Order).where(Order.client_order_id == snapshot.client_order_id)
            ).scalar_one_or_none()
        return order

    def _match_trade_for_order(self, db: Session, order: Order) -> Trade | None:
        statement = select(Trade)
        if order.action == "EXIT":
            statement = statement.where(
                Trade.symbol == order.symbol,
                Trade.exchange == order.exchange,
                Trade.status.in_(tuple({TRADE_FILLED, TRADE_PARTIAL})),
            )
        else:
            statement = statement.where(Trade.entry_order_id == order.id)
        return db.execute(statement.order_by(Trade.opened_at.asc())).scalars().first()

    def _sync_trade_from_order(
        self,
        db: Session,
        trade: Trade,
        order: Order,
        snapshot: BrokerOrderSnapshot,
    ) -> None:
        now = utcnow()
        if order.action in {"BUY", "SELL"}:
            trade.broker_trade_id = order.broker_order_id
            trade.last_reconciled_at = now
            trade.reconciliation_note = None
            if order.status == ORDER_REJECTED and order.filled_quantity == 0:
                trade.status = TRADE_REJECTED
                trade.is_orphaned = False
            elif order.status == ORDER_PARTIAL:
                trade.status = TRADE_PARTIAL
                trade.filled_quantity = order.filled_quantity
                trade.broker_position_quantity = order.filled_quantity
                trade.entry_price = order.average_fill_price or trade.entry_price
            elif order.status == ORDER_FILLED:
                trade.status = TRADE_FILLED
                trade.filled_quantity = order.filled_quantity or trade.quantity
                trade.broker_position_quantity = order.filled_quantity or trade.quantity
                trade.entry_price = order.average_fill_price or trade.entry_price
            elif order.status == ORDER_PLACED:
                trade.status = TRADE_PLACED
            db.add(trade)
            return

        if order.action == "EXIT":
            if order.filled_quantity > 0:
                self.trade_logger.apply_exit_fill(
                    db,
                    symbol=trade.symbol,
                    exchange=trade.exchange,
                    fill_quantity=order.filled_quantity,
                    exit_order_id=order.id,
                    exit_price=order.average_fill_price,
                )
            elif order.status == ORDER_REJECTED:
                trade.reconciliation_note = snapshot.rejection_reason or "Exit order rejected"
                trade.last_reconciled_at = now
                db.add(trade)

    def _start_order_feed_thread(self) -> None:
        if not self.settings.enable_order_feed_websocket or not self.settings.live_orders_enabled:
            self._order_feed_enabled = False
            return

        def worker() -> None:
            try:
                client = self._order_feed_auth.get_authenticated_client()
                if not hasattr(client, "subscribe_to_orderfeed"):
                    self._order_feed_enabled = False
                    return

                def on_message(message: Any) -> None:
                    self.circuit_breaker.record_heartbeat_success()
                    with self.session_factory() as db:
                        try:
                            snapshots = self.normalize_order_snapshots({"raw": [_coerce_message_dict(message)]})
                            positions = self.get_position_reads()
                            broker_positions = [
                                BrokerPositionSnapshot(
                                    symbol=position.symbol,
                                    exchange=position.exchange,
                                    quantity=position.quantity,
                                    side=position.side,
                                    average_price=position.average_entry_price,
                                    raw={},
                                )
                                for position in positions
                            ]
                            self.apply_reconciliation_snapshot(
                                db,
                                broker_orders=snapshots,
                                broker_positions=broker_positions,
                                source="order_feed",
                            )
                        except Exception:
                            logger.exception("Order feed message handling failed")

                client.on_message = on_message
                client.on_error = lambda error: logger.error("Kotak order feed error", extra={"error": str(error)})
                client.on_close = lambda msg: logger.warning("Kotak order feed closed", extra={"detail": str(msg)})
                client.on_open = lambda msg: logger.info("Kotak order feed opened", extra={"detail": str(msg)})
                self._order_feed_enabled = True
                client.subscribe_to_orderfeed()
            except Exception:
                self._order_feed_enabled = False
                logger.exception("Unable to start Kotak order feed websocket")

        self._order_feed_thread = threading.Thread(target=worker, name="kotak-order-feed", daemon=True)
        self._order_feed_thread.start()


def _find_first(row: dict[str, Any], keys: Iterable[str], *, default: Any = None) -> Any:
    for key in keys:
        if key in row and row[key] not in (None, ""):
            return row[key]
    return default


def _float_or_none(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _string_or_none(value: Any) -> str | None:
    if value in (None, ""):
        return None
    return str(value)


def _normalize_action(value: Any) -> str:
    text = str(value or "").strip().upper()
    if text == "B":
        return "BUY"
    if text == "S":
        return "SELL"
    return text


def _coerce_message_dict(message: Any) -> dict[str, Any]:
    if isinstance(message, dict):
        return message
    if hasattr(message, "to_dict"):
        return message.to_dict()
    return {"message": str(message)}


def _canonical_exchange(value: Any) -> str:
    text = str(value or "MCX").strip().upper()
    if "MCX" in text:
        return "MCX"
    if "NSE" in text:
        return "NSE"
    if "BSE" in text:
        return "BSE"
    if "CDE" in text:
        return "CDE"
    return text
