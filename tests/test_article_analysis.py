from datetime import datetime, timezone

from free_game.adapters.base import SourceObservation
from free_game.article_analysis import FourGamersArticleAnalyzer


def observation(title="限時免費《Example Game》", url="https://www.4gamers.com.tw/news/detail/123"):
    return SourceObservation(
        source_key="4gamers:latest-news",
        external_id="article-123",
        observed_at=datetime(2026, 11, 4, tzinfo=timezone.utc),
        source_url=url,
        raw_title=title,
        raw_description="本週限免",
    )


def test_extracts_steam_product_from_article_anchor() -> None:
    html = """
    <html><body>
      <a href="https://store.steampowered.com/app/12345/example/">
        Example Game
      </a>
    </body></html>
    """
    result = FourGamersArticleAnalyzer().analyze(observation(), html)

    assert len(result) == 1
    assert result[0].platform == "steam"
    assert result[0].external_product_id == "12345"
    assert result[0].title == "Example Game"
    assert result[0].verification_status == "candidate"


def test_uses_single_quoted_headline_when_anchor_is_generic() -> None:
    html = '<html><body><a href="https://store.epicgames.com/p/example">立即領取</a></body></html>'
    result = FourGamersArticleAnalyzer().analyze(observation(), html)

    assert len(result) == 1
    assert result[0].platform == "epic"
    assert result[0].external_product_id == "example"
    assert result[0].title == "Example Game"


def test_ignores_non_store_links_and_duplicate_links() -> None:
    html = """
    <html><body>
      <a href="https://www.youtube.com/watch?v=trailer">Example Game</a>
      <a href="https://store.steampowered.com/app/12345/example/">Example Game</a>
      <a href="https://store.steampowered.com/app/12345/example/">Example Game</a>
    </body></html>
    """
    result = FourGamersArticleAnalyzer().analyze(observation(), html)

    assert len(result) == 1
    assert result[0].external_product_id == "12345"


def test_unresolved_store_product_id_remains_discovery_candidate() -> None:
    html = '<html><body><a href="https://store.steampowered.com/">Example Game</a></body></html>'
    result = FourGamersArticleAnalyzer().analyze(observation(), html)

    assert len(result) == 1
    assert result[0].platform is None
    assert result[0].external_product_id is None
    assert "store_product_id_unresolved" in result[0].warnings


def test_unknown_storefront_is_preserved_as_discovery_candidate() -> None:
    html = """
    <html><body>
      <a href="https://new-store.example/products/abc">Mystery Game</a>
      <a href="https://www.4gamers.com.tw/news/detail/other">Related article</a>
      <a href="https://www.youtube.com/watch?v=abc">Trailer</a>
    </body></html>
    """
    result = FourGamersArticleAnalyzer().analyze(observation(), html)

    assert len(result) == 1
    assert result[0].platform == "new-store.example"
    assert result[0].external_product_id == "abc"
    assert result[0].title == "Mystery Game"


def test_article_without_store_link_is_not_a_game_candidate():
    html = '<html><head><meta property="og:image" content="https://cdn.example.com/cover.jpg"></head><body>No storefront link</body></html>'
    analyzer = FourGamersArticleAnalyzer()
    result = analyzer.analyze(observation(), html)
    assert result == ()
    assert analyzer.diagnostics(observation(), html) == {
        "html_bytes": len(html.encode("utf-8")),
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
        "dlc_only": False,
        "dlc_only_reason": "",
        "dlc_links_skipped": 0,
        "untitled_links_skipped": 0,
    }


