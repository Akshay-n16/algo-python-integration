from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Signal


class DuplicateAlertGuard:
    def is_duplicate(self, db: Session, alert_id: str | None) -> bool:
        if not alert_id:
            return False
        statement = select(Signal.id).where(Signal.alert_id == alert_id, Signal.status == "accepted").limit(1)
        return db.execute(statement).scalar_one_or_none() is not None
