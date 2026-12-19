"""Extract storefront game candidates from 4Gamers article pages."""

from __future__ import annotations

import hashlib
from dataclasses import replace
import re
from html import unescape
from html.parser import HTMLParser
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlparse, urlunparse

from free_game.adapters.base import NormalizedCandidate, SourceObservation


_IGNORED_HOSTS = {
    "4gamers.com.tw", "facebook.com", "instagram.com", "twitter.com",
    "x.com", "youtube.com", "youtu.be", "discord.gg", "discord.com",
    "line.me", "twitch.tv", "google.com", "apple.com",
}
_STORE_HOSTS = {
    "store.steampowered.com": "steam",
    "store.epicgames.com": "epic",
    "gog.com": "gog",
    "store.ubi.com": "ubisoft",
    "store.ubisoft.com": "ubisoft",
    "dlsite.com": "dlsite",
}
def platform_for_host(host: str) -> str | None:
    """Map a storefront hostname to its platform slug, if recognized.

    Suffix-matched like the article parser, so ``www.store.steampowered.com``
    and ``store.steampowered.com`` both resolve to ``"steam"``. Unknown
    hosts return None and callers keep the hostname as the identity.
    """
    normalized = (host or "").lower().removeprefix("www.").rstrip(".")
    if not normalized:
        return None
    return _ArticleHTMLParser._platform(normalized)


_GENERIC_LABELS = {
    "steam", "steam 商店", "epic games store", "epic games", "gog", "gog.com",
    "ubisoft", "ubisoft store", "dlsite", "立即領取", "前往商店",
    "商店連結", "點此前往", "點此領取",
}
_STORE_SUFFIX_RE = re.compile(
    r"\s*(?:[｜|]|[-（(])\s*(?:steam(?: 商店)?|epic games store|epic games|"
    r"gog(?:\.com)?|ubisoft(?: store)?|dlsite)\s*[）)]?\s*$",
    re.IGNORECASE,
)
# Anchor text that is a deadline sentence, not a game title, e.g. the
# 4Gamers Dead Age 2 article links "台灣時間 11 月 30 日晚上 10 點截止"
# to GOG. Treating it as the title creates a record titled with the
# deadline and breaks later title matching.
_DEADLINE_TITLE_RE = re.compile(
    r"截止|台灣時間|台北時間|[0-9０-９]+\s*月\s*[0-9０-９]+\s*日|"
    r"(?:凌晨|早上|上午|中午|下午|傍晚|晚上|晚間)\s*[0-9０-９]+\s*點",
)


