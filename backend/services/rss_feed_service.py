"""
Topic-Aware Curated RSS Source Registry & Feed Search Service
Includes verified official RSS feeds for Indian Express, The Hindu (National & Tamil Nadu),
BBC News, NDTV, Times of India, Hindustan Times, PIB, RBI, WHO, Alt News, and BOOM Live.
"""

import asyncio
import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any, Dict, List, Set

import httpx
from bs4 import BeautifulSoup

from backend.core.config import settings
from backend.core.resilience import TTLCache

logger = logging.getLogger("news_verification.rss_feed_service")

_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
}


@dataclass(frozen=True)
class RssSource:
    key: str
    name: str
    domain: str
    url: str
    topics: tuple[str, ...]


# Verified accessible RSS feeds (tested HTTP 200 + valid RSS XML)
VERIFIED_RSS_REGISTRY: tuple[RssSource, ...] = (
    # Core Indian & International Newsrooms
    RssSource("ie_india", "The Indian Express", "indianexpress.com", "https://indianexpress.com/section/india/feed/", ("general", "india", "policy")),
    RssSource("ie_world", "The Indian Express", "indianexpress.com", "https://indianexpress.com/section/world/feed/", ("world", "international")),
    RssSource("ie_politics", "The Indian Express", "indianexpress.com", "https://indianexpress.com/section/politics/feed/", ("policy", "elections")),
    RssSource("ie_business", "The Indian Express", "indianexpress.com", "https://indianexpress.com/section/business/feed/", ("finance", "business")),
    RssSource("ie_economy", "The Indian Express", "indianexpress.com", "https://indianexpress.com/section/business/economy/feed/", ("finance", "economy")),
    RssSource("ie_banking", "The Indian Express", "indianexpress.com", "https://indianexpress.com/section/business/banking-and-finance/feed/", ("finance", "banking")),
    RssSource("ie_tech", "The Indian Express", "indianexpress.com", "https://indianexpress.com/section/technology/feed/", ("tech", "ai")),
    RssSource("ie_ai", "The Indian Express", "indianexpress.com", "https://indianexpress.com/section/technology/artificial-intelligence/feed/", ("ai", "tech")),
    RssSource("ie_explained", "The Indian Express", "indianexpress.com", "https://indianexpress.com/section/explained/feed/", ("general", "policy", "law")),
    RssSource("ie_weather", "The Indian Express", "indianexpress.com", "https://indianexpress.com/section/weather/feed/", ("weather", "climate")),
    RssSource("ie_climate", "The Indian Express", "indianexpress.com", "https://indianexpress.com/section/world/climate-change/feed/", ("weather", "climate")),
    RssSource("ie_health", "The Indian Express", "indianexpress.com", "https://indianexpress.com/section/health-wellness/feed/", ("health",)),
    RssSource("ie_chennai", "The Indian Express", "indianexpress.com", "https://indianexpress.com/section/cities/chennai/feed/", ("tamil_nadu", "regional")),
    RssSource("ie_sports", "The Indian Express", "indianexpress.com", "https://indianexpress.com/section/sports/feed/", ("sports", "cricket")),

    # Established Broadcasters & National Dailies
    RssSource("the_hindu", "The Hindu", "thehindu.com", "https://www.thehindu.com/news/national/feeder/default.rss", ("general", "india", "policy")),
    RssSource("the_hindu_tn", "The Hindu", "thehindu.com", "https://www.thehindu.com/news/national/tamil-nadu/feeder/default.rss", ("tamil_nadu", "regional", "weather")),
    RssSource("bbc_world", "BBC News", "bbc.com", "https://feeds.bbci.co.uk/news/world/rss.xml", ("world", "international")),
    RssSource("bbc_india", "BBC News", "bbc.com", "https://feeds.bbci.co.uk/news/world/asia/india/rss.xml", ("general", "india")),
    RssSource("ndtv_india", "NDTV", "ndtv.com", "https://feeds.feedburner.com/ndtvnews-india-news", ("general", "india")),
    RssSource("toi_india", "Times of India", "timesofindia.indiatimes.com", "https://timesofindia.indiatimes.com/rssfeeds/-2128936835.cms", ("general", "india")),
    RssSource("ht_india", "Hindustan Times", "hindustantimes.com", "https://www.hindustantimes.com/feeds/rss/india-news/rssfeed.xml", ("general", "india")),

    # Institutional & Regulatory Authorities
    RssSource("pib", "Press Information Bureau", "pib.gov.in", "https://pib.gov.in/RssMain.aspx?ModId=6&Lang=1&Regid=3", ("policy", "government", "india")),
    RssSource("rbi", "Reserve Bank of India", "rbi.org.in", "https://www.rbi.org.in/pressreleases_rss.xml", ("finance", "banking", "economy")),
    RssSource("who", "World Health Organization", "who.int", "https://www.who.int/rss-feeds/news-english.xml", ("health", "international")),

    # Independent Fact-Checking Organizations
    RssSource("altnews", "Alt News", "altnews.in", "https://www.altnews.in/feed/", ("factcheck", "viral")),
    RssSource("boomlive", "BOOM Live", "boomlive.in", "https://www.boomlive.in/feed", ("factcheck", "viral")),
)