def test_diagnostics_ignores_storefront_mention_inside_style_block():
    # Regression test for 4Gamers article 83308 (Twitch GTA6 Drops giveaway):
    # the only store.steampowered.com mention sits in a dark-mode CSS
    # workaround for widget iframes, so there is no storefront signal even
    # though the raw domain mention count is 1.
    html = """
    <html><head><style>
      .dark .render-content iframe[src*="https://store.steampowered.com/widget/"] {
        color-scheme: normal;
      }
    </style></head><body>
      <p>Twitch 宣布連日送遊戲序號，限時免費領取上限超過 1 萬組。</p>
    </body></html>
    """
    analyzer = FourGamersArticleAnalyzer()
    diagnostics = analyzer.diagnostics(observation(), html)

    assert analyzer.analyze(observation(), html) == ()
    assert diagnostics["external_links_found"] == 0
    assert diagnostics["storefront_links_found"] == 0
    assert diagnostics["raw_storefront_domain_mentions"] == 1
    assert diagnostics["storefront_url_attributes_seen"] == 0


def test_diagnostics_counts_storefront_urls_seen_in_attributes():
    html = """
    <html><body>
      <a href="https://store.steampowered.com/app/12345/example/">Example Game</a>
      <iframe src="https://store.steampowered.com/widget/67890/"></iframe>
      <iframe src="https://www.youtube.com/embed/example"></iframe>
      <a href="https://www.4gamers.com.tw/news/detail/other">Related article</a>
    </body></html>
    """
    diagnostics = FourGamersArticleAnalyzer().diagnostics(observation(), html)

    assert diagnostics["storefront_url_attributes_seen"] == 2
    assert diagnostics["external_links_found"] == 2
    assert diagnostics["storefront_links_found"] == 2


def test_extracts_explicit_taiwan_deadline_from_article_body():
    html = """
    <html><body>
      <p>《Example Game》現正開放免費領取，期限至台灣時間 11 月 10 日晚間 9 點為止。</p>
      <a href="https://store.steampowered.com/app/12345/example/">Example Game</a>
    </body></html>
    """
    result = FourGamersArticleAnalyzer().analyze(observation(), html)

    assert len(result) == 1
    assert result[0].offer_end_at.isoformat() == "2026-11-10T21:00:00+08:00"


def test_shared_deadline_is_applied_to_each_game_in_multi_game_article():
    html = """
    <html><body>
      <p>以下兩款遊戲皆可免費領取至台灣時間 11 月 10 日晚間 9 點。</p>
      <a href="https://store.steampowered.com/app/12345/one/">Game One</a>
      <a href="https://store.epicgames.com/p/game-two">Game Two</a>
    </body></html>
    """
    result = FourGamersArticleAnalyzer().analyze(observation(), html)

    assert len(result) == 2
    assert all(item.offer_end_at.isoformat() == "2026-11-10T21:00:00+08:00" for item in result)


def test_single_game_deadline_is_not_applied_to_other_games_in_same_article():
    html = """
    <html><body>
      <p>《Game One》免費領取至台灣時間 11 月 10 日晚間 9 點。</p>
      <a href="https://store.steampowered.com/app/12345/one/">Game One</a>
      <a href="https://store.epicgames.com/p/game-two">Game Two</a>
    </body></html>
    """
    result = FourGamersArticleAnalyzer().analyze(observation(), html)

    assert len(result) == 2
    assert all(item.offer_end_at is None for item in result)



def test_extracts_slash_date_and_24_hour_clock_deadline():
    html = """
    <html><body>
      <p>免費領取期限至 11/10 23:59。</p>
      <a href="https://store.steampowered.com/app/12345/example/">Example Game</a>
    </body></html>
    """
    result = FourGamersArticleAnalyzer().analyze(observation(), html)

    assert len(result) == 1
    assert result[0].offer_end_at.isoformat() == "2026-11-10T23:59:00+08:00"


def test_extracts_chinese_date_with_colon_clock():
    html = """
    <html><body>
      <p>領取截止至 2026 年 11 月 10 日 21:30。</p>
      <a href="https://store.steampowered.com/app/12345/example/">Example Game</a>
    </body></html>
    """
    result = FourGamersArticleAnalyzer().analyze(observation(), html)

    assert len(result) == 1
    assert result[0].offer_end_at.isoformat() == "2026-11-10T21:30:00+08:00"


