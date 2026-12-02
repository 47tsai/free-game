import io
import json
from urllib.error import HTTPError

from free_game.fgc import fetch_fgc_claims, last_message_id, parse_fgc_messages


class FakeResponse:
    status = 200

    def __init__(self, body: bytes):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit: int) -> bytes:
        return self._body[:limit]


def _ndjson(*events: dict) -> bytes:
    return ("\n".join(json.dumps(event) for event in events)).encode("utf-8")



def test_parses_fgc_claim_message():
    payload = json.dumps({"message": "**Steam** (Chi):\n• **[Hexologic](https://store.steampowered.com/app/785890/Hexologic/)**: claimed"})
    claims = parse_fgc_messages(payload)
    assert claims == [{"platform": "steam", "external_product_id": "785890", "title": "Hexologic", "store_url": "https://store.steampowered.com/app/785890/Hexologic/"}]


def test_ignores_unclaimed_and_unrecognized_messages():
    payload = json.dumps({"message": "**Steam** (Chi):\n• **[Example](https://store.steampowered.com/app/1/Example/)**: available"})
    assert parse_fgc_messages(payload) == []


def test_unknown_platform_uses_store_url_host_as_identity():
    payload = json.dumps({"message": "**Mystery Store** (Chi):\n• **[Mystery Game](https://new-store.example/products/abc)**: claimed"})
    claims = parse_fgc_messages(payload)
    assert claims[0]["platform"] == "new-store.example"
    assert claims[0]["external_product_id"] == "abc"


def test_parse_includes_claim_time():
    payload = json.dumps({"time": 1795792237, "message": "**GOG** (Chi):\n• **[Dead Age 2](https://www.gog.com/en)**: claimed"})
    claims = parse_fgc_messages(payload)
    assert claims == [{"platform": "gog", "external_product_id": None, "title": "Dead Age 2", "store_url": "https://www.gog.com/en", "claimed_at": "2026-11-27T15:10:37Z"}]


def test_gog_homepage_link_has_no_product_id():
    # Regression: the Dead Age 2 FGC message linked to
    # https://www.gog.com/en, whose last path segment "en" was used as
    # the product id and created a duplicate record.
    payload = json.dumps({"message": "**GOG** (Chi):\n• **[Dead Age 2](https://www.gog.com/en)**: claimed"})
    claims = parse_fgc_messages(payload)
    assert claims == [{"platform": "gog", "external_product_id": None, "title": "Dead Age 2", "store_url": "https://www.gog.com/en"}]


def test_claim_without_platform_header_normalizes_store_hostname():
    # Regression: without a **Steam** header the hostname
    # "store.steampowered.com" was used as the platform, so the claim
    # computed a different game id than the ingested article ("steam").
    payload = json.dumps({"message": "• **[Hexologic](https://store.steampowered.com/app/785890/Hexologic/)**: claimed"})
    claims = parse_fgc_messages(payload)
    assert claims == [{"platform": "steam", "external_product_id": "785890", "title": "Hexologic", "store_url": "https://store.steampowered.com/app/785890/Hexologic/"}]


def test_claim_without_platform_header_normalizes_epic_hostname():
    payload = json.dumps({"message": "• **[Example](https://store.epicgames.com/en-US/p/example-abc123)**: claimed"})
    claims = parse_fgc_messages(payload)
    assert claims[0]["platform"] == "epic"
    assert claims[0]["external_product_id"] == "example-abc123"


def test_fetch_returns_claims_and_cursor_and_uses_since_id(monkeypatch):
    captured = {}
    payload = _ndjson(
        {"id": "msg-1", "message": "**Steam** (Chi):\n• **[Hexologic](https://store.steampowered.com/app/785890/Hexologic/)**: claimed"},
        {"id": "msg-2", "message": "unrelated"},
    )

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        return FakeResponse(payload)

    monkeypatch.setattr("free_game.fgc.urlopen", fake_urlopen)
    claims, cursor = fetch_fgc_claims(since="msg-0", sleep_fn=lambda _: None)
    assert captured["url"].endswith("since=msg-0")
    assert claims[0]["platform"] == "steam"
    assert claims[0]["external_product_id"] == "785890"
    assert cursor == "msg-2"
    assert last_message_id(payload) == "msg-2"


def test_fetch_defaults_to_24h_window_without_cursor(monkeypatch):
    captured = {}

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        return FakeResponse(_ndjson({"id": "msg-1", "message": "hi"}))

    monkeypatch.setattr("free_game.fgc.urlopen", fake_urlopen)
    _, cursor = fetch_fgc_claims(sleep_fn=lambda _: None)
    assert captured["url"].endswith("since=24h")
    assert cursor == "msg-1"


def test_fetch_retries_transient_500_then_succeeds(monkeypatch):
    calls = {"count": 0}
    payload = _ndjson({"id": "msg-7", "message": "**Steam** (Chi):\n• **[Hexologic](https://store.steampowered.com/app/785890/Hexologic/)**: claimed"})

    def flaky_urlopen(request, timeout):
        calls["count"] += 1
        if calls["count"] < 3:
            raise HTTPError(request.full_url, 500, "error", None, io.BytesIO(b""))
        return FakeResponse(payload)

    monkeypatch.setattr("free_game.fgc.urlopen", flaky_urlopen)
    claims, cursor = fetch_fgc_claims(sleep_fn=lambda _: None)
    assert calls["count"] == 3
    assert len(claims) == 1
    assert cursor == "msg-7"


def test_fetch_does_not_retry_400(monkeypatch):
    calls = {"count": 0}

    def failing_urlopen(request, timeout):
        calls["count"] += 1
        raise HTTPError(request.full_url, 400, "error", None, io.BytesIO(b""))

    monkeypatch.setattr("free_game.fgc.urlopen", failing_urlopen)
    try:
        fetch_fgc_claims(sleep_fn=lambda _: None)
    except Exception as exc:
        assert str(exc) == "ntfy_http_400"
    else:
        raise AssertionError("expected FGCError")
    assert calls["count"] == 1


def test_fetch_falls_back_to_24h_when_cursor_is_stale(monkeypatch):
    seen_urls = []
    payload = _ndjson({"id": "msg-9", "message": "**Steam** (Chi):\n• **[Hexologic](https://store.steampowered.com/app/785890/Hexologic/)**: claimed"})

    def fake_urlopen(request, timeout):
        seen_urls.append(request.full_url)
        if "since=old-id" in request.full_url:
            raise HTTPError(request.full_url, 404, "not found", None, io.BytesIO(b""))
        return FakeResponse(payload)

    monkeypatch.setattr("free_game.fgc.urlopen", fake_urlopen)
    claims, cursor = fetch_fgc_claims(since="old-id", sleep_fn=lambda _: None)
    assert seen_urls == [
        "https://ntfy.sh/47tsai-fgc/json?poll=1&since=old-id",
        "https://ntfy.sh/47tsai-fgc/json?poll=1&since=24h",
    ]
    assert len(claims) == 1
    assert cursor == "msg-9"
