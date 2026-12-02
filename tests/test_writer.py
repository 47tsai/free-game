from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone

import pytest

from free_game.adapters.base import NormalizedCandidate
from free_game.writer import ContentsConflictError, GitHubJsonWriter, StoredCollection


class MemoryStore:
    def __init__(self):
        self.documents = {}
        self.shas = {}
        self.writes = []
        self.conflict_once = False
        self.counter = 0

    def read(self, path):
        return StoredCollection(deepcopy(self.documents.get(path, {"schema_version": 1, "updated_at": "2026-11-04T00:00:00Z", "records": []})), self.shas.get(path))

    def write(self, path, document, sha):
        if self.conflict_once:
            self.conflict_once = False
            self.documents[path] = {"schema_version": 1, "updated_at": "2026-11-04T00:00:00Z", "records": []}
            self.shas[path] = "concurrent"
            raise ContentsConflictError("conflict")
        if self.shas.get(path) != sha:
            raise ContentsConflictError("stale sha")
        self.counter += 1
        next_sha = f"sha-{self.counter}"
        self.documents[path] = deepcopy(document)
        self.shas[path] = next_sha
        self.writes.append((path, deepcopy(document), sha))
        return next_sha


def candidate(**overrides):
    values = {
        "source_key": "4gamers:latest-news",
        "platform": "steam",
        "external_product_id": "785890",
        "title": "Hexologic",
        "product_url": "https://store.steampowered.com/app/785890/Hexologic/",
        "observed_at": datetime(2026, 11, 4, tzinfo=timezone.utc),
        "source_external_id": "4gamers-hexologic",
        "article_url": "https://www.4gamers.com.tw/news/detail/hexologic",
        "image_url": "https://example.com/hexologic.jpg",
    }
    values.update(overrides)
    return NormalizedCandidate(**values)


def test_fgc_cursor_round_trips_through_the_store():
    writer = GitHubJsonWriter(MemoryStore())
    assert writer.read_fgc_cursor() is None
    writer.write_fgc_cursor("msg-42")
    assert writer.read_fgc_cursor() == "msg-42"
    writer.write_fgc_cursor("msg-43")
    assert writer.read_fgc_cursor() == "msg-43"


def test_writer_creates_one_complete_game_record():
    store = MemoryStore()
    result = GitHubJsonWriter(store).write_candidates([candidate()])
    assert result.games_created == 1
    assert result.games_updated == 0
    games = store.documents[GitHubJsonWriter.GAMES_PATH]["records"]
    assert len(games) == 1
    game = games[0]
    assert game["title"] == "Hexologic"
    assert game["platform"] == "steam"
    assert game["store_url"].endswith("/785890/Hexologic/")
    assert game["article_url"].endswith("/hexologic")
    assert game["cover_image_url"] == "https://example.com/hexologic.jpg"
    assert game["claim_status"] == "unclaimed"
    assert game["added_at"] == game["created_at"]


def test_repeated_ingestion_is_idempotent():
    store = MemoryStore()
    writer = GitHubJsonWriter(store)
    first = writer.write_candidates([candidate()])
    second = writer.write_candidates([candidate()])
    assert first.games_created == 1
    assert second.games_created == second.games_updated == 0
    assert len(store.documents[writer.GAMES_PATH]["records"]) == 1


def test_same_store_product_from_multiple_articles_stays_one_game():
    store = MemoryStore()
    writer = GitHubJsonWriter(store)
    writer.write_candidates([candidate(), candidate(source_external_id="second-article", article_url="https://www.4gamers.com.tw/news/detail/second")])
    games = store.documents[writer.GAMES_PATH]["records"]
    assert len(games) == 1
    assert games[0]["added_at"] == games[0]["created_at"]