def test_does_not_treat_bare_number_after_date_as_clock():
    html = """
    <html><body>
      <p>免費領取期限至 11 月 10 日，活動編號 21。</p>
      <a href="https://store.steampowered.com/app/12345/example/">Example Game</a>
    </body></html>
    """
    result = FourGamersArticleAnalyzer().analyze(observation(), html)

    assert len(result) == 1
    assert result[0].offer_end_at is None

def test_ambiguous_or_date_only_deadline_is_not_guessed():
    html = """
    <html><body>
      <p>遊戲 A 領取期限至 11 月 10 日，遊戲 B 領取期限至 11 月 12 日下午。</p>
      <a href="https://store.steampowered.com/app/12345/one/">Game One</a>
    </body></html>
    """
    result = FourGamersArticleAnalyzer().analyze(observation(), html)

    assert len(result) == 1
    assert result[0].offer_end_at is None



def test_diagnostics_report_anchors_inside_unclosed_svg_context():
    html = """
    <html><body>
      <svg>
      <a href="https://store.epicgames.com/p/example">Example Game</a>
    </body></html>
    """
    diagnostics = FourGamersArticleAnalyzer().diagnostics(observation(), html)

    assert diagnostics["anchor_tags_seen"] == 1
    assert diagnostics["anchor_tags_with_href"] == 1
    assert diagnostics["anchor_tags_skipped_by_context"] == 1
    assert diagnostics["max_skip_depth"] == 1
    assert diagnostics["active_skip_tags"] == "svg"
    assert diagnostics["skipped_anchor_contexts"] == "svg:1"
    assert diagnostics["external_links_found"] == 0



def test_extracts_storefront_links_from_noscript_article_fallback():
    html = """
    <html><body>
      <noscript>
        <article>
          <a href="https://store.epicgames.com/p/flotsam-266287">Flotsam</a>
        </article>
      </noscript>
    </body></html>
    """
    analyzer = FourGamersArticleAnalyzer()
    result = analyzer.analyze(observation(), html)
    diagnostics = analyzer.diagnostics(observation(), html)

    assert len(result) == 1
    assert result[0].platform == "epic"
    assert result[0].external_product_id == "flotsam-266287"
    assert result[0].title == "Flotsam"
    assert diagnostics["anchor_tags_skipped_by_context"] == 0
    assert diagnostics["external_links_found"] == 1



def test_excludes_free_to_play_base_game_when_article_offers_only_dlc():
    html = """
    <html><body>
      <p>Epic Games Store 本週限時免費遊戲送出《Flotsam》。</p>
      <p>另外，這次還加碼送出《Idle Champions of the Forgotten Realms》的 DLC「Morte's Champions of Renown Pack」。</p>
      <a href="https://store.epicgames.com/p/flotsam-266287">Flotsam | Epic Games Store</a>
      <a href="https://store.epicgames.com/p/idle-champions-of-the-forgotten-realms">Idle Champions of the Forgotten Realms | Epic Games Store</a>
    </body></html>
    """
    result = FourGamersArticleAnalyzer().analyze(observation(), html)

    assert len(result) == 1
    assert result[0].title == "Flotsam"
    assert result[0].external_product_id == "flotsam-266287"



def test_extracts_steam_products_from_4gamers_steam_widget_iframes():
    analyzer = FourGamersArticleAnalyzer()
    cases = [
        (
            observation(title="Steam限免：《戰鬥掃雷》將下架"),
            '<iframe src="https://store.steampowered.com/widget/1380360/" '
            'width="646" height="190"></iframe>',
            "1380360",
            "戰鬥掃雷",
        ),
        (
            observation(title="Steam限免：《Sadball》將下架"),
            '<iframe src="https://store.steampowered.com/widget/2954030/" '
            'width="646" height="190"></iframe>',
            "2954030",
            "Sadball",
        ),
    ]

    for article, html, app_id, title in cases:
        result = analyzer.analyze(article, f"<html><body>{html}</body></html>")

        assert len(result) == 1
        assert result[0].platform == "steam"
        assert result[0].external_product_id == app_id
        assert result[0].title == title
        assert result[0].product_url == f"https://store.steampowered.com/app/{app_id}/"
        assert result[0].verification_status == "candidate"