_TOPIC_KEYWORDS: Dict[str, tuple[str, ...]] = {
    "weather": ("weather", "rain", "cyclone", "monsoon", "flood", "heatwave", "imd", "storm", "climate"),
    "policy": ("parliament", "bill", "cabinet", "ministry", "government", "supreme court", "election", "law", "scheme", "pib"),
    "finance": ("rbi", "bank", "inflation", "repo", "gdp", "tax", "budget", "rupee", "stock", "market", "economy", "sebi"),
    "health": ("who", "health", "vaccine", "virus", "hospital", "disease", "medical", "outbreak", "icmr"),
    "tamil_nadu": ("tamil nadu", "chennai", "coimbatore", "madurai", "trichy", "salem", "dmk", "aiadmk"),
    "ai": ("artificial intelligence", "openai", "llm", "chatgpt", "ai ", "semiconductor"),
    "factcheck": ("viral", "fake", "hoax", "rumor", "claim", "morphed", "deepfake", "video"),
    "world": ("us ", "china", "russia", "ukraine", "israel", "gaza", "un ", "europe", "uk "),
    "sports": ("cricket", "ipl", "fifa", "olympic", "bcci", "icc", "match"),
}

_STOP_WORDS = {
    "the", "and", "for", "with", "from", "that", "this", "have", "has", "was",
    "were", "are", "over", "into", "about", "after", "before", "news", "report",
    "says", "said", "live", "updates", "india",
}


