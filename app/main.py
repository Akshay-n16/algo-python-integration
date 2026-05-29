from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import Settings, get_settings
from app.database import create_db_engine, create_session_factory, init_db
from app.routes.health import router as health_router
from app.routes.trades import router as trades_router
from app.routes.webhook import router as webhook_router
from app.services.circuit_breaker import CircuitBreakerService
from app.services.duplicate_guard import DuplicateAlertGuard
from app.services.kotak_auth import KotakAuthService
from app.services.kotak_orders import KotakOrderService
from app.services.reconciliation import BrokerReconciliationService
from app.services.risk_engine import RiskEngine
from app.services.trade_logger import TradeLogger
from app.utils.logging import setup_logging


def create_app(settings: Settings | None = None) -> FastAPI:
    app_settings = settings or get_settings()
    setup_logging(app_settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        engine = create_db_engine(app_settings.database_url)
        session_factory = create_session_factory(engine)
        init_db(engine)

        app.state.settings = app_settings
        app.state.engine = engine
        app.state.session_factory = session_factory
        app.state.trade_logger = TradeLogger()
        app.state.duplicate_guard = DuplicateAlertGuard()
        app.state.circuit_breaker = CircuitBreakerService(app_settings)
        app.state.auth_service = KotakAuthService(app_settings)
        app.state.order_service = KotakOrderService(app_settings, app.state.auth_service)
        app.state.reconciliation_service = BrokerReconciliationService(
            app_settings,
            session_factory,
            app.state.order_service,
            app.state.trade_logger,
            app.state.circuit_breaker,
        )
        app.state.risk_engine = RiskEngine(
            app_settings,
            app.state.duplicate_guard,
            app.state.circuit_breaker,
            app.state.reconciliation_service,
        )
        await app.state.reconciliation_service.start()
        yield
        await app.state.reconciliation_service.stop()
        engine.dispose()

    app = FastAPI(title=app_settings.app_name, lifespan=lifespan)
    app.include_router(health_router)
    app.include_router(webhook_router)
    app.include_router(trades_router)
    return app


app = create_app()
