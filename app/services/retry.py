from __future__ import annotations

import time
from collections.abc import Callable
from typing import TypeVar

T = TypeVar("T")


def retry_sync(
    operation: Callable[[], T],
    *,
    attempts: int,
    base_delay_seconds: float,
    max_delay_seconds: float,
) -> T:
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return operation()
        except Exception as exc:
            last_error = exc
            if attempt >= attempts:
                break
            sleep_for = min(base_delay_seconds * (2 ** (attempt - 1)), max_delay_seconds)
            time.sleep(sleep_for)
    assert last_error is not None
    raise last_error