def test_extracts_two_steam_products_from_multi_widget_article_83818():
    # Regression: 4Gamers article 83818 has 2 Steam widget iframes and
    # 2 《...》 titles in the RSS headline. The old fallback only applied
    # when there was exactly 1 link and 1 title, so both games were
    # skipped and the run failed with no_storefront_products_extracted.
    # The article states both games end free on 2026-12-24 with no clock
    # time; per Chi's 2026-12-10 approval, that phrasing is interpreted
    # as 2026-12-24 00:00 Taipei.
    html = """
    <html><body>
      <p>OneTonSkeleton 開發的《Farmer Pug Dash》將於 2026 年 12 月 24 日起結束免費遊玩，改以 2.99 美元的價格販售。</p>
      <iframe src="https://store.steampowered.com/widget/1221830/" width="646" height="190"></iframe>
      <p>同場加映《Escape Initiative》（逃脫計畫）也將在 12 月 24 日起結束免費遊玩，改以 7.99 美元的價格販售。</p>
      <iframe src="https://store.steampowered.com/widget/1282110/" width="646" height="190"></iframe>
    </body></html>
    """
    result = FourGamersArticleAnalyzer().analyze(
        observation(
            title="Steam限免：平台跑酷《農夫巴戈》與《逃脫計畫》兩款免費遊戲聖誕節前轉付費",
            url="https://www.4gamers.com.tw/news/detail/83818/farmer-pug-dash-steam-free-game-becomes-paid-december-24-2026",
        ),
        html,
    )

    assert len(result) == 2
    assert result[0].platform == "steam"
    assert result[0].external_product_id == "1221830"
    assert result[0].title == "農夫巴戈"
    assert result[0].product_url == "https://store.steampowered.com/app/1221830/"
    assert result[1].platform == "steam"
    assert result[1].external_product_id == "1282110"
    assert result[1].title == "逃脫計畫"
    assert result[1].product_url == "https://store.steampowered.com/app/1282110/"
    assert all(item.offer_end_at.isoformat() == "2026-12-24T00:00:00+08:00" for item in result)


def test_untitled_links_are_skipped_when_title_count_does_not_match():
    # Guard against mis-titling: 2 untitled widget links but only 1
    # headline title must not be mapped to the wrong game.
    html = """
    <html><body>
      <iframe src="https://store.steampowered.com/widget/1221830/" width="646" height="190"></iframe>
      <iframe src="https://store.steampowered.com/widget/1282110/" width="646" height="190"></iframe>
    </body></html>
    """
    result = FourGamersArticleAnalyzer().analyze(
        observation(title="Steam限免：《農夫巴戈》將下架"),
        html,
    )

    assert result == ()


def test_single_widget_with_context_title_in_headline_84086():
    # Regression: 4Gamers 84086 headline names the developer's older game
    # plus the new free game, but the article embeds one untitled Steam
    # widget. Count-matching (1 link vs 2 titles) skipped it, the article
    # failed extraction, and every ingest run exited 1 from 2026-12-19
    # 04:17 Taipei onward. Only the title tied to the free claim maps.
    html = """
    <html><body>
      <p>《吸血鬼倖存者》開發商新作《Vampire Party》限時免費。</p>
      <iframe src="https://store.steampowered.com/widget/5711280/" width="646" height="190"></iframe>
    </body></html>
    """
    result = FourGamersArticleAnalyzer().analyze(
        observation(
            title="Steam限免：《吸血鬼倖存者》開發商派對新作《Vampire Party》48小時限時免費 拿大蒜石頭砸朋友",
            url="https://www.4gamers.com.tw/news/detail/84086/vampire-party",
        ),
        html,
    )

    assert len(result) == 1
    assert result[0].title == "Vampire Party"
    assert result[0].platform == "steam"
    assert result[0].external_product_id == "5711280"


