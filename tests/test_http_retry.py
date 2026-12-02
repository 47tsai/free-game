from __future__ import annotations

from urllib.error import HTTPError, URLError

from free_game.http_retry import (
    call_with_get_retry,
    is_retryable_status,
    retry_delay_seconds,
)


def _http_error(code: int, retry_after: str | None = None) -> HTTPError:
    headers = {"Retry-After": retry_after} if retry_after is not None else None
    return HTTPError("https://example.test/", code, "error", headers, None)


def test_retryable_statuses_are_429_and_5xx_only():
    assert is_retryable_status(429)
    assert is_retryable_status(500)
    assert is_retryable_status(503)
    assert not is_retryable_status(400)
    assert not is_retryable_status(404)
    assert not is_retryable_status(200)


def test_retry_after_header_wins_but_is_clamped_to_30_seconds():
    assert retry_delay_seconds(0, {"Retry-After": "120"}) == 30.0
    assert retry_delay_seconds(0, {"Retry-After": "5"}) == 5.0


def test_backoff_without_retry_after_is_exponential_and_capped():
    assert retry_delay_seconds(0) == 1.0
    assert retry_delay_seconds(1) == 2.0
    assert retry_delay_seconds(2) == 4.0
    assert retry_delay_seconds(10) == 30.0


def test_get_retry_succeeds_after_transient_500s():
    sleeps: list[float] = []
    calls = {"count": 0}

    def flaky():
        calls["count"] += 1
        if calls["count"] < 3:
            raise _http_error(500)
        return "ok"

    assert call_with_get_retry(flaky, sleep_fn=sleeps.append) == "ok"
    assert calls["count"] == 3
    assert sleeps == [1.0, 2.0]


def test_get_retry_does_not_retry_400():
    calls = {"count": 0}

    def bad_request():
        calls["count"] += 1
        raise _http_error(400)

    try:
        call_with_get_retry(bad_request, sleep_fn=lambda _: None)
    except HTTPError as exc:
        assert exc.code == 400
    else:
        raise AssertionError("expected HTTPError")
    assert calls["count"] == 1


def test_get_retry_retries_transport_errors_then_gives_up():
    calls = {"count": 0}

    def always_down():
        calls["count"] += 1
        raise URLError("connection reset")

    try:
        call_with_get_retry(always_down, sleep_fn=lambda _: None)
    except URLError:
        pass
    else:
        raise AssertionError("expected URLError")
    assert calls["count"] == 3
