"""
Curated RSS Feed Search Service (The Indian Express & Topic-Matched Feeds)
Zero-key real-time RSS ingestion with concurrent fetching and keyword relevance filtering.
"""

import asyncio
import logging
import re
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Set

import httpx
from bs4 import BeautifulSoup

from backend.core.config import settings

logger = logging.getLogger("news_verification.rss_feed_service")

_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
}

# Core Indian Express feeds always queried for broad breaking coverage
INDIAN_EXPRESS_CORE_FEEDS: Dict[str, str] = {
    "india": "https://indianexpress.com/section/india/feed/",
    "world": "https://indianexpress.com/section/world/feed/",
    "politics": "https://indianexpress.com/section/politics/feed/",
    "business": "https://indianexpress.com/section/business/feed/",
    "technology": "https://indianexpress.com/section/technology/feed/",
    "explained": "https://indianexpress.com/section/explained/feed/",
    "live-news": "https://indianexpress.com/section/live-news/feed/",
    "sports": "https://indianexpress.com/section/sports/feed/",
}

# Curated Indian Express section/topic RSS feeds matched dynamically by query keywords
INDIAN_EXPRESS_TOPIC_FEEDS: Dict[str, str] = {
    "ai": "https://indianexpress.com/section/technology/artificial-intelligence/feed/",
    "artificial intelligence": "https://indianexpress.com/section/technology/artificial-intelligence/feed/",
    "economy": "https://indianexpress.com/section/business/economy/feed/",
    "budget": "https://indianexpress.com/section/business/budget/feed/",
    "bank": "https://indianexpress.com/section/business/banking-and-finance/feed/",
    "finance": "https://indianexpress.com/section/business/banking-and-finance/feed/",
    "market": "https://indianexpress.com/section/business/market/feed/",
    "aviation": "https://indianexpress.com/section/business/aviation/feed/",
    "climate": "https://indianexpress.com/section/world/climate-change/feed/",
    "bangladesh": "https://indianexpress.com/section/world/bangladesh/feed/",
    "pakistan": "https://indianexpress.com/section/pakistan/feed/",
    "elections": "https://indianexpress.com/elections/feed/",
    "governance": "https://indianexpress.com/section/governance/feed/",
    "education": "https://indianexpress.com/section/education/feed/",
    "exams": "https://indianexpress.com/section/education/exams/feed/",
    "health": "https://indianexpress.com/section/health-wellness/feed/",
    "science": "https://indianexpress.com/section/technology/science/feed/",
    "cricket": "https://indianexpress.com/section/sports/cricket/feed/",
    "ipl": "https://indianexpress.com/section/sports/ipl/feed/",
    "football": "https://indianexpress.com/section/sports/football/feed/",
    "olympics": "https://indianexpress.com/section/olympics/feed/",
    "bollywood": "https://indianexpress.com/section/entertainment/bollywood/feed/",
    "hollywood": "https://indianexpress.com/section/entertainment/hollywood/feed/",
    "delhi": "https://indianexpress.com/section/cities/delhi/feed/",
    "mumbai": "https://indianexpress.com/section/cities/mumbai/feed/",
    "chennai": "https://indianexpress.com/section/cities/chennai/feed/",
    "bangalore": "https://indianexpress.com/section/cities/bangalore/feed/",
    "bengaluru": "https://indianexpress.com/section/cities/bangalore/feed/",
    "kolkata": "https://indianexpress.com/section/cities/kolkata/feed/",
    "hyderabad": "https://indianexpress.com/section/cities/hyderabad/feed/",
    "pune": "https://indianexpress.com/section/cities/pune/feed/",
    "kerala": "https://indianexpress.com/section/india/kerala/feed/",
    "assam": "https://indianexpress.com/section/north-east-india/assam/feed/",
    "manipur": "https://indianexpress.com/section/north-east-india/manipur/feed/",
    "jaipur": "https://indianexpress.com/section/cities/jaipur/feed/",
    "lucknow": "https://indianexpress.com/section/cities/lucknow/feed/",
    "ahmedabad": "https://indianexpress.com/section/cities/ahmedabad/feed/",
    "chandigarh": "https://indianexpress.com/section/cities/chandigarh/feed/",
    "research": "https://indianexpress.com/section/research/feed/",
    "law": "https://indianexpress.com/section/explained/explained-law/feed/",
    "supreme court": "https://indianexpress.com/section/explained/explained-law/feed/",
    "parliament": "https://indianexpress.com/section/politics/feed/",
}

_STOP_WORDS = {
    "the", "and", "for", "with", "from", "that", "this", "have", "has", "was",
    "were", "are", "over", "into", "about", "after", "before", "news", "report",
    "says", "said", "live", "updates", "india",
}


class RssFeedService:
    def __init__(self):
        self.timeout = settings.REQUEST_TIMEOUT_SECONDS

    def is_configured(self) -> bool:
        return bool(settings.RSS_FEEDS_ENABLED)

    @staticmethod
    def _select_feeds(queries: List[str]) -> List[str]:
        """Select up to 8 relevant Indian Express RSS feed URLs for the given queries."""
        combined = " ".join(queries).lower()
        selected: List[str] = []

        for keyword, feed_url in INDIAN_EXPRESS_TOPIC_FEEDS.items():
            if keyword in combined and feed_url not in selected:
                selected.append(feed_url)
            if len(selected) >= 4:
                break

        for feed_url in INDIAN_EXPRESS_CORE_FEEDS.values():
            if feed_url not in selected:
                selected.append(feed_url)
            if len(selected) >= 8:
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
    def _parse_rss(xml_bytes: bytes, feed_url: str) -> List[Dict[str, Any]]:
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
            content = clean_desc if len(clean_desc) >= 35 else f"{title}. Reported by The Indian Express."

            items.append({
                "title": title,
                "url": link,
                "source_name": "The Indian Express",
                "domain": "indianexpress.com",
                "author": author,
                "published_at": pub_date,
                "content": content,
                "description": clean_desc or title,
                "search_provider": "indian_express_rss",
                "matched_query": feed_url,
            })
        return items

    async def _fetch_feed(self, client: httpx.AsyncClient, feed_url: str) -> List[Dict[str, Any]]:
        try:
            resp = await client.get(feed_url, headers=_BROWSER_HEADERS)
            if resp.status_code == 200 and resp.content:
                return self._parse_rss(resp.content, feed_url)
        except Exception as exc:
            logger.debug(f"RSS feed fetch failed for {feed_url}: {exc}")
        return []

    async def search(self, queries: List[str]) -> List[Dict[str, Any]]:
        """Fetch relevant Indian Express RSS feeds concurrently and filter by query keyword overlap."""
        if not self.is_configured() or not queries:
            return []

        feed_urls = self._select_feeds(queries)
        tokens = self._query_tokens(queries)
        if not tokens:
            return []

        async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=True) as client:
            batches = await asyncio.gather(
                *(self._fetch_feed(client, url) for url in feed_urls),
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
                # Require at least 2 matching query tokens (or 1 if query only has 1 token)
                min_overlap = 1 if len(tokens) <= 2 else 2
                if overlap >= min_overlap:
                    seen_urls.add(url)
                    scored.append((overlap, art))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        matched = [art for _, art in scored[: settings.WEB_SEARCH_LIMIT]]
        logger.info(f"Indian Express RSS matched {len(matched)} relevant articles across {len(feed_urls)} feeds.")
        return matched
