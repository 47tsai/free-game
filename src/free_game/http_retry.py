"""Shared retry policy for idempotent GET requests.

Only GETs are retried: repeating a GET cannot create a duplicate side
effect, while POST/PUT/Discord deliveries must never be auto-retried.
Retries cover HTTP 429/5xx and transport errors, honour Retry-After
(clamped to 30 seconds), and otherwise back off exponentially.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError

MAX_ATTEMPTS = 3
MAX_RETRY_AFTER_SECONDS = 30.0
_BASE_DELAY_SECONDS = 1.0


def is_retryable_status(code: int) -> bool:
    """Whether an HTTP status is worth one more GET attempt."""
    return code == 429 or 500 <= code < 600


def retry_delay_seconds(attempt: int, headers=None, *, max_delay_seconds: float = MAX_RETRY_AFTER_SECONDS) -> float:
    """Delay before retry ``attempt`` (0-based).

    A Retry-After header wins (seconds, or an HTTP date), clamped to
    ``max_delay_seconds``; otherwise exponential backoff capped the same way.
    """
    retry_after = None
    if headers is not None:
        raw = headers.get("Retry-After")
        if raw is not None:
            retry_after = _parse_retry_after(str(raw))
    if retry_after is not None:
        return max(0.0, min(retry_after, max_delay_seconds))
    return min(_BASE_DELAY_SECONDS * (2 ** attempt), max_delay_seconds)


def _parse_retry_after(raw: str) -> float | None:
    raw = raw.strip()
    if raw.isdigit():
        return float(raw)
    try:
        parsed = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return (parsed - datetime.now(timezone.utc)).total_seconds()


def call_with_get_retry(operation, *, max_attempts: int = MAX_ATTEMPTS, sleep_fn=None):
    """Run a zero-arg GET ``operation``, retrying transient failures.

    Retries HTTP 429/5xx (via :func:`is_retryable_status`) and transport
    errors. The final failure is re-raised unchanged so callers keep their
    existing error mapping; non-retryable errors raise immediately.
    """
    sleep = sleep_fn or time.sleep
    attempts = max(1, max_attempts)
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            return operation()
        except HTTPError as exc:
            last_error = exc
            if not is_retryable_status(exc.code) or attempt >= attempts - 1:
                raise
            sleep(retry_delay_seconds(attempt, exc.headers))
        except URLError as exc:
            last_error = exc
            if attempt >= attempts - 1:
                raise
            sleep(retry_delay_seconds(attempt))
    if last_error is not None:
        raise last_error
    raise RuntimeError("get retry exhausted without an operation error")
