from __future__ import annotations

import json
from datetime import datetime, timezone

from free_game.adapters.base import NormalizedCandidate
from free_game.cli import collect_candidates, error_summary, main
from free_game.runner import HTTPFetchResponse, SourceFetchError


RSS = """<rss><channel><item><title>限時免費《Hexologic》</title><link>https://www.4gamers.com.tw/news/detail/123</link><guid>article-123</guid><description>限免</description></item></channel></rss>""".encode("utf-8")


def test_collect_candidates_extracts_storefront_product(monkeypatch):
    class FakeFetcher:
        def fetch(self, url):
            assert url == "https://www.4gamers.com.tw/news/detail/123"
            return HTTPFetchResponse(b'<html><head><meta property="og:image" content="https://example.com/cover.jpg"></head><body><a href="https://store.steampowered.com/app/785890/Hexologic/">Hexologic</a></body></html>', 200, url)
    candidates, failures, skipped = collect_candidates(RSS, fetcher=FakeFetcher())
    assert failures == []
    assert skipped == []
    assert len(candidates) == 1
    assert candidates[0].platform == "steam"
    assert candidates[0].external_product_id == "785890"
    assert candidates[0].title == "Hexologic"
    assert candidates[0].article_url.endswith("/123")
    assert candidates[0].image_url == "https://example.com/cover.jpg"


def test_collect_candidates_skips_article_without_any_storefront_signal():
    # An RSS-matched article with no storefront-domain URL in any parsed
    # href/src attribute (e.g. a Twitch Drops serial-code giveaway) is a
    # non-offer news item, not an extraction failure: it is skipped and the
    # run must not fail because of it.
    class FakeFetcher:
        def fetch(self, url):
            body = b"<html><body>No storefront link</body></html>"
            return HTTPFetchResponse(body, 200, url)
    candidates, failures, skipped = collect_candidates(RSS, fetcher=FakeFetcher())
    assert candidates == []
    assert failures == []
    assert skipped == [{
        "article_id": "article-123",
        "error": "no_storefront_signal",
        "category": "non_offer_article",
        "dlc_only": False,
        "dlc_only_reason": "",
        "dlc_links_skipped": 0,
        "untitled_links_skipped": 0,
        "html_bytes": len(b"<html><body>No storefront link</body></html>"),
        "external_links_found": 0,
        "storefront_links_found": 0,
        "storefront_url_attributes_seen": 0,
        "raw_storefront_domain_mentions": 0,
        "href_attributes_found": 0,
        "body_tag_present": True,
        "anchor_tags_seen": 0,
        "anchor_tags_with_href": 0,
        "anchor_tags_skipped_by_context": 0,
        "max_skip_depth": 0,
        "active_skip_tags": "",
        "skipped_anchor_contexts": "",
    }]


def test_collect_candidates_reports_article_when_store_signal_exists_but_extraction_fails():
    # A storefront anchor whose title cannot be resolved is still a real
    # extraction failure: the article does carry a storefront signal.
    rss = """<rss><channel><item><title>限時免費</title><link>https://www.4gamers.com.tw/news/detail/123</link><guid>article-123</guid><description>限免</description></item></channel></rss>""".encode("utf-8")
    class FakeFetcher:
        def fetch(self, url):
            body = b'<html><body><a href="https://store.steampowered.com/app/785890/Hexologic/">\xe7\xab\x8b\xe5\x8d\xb3\xe9\xa0\x98\xe5\x8f\x96</a></body></html>'
            return HTTPFetchResponse(body, 200, url)
    candidates, failures, skipped = collect_candidates(rss, fetcher=FakeFetcher())
    assert candidates == []
    assert skipped == []
    assert failures == [{
        "article_id": "article-123",
        "error": "no_storefront_products_extracted",
        "category": "article_extraction",
        "dlc_only": False,
        "dlc_only_reason": "",
        "dlc_links_skipped": 0,
        "untitled_links_skipped": 1,
        "html_bytes": len(b'<html><body><a href="https://store.steampowered.com/app/785890/Hexologic/">\xe7\xab\x8b\xe5\x8d\xb3\xe9\xa0\x98\xe5\x8f\x96</a></body></html>'),
        "external_links_found": 1,
        "storefront_links_found": 1,
        "storefront_url_attributes_seen": 1,
        "raw_storefront_domain_mentions": 1,
        "href_attributes_found": 1,
        "body_tag_present": True,
        "anchor_tags_seen": 1,
        "anchor_tags_with_href": 1,
        "anchor_tags_skipped_by_context": 0,
        "max_skip_depth": 0,
        "active_skip_tags": "",
        "skipped_anchor_contexts": "",
    }]


