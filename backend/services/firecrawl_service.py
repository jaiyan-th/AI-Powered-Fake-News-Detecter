"""
Firecrawl API Service for Web Scraping & Live Web Search
Handles JS-rendered and bot-protected news sites via https://api.firecrawl.dev/v1
"""

import asyncio
import logging
import re
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

import httpx

from backend.core.config import settings
from backend.core.resilience import CircuitBreaker

logger = logging.getLogger("news_verification.firecrawl_service")

_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)")


def _clean_markdown(md_text: str) -> str:
    """Convert Firecrawl markdown into clean readable prose."""
    if not md_text:
        return ""
    text = _MD_IMAGE_RE.sub("", md_text)
    text = _MD_LINK_RE.sub(r"\1", text)
    text = re.sub(r"[#*_`>]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return "\n\n".join(line.strip() for line in text.splitlines() if line.strip())


class FirecrawlService:
    def __init__(self, api_key: Optional[str] = None):
        raw_key = api_key if api_key is not None else settings.FIRECRAWL_API_KEY
        self.api_key = raw_key.strip() if isinstance(raw_key, str) and raw_key.strip() else None
        self.base_url = "https://api.firecrawl.dev/v1"
        self.timeout = settings.FIRECRAWL_TIMEOUT_SECONDS
        self.breaker = CircuitBreaker("firecrawl", failure_threshold=4, recovery_seconds=90.0)

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    def scrape_url(self, url: str) -> Optional[Dict[str, Any]]:
        """Synchronously scrape a single public URL using Firecrawl /v1/scrape."""
        if not self.is_configured() or not self.breaker.allow_request():
            return None
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(
                    f"{self.base_url}/scrape",
                    headers=self._headers(),
                    json={
                        "url": url,
                        "formats": ["markdown"],
                        "onlyMainContent": True,
                    },
                )
            if resp.status_code in (401, 402, 429):
                self.breaker.record_failure(f"HTTP {resp.status_code}", open_immediately=True, cooldown_seconds=180.0)
                logger.warning(f"Firecrawl scrape HTTP {resp.status_code} for {url}")
                return None
            if resp.status_code != 200:
                logger.warning(f"Firecrawl scrape HTTP {resp.status_code} for {url}")
                return None
            self.breaker.record_success()
            payload = resp.json()
            if not payload.get("success"):
                return None
            data = payload.get("data") or {}
            metadata = data.get("metadata") or {}
            content = _clean_markdown(data.get("markdown") or data.get("content") or "")
            title = (metadata.get("title") or metadata.get("ogTitle") or "").strip()
            if not title and content:
                title = content.splitlines()[0][:140]
            if len(content) < 80:
                return None
            final_url = metadata.get("sourceURL") or url
            return {
                "url": final_url,
                "title": title,
                "content": content[:8000],
                "publisher": (urlsplit(final_url).hostname or "").removeprefix("www."),
                "published_date": metadata.get("publishedTime") or metadata.get("article:published_time"),
                "author": metadata.get("author"),
            }
        except Exception as exc:
            logger.warning(f"Firecrawl scrape failed for {url}: {type(exc).__name__}: {exc}")
            return None

    async def _search_single_query(self, client: httpx.AsyncClient, query: str) -> List[Dict[str, Any]]:
        try:
            resp = await client.post(
                f"{self.base_url}/search",
                headers=self._headers(),
                json={
                    "query": query,
                    "limit": min(settings.WEB_SEARCH_LIMIT, 6),
                    "scrapeOptions": {
                        "formats": ["markdown"],
                        "onlyMainContent": True,
                    },
                },
            )
            if resp.status_code == 401:
                logger.warning("Firecrawl search authentication failed (401).")
                return []
            if resp.status_code == 429:
                logger.warning("Firecrawl search rate limit reached (429).")
                return []
            if resp.status_code != 200:
                logger.warning(f"Firecrawl search HTTP {resp.status_code} for '{query}'")
                return []

            payload = resp.json()
            items = payload.get("data") or []
            results: List[Dict[str, Any]] = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                url = str(item.get("url") or "").strip()
                title = str(item.get("title") or "").strip()
                if not url.startswith(("http://", "https://")) or not title:
                    continue
                md = _clean_markdown(item.get("markdown") or "")
                desc = str(item.get("description") or "").strip()
                content = md[:4000] if len(md) >= 80 else (desc or title)
                domain = (urlsplit(url).hostname or "").lower().removeprefix("www.")
                metadata = item.get("metadata") or {}
                results.append({
                    "title": title,
                    "url": url,
                    "source_name": domain or "Web",
                    "domain": domain,
                    "author": metadata.get("author"),
                    "published_at": metadata.get("publishedTime"),
                    "content": content,
                    "description": desc or title,
                    "search_provider": "firecrawl",
                    "matched_query": query,
                    "scraped_online": len(md) >= 80,
                })
            return results
        except Exception as exc:
            logger.debug(f"Firecrawl search error for '{query}': {exc}")
            return []

    async def search(self, queries: List[str]) -> List[Dict[str, Any]]:
        """Run Firecrawl web search concurrently across the top 2 queries."""
        if not self.is_configured() or not queries or not self.breaker.allow_request():
            return []

        clean_queries = [q.strip() for q in queries[:2] if q and len(q.strip()) >= 3]
        if not clean_queries:
            return []

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            batches = await asyncio.gather(
                *(self._search_single_query(client, q) for q in clean_queries),
                return_exceptions=True,
            )

        articles: List[Dict[str, Any]] = []
        seen_urls = set()
        for batch in batches:
            if isinstance(batch, list):
                for art in batch:
                    if art["url"] not in seen_urls:
                        seen_urls.add(art["url"])
                        articles.append(art)

        logger.info(f"Firecrawl retrieved {len(articles)} articles across {len(clean_queries)} queries.")
        return articles

    async def check_live_connectivity(self) -> Dict[str, Any]:
        """Verify Firecrawl API key against /v1/scrape or /v1/team/credit-usage."""
        if not self.is_configured():
            return {"ok": False, "status": "unconfigured", "detail": "FIRECRAWL_API_KEY is not set."}
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                resp = await client.get(
                    f"{self.base_url}/team/credit-usage",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                )
            if resp.status_code == 200:
                return {"ok": True, "status": "operational"}
            if resp.status_code == 401:
                return {"ok": False, "status": "auth_error", "detail": "FIRECRAWL_API_KEY was rejected (401)."}
            return {"ok": False, "status": "error", "detail": f"Firecrawl returned HTTP {resp.status_code}."}
        except Exception as exc:
            return {"ok": False, "status": "error", "detail": f"{type(exc).__name__}: {exc}"}
