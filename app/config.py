from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "TradingView Kotak Bot"
    app_env: str = "development"
    api_v1_prefix: str = ""
    log_level: str = "INFO"

    webhook_secret: str = Field("change-me", alias="WEBHOOK_SECRET")
    trading_mode: Literal["paper", "live"] = Field("paper", alias="TRADING_MODE")
    enable_live_orders: bool = Field(False, alias="ENABLE_LIVE_ORDERS")
    broker: str = Field("kotak", alias="BROKER")

    kotak_consumer_key: str | None = Field(None, alias="KOTAK_CONSUMER_KEY")
    kotak_consumer_secret: str | None = Field(None, alias="KOTAK_CONSUMER_SECRET")
    kotak_mobile_number: str | None = Field(None, alias="KOTAK_MOBILE_NUMBER")
    kotak_password: str | None = Field(None, alias="KOTAK_PASSWORD")
    kotak_totp_secret: str | None = Field(None, alias="KOTAK_TOTP_SECRET")
    kotak_mpin: str | None = Field(None, alias="KOTAK_MPIN")
    kotak_ucc: str | None = Field(None, alias="KOTAK_UCC")
    kotak_product: str = Field("MIS", alias="KOTAK_PRODUCT")
    kotak_validity: str = Field("DAY", alias="KOTAK_VALIDITY")
    kotak_amo: str = Field("NO", alias="KOTAK_AMO")
    kotak_paper_exchange_segment: str = Field("mcx_fo", alias="KOTAK_PAPER_EXCHANGE_SEGMENT")
    kotak_session_ttl_minutes: int = Field(480, alias="KOTAK_SESSION_TTL_MINUTES")
    enable_background_tasks: bool = Field(True, alias="ENABLE_BACKGROUND_TASKS")
    enable_order_feed_websocket: bool = Field(True, alias="ENABLE_ORDER_FEED_WEBSOCKET")
    startup_reconciliation_required: bool = Field(True, alias="STARTUP_RECONCILIATION_REQUIRED")
    reconciliation_poll_interval_seconds: int = Field(10, alias="RECONCILIATION_POLL_INTERVAL_SECONDS")
    broker_heartbeat_timeout_seconds: int = Field(30, alias="BROKER_HEARTBEAT_TIMEOUT_SECONDS")
    broker_heartbeat_failure_threshold: int = Field(3, alias="BROKER_HEARTBEAT_FAILURE_THRESHOLD")
    circuit_breaker_cooldown_seconds: int = Field(60, alias="CIRCUIT_BREAKER_COOLDOWN_SECONDS")
    max_retry_attempts: int = Field(5, alias="MAX_RETRY_ATTEMPTS")
    retry_base_delay_seconds: float = Field(0.5, alias="RETRY_BASE_DELAY_SECONDS")
    retry_max_delay_seconds: float = Field(8.0, alias="RETRY_MAX_DELAY_SECONDS")
    enforce_slippage_protection: bool = Field(True, alias="ENFORCE_SLIPPAGE_PROTECTION")
    require_quote_for_slippage: bool = Field(False, alias="REQUIRE_QUOTE_FOR_SLIPPAGE")
    max_slippage_pct: float = Field(0.5, alias="MAX_SLIPPAGE_PCT")

    max_trades_per_day: int = Field(5, alias="MAX_TRADES_PER_DAY")
    max_daily_loss: float = Field(3000.0, alias="MAX_DAILY_LOSS")
    max_open_positions_per_symbol: int = Field(1, alias="MAX_OPEN_POSITIONS_PER_SYMBOL")
    allowed_symbols: list[str] = Field(default_factory=lambda: ["SILVERMIC"], alias="ALLOWED_SYMBOLS")
    database_url: str = Field("sqlite:///./trades.db", alias="DATABASE_URL")
    trading_timezone: str = Field("Asia/Kolkata", alias="TRADING_TIMEZONE")
    trading_window_start: str = Field("09:00", alias="TRADING_WINDOW_START")
    trading_window_end: str = Field("23:30", alias="TRADING_WINDOW_END")

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        populate_by_name=True,
    )

    @field_validator("allowed_symbols", mode="before")
    @classmethod
    def parse_allowed_symbols(cls, value: object) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            return [item.strip().upper() for item in value.split(",") if item.strip()]
        if isinstance(value, list):
            return [str(item).strip().upper() for item in value if str(item).strip()]
        raise ValueError("ALLOWED_SYMBOLS must be a comma-separated string or list")

    @property
    def is_live_mode(self) -> bool:
        return self.trading_mode == "live"

    @property
    def live_orders_enabled(self) -> bool:
        return self.is_live_mode and self.enable_live_orders


@lru_cache
def get_settings() -> Settings:
    return Settings()
