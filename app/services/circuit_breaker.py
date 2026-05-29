from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from app.config import Settings


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@dataclass
class CircuitSnapshot:
    state: str
    reason: str | None
    startup_recovery_complete: bool
    last_success_at: datetime | None
    last_failure_at: datetime | None
    heartbeat_healthy: bool


class CircuitBreakerService:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.state = "CLOSED"
        self.reason: str | None = None
        self.last_success_at: datetime | None = None
        self.last_failure_at: datetime | None = None
        self.last_transition_at: datetime = utcnow()
        self.consecutive_failures = 0
        self.startup_recovery_complete = not settings.is_live_mode

    def trip(self, reason: str) -> None:
        self.state = "OPEN"
        self.reason = reason
        self.last_failure_at = utcnow()
        self.last_transition_at = self.last_failure_at

    def reset(self) -> None:
        self.state = "CLOSED"
        self.reason = None
        self.consecutive_failures = 0
        self.last_success_at = utcnow()
        self.last_transition_at = self.last_success_at

    def mark_startup_recovery_complete(self) -> None:
        self.startup_recovery_complete = True

    def mark_startup_recovery_pending(self) -> None:
        self.startup_recovery_complete = False

    def record_heartbeat_success(self) -> None:
        self.last_success_at = utcnow()
        self.consecutive_failures = 0
        if self.state == "OPEN" and self.reason and "heartbeat" in self.reason.lower():
            self.reset()

    def record_heartbeat_failure(self, reason: str) -> None:
        self.consecutive_failures += 1
        self.last_failure_at = utcnow()
        if self.consecutive_failures >= self.settings.broker_heartbeat_failure_threshold:
            self.trip(f"Broker heartbeat failure: {reason}")

    def can_execute_live_orders(self) -> tuple[bool, str | None]:
        if not self.startup_recovery_complete:
            return False, "Startup recovery is not complete yet"
        if self.state != "OPEN":
            return True, None
        cooldown_deadline = self.last_transition_at + timedelta(seconds=self.settings.circuit_breaker_cooldown_seconds)
        if utcnow() >= cooldown_deadline:
            self.state = "HALF_OPEN"
            return True, None
        return False, self.reason

    def snapshot(self) -> CircuitSnapshot:
        heartbeat_healthy = self.last_success_at is not None and (
            utcnow() - self.last_success_at
        ) <= timedelta(seconds=self.settings.broker_heartbeat_timeout_seconds)
        return CircuitSnapshot(
            state=self.state,
            reason=self.reason,
            startup_recovery_complete=self.startup_recovery_complete,
            last_success_at=self.last_success_at,
            last_failure_at=self.last_failure_at,
            heartbeat_healthy=heartbeat_healthy,
        )
