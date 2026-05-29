from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Order, Trade
from app.schemas import ParsedSignal
from app.services.circuit_breaker import CircuitBreakerService
from app.services.duplicate_guard import DuplicateAlertGuard
from app.services.reconciliation import BrokerReconciliationService
from app.services.state_machine import ACTIVE_ENTRY_ORDER_STATES, OPEN_POSITION_TRADE_STATES, TRADE_CLOSED
from app.utils.time_utils import is_within_window, local_day_bounds_utc_naive, now_in_timezone


@dataclass
class RiskDecision:
    allowed: bool
    reason: str | None = None


class RiskEngine:
    def __init__(
        self,
        settings: Settings,
        duplicate_guard: DuplicateAlertGuard,
        circuit_breaker: CircuitBreakerService,
        reconciliation_service: BrokerReconciliationService,
    ) -> None:
        self.settings = settings
        self.duplicate_guard = duplicate_guard
        self.circuit_breaker = circuit_breaker
        self.reconciliation_service = reconciliation_service

    def evaluate(self, db: Session, signal: ParsedSignal) -> RiskDecision:
        if signal.symbol.upper() not in self.settings.allowed_symbols:
            return RiskDecision(False, "Symbol is not allowed")

        if signal.action not in {"BUY", "SELL", "EXIT"}:
            return RiskDecision(False, "Action is not allowed")

        current_time = now_in_timezone(self.settings.trading_timezone)
        if not is_within_window(current_time, self.settings.trading_window_start, self.settings.trading_window_end):
            return RiskDecision(False, "Signal received outside allowed trading window")

        if self.duplicate_guard.is_duplicate(db, signal.alert_id):
            return RiskDecision(False, "Duplicate alert_id detected")

        if self.settings.is_live_mode:
            can_execute_live, reason = self.circuit_breaker.can_execute_live_orders()
            if not can_execute_live:
                return RiskDecision(False, reason or "Global circuit breaker is open")

        if signal.action != "EXIT" and self._entry_orders_today(db) >= self.settings.max_trades_per_day:
            return RiskDecision(False, "Max trades per day reached")

        if signal.action != "EXIT" and self._open_positions_for_symbol(db, signal.symbol, signal.exchange) >= self.settings.max_open_positions_per_symbol:
            return RiskDecision(False, "Max open positions per symbol reached")

        if signal.action == "EXIT" and self._open_positions_for_symbol(db, signal.symbol, signal.exchange) == 0:
            return RiskDecision(False, "No open position available to exit")

        if signal.action != "EXIT" and self._has_pending_entry_order(db, signal.symbol, signal.exchange):
            return RiskDecision(False, "An active entry order already exists for this symbol")

        if signal.action != "EXIT" and self._current_daily_loss(db) >= self.settings.max_daily_loss:
            return RiskDecision(False, "Max daily loss reached")

        if self.settings.is_live_mode and not self.settings.enable_live_orders:
            return RiskDecision(False, "Live mode blocked because ENABLE_LIVE_ORDERS is not true")

        return RiskDecision(True)

    def _entry_orders_today(self, db: Session) -> int:
        day_start, day_end = local_day_bounds_utc_naive(self.settings.trading_timezone)
        statement = select(func.count(Order.id)).where(
            Order.action.in_(("BUY", "SELL")),
            Order.created_at >= day_start,
            Order.created_at < day_end,
            Order.status.in_(tuple(ACTIVE_ENTRY_ORDER_STATES)),
        )
        count = db.execute(statement).scalar_one()
        return int(count or 0)

    def _open_positions_for_symbol(self, db: Session, symbol: str, exchange: str) -> int:
        if self.settings.is_live_mode:
            return 1 if self.reconciliation_service.has_live_position(symbol, exchange) else 0
        statement = select(func.count(Trade.id)).where(
            Trade.symbol == symbol,
            Trade.exchange == exchange,
            Trade.status.in_(tuple(OPEN_POSITION_TRADE_STATES)),
            Trade.broker_position_quantity > 0,
        )
        count = db.execute(statement).scalar_one()
        return int(count or 0)

    def _has_pending_entry_order(self, db: Session, symbol: str, exchange: str) -> bool:
        if self.settings.is_live_mode and self.reconciliation_service.has_pending_live_order(db, symbol, exchange):
            return True
        statement = select(func.count(Order.id)).where(
            Order.symbol == symbol,
            Order.exchange == exchange,
            Order.action.in_(("BUY", "SELL")),
            Order.status.in_(tuple(ACTIVE_ENTRY_ORDER_STATES)),
        )
        count = db.execute(statement).scalar_one()
        return int(count or 0) > 0

    def _current_daily_loss(self, db: Session) -> float:
        day_start, day_end = local_day_bounds_utc_naive(self.settings.trading_timezone)
        statement = select(func.coalesce(func.sum(Trade.pnl), 0.0)).where(
            Trade.status == TRADE_CLOSED,
            Trade.closed_at >= day_start,
            Trade.closed_at < day_end,
        )
        pnl = float(db.execute(statement).scalar_one() or 0.0)
        return abs(pnl) if pnl < 0 else 0.0