def test_collect_candidates_skips_dlc_only_article():
    # Regression: 4Gamers article 83848 offers only the Dave the Diver
    # Godzilla DLC. DLC does not enter the catalog (Chi 2026-12-10), so
    # the article is skipped and must not fail the run.
    rss = """<rss><channel><item><title>《潛水員戴夫》哥吉拉DLC限時免費至12月底 家機版玩家須手動領取</title><link>https://www.4gamers.com.tw/news/detail/83848/dave-the-diver-godzilla-dlc-free-claim-console-ps5-switch-xbox-december-2026</link><guid>article-83848</guid><description>DLC</description></item></channel></rss>""".encode("utf-8")
    class FakeFetcher:
        def fetch(self, url):
            body = """
            <html><body>
              <p>MINTROCKET 開發的《潛水員戴夫》與《哥吉拉》合作推出的 DLC「哥吉拉 Content Pack」將於 2026 年 12 月 31 日結束限時免費提供，從數位商店永久下架。</p>
              <iframe src="https://store.steampowered.com/widget/2841140/" width="646" height="190"></iframe>
              <p>PS4、PS5：進入 <a href="https://store.playstation.com/zh-hant-tw/product/UP8236-PPSA19115_00-0215443120330132">《潛水員戴夫》</a>，即可免費領取。</p>
              <p>Nintendo Switch：前往 <a href="https://ec.nintendo.com/HK/zh/aocs/70050000049102">《潛水員戴夫》</a>，即可免費取得。</p>
              <p>Xbox One、Xbox Series X|S：進入 <a href="https://www.xbox.com/zh-TW/games/store/content-pack/9nth8zldhj4m">《潛水員戴夫》</a>，即可免費領取。</p>
              <iframe src="https://store.steampowered.com/widget/3543180/" width="646" height="190"></iframe>
              <iframe src="https://store.steampowered.com/widget/5246570/" width="646" height="190"></iframe>
            </body></html>
            """.encode("utf-8")
            return HTTPFetchResponse(body, 200, url)
    candidates, failures, skipped = collect_candidates(rss, fetcher=FakeFetcher())
    assert candidates == []
    assert failures == []
    assert len(skipped) == 1
    assert skipped[0]["article_id"] == "article-83848"
    assert skipped[0]["error"] == "dlc_only"
    assert skipped[0]["dlc_only"] is True


def test_collect_candidates_failure_reason_keeps_error_message():
    class FailingFetcher:
        def fetch(self, url):
            raise RuntimeError("boom 403 forbidden")

    candidates, failures, skipped = collect_candidates(RSS, fetcher=FailingFetcher())
    assert candidates == []
    assert skipped == []
    assert failures == [{
        "article_id": "article-123",
        "error": "article_fetch_or_analysis_failed",
        "category": "article_analysis",
        "reason": "RuntimeError: boom 403 forbidden",
    }]