def test_single_widget_ambiguous_free_claim_titles_are_skipped():
    # Guard: when two headline titles both sit next to a free claim, the
    # single widget cannot be attributed safely and stays skipped.
    html = """
    <html><body>
      <iframe src="https://store.steampowered.com/widget/5711280/"></iframe>
    </body></html>
    """
    result = FourGamersArticleAnalyzer().analyze(
        observation(title="Steam限免：《甲遊戲》限時免費、《乙遊戲》也免費領取"),
        html,
    )

    assert result == ()


def test_dlc_only_article_83848_yields_no_candidates_and_is_flagged():
    # Regression: 4Gamers article 83848 offers only the Dave the Diver
    # Godzilla DLC. Its 3 Steam widget iframes are untitled (and 3 titles
    # do not match 1 headline title), and its 3 console anchors are
    # filtered out by the DLC check, so nothing is extracted. The article
    # must be flagged dlc_only so cli.py can skip it instead of failing
    # the run (DLC does not enter the catalog, per Chi 2026-12-10).
    html = """
    <html><body>
      <p>MINTROCKET 開發的《潛水員戴夫》與《哥吉拉》合作推出的 DLC「哥吉拉 Content Pack」將於 2026 年 12 月 31 日結束限時免費提供，從數位商店永久下架。</p>
      <iframe src="https://store.steampowered.com/widget/2841140/" width="646" height="190"></iframe>
      <p>PS4、PS5：前往台灣 PlayStation Store，進入 <a href="https://store.playstation.com/zh-hant-tw/product/UP8236-PPSA19115_00-0215443120330132">《潛水員戴夫》</a>，即可免費領取。</p>
      <p>Nintendo Switch：可透過香港 Nintendo eShop 領取，前往 <a href="https://ec.nintendo.com/HK/zh/aocs/70050000049102">《潛水員戴夫》</a>，即可免費取得。</p>
      <p>Xbox One、Xbox Series X|S：前往台灣 Microsoft Store，進入 <a href="https://www.xbox.com/zh-TW/games/store/content-pack/9nth8zldhj4m">《潛水員戴夫》</a>，即可免費領取。</p>
      <p>另外，同樣預計於 12 月 31 日下架的還有「Ichiban's Holiday Content Pack」，但需要花錢另外購買，即將免費上架的是《深海迷航 2》聯動 DLC。</p>
      <iframe src="https://store.steampowered.com/widget/3543180/" width="646" height="190"></iframe>
      <iframe src="https://store.steampowered.com/widget/5246570/" width="646" height="190"></iframe>
    </body></html>
    """
    analyzer = FourGamersArticleAnalyzer()
    candidates, diagnostics = analyzer.analyze_with_diagnostics(
        observation(
            title="《潛水員戴夫》哥吉拉DLC限時免費至12月底 家機版玩家須手動領取",
            url="https://www.4gamers.com.tw/news/detail/83848/dave-the-diver-godzilla-dlc-free-claim-console-ps5-switch-xbox-december-2026",
        ),
        html,
    )

    assert candidates == ()
    assert diagnostics["dlc_only"] is True
    assert diagnostics["external_links_found"] == 6
    assert diagnostics["storefront_url_attributes_seen"] == 3


def test_untitled_links_without_dlc_signal_are_not_flagged_dlc_only():
    # Guard: untitled links alone must not be treated as DLC-only, or a
    # real base-game extraction failure would be silently skipped.
    html = """
    <html><body>
      <iframe src="https://store.steampowered.com/widget/1221830/" width="646" height="190"></iframe>
      <iframe src="https://store.steampowered.com/widget/1282110/" width="646" height="190"></iframe>
    </body></html>
    """
    _, diagnostics = FourGamersArticleAnalyzer().analyze_with_diagnostics(
        observation(title="Steam限免：《農夫巴戈》將下架"),
        html,
    )

    assert diagnostics["dlc_only"] is False