def test_discovery_without_store_link_is_still_saved():
    store = MemoryStore()
    result = GitHubJsonWriter(store).write_candidates([candidate(platform=None, external_product_id=None, product_url="https://www.4gamers.com.tw/news/detail/discovery", article_url=None, image_url=None)])
    assert result.games_created == 1
    game = store.documents[GitHubJsonWriter.GAMES_PATH]["records"][0]
    assert game["platform"] is None
    assert game["store_url"] is None
    assert game["article_url"].endswith("/discovery")


def test_candidate_without_source_identity_is_skipped():
    store = MemoryStore()
    result = GitHubJsonWriter(store).write_candidates([candidate(source_external_id=None)])
    assert result.candidates_skipped == 1
    assert store.writes == []


def test_invalid_store_url_is_skipped():
    store = MemoryStore()
    result = GitHubJsonWriter(store).write_candidates([candidate(product_url="http://store.steampowered.com/app/785890/")])
    assert result.candidates_skipped == 1
    assert store.writes == []


def test_fgc_claim_is_saved_and_matched_to_later_4gamers_game():
    store = MemoryStore()
    writer = GitHubJsonWriter(store)
    writer.sync_fgc_claims([{"platform": "steam", "external_product_id": "785890", "title": "Hexologic", "store_url": "https://store.steampowered.com/app/785890/Hexologic/"}])
    placeholder = store.documents[writer.GAMES_PATH]["records"][0]
    assert placeholder["claim_status"] == "claimed"
    assert placeholder["claim_source"] == "fgc"
    writer.write_candidates([candidate()])
    games = store.documents[writer.GAMES_PATH]["records"]
    assert len(games) == 1
    assert games[0]["claim_status"] == "claimed"
    assert games[0]["article_url"].endswith("/hexologic")
    assert games[0]["cover_image_url"] == "https://example.com/hexologic.jpg"


def test_placeholder_keeps_claim_date_added_at_when_article_arrives():
    # Reminder baseline is the claim date: when a placeholder created by
    # an FGC claim later gains its 4Gamers article, added_at must stay at
    # the claim date instead of resetting to the article arrival date.
    store = MemoryStore()
    writer = GitHubJsonWriter(store)
    writer.sync_fgc_claims([{"platform": "steam", "external_product_id": "785890", "title": "Hexologic", "store_url": "https://store.steampowered.com/app/785890/Hexologic/", "claimed_at": "2026-11-27T23:10:37Z"}])
    placeholder = store.documents[writer.GAMES_PATH]["records"][0]
    placeholder["added_at"] = "2026-11-27T23:10:37Z"
    writer.write_candidates([candidate()])
    games = store.documents[writer.GAMES_PATH]["records"]
    assert len(games) == 1
    assert games[0]["article_url"].endswith("/hexologic")
    assert games[0]["added_at"] == "2026-11-27T23:10:37Z"
    assert games[0]["claim_status"] == "claimed"


def test_merge_never_moves_added_at():
    from free_game.writer import _merge_game

    existing = {"id": "game_1", "added_at": "2026-11-27T23:10:37Z"}
    merged = _merge_game(existing, {"added_at": "2026-11-30T00:00:00Z", "title": "New Title"})
    assert merged["added_at"] == "2026-11-27T23:10:37Z"
    assert merged["title"] == "New Title"
    # A record with no added_at yet still gets one from the incoming write.
    merged = _merge_game({"id": "game_2"}, {"added_at": "2026-11-30T00:00:00Z"})
    assert merged["added_at"] == "2026-11-30T00:00:00Z"


def test_manual_claim_state_is_not_overwritten_by_fgc_sync():
    store = MemoryStore()
    writer = GitHubJsonWriter(store)
    writer.write_candidates([candidate()])
    game = store.documents[writer.GAMES_PATH]["records"][0]
    writer.update_game(game["id"], {"claim_status": "claimed", "claimed_at": "2026-11-04T01:00:00Z", "claim_source": "manual", "claim_notification_pending": True})
    writer.sync_fgc_claims([{"platform": "steam", "external_product_id": "785890", "title": "Hexologic", "store_url": candidate().product_url}])
    game = store.documents[writer.GAMES_PATH]["records"][0]
    assert game["claim_source"] == "manual"
    assert game["claim_notification_pending"] is True


