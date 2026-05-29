from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from threading import Lock
from typing import Any

import pyotp

from app.config import Settings
from app.utils.logging import get_logger

logger = get_logger(__name__)


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class KotakAuthError(Exception):
    """Raised when broker authentication fails."""


@dataclass
class AuthSession:
    authenticated_at: datetime
    expires_at: datetime
    metadata: dict[str, Any]

    @property
    def is_valid(self) -> bool:
        return utcnow() < self.expires_at


class KotakAuthService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._lock = Lock()
        self._client: Any | None = None
        self._session: AuthSession | None = None

    def get_authenticated_client(self) -> Any:
        with self._lock:
            if self._client is not None and self._session and self._session.is_valid:
                return self._client

            if not self.settings.live_orders_enabled:
                raise KotakAuthError("Live client requested while live trading is disabled")

            self._client = self._build_client()
            metadata = self._login(self._client)
            authenticated_at = utcnow()
            expires_at = authenticated_at + timedelta(minutes=self.settings.kotak_session_ttl_minutes)
            self._session = AuthSession(
                authenticated_at=authenticated_at,
                expires_at=expires_at,
                metadata=metadata,
            )
            return self._client

    def get_session_snapshot(self) -> dict[str, Any] | None:
        if not self._session:
            return None
        return {
            "authenticated_at": self._session.authenticated_at.isoformat(),
            "expires_at": self._session.expires_at.isoformat(),
            "metadata": self._session.metadata,
        }

    def _build_client(self) -> Any:
        if not self.settings.kotak_consumer_key:
            raise KotakAuthError("KOTAK_CONSUMER_KEY is required for live trading")
        if not self.settings.kotak_mobile_number:
            raise KotakAuthError("KOTAK_MOBILE_NUMBER is required for live trading")
        if not self.settings.kotak_totp_secret:
            raise KotakAuthError("KOTAK_TOTP_SECRET is required for live trading")
        if not self.settings.kotak_mpin:
            raise KotakAuthError("KOTAK_MPIN is required for live trading")
        if not self.settings.kotak_ucc:
            raise KotakAuthError(
                "KOTAK_UCC is required for the current Kotak Neo v2 login flow. "
                "KOTAK_PASSWORD and KOTAK_CONSUMER_SECRET are retained only as placeholders."
            )

        try:
            from neo_api_client import NeoAPI
        except ImportError as exc:
            raise KotakAuthError(
                "neo_api_client is not installed. Install requirements before using live Kotak integration."
            ) from exc

        return NeoAPI(
            environment="prod",
            access_token=None,
            neo_fin_key=None,
            consumer_key=self.settings.kotak_consumer_key,
        )

    def _login(self, client: Any) -> dict[str, Any]:
        totp = pyotp.TOTP(self.settings.kotak_totp_secret).now()
        try:
            login_response = client.totp_login(
                mobile_number=self.settings.kotak_mobile_number,
                ucc=self.settings.kotak_ucc,
                totp=totp,
            )
            validate_response = client.totp_validate(mpin=self.settings.kotak_mpin)
        except Exception as exc:  # pragma: no cover - broker runtime path
            logger.exception("Kotak login failed")
            raise KotakAuthError(f"Kotak authentication failed: {exc}") from exc

        logger.info("Kotak session established", extra={"broker": "kotak"})
        return {
            "login_response": _json_safe(login_response),
            "validate_response": _json_safe(validate_response),
        }


def _json_safe(value: Any) -> Any:
    if isinstance(value, (dict, list, str, int, float, bool)) or value is None:
        return value
    if hasattr(value, "to_dict"):
        return value.to_dict()
    return str(value)