def test_extracts_end_of_free_deadline_as_2359():
    # Per Chi's 2026-12-10 approval: "將於 X月X日結束限時免費(提供)"
    # is the last free day, so the deadline is 23:59 Taipei that day --
    # deliberately different from the "X月X日起結束免費" phrasing, which
    # is the first day it is no longer free and therefore 00:00.
    html = """
    <html><body>
      <p>《Example Game》將於 2026 年 12 月 31 日結束限時免費提供。</p>
      <a href="https://store.steampowered.com/app/12345/example/">Example Game</a>
    </body></html>
    """
    result = FourGamersArticleAnalyzer().analyze(observation(), html)

    assert len(result) == 1
    assert result[0].offer_end_at.isoformat() == "2026-12-31T23:59:00+08:00"


def test_ambiguous_end_of_free_2359_deadline_is_not_guessed():
    html = """
    <html><body>
      <p>遊戲 A 將於 2026 年 12 月 30 日結束限時免費提供，遊戲 B 將於 2026 年 12 月 31 日結束限時免費提供。</p>
      <a href="https://store.steampowered.com/app/12345/example/">Example Game</a>
    </body></html>
    """
    result = FourGamersArticleAnalyzer().analyze(observation(), html)

    assert len(result) == 1
    assert result[0].offer_end_at is None


def test_deadline_anchor_does_not_become_game_title():
    # Regression: 4Gamers article 83565 links the same GOG URL once as
    # the deadline sentence and once as "Dead Age 2｜GOG.com". The
    # deadline text used to win and become the game title.
    html = """
    <html><body>
      <p>GOG 目前推出限時免費活動，活動截至<a href="https://www.gog.com/en/game/dead_age_2">台灣時間 11 月 30 日晚上 10 點截止</a>，只要在期限內將遊戲加入 GOG 收藏庫即可永久保留。</p>
      <p>《屍變紀元 2》免費領取連結：<a href="https://www.gog.com/en/game/dead_age_2">Dead Age 2｜GOG.com</a></p>
    </body></html>
    """
    result = FourGamersArticleAnalyzer().analyze(
        observation(title="GOG限免：殭屍末日RPG《屍變紀元2》三日限時免費"), html
    )

    assert len(result) == 1
    assert result[0].platform == "gog"
    assert result[0].external_product_id == "dead_age_2"
    assert result[0].title == "Dead Age 2"
    assert result[0].offer_end_at.isoformat() == "2026-11-30T22:00:00+08:00"


def test_ignores_non_steam_and_non_widget_iframes():
    html = """
    <html><body>
      <iframe src="https://www.youtube.com/embed/example"></iframe>
      <iframe src="https://store.steampowered.com/app/12345/example/"></iframe>
      <iframe src="https://store.steampowered.com/widget/not-a-number/"></iframe>
    </body></html>
    """
    assert FourGamersArticleAnalyzer().analyze(observation(), html) == ()


def test_analyze_with_diagnostics_matches_standalone_diagnostics():
    html = '<html><head><meta property="og:image" content="https://cdn.example.com/cover.jpg"></head><body>No storefront link</body></html>'
    analyzer = FourGamersArticleAnalyzer()
    candidates, diagnostics = analyzer.analyze_with_diagnostics(observation(), html)
    assert candidates == ()
    assert diagnostics["dlc_only"] is False
    assert diagnostics == analyzer.diagnostics(observation(), html)


def test_analyze_with_diagnostics_returns_candidates_and_diagnostics():
    html = """
    <html><body>
      <a href="https://store.steampowered.com/app/12345/example/">
        Example Game
      </a>
    </body></html>
    """
    analyzer = FourGamersArticleAnalyzer()
    candidates, diagnostics = analyzer.analyze_with_diagnostics(observation(), html)
    assert candidates == analyzer.analyze(observation(), html)
    assert len(candidates) == 1
    assert diagnostics["external_links_found"] == 1
    assert diagnostics["storefront_links_found"] == 1
    assert diagnostics["dlc_only"] is False