def test_fgc_claim_without_product_slug_matches_existing_game_by_title():
    # Regression: Dead Age 2 was claimed via a GOG homepage link, so the
    # claim carried no product id and previously created a duplicate
    # record instead of updating the ingested one.
    store = MemoryStore()
    writer = GitHubJsonWriter(store)
    writer.write_candidates([candidate(
        platform="gog", external_product_id="dead_age_2", title="Dead Age 2",
        product_url="https://www.gog.com/en/game/dead_age_2",
        article_url="https://www.4gamers.com.tw/news/detail/83565/gog-dead-age-2-free-to-claim-limited-time",
        source_external_id="4gamers-dead-age-2",
    )])
    (created, updated), _ = writer.sync_fgc_claims([{"platform": "gog", "external_product_id": None, "title": "Dead Age 2", "store_url": "https://www.gog.com/en"}])
    assert (created, updated) == (0, 1)
    games = store.documents[writer.GAMES_PATH]["records"]
    assert len(games) == 1
    game = games[0]
    assert game["claim_status"] == "claimed"
    assert game["claim_source"] == "fgc"
    assert game["external_product_id"] == "dead_age_2"
    assert game["store_url"] == "https://www.gog.com/en/game/dead_age_2"
    assert game["title"] == "Dead Age 2"


def test_fgc_claim_without_product_slug_and_no_match_creates_title_placeholder():
    store = MemoryStore()
    writer = GitHubJsonWriter(store)
    (created, updated), _ = writer.sync_fgc_claims([{"platform": "gog", "external_product_id": None, "title": "Dead Age 2", "store_url": "https://www.gog.com/en"}])
    assert (created, updated) == (1, 0)
    games = store.documents[writer.GAMES_PATH]["records"]
    assert len(games) == 1
    assert games[0]["claim_status"] == "claimed"
    assert games[0]["external_product_id"] is None
    # A later ingestion of the same game must merge into this
    # placeholder instead of creating a second record.
    writer.write_candidates([candidate(
        platform="gog", external_product_id="dead_age_2", title="Dead Age 2",
        product_url="https://www.gog.com/en/game/dead_age_2",
        article_url="https://www.4gamers.com.tw/news/detail/83565/gog-dead-age-2-free-to-claim-limited-time",
        source_external_id="4gamers-dead-age-2",
    )])
    games = store.documents[writer.GAMES_PATH]["records"]
    assert len(games) == 1
    assert games[0]["external_product_id"] == "dead_age_2"
    assert games[0]["claim_status"] == "claimed"
    assert games[0]["article_url"].endswith("/gog-dead-age-2-free-to-claim-limited-time")


def _ingest_gog(writer, store, *, title, external_id, source_id, added_at):
    writer.write_candidates([candidate(
        platform="gog", external_product_id=external_id, title=title,
        product_url=f"https://www.gog.com/en/game/{external_id}",
        article_url=f"https://www.4gamers.com.tw/news/detail/{source_id}",
        source_external_id=source_id,
    )])
    game = next(item for item in store.documents[writer.GAMES_PATH]["records"] if item["external_product_id"] == external_id)
    # update_game cannot move added_at (the merge guard keeps it once it
    # is set), so set it directly in the test store.
    game["added_at"] = added_at
    return game


