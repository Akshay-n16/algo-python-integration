from __future__ import annotations

from collections import defaultdict
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import Order, Signal, Trade
from app.schemas import ExitPositionRequest, OrderRead, PositionRead, SignalRead, TradeRead
from app.services.kotak_orders import KotakOrderError
from app.services.state_machine import ORDER_PENDING
from app.services.state_machine import OPEN_POSITION_TRADE_STATES
from uuid import uuid4

router = APIRouter(tags=["trading"])


@router.get("/signals", response_model=list[SignalRead])
def list_signals(db: Session = Depends(get_db)) -> list[Signal]:
    return db.execute(select(Signal).order_by(Signal.received_at.desc())).scalars().all()


@router.get("/orders", response_model=list[OrderRead])
def list_orders(db: Session = Depends(get_db)) -> list[Order]:
    return db.execute(select(Order).order_by(Order.created_at.desc())).scalars().all()


@router.get("/trades", response_model=list[TradeRead])
def list_trades(db: Session = Depends(get_db)) -> list[Trade]:
    return db.execute(select(Trade).order_by(Trade.opened_at.desc())).scalars().all()


@router.get("/positions")
def get_positions(request: Request, db: Session = Depends(get_db)) -> list[PositionRead] | dict[str, Any]:
    settings = request.app.state.settings
    reconciliation_service = request.app.state.reconciliation_service

    if settings.trading_mode == "live":
        return reconciliation_service.get_position_reads()

    open_trades = db.execute(
        select(Trade).where(Trade.status.in_(tuple(OPEN_POSITION_TRADE_STATES))).order_by(Trade.opened_at.asc())
    ).scalars().all()
    grouped: dict[tuple[str, str, str], list[Trade]] = defaultdict(list)
    for trade in open_trades:
        grouped[(trade.symbol, trade.exchange, trade.side)].append(trade)

    positions: list[PositionRead] = []
    for (symbol, exchange, side), trades in grouped.items():
        prices = [trade.entry_price for trade in trades if trade.entry_price is not None]
        average_entry_price = sum(prices) / len(prices) if prices else None
        positions.append(
            PositionRead(
                symbol=symbol,
                exchange=exchange,
                side=side,
                quantity=sum(trade.broker_position_quantity or trade.filled_quantity for trade in trades),
                average_entry_price=average_entry_price,
                opened_trade_ids=[trade.id for trade in trades],
                source="database",
            )
        )
    return positions


@router.post("/positions/exit", response_model=OrderRead, status_code=status.HTTP_201_CREATED)
def exit_position(
    payload: ExitPositionRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> Order:
    settings = request.app.state.settings
    order_service = request.app.state.order_service
    trade_logger = request.app.state.trade_logger

    symbol = payload.symbol.strip().upper()
    exchange = payload.exchange.strip().upper()
    open_trades = trade_logger.list_open_trades(db, symbol=symbol)
    open_trades = [trade for trade in open_trades if trade.exchange == exchange]
    if not open_trades:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No open positions for symbol")

    quantity = sum(trade.broker_position_quantity or trade.filled_quantity for trade in open_trades)
    client_order_id = f"exit-{uuid4().hex[:20]}"
    order = trade_logger.create_order(
        db,
        signal_id=None,
        client_order_id=client_order_id,
        broker=settings.broker,
        mode=settings.trading_mode,
        symbol=symbol,
        exchange=exchange,
        action="EXIT",
        quantity=quantity,
        order_type="MKT",
        requested_price=payload.price,
        broker_order_id=None,
        status=ORDER_PENDING,
        response_json={"detail": "Exit order intent created"},
    )
    try:
        result = order_service.exit_position(
            symbol,
            exchange,
            quantity,
            client_order_id=client_order_id,
            reference_price=payload.price,
        )
    except KotakOrderError as exc:
        trade_logger.update_order_status(
            db,
            order,
            status="REJECTED",
            response_json={"error": str(exc)},
            rejection_reason=str(exc),
        )
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    order = trade_logger.update_order_status(
        db,
        order,
        status=result.status,
        broker_order_id=result.broker_order_id,
        response_json=result.response,
        broker_status=result.broker_status,
        filled_quantity=result.filled_quantity,
        remaining_quantity=result.remaining_quantity,
        average_fill_price=result.average_fill_price,
        rejection_reason=result.rejection_reason,
        slippage_pct=result.slippage_pct,
    )
    if settings.trading_mode == "paper":
        trade_logger.apply_exit_fill(
            db,
            symbol=symbol,
            exchange=exchange,
            fill_quantity=result.filled_quantity,
            exit_order_id=order.id,
            exit_price=result.average_fill_price or payload.price,
        )
    return order
