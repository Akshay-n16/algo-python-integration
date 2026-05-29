from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.database import create_db_engine, create_session_factory, init_db
from app.models import Trade
from app.services.circuit_breaker import CircuitBreakerService
from app.services.reconciliation import BrokerOrderSnapshot, BrokerPositionSnapshot, BrokerReconciliationService
from app.services.state_machine import ORDER_PENDING, ORDER_REJECTED, TRADE_FILLED, TRADE_PENDING, TRADE_REJECTED
from app.services.trade_logger import TradeLogger


class DummyOrderService:
    def get_order_report(self):
        return {"raw": []}

    def get_positions(self):
        return {"raw": []}


def _build_db(tmp_path) -> tuple[Settings, Session, TradeLogger, BrokerReconciliationService, CircuitBreakerService]:
    db_path = tmp_path / "reconcile.db"
    settings = Settings(
        WEBHOOK_SECRET="secret",
        TRADING_MODE="live",
        ENABLE_LIVE_ORDERS=True,
        ENABLE_BACKGROUND_TASKS=False,
        ENABLE_ORDER_FEED_WEBSOCKET=False,
        DATABASE_URL=f"sqlite:///{db_path.as_posix()}",
        ALLOWED_SYMBOLS="SILVERMIC",
    )
    engine = create_db_engine(settings.database_url)
    init_db(engine)
    session_factory = create_session_factory(engine)
    db = session_factory()
    trade_logger = TradeLogger()
    circuit_breaker = CircuitBreakerService(settings)
    recon = BrokerReconciliationService(settings, session_factory, DummyOrderService(), trade_logger, circuit_breaker)
    return settings, db, trade_logger, recon, circuit_breaker


def test_reconciliation_marks_rejected_order_and_trade(tmp_path):
    _, db, trade_logger, recon, _ = _build_db(tmp_path)
    order = trade_logger.create_order(
        db,
        signal_id=None,
        client_order_id="co-reject-1",
        broker="kotak",
        mode="live",
        symbol="SILVERMIC",
        exchange="MCX",
        action="BUY",
        quantity=1,
        order_type="MKT",
        requested_price=100.0,
        broker_order_id="BROKER-1",
        status=ORDER_PENDING,
        response_json={},
    )
    trade = trade_logger.create_trade(
        db,
        signal_id=None,
        entry_order_id=order.id,
        strategy="TEST",
        symbol="SILVERMIC",
        exchange="MCX",
        side="LONG",
        quantity=1,
        status=TRADE_PENDING,
        origin="strategy",
        is_orphaned=False,
        entry_price=100.0,
    )

    recon.apply_reconciliation_snapshot(
        db,
        broker_orders=[
            BrokerOrderSnapshot(
                broker_order_id="BROKER-1",
                client_order_id="co-reject-1",
                symbol="SILVERMIC",
                exchange="MCX",
                action="BUY",
                requested_quantity=1,
                filled_quantity=0,
                average_fill_price=None,
                broker_status="rejected",
                rejection_reason="RMS block",
                raw={"status": "rejected"},
            )
        ],
        broker_positions=[],
        source="test",
    )

    db.refresh(order)
    db.refresh(trade)
    assert order.status == ORDER_REJECTED
    assert trade.status == TRADE_REJECTED


def test_reconciliation_recovers_orphan_broker_position(tmp_path):
    _, db, _, recon, _ = _build_db(tmp_path)
    recon.apply_reconciliation_snapshot(
        db,
        broker_orders=[],
        broker_positions=[
            BrokerPositionSnapshot(
                symbol="SILVERMIC",
                exchange="MCX",
                quantity=1,
                side="LONG",
                average_price=101.5,
                raw={"net_quantity": 1},
            )
        ],
        source="startup",
    )

    positions = recon.get_position_reads()
    assert len(positions) == 1
    recovered_trade = db.execute(select(Trade)).scalars().one()
    assert recovered_trade.status == TRADE_FILLED
    assert recovered_trade.is_orphaned is True
    assert recovered_trade.origin == "broker_recovery"


def test_reconciliation_trips_circuit_breaker_on_duplicate_live_trades(tmp_path):
    _, db, trade_logger, recon, circuit_breaker = _build_db(tmp_path)
    trade_logger.create_trade(
        db,
        signal_id=None,
        entry_order_id=None,
        strategy="TEST",
        symbol="SILVERMIC",
        exchange="MCX",
        side="LONG",
        quantity=1,
        status=TRADE_FILLED,
        origin="strategy",
        is_orphaned=False,
        entry_price=100.0,
    )
    trade_logger.create_trade(
        db,
        signal_id=None,
        entry_order_id=None,
        strategy="TEST2",
        symbol="SILVERMIC",
        exchange="MCX",
        side="LONG",
        quantity=1,
        status=TRADE_FILLED,
        origin="strategy",
        is_orphaned=False,
        entry_price=101.0,
    )

    recon.apply_reconciliation_snapshot(
        db,
        broker_orders=[],
        broker_positions=[
            BrokerPositionSnapshot(
                symbol="SILVERMIC",
                exchange="MCX",
                quantity=1,
                side="LONG",
                average_price=101.0,
                raw={},
            )
        ],
        source="restart",
    )

    assert circuit_breaker.snapshot().state == "OPEN"