def test_fgc_claim_without_product_slug_matches_unique_recent_unclaimed_by_time_window():
    # Title does not match (ingested title is Chinese, claim title is
    # English), but exactly one unclaimed GOG record was added near the
    # claim time, so the time-window fallback matches it.
    store = MemoryStore()
    writer = GitHubJsonWriter(store)
    _ingest_gog(writer, store, title="屍變紀元2", external_id="dead_age_2", source_id="4gamers-dead-age-2", added_at="2026-11-27T22:01:23Z")
    (created, updated), _ = writer.sync_fgc_claims([{"platform": "gog", "external_product_id": None, "title": "Dead Age 2", "store_url": "https://www.gog.com/en", "claimed_at": "2026-11-27T23:10:37Z"}])
    assert (created, updated) == (0, 1)
    games = store.documents[writer.GAMES_PATH]["records"]
    assert len(games) == 1
    assert games[0]["claim_status"] == "claimed"
    assert games[0]["claim_source"] == "fgc"
    assert games[0]["claimed_at"] == "2026-11-27T23:10:37Z"
    assert games[0]["external_product_id"] == "dead_age_2"


def test_fgc_claim_time_window_does_not_match_when_multiple_recent_unclaimed():
    store = MemoryStore()
    writer = GitHubJsonWriter(store)
    _ingest_gog(writer, store, title="屍變紀元2", external_id="dead_age_2", source_id="4gamers-dead-age-2", added_at="2026-11-27T22:01:23Z")
    _ingest_gog(writer, store, title="另一款遊戲", external_id="other_game", source_id="4gamers-other", added_at="2026-11-27T22:05:00Z")
    (created, updated), _ = writer.sync_fgc_claims([{"platform": "gog", "external_product_id": None, "title": "Dead Age 2", "store_url": "https://www.gog.com/en", "claimed_at": "2026-11-27T23:10:37Z"}])
    assert (created, updated) == (1, 0)
    games = store.documents[writer.GAMES_PATH]["records"]
    assert len(games) == 3
    assert all(game["claim_status"] == "unclaimed" for game in games if game["external_product_id"])


def test_fgc_claim_time_window_does_not_match_when_outside_window():
    store = MemoryStore()
    writer = GitHubJsonWriter(store)
    _ingest_gog(writer, store, title="屍變紀元2", external_id="dead_age_2", source_id="4gamers-dead-age-2", added_at="2026-11-20T22:01:23Z")
    (created, updated), _ = writer.sync_fgc_claims([{"platform": "gog", "external_product_id": None, "title": "Dead Age 2", "store_url": "https://www.gog.com/en", "claimed_at": "2026-11-27T23:10:37Z"}])
    assert (created, updated) == (1, 0)
    games = store.documents[writer.GAMES_PATH]["records"]
    assert len(games) == 2
    assert next(game for game in games if game["external_product_id"] == "dead_age_2")["claim_status"] == "unclaimed"


def test_retries_sha_conflict_after_rereading():
    store = MemoryStore()
    store.conflict_once = True
    result = GitHubJsonWriter(store).write_candidates([candidate()])
    assert result.games_created == 1
    assert len(store.writes) == 1


def test_rejects_exhausted_sha_conflicts():
    class AlwaysConflict(MemoryStore):
        def write(self, path, document, sha):
            raise ContentsConflictError("conflict")
    with pytest.raises(ContentsConflictError):
        GitHubJsonWriter(AlwaysConflict(), max_conflict_retries=0).write_candidates([candidate()])


def test_writer_persists_offer_end_at_and_keeps_existing_deadline():
    from datetime import timedelta

    store = MemoryStore()
    writer = GitHubJsonWriter(store)
    deadline = datetime(2026, 11, 10, 21, tzinfo=timezone(timedelta(hours=8)))
    writer.write_candidates([candidate(offer_end_at=deadline)])
    game = store.documents[writer.GAMES_PATH]["records"][0]
    assert game["offer_end_at"] == "2026-11-10T21:00:00+08:00"

    writer.write_candidates([candidate(offer_end_at=None)])
    game = store.documents[writer.GAMES_PATH]["records"][0]
    assert game["offer_end_at"] == "2026-11-10T21:00:00+08:00"
