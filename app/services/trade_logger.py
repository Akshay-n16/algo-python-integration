from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import BrokerSession, Order, RiskEvent, Signal, Trade
from app.services.state_machine import (
    OPEN_POSITION_TRADE_STATES,
    ORDER_PENDING,
    TRADE_CLOSED,
    TRADE_FILLED,
    TRADE_PARTIAL,
)


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class TradeLogger:
    def create_signal(
        self,
        db: Session,
        *,
        payload: dict[str, Any],
        strategy: str | None,
        symbol: str | None,
        exchange: str | None,
        action: str | None,
        quantity: int | None,
        price: float | None,
        alert_id: str | None,
        status: str = "received",
        rejection_reason: str | None = None,
    ) -> Signal:
        signal = Signal(
            raw_payload=payload,
            strategy=strategy,
            symbol=symbol,
            exchange=exchange,
            action=action,
            quantity=quantity,
            price=price,
            alert_id=alert_id,
            status=status,
            rejection_reason=rejection_reason,
        )
        db.add(signal)
        db.commit()
        db.refresh(signal)
        return signal

    def update_signal_status(self, db: Session, signal: Signal, status: str, rejection_reason: str | None = None) -> Signal:
        signal.status = status
        signal.rejection_reason = rejection_reason
        db.add(signal)
        db.commit()
        db.refresh(signal)
        return signal

    def create_risk_event(
        self,
        db: Session,
        *,
        strategy: str | None,
        symbol: str | None,
        action: str | None,
        event_type: str,
        reason: str,
        raw_payload: dict[str, Any],
    ) -> RiskEvent:
        event = RiskEvent(
            strategy=strategy,
            symbol=symbol,
            action=action,
            event_type=event_type,
            reason=reason,
            raw_payload=raw_payload,
        )
        db.add(event)
        db.commit()
        db.refresh(event)
        return event

    def create_order(
        self,
        db: Session,
        *,
        signal_id: int | None,
        client_order_id: str,
        broker: str,
        mode: str,
        symbol: str,
        exchange: str,
        action: str,
        quantity: int,
        order_type: str,
        requested_price: float | None,
        broker_order_id: str | None,
        status: str,
        response_json: dict[str, Any],
        broker_status: str | None = None,
        filled_quantity: int = 0,
        remaining_quantity: int | None = None,
        average_fill_price: float | None = None,
        rejection_reason: str | None = None,
        slippage_pct: float | None = None,
        retry_count: int = 0,
    ) -> Order:
        order = Order(
            signal_id=signal_id,
            client_order_id=client_order_id,
            broker=broker,
            mode=mode,
            symbol=symbol,
            exchange=exchange,
            action=action,
            quantity=quantity,
            filled_quantity=filled_quantity,
            remaining_quantity=quantity if remaining_quantity is None else remaining_quantity,
            order_type=order_type,
            requested_price=requested_price,
            average_fill_price=average_fill_price,
            slippage_pct=slippage_pct,
            broker_order_id=broker_order_id,
            broker_status=broker_status,
            status=status,
            rejection_reason=rejection_reason,
            response_json=response_json,
            retry_count=retry_count,
        )
        db.add(order)
        db.commit()
        db.refresh(order)
        return order

    def update_order_status(
        self,
        db: Session,
        order: Order,
        *,
        status: str,
        broker_order_id: str | None = None,
        response_json: dict[str, Any] | None = None,
        broker_status: str | None = None,
        filled_quantity: int | None = None,
        remaining_quantity: int | None = None,
        average_fill_price: float | None = None,
        rejection_reason: str | None = None,
        slippage_pct: float | None = None,
        retry_count: int | None = None,
    ) -> Order:
        order.status = status
        if broker_order_id is not None:
            order.broker_order_id = broker_order_id
        if response_json is not None:
            order.response_json = response_json
        if broker_status is not None:
            order.broker_status = broker_status
        if filled_quantity is not None:
            order.filled_quantity = filled_quantity
        if remaining_quantity is not None:
            order.remaining_quantity = remaining_quantity
        if average_fill_price is not None:
            order.average_fill_price = average_fill_price
        if rejection_reason is not None:
            order.rejection_reason = rejection_reason
        if slippage_pct is not None:
            order.slippage_pct = slippage_pct
        if retry_count is not None:
            order.retry_count = retry_count
        order.last_update_at = utcnow()
        db.add(order)
        db.commit()
        db.refresh(order)
        return order

    def create_trade(
        self,
        db: Session,
        *,
        signal_id: int | None,
        entry_order_id: int | None,
        strategy: str | None,
        symbol: str,
        exchange: str,
        side: str,
        quantity: int,
        status: str,
        origin: str,
        is_orphaned: bool,
        entry_price: float | None = None,
        broker_trade_id: str | None = None,
    ) -> Trade:
        trade = Trade(
            signal_id=signal_id,
            entry_order_id=entry_order_id,
            strategy=strategy,
            symbol=symbol,
            exchange=exchange,
            side=side,
            quantity=quantity,
            status=status,
            entry_price=entry_price,
            broker_trade_id=broker_trade_id,
            origin=origin,
            is_orphaned=is_orphaned,
        )
        db.add(trade)
        db.commit()
        db.refresh(trade)
        return trade

    def update_trade_state(
        self,
        db: Session,
        trade: Trade,
        *,
        status: str,
        filled_quantity: int | None = None,
        broker_position_quantity: int | None = None,
        entry_price: float | None = None,
        exit_price: float | None = None,
        reconciliation_note: str | None = None,
        is_orphaned: bool | None = None,
        broker_trade_id: str | None = None,
    ) -> Trade:
        trade.status = status
        if filled_quantity is not None:
            trade.filled_quantity = filled_quantity
        if broker_position_quantity is not None:
            trade.broker_position_quantity = broker_position_quantity
        if entry_price is not None:
            trade.entry_price = entry_price
        if exit_price is not None:
            trade.exit_price = exit_price
        if reconciliation_note is not None:
            trade.reconciliation_note = reconciliation_note
        if is_orphaned is not None:
            trade.is_orphaned = is_orphaned
        if broker_trade_id is not None:
            trade.broker_trade_id = broker_trade_id
        trade.last_reconciled_at = utcnow()
        if status == TRADE_CLOSED:
            trade.closed_at = trade.closed_at or utcnow()
        db.add(trade)
        db.commit()
        db.refresh(trade)
        return trade

    def close_open_trades(
        self,
        db: Session,
        *,
        symbol: str,
        exchange: str,
        exit_order_id: int | None,
        exit_price: float | None,
    ) -> list[Trade]:
        trades = db.execute(
            select(Trade).where(
                Trade.symbol == symbol,
                Trade.exchange == exchange,
                Trade.status.in_(tuple(OPEN_POSITION_TRADE_STATES)),
            )
        ).scalars().all()
        for trade in trades:
            self._apply_exit_fill_to_trade(trade, exit_order_id=exit_order_id, exit_price=exit_price, fill_quantity=trade.broker_position_quantity or trade.filled_quantity)
            db.add(trade)
        db.commit()
        for trade in trades:
            db.refresh(trade)
        return trades

    def list_open_trades(self, db: Session, symbol: str | None = None) -> list[Trade]:
        statement = select(Trade).where(Trade.status.in_(tuple(OPEN_POSITION_TRADE_STATES)))
        if symbol:
            statement = statement.where(Trade.symbol == symbol)
        return db.execute(statement.order_by(Trade.opened_at.desc())).scalars().all()

    def apply_exit_fill(
        self,
        db: Session,
        *,
        symbol: str,
        exchange: str,
        fill_quantity: int,
        exit_order_id: int | None,
        exit_price: float | None,
    ) -> list[Trade]:
        trades = db.execute(
            select(Trade).where(
                Trade.symbol == symbol,
                Trade.exchange == exchange,
                Trade.status.in_(tuple(OPEN_POSITION_TRADE_STATES)),
            ).order_by(Trade.opened_at.asc())
        ).scalars().all()

        remaining_fill = fill_quantity
        updated: list[Trade] = []
        for trade in trades:
            if remaining_fill <= 0:
                break
            current_open_qty = trade.broker_position_quantity or trade.filled_quantity
            if current_open_qty <= 0:
                continue
            consumed = min(current_open_qty, remaining_fill)
            self._apply_exit_fill_to_trade(trade, exit_order_id=exit_order_id, exit_price=exit_price, fill_quantity=consumed)
            remaining_fill -= consumed
            db.add(trade)
            updated.append(trade)

        db.commit()
        for trade in updated:
            db.refresh(trade)
        return updated

    def daily_realized_pnl(self, db: Session) -> float:
        statement = select(func.coalesce(func.sum(Trade.pnl), 0.0)).where(Trade.status == TRADE_CLOSED)
        result = db.execute(statement).scalar_one()
        return float(result or 0.0)

    def log_broker_session(
        self,
        db: Session,
        *,
        broker: str,
        mode: str,
        status: str,
        expires_at: datetime | None,
        response_json: dict[str, Any],
    ) -> BrokerSession:
        session = BrokerSession(
            broker=broker,
            mode=mode,
            status=status,
            expires_at=expires_at,
            response_json=response_json,
        )
        db.add(session)
        db.commit()
        db.refresh(session)
        return session

    @staticmethod
    def _calculate_pnl(side: str, entry_price: float | None, exit_price: float | None, quantity: int) -> float:
        if entry_price is None or exit_price is None:
            return 0.0
        if side == "LONG":
            return (exit_price - entry_price) * quantity
        return (entry_price - exit_price) * quantity

    def _apply_exit_fill_to_trade(
        self,
        trade: Trade,
        *,
        exit_order_id: int | None,
        exit_price: float | None,
        fill_quantity: int,
    ) -> None:
        current_open_qty = trade.broker_position_quantity or trade.filled_quantity
        consumed = min(fill_quantity, current_open_qty)
        trade.exit_order_id = exit_order_id
        if exit_price is not None:
            trade.exit_price = exit_price
        trade.pnl += self._calculate_pnl(trade.side, trade.entry_price, exit_price, consumed)
        trade.broker_position_quantity = max(current_open_qty - consumed, 0)
        if trade.broker_position_quantity == 0:
            trade.status = TRADE_CLOSED
            trade.closed_at = utcnow()
        elif trade.broker_position_quantity < trade.filled_quantity:
            trade.status = TRADE_PARTIAL
        else:
            trade.status = TRADE_FILLED
        trade.last_reconciled_at = utcnow()