class RssFeedService:
    def __init__(self, registry: tuple[RssSource, ...] = VERIFIED_RSS_REGISTRY):
        self.registry = registry
        self.timeout = settings.REQUEST_TIMEOUT_SECONDS
        self._feed_cache = TTLCache(ttl_seconds=settings.RSS_CACHE_TTL_SECONDS, max_entries=64)

    def is_configured(self) -> bool:
        return bool(settings.RSS_FEEDS_ENABLED)

    @staticmethod
    def detect_topics(queries: List[str]) -> Set[str]:
        combined = " ".join(queries).lower()
        detected: Set[str] = set()
        for topic, keywords in _TOPIC_KEYWORDS.items():
            if any(kw in combined for kw in keywords):
                detected.add(topic)
        if not detected:
            detected.add("general")
        return detected

    def _select_feeds(self, queries: List[str], max_feeds: int = 8) -> List[RssSource]:
        """Select up to `max_feeds` topic-matched and core verified RSS sources."""
        topics = self.detect_topics(queries)
        selected: List[RssSource] = []
        seen_urls: Set[str] = set()

        # 1. Prioritize topic-specific institutional and specialist sources
        for src in self.registry:
            if any(t in topics for t in src.topics) and src.url not in seen_urls:
                selected.append(src)
                seen_urls.add(src.url)
            if len(selected) >= max_feeds - 2:
                break

        # 2. Fill remaining slots with broad national/international coverage
        for src in self.registry:
            if "general" in src.topics and src.url not in seen_urls:
                selected.append(src)
                seen_urls.add(src.url)
            if len(selected) >= max_feeds:
                break

        return selected

    @staticmethod
    def _query_tokens(queries: List[str]) -> Set[str]:
        tokens: Set[str] = set()
        for q in queries:
            for word in re.findall(r"[a-zA-Z0-9]{3,}", q.lower()):
                if word not in _STOP_WORDS:
                    tokens.add(word)
        return tokens

    @staticmethod
    def _parse_rss(xml_bytes: bytes, source: RssSource) -> List[Dict[str, Any]]:
        items: List[Dict[str, Any]] = []
        try:
            root = ET.fromstring(xml_bytes)
        except ET.ParseError:
            return items

        for entry in root.findall(".//item")[:25]:
            title = (entry.findtext("title") or "").strip()
            link = (entry.findtext("link") or "").strip()
            raw_desc = (entry.findtext("description") or "").strip()
            pub_date = (entry.findtext("pubDate") or "").strip() or None
            if not title or not link.startswith(("http://", "https://")):
                continue

            author = None
            for child in entry:
                if child.tag.lower().endswith("creator") and child.text:
                    author = child.text.strip()
                    break

            clean_desc = BeautifulSoup(raw_desc, "html.parser").get_text(" ", strip=True) if raw_desc else ""
            content = clean_desc if len(clean_desc) >= 35 else f"{title}. Reported by {source.name}."

            items.append({
                "title": title,
                "url": link,
                "source_name": source.name,
                "domain": source.domain,
                "author": author,
                "published_at": pub_date,
                "content": content,
                "description": clean_desc or title,
                "search_provider": f"rss:{source.key}",
                "matched_query": source.url,
            })
        return items

    async def _fetch_feed(self, client: httpx.AsyncClient, source: RssSource) -> List[Dict[str, Any]]:
        cached = self._feed_cache.get(source.url)
        if cached is not None:
            return cached
        try:
            async with client.stream("GET", source.url, headers=_BROWSER_HEADERS, follow_redirects=False) as resp:
                if resp.status_code == 200:
                    data = bytearray()
                    async for chunk in resp.aiter_bytes():
                        data.extend(chunk)
                        if len(data) >= settings.MAX_SEARCH_RESPONSE_BYTES:
                            break
                    if data:
                        parsed = self._parse_rss(bytes(data[: settings.MAX_SEARCH_RESPONSE_BYTES]), source)
                        if parsed:
                            self._feed_cache.set(source.url, parsed)
                        return parsed
        except Exception as exc:
            logger.debug(f"RSS feed fetch failed for {source.key}: {exc}")
        return []

    async def search(self, queries: List[str]) -> List[Dict[str, Any]]:
        """Fetch topic-matched verified RSS feeds concurrently and filter by query keyword overlap."""
        if not self.is_configured() or not queries:
            return []

        selected_sources = self._select_feeds(queries)
        tokens = self._query_tokens(queries)
        if not tokens:
            return []

        async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=True) as client:
            batches = await asyncio.gather(
                *(self._fetch_feed(client, src) for src in selected_sources),
                return_exceptions=True,
            )

        scored: List[tuple[int, Dict[str, Any]]] = []
        seen_urls: Set[str] = set()
        for batch in batches:
            if not isinstance(batch, list):
                continue
            for art in batch:
                url = art["url"]
                if url in seen_urls:
                    continue
                haystack = f"{art['title']} {art['content']}".lower()
                overlap = sum(1 for tok in tokens if tok in haystack)
                min_overlap = 1 if len(tokens) <= 2 else 2
                if overlap >= min_overlap:
                    seen_urls.add(url)
                    scored.append((overlap, art))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        matched = [art for _, art in scored[: settings.WEB_SEARCH_LIMIT]]
        logger.info(f"Topic-aware RSS registry matched {len(matched)} relevant articles across {len(selected_sources)} feeds.")
        return matched