class _ArticleHTMLParser(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.in_body = False
        self.skip_depth = 0
        self.skip_tags: list[str] = []
        self.links: list[tuple[str, str]] = []
        self.body_text: list[str] = []
        self.image_url: str | None = None
        self._active_url: str | None = None
        self._active_text: list[str] = []
        self.anchor_tags_seen = 0
        self.anchor_tags_with_href = 0
        self.anchor_tags_skipped_by_context = 0
        self.skipped_anchor_contexts: dict[str, int] = {}
        self.max_skip_depth = 0
        # Storefront-domain URLs seen in parsed href/src attributes, outside
        # ignored contexts. A storefront mention that only exists in CSS or
        # script text (e.g. a dark-mode workaround for widget iframes) is not
        # a product signal; this counter tells a no-extraction article apart
        # from a non-offer news item the RSS keyword filter admitted.
        self.storefront_url_attributes_seen = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        attrs_map = dict(attrs)
        if tag == "body":
            self.in_body = True
        if tag == "meta":
            prop = (attrs_map.get("property") or attrs_map.get("name") or "").lower()
            if prop in {"og:image", "twitter:image"} and attrs_map.get("content"):
                candidate = urljoin(self.base_url, unescape(attrs_map["content"]))
                if urlparse(candidate).scheme == "https":
                    self.image_url = candidate
        # Unlike script/style, noscript may contain the server-rendered article body
        # (including real storefront anchors) when the site provides a fallback.
        if tag in {"script", "style", "svg"}:
            self.skip_tags.append(tag)
            self.skip_depth = len(self.skip_tags)
            self.max_skip_depth = max(self.max_skip_depth, self.skip_depth)
        if tag == "a":
            self.anchor_tags_seen += 1
            if attrs_map.get("href"):
                self.anchor_tags_with_href += 1
            if self.skip_depth:
                self.anchor_tags_skipped_by_context += 1
                context = ">".join(self.skip_tags) or "unknown"
                self.skipped_anchor_contexts[context] = self.skipped_anchor_contexts.get(context, 0) + 1
            # Some article templates emit malformed/unclosed anchors. Finish the
            # previous anchor before starting another so its href is not lost.
            self._finish_active_link()
        if tag == "a" and attrs_map.get("href") and not self.skip_depth:
            absolute = urljoin(self.base_url, unescape(attrs_map["href"]))
            parsed = urlparse(absolute)
            host = (parsed.hostname or "").lower().rstrip(".")
            article_host = (urlparse(self.base_url).hostname or "").lower().rstrip(".")
            ignored = any(host == domain or host.endswith("." + domain) for domain in _IGNORED_HOSTS)
            same_site = host == article_host or host.endswith("." + article_host)
            if parsed.scheme == "https" and host and not ignored and not same_site:
                self._active_url = urlunparse(parsed._replace(query="", fragment=""))
                self._active_text = []
        # 4Gamers embeds Steam products as widget iframes rather than anchors.
        # Convert the widget URL to its canonical app URL so the existing ID
        # extraction and candidate pipeline can handle it unchanged.
        if tag == "iframe" and attrs_map.get("src") and not self.skip_depth:
            absolute = urljoin(self.base_url, unescape(attrs_map["src"]))
            parsed = urlparse(absolute)
            host = (parsed.hostname or "").lower().rstrip(".")
            widget = re.fullmatch(r"/widget/(\d+)/?", parsed.path)
            if parsed.scheme == "https" and host == "store.steampowered.com" and widget:
                app_url = urlunparse(parsed._replace(
                    path=f"/app/{widget.group(1)}/", query="", fragment=""
                ))
                self.links.append((app_url, ""))
        # Count storefront-domain URLs in parsed attributes, outside ignored
        # contexts, so diagnostics can tell an article with a real storefront
        # signal apart from one whose only mention sits in CSS or script text.
        if not self.skip_depth:
            for attr_name in ("href", "src"):
                value = attrs_map.get(attr_name)
                if not value:
                    continue
                candidate = urljoin(self.base_url, unescape(value))
                parsed_attr = urlparse(candidate)
                host_attr = (parsed_attr.hostname or "").lower().rstrip(".")
                if parsed_attr.scheme == "https" and host_attr and self._platform(host_attr):
                    self.storefront_url_attributes_seen += 1

    def _finish_active_link(self) -> None:
        if self._active_url:
            label = " ".join(" ".join(self._active_text).split())
            self.links.append((self._active_url, label))
            self._active_url = None
            self._active_text = []

    def close(self) -> None:
        super().close()
        # HTMLParser does not synthesize end tags for malformed source HTML.
        self._finish_active_link()

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "svg"} and tag in self.skip_tags:
            # Match the closing tag by name. A mismatched closing tag must not
            # accidentally close a different ignored context.
            index = len(self.skip_tags) - 1 - self.skip_tags[::-1].index(tag)
            del self.skip_tags[index:]
            self.skip_depth = len(self.skip_tags)
        if tag == "a":
            self._finish_active_link()
        if tag == "body":
            self.in_body = False

    def handle_data(self, data: str) -> None:
        if self.in_body and not self.skip_depth:
            value = " ".join(data.split())
            if value:
                self.body_text.append(value)
                if self._active_url:
                    self._active_text.append(value)

    @staticmethod
    def _platform(host: str) -> str | None:
        for domain, platform in _STORE_HOSTS.items():
            if host == domain or host.endswith("." + domain):
                return platform
        return None