def test_untitled_widget_dlc_only_article_84069_is_flagged():
    # Regression: 4Gamers 84069 offers two free DLC/add-on packs, but all
    # three Steam widgets are untitled and one is the discounted base game
    # shown for context. The old titled-link-only DLC rule therefore
    # reported no_storefront_products_extracted and failed ingest.
    html = """
    <html><body>
      <p>由英國鐵道模擬名廠 Dovetail Games 推出兩款節慶限時免費活動，原需付費的《Train Simulator Classic》DLC《The Holiday Express》與《Train Sim World 7》的《Metrolink Holiday Train Pack》皆能免費領取。</p>
      <p>兩款追加內容分別隸屬於 Dovetail Games 旗下兩大鐵道模擬系列。目前遊戲本體《Train Simulator Classic》有限時優惠 -80%，售價新台幣 97 元。</p>
      <iframe src="https://store.steampowered.com/widget/24010/"></iframe>
      <p>本次限免的 DLC《The Holiday Express》無須擁有《Train Simulator Classic》即可遊玩。</p>
      <iframe src="https://store.steampowered.com/widget/222621/"></iframe>
      <p>同步推出限時免費的《Train Sim World 7: Metrolink Holiday Train Pack》是聖誕主題列車包，這個 DLC 需搭配遊戲本體方能遊玩。</p>
      <iframe src="https://store.steampowered.com/widget/4680240/"></iframe>
      <p>兩款 DLC 的免費期限均至台灣時間 2027 年 1 月 5 日上午 2:00。</p>
    </body></html>
    """
    candidates, diagnostics = FourGamersArticleAnalyzer().analyze_with_diagnostics(
        observation(
            title="Steam限免：鐵道模擬《Train Simulator Classic》付費DLC「The Holiday Express」免費領取 本體2折銅板價",
            url="https://www.4gamers.com.tw/news/detail/84069/train-simulator-classic-dlc-the-holiday-express-and-train-sim-world-7-metrolink-holiday-train-pack-free-to-keep",
        ),
        html,
    )

    assert candidates == ()
    assert diagnostics["dlc_only"] is True
    assert diagnostics["dlc_only_reason"] == "untitled_dlc_article"
    assert diagnostics["untitled_links_skipped"] == 3


def test_untitled_widgets_are_not_dlc_only_when_base_game_is_also_free():
    # Guard: article-level DLC classification must not silently skip a
    # mixed base-game + DLC offer just because the widgets are untitled.
    html = """
    <html><body>
      <p>遊戲本體與 DLC 皆能免費領取，兩款追加內容同步限時免費。</p>
      <iframe src="https://store.steampowered.com/widget/24010/"></iframe>
      <iframe src="https://store.steampowered.com/widget/222621/"></iframe>
    </body></html>
    """
    candidates, diagnostics = FourGamersArticleAnalyzer().analyze_with_diagnostics(
        observation(title="Steam限免：《Train Simulator Classic》本體與DLC免費領取"),
        html,
    )

    assert candidates == ()
    assert diagnostics["dlc_only"] is False
    assert diagnostics["dlc_only_reason"] == ""


def test_extracts_midnight_deadline_written_as_0000():
    # Regression: 4Gamers 84061 writes the deadline as 凌晨 00:00. The
    # clock regex used to reject hour 00, so offer_end_at was lost.
    html = """
    <html><body>
      <p>《沙石鎮時光》限時免費即日起開放至台灣時間 12 月 19 日凌晨 00:00 截止，活動僅有 24 小時。</p>
      <a href="https://store.epicgames.com/p/my-time-at-sandrock">My Time at Sandrock | Epic Games Store</a>
    </body></html>
    """
    result = FourGamersArticleAnalyzer().analyze(
        observation(title="EGS一日限免《沙石鎮時光》24小時限時免費"),
        html,
    )

    assert len(result) == 1
    assert result[0].offer_end_at.isoformat() == "2026-12-19T00:00:00+08:00"
