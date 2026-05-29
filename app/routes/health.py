from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Request

from app.schemas import HealthResponse

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse)
def health_check(request: Request) -> HealthResponse:
    settings = request.app.state.settings
    reconciliation_snapshot = request.app.state.reconciliation_service.snapshot()
    circuit_snapshot = request.app.state.circuit_breaker.snapshot()
    return HealthResponse(
        status="ok",
        broker=settings.broker,
        mode=settings.trading_mode,
        live_orders_enabled=settings.live_orders_enabled,
        database=settings.database_url,
        broker_heartbeat_healthy=circuit_snapshot.heartbeat_healthy,
        circuit_breaker_state=circuit_snapshot.state,
        circuit_breaker_reason=circuit_snapshot.reason,
        startup_recovery_complete=circuit_snapshot.startup_recovery_complete,
        last_reconciliation_at=reconciliation_snapshot["last_reconciliation_at"],
        order_feed_enabled=bool(reconciliation_snapshot["order_feed_enabled"]),
        timestamp=datetime.now(timezone.utc),
    )