def test_ingest_command_writes_game_records_and_notifies(monkeypatch, capsys):
    candidate = NormalizedCandidate(
        source_key="4gamers:latest-news", platform="steam", external_product_id="785890",
        title="Hexologic", product_url="https://store.steampowered.com/app/785890/Hexologic/",
        observed_at=datetime(2026, 11, 4, tzinfo=timezone.utc), source_external_id="article-123",
        article_url="https://www.4gamers.com.tw/news/detail/123",
    )
    monkeypatch.setattr("free_game.cli._make_writer", lambda: object())
    monkeypatch.setattr("free_game.cli.HTTPFetcher.fetch", lambda self, url: HTTPFetchResponse(RSS, 200, url))
    monkeypatch.setattr("free_game.cli.collect_candidates", lambda payload: ([candidate], [], []))
    monkeypatch.setattr("free_game.cli.GitHubJsonWriter", lambda store: None)
    class FakeWriter:
        def write_candidates(self, candidates):
            assert candidates == [candidate]
            return type("Result", (), {"games_created": 1, "games_updated": 0, "candidates_skipped": 0})()
    writer = FakeWriter()
    monkeypatch.setattr("free_game.cli._make_writer", lambda: writer)
    monkeypatch.setattr("free_game.cli._send_notifications", lambda writer: {"status": "success", "sent": 1, "skipped": 0, "failed": 0})
    assert main(["ingest"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "success"
    assert output["write"]["games_created"] == 1


def test_ingest_command_succeeds_when_only_non_offer_article_is_skipped(monkeypatch, capsys):
    def fake_fetch(self, url):
        if url == "https://www.4gamers.com.tw/rss/latest-news":
            return HTTPFetchResponse(RSS, 200, url)
        return HTTPFetchResponse(b"<html><body>No storefront link</body></html>", 200, url)
    monkeypatch.setattr("free_game.cli._make_writer", lambda: object())
    monkeypatch.setattr("free_game.cli.HTTPFetcher.fetch", fake_fetch)
    assert main(["ingest"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["status"] == "success"
    assert output["candidates"] == 0
    assert output["failed_articles"] == []
    assert len(output["skipped_articles"]) == 1
    assert output["skipped_articles"][0]["error"] == "no_storefront_signal"
    assert output["write"] is None


def test_fgc_sync_updates_claims_and_notifies(monkeypatch, capsys):
    class FakeWriter:
        def __init__(self):
            self.cursor = "msg-0"
            self.saved_cursor = None

        def read_fgc_cursor(self):
            return self.cursor

        def write_fgc_cursor(self, cursor):
            self.saved_cursor = cursor

        def sync_fgc_claims(self, claims):
            assert claims == [{"title": "Hexologic"}]
            return (1, 0), "sha"

    writer = FakeWriter()

    def fake_fetch(*, since=None):
        assert since == "msg-0"
        return [{"title": "Hexologic"}], "msg-9"

    monkeypatch.setattr("free_game.cli._make_writer", lambda: writer)
    monkeypatch.setattr("free_game.cli.fetch_fgc_claims", fake_fetch)
    monkeypatch.setattr("free_game.cli._send_notifications", lambda writer: {"status": "success", "sent": 0, "skipped": 0, "failed": 0})
    assert main(["fgc-sync"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["fgc_claims"] == 1
    assert writer.saved_cursor == "msg-9"


def test_collect_candidates_parses_each_article_only_once(monkeypatch):
    # Regression test for the double parse: collect_candidates used to
    # call analyze() and then diagnostics(), feeding the same HTML to a
    # fresh parser twice. A failing article is the worst case (the
    # largest, oddest pages), so count feed() calls for one.
    from free_game.article_analysis import _ArticleHTMLParser

    calls = []
    original_feed = _ArticleHTMLParser.feed

    def counting_feed(self, data):
        calls.append(1)
        return original_feed(self, data)

    monkeypatch.setattr(_ArticleHTMLParser, "feed", counting_feed)

    class FakeFetcher:
        def fetch(self, url):
            body = b"<html><body>No storefront link</body></html>"
            return HTTPFetchResponse(body, 200, url)

    candidates, failures, skipped = collect_candidates(RSS, fetcher=FakeFetcher())
    assert candidates == []
    assert failures == []
    assert len(skipped) == 1
    assert len(calls) == 1


def test_collect_candidates_classifies_article_fetch_failures():
    class FailingFetcher:
        def fetch(self, url):
            raise SourceFetchError("http_status_403")

    candidates, failures, skipped = collect_candidates(RSS, fetcher=FailingFetcher())

    assert candidates == []
    assert skipped == []
    assert failures[0]["category"] == "article_fetch_http_status"
    assert failures[0]["reason"] == "SourceFetchError: http_status_403"


def test_error_summary_counts_failures_skips_and_notifications_by_category():
    summary = error_summary(
        [
            {"error": "no_storefront_products_extracted", "category": "article_extraction"},
            {"error": "article_fetch_or_analysis_failed", "category": "article_fetch_network"},
            {"error": "article_fetch_or_analysis_failed", "category": "article_fetch_network"},
        ],
        [
            {"error": "dlc_only", "category": "dlc_only_article"},
            {"error": "no_storefront_signal", "category": "non_offer_article"},
        ],
        {"failed": 2, "failures_by_category": {"discord_http_5xx": 1, "discord_network": 1}},
    )

    assert summary == {
        "failed_articles": {
            "total": 3,
            "by_category": {"article_extraction": 1, "article_fetch_network": 2},
            "by_error": {
                "article_fetch_or_analysis_failed": 2,
                "no_storefront_products_extracted": 1,
            },
        },
        "skipped_articles": {
            "total": 2,
            "by_category": {"dlc_only_article": 1, "non_offer_article": 1},
            "by_error": {"dlc_only": 1, "no_storefront_signal": 1},
        },
        "notifications_failed": 2,
        "notifications_by_category": {"discord_http_5xx": 1, "discord_network": 1},
    }
