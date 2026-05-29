from __future__ import annotations

from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


@pytest.fixture
def settings(tmp_path) -> Settings:
    db_path = tmp_path / "test.db"
    return Settings(
        WEBHOOK_SECRET="test-secret",
        TRADING_MODE="paper",
        ENABLE_LIVE_ORDERS=False,
        BROKER="kotak",
        ALLOWED_SYMBOLS="SILVERMIC",
        DATABASE_URL=f"sqlite:///{db_path.as_posix()}",
        MAX_TRADES_PER_DAY=5,
        MAX_DAILY_LOSS=3000,
        MAX_OPEN_POSITIONS_PER_SYMBOL=1,
        TRADING_WINDOW_START="00:00",
        TRADING_WINDOW_END="23:59",
        ENABLE_BACKGROUND_TASKS=False,
        ENABLE_ORDER_FEED_WEBSOCKET=False,
    )


@pytest.fixture
def client(settings: Settings) -> Generator[TestClient, None, None]:
    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client
