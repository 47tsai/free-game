"""4Gamers RSS and FGC claim synchronization commands."""

from __future__ import annotations

import argparse
from collections import Counter
import json
import os
import sys

from free_game.adapters.fourgamers import FourGamersAdapter
from free_game.article_analysis import FourGamersArticleAnalyzer
from free_game.fgc import fetch_fgc_claims
from free_game.notifications import DiscordNotificationService, DiscordWebhookSender
from free_game.runner import HTTPFetcher, SourceFetchError
from free_game.writer import GitHubContentsStore, GitHubJsonWriter

FOUR_GAMERS_RSS = "https://www.4gamers.com.tw/rss/latest-news"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="free-game")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("ingest", help="read 4Gamers RSS and persist free games")
    subparsers.add_parser("fgc-sync", help="sync claimed games from FGC ntfy")
    return parser


def _fetch_failure_category(error: Exception) -> str:
    """Classify article/RSS fetch failures for the run summary."""
    if not isinstance(error, SourceFetchError):
        return "article_analysis"
    message = str(error)
    if message.startswith("http_status_"):
        return "article_fetch_http_status"
    if message == "network_error":
        return "article_fetch_network"
    if message == "response_too_large":
        return "article_fetch_response_too_large"
    if message in {
        "source_url_must_be_absolute_https",
        "redirected_to_non_https_url",
    }:
        return "article_fetch_invalid_url"
    return "article_fetch"


def _summarize_entries(entries: list[dict]) -> dict:
    return {
        "total": len(entries),
        "by_category": dict(sorted(Counter(
            str(entry.get("category") or "unknown") for entry in entries
        ).items())),
        "by_error": dict(sorted(Counter(
            str(entry.get("error") or "unknown") for entry in entries
        ).items())),
    }


def error_summary(
    failed_articles: list[dict],
    skipped_articles: list[dict],
    notifications: dict,
) -> dict:
    """Build a compact, stable error/skip summary for Actions logs."""
    return {
        "failed_articles": _summarize_entries(failed_articles),
        "skipped_articles": _summarize_entries(skipped_articles),
        "notifications_failed": int(notifications.get("failed") or 0),
        "notifications_by_category": dict(sorted(
            (notifications.get("failures_by_category") or {}).items()
        )),
    }


def collect_candidates(feed_payload: bytes | str, *, fetcher=None):
    adapter = FourGamersAdapter()
    observations = adapter.parse(feed_payload)
    article_fetcher = fetcher or HTTPFetcher()
    analyzer = FourGamersArticleAnalyzer()
    candidates = []
    failures = []
    skipped = []
    for observation in observations:
        try:
            response = article_fetcher.fetch(observation.source_url)
            # One parse only: analyze_with_diagnostics returns the
            # diagnostics built from the same parse, instead of parsing
            # the HTML a second time when extraction comes up empty.
            extracted, diagnostics = analyzer.analyze_with_diagnostics(
                observation, response.body
            )
            if extracted:
                candidates.extend(extracted)
            else:
                # An article with no storefront-domain URL in any parsed
                # href/src attribute is a non-offer news item the RSS keyword
                # filter admitted (e.g. a Twitch Drops serial-code giveaway),
                # not an extraction failure. Skip it instead of failing the
                # run; an article that does carry a storefront signal but
                # yields nothing is still reported as a failure -- unless
                # every link was DLC-related (DLC does not enter the
                # catalog, per Chi 2026-12-10), in which case skip it too.
                if diagnostics["storefront_url_attributes_seen"] == 0:
                    error = "no_storefront_signal"
                    category = "non_offer_article"
                elif diagnostics.get("dlc_only"):
                    error = "dlc_only"
                    category = "dlc_only_article"
                else:
                    error = "no_storefront_products_extracted"
                    category = "article_extraction"
                entry = {
                    "article_id": observation.external_id,
                    "error": error,
                    "category": category,
                    **diagnostics,
                }
                if error in {"no_storefront_signal", "dlc_only"}:
                    skipped.append(entry)
                else:
                    failures.append(entry)
        except Exception as exc:
            failures.append({
                "article_id": observation.external_id,
                "error": "article_fetch_or_analysis_failed",
                "category": _fetch_failure_category(exc),
                # Keep the message, not just the class name: "HTTPError"
                # alone cannot tell a 403 from a timeout in the log.
                "reason": f"{type(exc).__name__}: {str(exc)[:200] or 'no_error_message'}",
            })
    return candidates, failures, skipped


def _make_writer():
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        raise RuntimeError("github_token_required")
    repository = os.environ.get("GITHUB_REPOSITORY", "47tsai/free-game")
    branch = os.environ.get("GITHUB_REF_NAME", "main")
    return GitHubJsonWriter(GitHubContentsStore(repository, token, branch=branch))


def _send_notifications(writer):
    webhook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not webhook:
        return {
            "status": "webhook_not_configured",
            "sent": 0,
            "skipped": 0,
            "failed": 0,
            "failures_by_category": {},
        }
    result = DiscordNotificationService(writer, DiscordWebhookSender(webhook)).process_games()
    return {
        "status": result.status,
        "sent": result.sent,
        "skipped": result.skipped,
        "failed": result.failed,
        "failures_by_category": result.failures_by_category,
    }


def _top_level_error_category(error: Exception) -> str:
    message = str(error)
    if message == "github_token_required":
        return "configuration"
    if isinstance(error, SourceFetchError):
        return _fetch_failure_category(error).replace("article_", "source_", 1)
    if message == "invalid_4gamers_rss":
        return "rss_parse"
    if message == "discord_webhook_url_invalid":
        return "configuration"
    return "unexpected"


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        writer = _make_writer()
        if args.command == "fgc-sync":
            cursor = writer.read_fgc_cursor()
            claims, new_cursor = fetch_fgc_claims(since=cursor)
            stats, _ = writer.sync_fgc_claims(claims)
            # Advance the cursor only after the sync built on this fetch
            # succeeded; a failed run re-fetches the same window next time.
            if new_cursor:
                writer.write_fgc_cursor(new_cursor)
            notifications = _send_notifications(writer)
            print(json.dumps({
                "status": "partial_failure" if notifications["failed"] else "success",
                "fgc_claims": len(claims),
                "games_created": stats[0],
                "games_updated": stats[1],
                "notifications": notifications,
                "error_summary": error_summary([], [], notifications),
            }, ensure_ascii=False))
            return 1 if notifications["failed"] else 0

        response = HTTPFetcher().fetch(FOUR_GAMERS_RSS)
        candidates, failed_articles, skipped_articles = collect_candidates(response.body)
        write_summary = None
        if candidates:
            result = writer.write_candidates(candidates)
            write_summary = {
                "games_created": result.games_created,
                "games_updated": result.games_updated,
                "candidates_skipped": result.candidates_skipped,
            }
        notifications = _send_notifications(writer)
        failed = bool(failed_articles or notifications["failed"])
        print(json.dumps({
            "status": "partial_failure" if failed else "success",
            "rss": FOUR_GAMERS_RSS,
            "candidates": len(candidates),
            "failed_articles": failed_articles,
            "skipped_articles": skipped_articles,
            "write": write_summary,
            "notifications": notifications,
            "error_summary": error_summary(
                failed_articles,
                skipped_articles,
                notifications,
            ),
        }, ensure_ascii=False))
        return 1 if failed else 0
    except Exception as exc:
        print(json.dumps({
            "status": "error",
            "error": f"{type(exc).__name__}: {str(exc) or 'no_error_message'}",
            "error_category": _top_level_error_category(exc),
        }, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())
