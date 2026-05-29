from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.schemas import WebhookResponse
from app.services.kotak_orders import KotakOrderError
from app.services.risk_engine import RiskEngine
from app.services.signal_parser import SignalParseError, extract_signal_stub, parse_tradingview_payload
from app.services.state_machine import ORDER_PENDING, TRADE_PENDING, TRADE_PLACED, TRADE_REJECTED
from app.utils.logging import get_logger

logger = get_logger(__name__)
router = APIRouter(prefix="/webhook", tags=["webhook"])


@router.post("/tradingview", response_model=WebhookResponse, status_code=status.HTTP_201_CREATED)
async def tradingview_webhook(request: Request, db: Session = Depends(get_db)) -> WebhookResponse:
    settings = request.app.state.settings
    order_service = request.app.state.order_service
    trade_logger = request.app.state.trade_logger
    risk_engine: RiskEngine = request.app.state.risk_engine

    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON payload") from exc

    if not isinstance(payload, dict):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Payload must be a JSON object")

    stub = extract_signal_stub(payload)
    signal = trade_logger.create_signal(
        db,
        payload=payload,
        strategy=stub.strategy,
        symbol=stub.symbol,
        exchange=stub.exchange,
        action=stub.action,
        quantity=stub.quantity,
        price=stub.price,
        alert_id=stub.alert_id,
    )

    logger.info("TradingView alert received", extra={"signal_id": signal.id, "payload": payload})

    try:
        parsed_signal = parse_tradingview_payload(payload, settings)
    except SignalParseError as exc:
        trade_logger.update_signal_status(db, signal, status="rejected", rejection_reason=exc.reason)
        trade_logger.create_risk_event(
            db,
            strategy=stub.strategy,
            symbol=stub.symbol,
            action=stub.action,
            event_type="validation_rejection",
            reason=exc.reason,
            raw_payload=payload,
        )
        logger.warning("Alert rejected during validation", extra={"signal_id": signal.id, "reason": exc.reason})
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=exc.reason) from exc

    decision = risk_engine.evaluate(db, parsed_signal)
    if not decision.allowed:
        trade_logger.update_signal_status(db, signal, status="rejected", rejection_reason=decision.reason)
        trade_logger.create_risk_event(
            db,
            strategy=parsed_signal.strategy,
            symbol=parsed_signal.symbol,
            action=parsed_signal.action,
            event_type="risk_rejection",
            reason=decision.reason or "Risk rejection",
            raw_payload=payload,
        )
        logger.warning("Alert rejected by risk engine", extra={"signal_id": signal.id, "reason": decision.reason})
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=decision.reason)

    trade_logger.update_signal_status(db, signal, status="accepted")
    client_order_id = f"tv-{uuid4().hex[:20]}"
    quantity = parsed_signal.quantity
    requested_order_type = str(parsed_signal.raw_payload.get("order_type", "MKT")).strip().upper()
    transaction_type = "B" if parsed_signal.action == "BUY" else "S"
    initial_order_type = "MKT" if requested_order_type not in {"L", "LIMIT", "SL", "SL-M"} else requested_order_type

    order = trade_logger.create_order(
        db,
        signal_id=signal.id,
        client_order_id=client_order_id,
        broker=settings.broker,
        mode=settings.trading_mode,
        symbol=parsed_signal.symbol,
        exchange=parsed_signal.exchange,
        action=parsed_signal.action,
        quantity=quantity,
        order_type=initial_order_type,
        requested_price=parsed_signal.price,
        broker_order_id=None,
        status=ORDER_PENDING,
        response_json={"detail": "Order intent created"},
    )

    trade = None
    if parsed_signal.action in {"BUY", "SELL"}:
        trade = trade_logger.create_trade(
            db,
            signal_id=signal.id,
            entry_order_id=order.id,
            strategy=parsed_signal.strategy,
            symbol=parsed_signal.symbol,
            exchange=parsed_signal.exchange,
            side="LONG" if parsed_signal.action == "BUY" else "SHORT",
            quantity=parsed_signal.quantity,
            status=TRADE_PENDING,
            origin="strategy",
            is_orphaned=False,
            entry_price=parsed_signal.price,
        )

    try:
        if parsed_signal.action == "EXIT":
            open_trades = trade_logger.list_open_trades(db, symbol=parsed_signal.symbol)
            open_trades = [trade for trade in open_trades if trade.exchange == parsed_signal.exchange]
            quantity = sum(trade.broker_position_quantity or trade.filled_quantity for trade in open_trades)
            result = order_service.exit_position(
                parsed_signal.symbol,
                parsed_signal.exchange,
                quantity,
                client_order_id=client_order_id,
                reference_price=parsed_signal.price,
            )
        elif requested_order_type in {"L", "LIMIT"} and parsed_signal.price is not None:
            result = order_service.place_limit_order(
                parsed_signal.symbol,
                parsed_signal.exchange,
                transaction_type,
                parsed_signal.quantity,
                parsed_signal.price,
                client_order_id=client_order_id,
                reference_price=parsed_signal.price,
            )
        elif requested_order_type in {"SL", "SL-M"} and parsed_signal.price is not None:
            trigger_price = parsed_signal.raw_payload.get("trigger_price")
            trigger_value = float(trigger_price) if trigger_price is not None else parsed_signal.price
            result = order_service.place_stoploss_order(
                parsed_signal.symbol,
                parsed_signal.exchange,
                transaction_type,
                parsed_signal.quantity,
                parsed_signal.price,
                trigger_value,
                client_order_id=client_order_id,
                reference_price=parsed_signal.price,
            )
        else:
            result = order_service.place_market_order(
                parsed_signal.symbol,
                parsed_signal.exchange,
                transaction_type,
                parsed_signal.quantity,
                client_order_id=client_order_id,
                reference_price=parsed_signal.price,
            )
    except KotakOrderError as exc:
        order = trade_logger.update_order_status(
            db,
            order,
            status="REJECTED",
            response_json={"error": str(exc)},
            rejection_reason=str(exc),
        )
        if trade is not None:
            trade_logger.update_trade_state(db, trade, status=TRADE_REJECTED, reconciliation_note=str(exc))
        logger.exception("Order placement failed", extra={"signal_id": signal.id})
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

    if trade is not None:
        entry_state = result.status if result.status in {"FILLED", "PARTIAL"} else TRADE_PLACED
        trade_logger.update_trade_state(
            db,
            trade,
            status=entry_state,
            filled_quantity=result.filled_quantity,
            broker_position_quantity=result.filled_quantity,
            entry_price=result.average_fill_price or parsed_signal.price,
            broker_trade_id=result.broker_order_id,
        )
    elif parsed_signal.action == "EXIT" and settings.trading_mode == "paper":
        trade_logger.apply_exit_fill(
            db,
            symbol=parsed_signal.symbol,
            exchange=parsed_signal.exchange,
            fill_quantity=result.filled_quantity,
            exit_order_id=order.id,
            exit_price=result.average_fill_price or parsed_signal.price,
        )

    if settings.trading_mode == "live":
        session_snapshot = request.app.state.auth_service.get_session_snapshot()
        if session_snapshot:
            expires_at = None
            expires_at_raw = session_snapshot.get("expires_at")
            if isinstance(expires_at_raw, str):
                expires_at = datetime.fromisoformat(expires_at_raw)
            trade_logger.log_broker_session(
                db,
                broker=settings.broker,
                mode=settings.trading_mode,
                status="ACTIVE",
                expires_at=expires_at,
                response_json=session_snapshot,
            )

    logger.info(
        "Alert executed successfully",
        extra={"signal_id": signal.id, "order_id": order.id, "broker_order_id": order.broker_order_id},
    )
    return WebhookResponse(
        success=True,
        status=order.status,
        message="Alert processed successfully",
        signal_id=signal.id,
        order_id=order.id,
        broker_order_id=order.broker_order_id,
    )