class FourGamersArticleAnalyzer:
    """Fetch-independent article parser and conservative storefront link extractor."""

    def analyze(
        self,
        observation: SourceObservation,
        html: bytes | str,
    ) -> tuple[NormalizedCandidate, ...]:
        candidates, _diagnostics = self.analyze_with_diagnostics(observation, html)
        return candidates

    def analyze_with_diagnostics(
        self,
        observation: SourceObservation,
        html: bytes | str,
    ) -> tuple[tuple[NormalizedCandidate, ...], dict[str, int | bool | str]]:
        """Parse once and return both the candidates and the diagnostics.

        Callers that need diagnostics for a failed extraction (``cli``)
        previously parsed the same HTML twice -- once in ``analyze`` and
        again in ``diagnostics`` -- paying the full parse cost twice for
        exactly the largest, oddest articles. This keeps a single parse.
        """
        if not observation.source_url:
            return (), {
                "html_bytes": 0,
                "external_links_found": 0,
                "storefront_links_found": 0,
                "dlc_only": False,
                "dlc_only_reason": "",
                "dlc_links_skipped": 0,
                "untitled_links_skipped": 0,
            }
        text, parser = self._parse(observation, html)
        # One storefront URL can appear several times with different anchor
        # text (the Dead Age 2 article links the same GOG URL once as the
        # deadline sentence and once as "Dead Age 2｜GOG.com"). Keep only
        # the best title per URL so a deadline sentence never becomes the
        # game title and shadows the real one.
        links = self._best_link_per_url(parser.links)
        offer_end_at = self._extract_offer_end_at(" ".join(parser.body_text), observation.observed_at)
        headline_titles = self._headline_titles(observation.raw_title or "")
        if not links:
            diagnostics = self._diagnostics_from(parser, text)
            diagnostics.update({
                "dlc_only": False,
                "dlc_only_reason": "",
                "dlc_links_skipped": 0,
                "untitled_links_skipped": 0,
            })
            return (), diagnostics
        # Multi-widget articles (e.g. 4Gamers 83818): Steam widget iframes
        # have no anchor text, so their titles are empty. When the number of
        # untitled storefront links exactly matches the number of 《...》
        # titles in the RSS headline, map them in order (1st link <-> 1st
        # title, 2nd <-> 2nd). Counts must match, otherwise keep the old
        # behaviour (skip untitled links) to avoid mis-titling.
        untitled_indices = [
            idx for idx, (_url, anchor_text) in enumerate(links)
            if not self._clean_name(anchor_text)
            or self._is_deadline_like(self._clean_name(anchor_text))
        ]
        untitled_title_by_index: dict[int, str] = {}
        if headline_titles and len(untitled_indices) == len(headline_titles):
            untitled_title_by_index = {
                idx: self._clean_name(headline_titles[i])
                for i, idx in enumerate(untitled_indices)
            }
        results: list[NormalizedCandidate] = []
        seen: set[tuple[str, str]] = set()
        # DLC-only articles (e.g. 4Gamers 83848, a Dave the Diver Godzilla
        # DLC): every storefront link is either a DLC link filtered out by
        # _is_dlc_candidate or an untitled link with no title to map to.
        # Per Chi's 2026-12-10 decision, DLC does not enter the catalog, so
        # such an article is skipped in cli.py instead of failing the run.
        # At least one link must actually have been DLC-filtered; untitled
        # links alone (e.g. a base-game widget whose title could not be
        # resolved) stay a real extraction failure.
        dlc_skipped = 0
        untitled_skipped = 0
        for link_index, (url, anchor_text) in enumerate(links):
            parsed = urlparse(url)
            host = (parsed.hostname or "").lower().removeprefix("www.")
            recognized_platform = _ArticleHTMLParser._platform(host)
            platform = recognized_platform or host
            title = self._clean_name(anchor_text)
            if title and self._is_deadline_like(title):
                title = ""
            if title and self._is_dlc_candidate(title, " ".join(parser.body_text)):
                dlc_skipped += 1
                continue
            if not title and len(links) == 1 and len(headline_titles) == 1:
                title = self._clean_name(headline_titles[0])
            if not title and len(links) == 1 and len(headline_titles) > 1:
                # 4Gamers 84086: the headline names the developer's older
                # game and the new free game (《吸血鬼倖存者》開發商派對
                # 新作《Vampire Party》48小時限時免費) but the article has
                # a single untitled Steam widget, so the count-matching
                # rule above cannot map a title and the whole ingest run
                # failed. Only the title the headline itself ties to the
                # free claim (immediately followed by 限免/限時免費/免費)
                # may be used, and only when exactly one title qualifies.
                title = self._free_claim_headline_title(
                    observation.raw_title or "", headline_titles
                )
            if title and self._is_dlc_candidate(title, " ".join(parser.body_text)):
                dlc_skipped += 1
                continue
            if not title:
                title = untitled_title_by_index.get(link_index, "")
            if not title:
                untitled_skipped += 1
                continue
            external_id = self._external_product_id(platform, parsed.path) if recognized_platform else None
            if not recognized_platform:
                external_id = parsed.path.rstrip("/").split("/")[-1] or hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
            key = (platform or "unknown", url)
            if key in seen:
                continue
            seen.add(key)
            suffix = hashlib.sha256(url.encode("utf-8")).hexdigest()[:12]
            source_external_id = f"{observation.external_id or observation.source_url}:{suffix}"
            results.append(NormalizedCandidate(
                source_key=observation.source_key,
                platform=platform if external_id else None,
                external_product_id=external_id,
                title=title,
                product_url=url,
                observed_at=observation.observed_at,
                verification_status="candidate",
                source_external_id=source_external_id,
                article_url=observation.source_url,
                image_url=parser.image_url,
                offer_end_at=offer_end_at,
                warnings=(
                    () if external_id
                    else ("store_product_id_unresolved",) if platform
                    else ("unknown_storefront_platform",)
                ),
            ))
        if len(results) > 1:
            body_joined = " ".join(parser.body_text)
            shared_scope = bool(re.search(
                r"(?:以下|上述|本篇|這|該)?\s*(?:兩|三|多)?款?\s*(?:遊戲|作品).{0,32}(?:皆|均|都|全部)"
                r"|(?:所有|全部)(?:的)?\s*(?:遊戲|作品)",
                body_joined,
            ))
            # A deadline mentioned in a multi-game article is not necessarily
            # shared. Keep it only when the article explicitly scopes it to
            # all games, or when the same date-only end-of-free phrasing is
            # stated once per game (e.g. 4Gamers 83818 states 12/24 for both
            # games separately), which is independent evidence for each game.
            # The same per-game counting applies to the 23:59 "將於...結束
            # 限時免費" phrasing.
            per_game_end = (
                offer_end_at is not None
                and (
                    self._date_only_end_phrase_count(body_joined, offer_end_at) >= len(results)
                    or self._end_of_free_2359_phrase_count(body_joined, offer_end_at) >= len(results)
                )
            )
            if not shared_scope and not per_game_end:
                results = [replace(item, offer_end_at=None) for item in results]
        diagnostics = self._diagnostics_from(parser, text)
        all_links_skipped = dlc_skipped + untitled_skipped == len(links)
        titled_dlc_only = not results and dlc_skipped > 0 and all_links_skipped
        # 4Gamers 84069 is the untitled-widget variant: the headline and
        # body both say the free offer is DLC/add-on content, while every
        # Steam widget (including the discounted base game shown for
        # context) has no anchor text. The old rule required at least one
        # titled DLC link to be filtered, so this article was reported as
        # an extraction failure and failed the whole ingest run. Article-
        # level evidence can classify it as DLC-only, but only when no
        # candidate was extracted, every link was skipped, and the article
        # does not also say the base game itself is free.
        untitled_dlc_only = (
            not results
            and all_links_skipped
            and untitled_skipped > 0
            and self._is_dlc_only_article(
                observation.raw_title or "",
                " ".join(parser.body_text),
            )
        )
        diagnostics.update({
            "dlc_only": titled_dlc_only or untitled_dlc_only,
            "dlc_only_reason": (
                "titled_dlc_links" if titled_dlc_only
                else "untitled_dlc_article" if untitled_dlc_only
                else ""
            ),
            "dlc_links_skipped": dlc_skipped,
            "untitled_links_skipped": untitled_skipped,
        })
        return tuple(results), diagnostics

    def diagnostics(self, observation: SourceObservation, html: bytes | str) -> dict[str, int | bool | str]:
        """Return bounded, non-content diagnostics for failed article extraction."""
        if not observation.source_url:
            return {
                "html_bytes": 0,
                "external_links_found": 0,
                "storefront_links_found": 0,
                "dlc_only": False,
                "dlc_only_reason": "",
                "dlc_links_skipped": 0,
                "untitled_links_skipped": 0,
            }
        text, parser = self._parse(observation, html)
        return self._diagnostics_from(parser, text)

    @staticmethod
    def _parse(
        observation: SourceObservation, html: bytes | str
    ) -> tuple[str, _ArticleHTMLParser]:
        """Decode the article once and feed it to a fresh parser."""
        text = html.decode("utf-8", errors="replace") if isinstance(html, bytes) else html
        parser = _ArticleHTMLParser(observation.source_url)
        parser.feed(text)
        parser.close()
        return text, parser

    @staticmethod
    def _diagnostics_from(
        parser: _ArticleHTMLParser, text: str
    ) -> dict[str, int | bool | str]:
        """Build the diagnostics dict from an already-parsed article."""
        storefront_links = 0
        for url, _label in parser.links:
            host = (urlparse(url).hostname or "").lower().removeprefix("www.")
            if _ArticleHTMLParser._platform(host):
                storefront_links += 1
        # Compare parsed anchors with raw HTML mentions. If a storefront domain
        # exists in the response but no anchor was parsed, the next run can
        # distinguish malformed/JS-embedded markup from a challenge or wrong page.
        raw_storefront_mentions = len(re.findall(
            r"(?:store\.steampowered\.com|store\.epicgames\.com|"
            r"(?:www\.)?gog\.com|store\.ubi\.com|store\.ubisoft\.com|"
            r"(?:www\.)?dlsite\.com)",
            text,
            flags=re.IGNORECASE,
        ))
        href_attributes = len(re.findall(r"\bhref\s*=", text, flags=re.IGNORECASE))
        return {
            "html_bytes": len(text.encode("utf-8")),
            "external_links_found": len(parser.links),
            "storefront_links_found": storefront_links,
            "storefront_url_attributes_seen": parser.storefront_url_attributes_seen,
            "raw_storefront_domain_mentions": raw_storefront_mentions,
            "href_attributes_found": href_attributes,
            "body_tag_present": bool(re.search(r"<body(?:\s|>)", text, flags=re.IGNORECASE)),
            "anchor_tags_seen": parser.anchor_tags_seen,
            "anchor_tags_with_href": parser.anchor_tags_with_href,
            "anchor_tags_skipped_by_context": parser.anchor_tags_skipped_by_context,
            "max_skip_depth": parser.max_skip_depth,
            "active_skip_tags": ",".join(parser.skip_tags),
            "skipped_anchor_contexts": ",".join(
                f"{tag}:{count}" for tag, count in sorted(parser.skipped_anchor_contexts.items())
            ),
            "dlc_only": False,
            "dlc_only_reason": "",
            "dlc_links_skipped": 0,
            "untitled_links_skipped": 0,
        }

    @staticmethod
    def _is_dlc_candidate(title: str, article_text: str) -> bool:
        """Exclude links to a free-to-play base game when the article offers DLC only."""
        escaped = re.escape(title)
        quoted_title = rf"(?:《|「|『)?{escaped}(?:》|」|』)?"
        dlc_terms = r"(?:DLC|追加內容|擴充包|資料片|下載內容)"
        return bool(
            re.search(rf"{quoted_title}[\s\S]{{0,48}}{dlc_terms}", article_text, re.IGNORECASE)
            or re.search(rf"{dlc_terms}[\s\S]{{0,32}}{quoted_title}", article_text, re.IGNORECASE)
        )

    @staticmethod
    def _is_dlc_only_article(headline: str, article_text: str) -> bool:
        """Return True only for explicit DLC/add-on-only free offers.

        This is intentionally stricter than "the article mentions DLC":
        both the headline and body must tie DLC/add-on content to a free
        claim, and neither may say the base game itself is free. It is
        used only after extraction produced no candidates and every
        storefront link was skipped, primarily for untitled Steam widgets.
        """
        dlc_terms = r"(?:DLC|追加內容|擴充包|資料片|下載內容|列車包|內容包)"
        free_terms = r"(?:免費領取|免費取得|限時免費|免費期限|結束限時免費|免費提供|限免|免費)"
        headline_dlc_free = bool(
            re.search(rf"{dlc_terms}[\s\S]{{0,80}}{free_terms}", headline, re.IGNORECASE)
            or re.search(rf"{free_terms}[\s\S]{{0,80}}{dlc_terms}", headline, re.IGNORECASE)
        )
        body_dlc_free = bool(
            re.search(rf"{dlc_terms}[\s\S]{{0,100}}{free_terms}", article_text, re.IGNORECASE)
            or re.search(rf"{free_terms}[\s\S]{{0,100}}{dlc_terms}", article_text, re.IGNORECASE)
            or re.search(
                r"(?:兩款|多款|本次|這次|同步推出)[\s\S]{0,24}(?:追加內容|DLC)",
                article_text,
                re.IGNORECASE,
            )
        )
        if not (headline_dlc_free and body_dlc_free):
            return False

        combined = f"{headline} {article_text}"
        base_game_free = bool(
            re.search(
                r"(?:遊戲本體|主遊戲|本體)(?:與|和|及|、|\+)\s*"
                r"(?:DLC|追加內容|擴充包|資料片|下載內容)[\s\S]{0,24}"
                r"(?:免費領取|免費取得|限時免費|免費提供|免費遊玩|免費)",
                combined,
                re.IGNORECASE,
            )
            or re.search(
                r"(?:遊戲本體|主遊戲|本體)(?:也|皆|都|同步|同時|將|可|開放|限時)?\s*"
                r"(?:免費領取|免費取得|限時免費|免費提供|免費遊玩|免費)",
                combined,
                re.IGNORECASE,
            )
            or re.search(
                r"(?:免費領取|免費取得|限時免費領取)\s*(?:《[^》]{1,80}》)?\s*"
                r"(?:遊戲本體|主遊戲|本體)(?!\s*(?:\d|折|優惠|特價|售價))",
                combined,
                re.IGNORECASE,
            )
        )
        return not base_game_free

    @staticmethod
    def _extract_offer_end_at(article_text: str, observed_at: datetime) -> datetime | None:
        """Extract one unambiguous Taiwan-local deadline with an explicit clock time."""
        pattern = re.compile(
            r"(?:期限)?(?:至|到|截止於|截止至)\s*(?:台灣時間|台北時間)?\s*"
            r"(?:(?P<year>20\d{2})\s*(?:年|/)\s*)?"
            r"(?P<month>1[0-2]|0?[1-9])\s*(?:月|/)\s*"
            r"(?P<day>3[01]|[12]\d|0?[1-9])\s*(?:日|號)?"
            r"(?P<tail>[^。；;\n]{0,28})"
        )
        matches = []
        for match in pattern.finditer(article_text):
            clock = re.search(
                r"(?P<period>凌晨|早上|上午|中午|下午|傍晚|晚上|晚間)?\s*"
                r"(?P<hour>2[0-3]|1\d|0?\d)"
                r"(?:[:：](?P<minute>[0-5]\d)|\s*點(?:\s*(?P<point_minute>[0-5]\d)\s*分)?)",
                match.group("tail"),
            )
            if not clock:
                continue
            hour = int(clock.group("hour"))
            minute = int(clock.group("minute") or clock.group("point_minute") or 0)
            period = clock.group("period")
            if period in {"下午", "傍晚", "晚上", "晚間"} and hour < 12:
                hour += 12
            elif period in {"凌晨", "早上", "上午"} and hour == 12:
                hour = 0
            elif period == "中午" and hour < 11:
                hour += 12
            elif period is None and hour < 13:
                continue
            local_tz = timezone(timedelta(hours=8))
            year = int(match.group("year")) if match.group("year") else observed_at.astimezone(local_tz).year
            try:
                deadline = datetime(
                    year, int(match.group("month")), int(match.group("day")),
                    hour, minute, tzinfo=local_tz,
                )
                if not match.group("year") and deadline <= observed_at.astimezone(local_tz):
                    deadline = deadline.replace(year=year + 1)
            except ValueError:
                continue
            matches.append(deadline)
        unique = list(dict.fromkeys(matches))
        if len(unique) == 1:
            return unique[0]
        # User-approved (2026-12-10, Chi) relaxation, scoped to this
        # phrasing only: "X月X日起結束免費 / 轉付費" states the day free
        # play ends, with no clock time. Interpret it as 00:00 Taipei on
        # that day -- the start of the day it stops being free. Other
        # date-only deadlines are still not guessed (see
        # test_ambiguous_or_date_only_deadline_is_not_guessed).
        date_only = FourGamersArticleAnalyzer._extract_date_only_end_at(article_text, observed_at)
        if date_only is not None:
            return date_only
        # User-approved (2026-12-10, Chi), scoped to this phrasing only:
        # "將於 X月X日結束限時免費(提供)" states the last day something
        # is free, with no clock time. Interpret it as 23:59 Taipei on
        # that day -- the end of the last free day. This is deliberately
        # different from the "X月X日起結束免費" phrasing above, which is
        # the first day it is no longer free and therefore 00:00.
        return FourGamersArticleAnalyzer._extract_end_of_free_2359_at(article_text, observed_at)

    @staticmethod
    def _extract_end_of_free_2359_at(article_text: str, observed_at: datetime) -> datetime | None:
        """Extract a date-only end-of-free deadline, as 23:59 Taipei.

        Only for the phrasing "將於 / 於 <date> 結束限時免費(提供)".
        Returns None unless exactly one unique date is found.
        """
        pattern = re.compile(
            r"(?:將於|於)\s*"
            r"(?:(?P<year>20\d{2})\s*(?:年|/)\s*)?"
            r"(?P<month>1[0-2]|0?[1-9])\s*(?:月|/)\s*"
            r"(?P<day>3[01]|[12]\d|0?[1-9])\s*(?:日|號)?"
            r"\s*結束限時免費(?:提供)?"
        )
        local_tz = timezone(timedelta(hours=8))
        deadlines: list[datetime] = []
        for match in pattern.finditer(article_text):
            year = int(match.group("year")) if match.group("year") else observed_at.astimezone(local_tz).year
            try:
                deadline = datetime(
                    year, int(match.group("month")), int(match.group("day")),
                    23, 59, tzinfo=local_tz,
                )
                if not match.group("year") and deadline <= observed_at.astimezone(local_tz):
                    deadline = deadline.replace(year=year + 1)
            except ValueError:
                continue
            deadlines.append(deadline)
        unique = list(dict.fromkeys(deadlines))
        return unique[0] if len(unique) == 1 else None

    @staticmethod
    def _end_of_free_2359_phrase_count(article_text: str, deadline: datetime | None) -> int:
        """Count "將於 / 於 <deadline date> 結束限時免費" mentions."""
        if deadline is None:
            return 0
        pattern = re.compile(
            rf"(?:將於|於)\s*(?:20\d{{2}}\s*年\s*)?{deadline.month}\s*月\s*{deadline.day}\s*日"
            r"\s*結束限時免費(?:提供)?"
        )
        return len(pattern.findall(article_text))

    @staticmethod
    def _extract_date_only_end_at(article_text: str, observed_at: datetime) -> datetime | None:
        """Extract a date-only end-of-free deadline, as 00:00 Taipei.

        Only for the phrasing "<date>起結束免費 / 轉付費 / 結束限免".
        Returns None unless exactly one unique date is found.
        """
        pattern = re.compile(
            r"(?:(?P<year>20\d{2})\s*(?:年|/)\s*)?"
            r"(?P<month>1[0-2]|0?[1-9])\s*(?:月|/)\s*"
            r"(?P<day>3[01]|[12]\d|0?[1-9])\s*(?:日|號)?"
            r"\s*起\s*(?:結束免費|轉付費|結束限免)"
        )
        local_tz = timezone(timedelta(hours=8))
        deadlines: list[datetime] = []
        for match in pattern.finditer(article_text):
            year = int(match.group("year")) if match.group("year") else observed_at.astimezone(local_tz).year
            try:
                deadline = datetime(
                    year, int(match.group("month")), int(match.group("day")),
                    0, 0, tzinfo=local_tz,
                )
                if not match.group("year") and deadline <= observed_at.astimezone(local_tz):
                    deadline = deadline.replace(year=year + 1)
            except ValueError:
                continue
            deadlines.append(deadline)
        unique = list(dict.fromkeys(deadlines))
        return unique[0] if len(unique) == 1 else None

    @staticmethod
    def _date_only_end_phrase_count(article_text: str, deadline: datetime | None) -> int:
        """Count "<deadline date>起結束免費 / 轉付費 / 結束限免" mentions."""
        if deadline is None:
            return 0
        pattern = re.compile(
            rf"(?:20\d{{2}}\s*年\s*)?{deadline.month}\s*月\s*{deadline.day}\s*日"
            r"\s*起\s*(?:結束免費|轉付費|結束限免)"
        )
        return len(pattern.findall(article_text))

    @staticmethod
    def _is_deadline_like(value: str) -> bool:
        return bool(_DEADLINE_TITLE_RE.search(value))

    @classmethod
    def _best_link_per_url(cls, links: list[tuple[str, str]]) -> list[tuple[str, str]]:
        best: dict[str, tuple[int, str]] = {}
        for url, label in links:
            cleaned = cls._clean_name(label)
            if not cleaned:
                score = -1
            elif cls._is_deadline_like(cleaned) or cleaned.casefold() in _GENERIC_LABELS:
                score = -10
            else:
                score = 0
            current = best.get(url)
            if current is None or score > current[0]:
                best[url] = (score, label)
        return [(url, label) for url, (_, label) in best.items()]

    @staticmethod
    def _clean_name(value: str) -> str:
        name = re.sub(r"\s+", " ", str(value or "")).strip()
        name = re.sub(r"^[\s⏩👉➡️🔗🎮：:]+", "", name)
        name = _STORE_SUFFIX_RE.sub("", name).strip(" \t-｜|：:，,。")
        name = re.sub(
            r"^(?:立即領取|前往商店|商店連結|點此前往|點此領取)\s*[:：｜|]*",
            "", name,
        ).strip(" \t-｜|：:，,。")
        if not name or name.casefold() in _GENERIC_LABELS or len(name) > 200:
            return ""
        return name

    @staticmethod
    def _headline_titles(title: str) -> list[str]:
        matches = re.findall(r"《([^《》]{1,200})》", title)
        if not matches:
            matches = re.findall(r"[「『]([^「」『』]{1,200})[」』]", title)
        return list(dict.fromkeys(item.strip() for item in matches if item.strip()))

    @classmethod
    def _free_claim_headline_title(cls, headline: str, titles: list[str]) -> str:
        """Return the one headline title tied to the free claim, else "".

        A title qualifies when the headline puts a free-offer phrase right
        after it (《Vampire Party》48小時限時免費). Titles mentioned only
        as context (the developer's previous game) do not qualify. If zero
        or several titles qualify the mapping is ambiguous and no title is
        returned, preserving the skip-untitled behaviour.
        """
        qualified = []
        for title in titles:
            pattern = (
                rf"《{re.escape(title)}》[^《》]{{0,16}}?"
                r"(?:限時免費|限免|免費領取|免費取得|免費遊玩|免費)"
            )
            if re.search(pattern, headline):
                qualified.append(title)
        if len(qualified) != 1:
            return ""
        return cls._clean_name(qualified[0])

    @staticmethod
    def _external_product_id(platform: str, path: str) -> str | None:
        if platform == "steam":
            match = re.search(r"/app/(\d+)(?:/|$)", path)
            return match.group(1) if match else None
        if platform == "epic":
            match = re.search(r"/p/([^/]+)", path)
            return match.group(1) if match else None
        if platform == "gog":
            match = re.search(r"/game/([^/]+)", path)
            return match.group(1) if match else None
        if platform == "dlsite":
            match = re.search(r"/soft/([^/]+)", path, re.IGNORECASE)
            if not match:
                match = re.search(r"/product_id/([^/]+)", path, re.IGNORECASE)
            return match.group(1) if match else None
        if platform == "ubisoft":
            parts = [part for part in path.split("/") if part]
            return parts[-1] if parts else None
        return None
