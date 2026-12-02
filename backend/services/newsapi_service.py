"""
Async NewsAPI Search Service with Concurrent Queries, Precision Optimization & Error Reporting
"""

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import httpx

from backend.core.config import settings
from backend.core.exceptions import SearchProviderError
from backend.core.resilience import CircuitBreaker

logger = logging.getLogger("news_verification.newsapi_service")


class NewsAPIService:
    def __init__(self, api_key: Optional[str] = None):
        raw_key = api_key if api_key is not None else settings.NEWS_API_KEY
        self.api_key = raw_key.strip() if isinstance(raw_key, str) and raw_key.strip() else None
        self.base_url = "https://newsapi.org/v2/everything"
        self.top_headlines_url = "https://newsapi.org/v2/top-headlines"
        self.timeout = settings.REQUEST_TIMEOUT_SECONDS
        self.breaker = CircuitBreaker("newsapi", failure_threshold=3, recovery_seconds=90.0)

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _clean_query(self, query: str) -> str:
        """Strip punctuation and format concise 2-3 keyword queries for NewsAPI."""
        cleaned = re.sub(r'["\'\(\)\[\]\{\}\+\-]', " ", query)
        stop = {
            "announced", "announces", "reported", "statement", "case", "cases",
            "and", "the", "for", "with", "from", "over",
        }
        words = [w for w in cleaned.split() if w.lower() not in stop]
        return " ".join(words[:3])

    @staticmethod
    def _is_removed_article(art: Dict[str, Any]) -> bool:
        title = str(art.get("title") or "").strip()
        url = str(art.get("url") or "").strip()
        source_name = str((art.get("source") or {}).get("name") or "").strip()
        return (
            not url
            or not title
            or title == "[Removed]"
            or source_name == "[Removed]"
            or url.startswith("https://removed.com")
        )

    async def check_live_connectivity(self) -> Dict[str, Any]:
        """Perform a lightweight live check against NewsAPI."""
        if not self.is_configured():
            return {"ok": False, "status": "unconfigured", "detail": "NEWS_API_KEY is not set."}
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(
                    self.top_headlines_url,
                    params={"country": "us", "pageSize": 1, "apiKey": self.api_key},
                )
            if resp.status_code == 200:
                return {"ok": True, "status": "operational"}
            if resp.status_code == 401:
                return {"ok": False, "status": "auth_error", "detail": "NEWS_API_KEY was rejected (401)."}
            if resp.status_code == 429:
                return {"ok": False, "status": "rate_limited", "detail": "NewsAPI rate limit reached (429)."}
            return {"ok": False, "status": "error", "detail": f"NewsAPI returned HTTP {resp.status_code}."}
        except Exception as exc:
            return {"ok": False, "status": "error", "detail": f"{type(exc).__name__}: {exc}"}

    async def _search_single_query(
        self, client: httpx.AsyncClient, clean_q: str, from_date: str
    ) -> List[Dict[str, Any]]:
        params = {
            "q": clean_q,
            "apiKey": self.api_key,
            "pageSize": min(settings.NEWS_API_LIMIT, 10),
            "language": "en",
            "sortBy": "relevancy",
            "from": from_date,
        }
        response = await client.get(self.base_url, params=params)

        if response.status_code == 401:
            raise SearchProviderError("NewsAPI authentication failed (401). Check NEWS_API_KEY.")
        if response.status_code == 429:
            raise SearchProviderError("NewsAPI rate limit reached (429).")
        if response.status_code == 426:
            # Free tier limits `from` date to ~30 days; retry without `from`
            params.pop("from", None)
            response = await client.get(self.base_url, params=params)

        articles: List[Dict[str, Any]] = []
        if response.status_code == 200:
            data = response.json()
            if data.get("status") == "error":
                raise SearchProviderError(f"NewsAPI error: {data.get('message', 'unknown error')}")
            articles = data.get("articles", [])
        elif response.status_code >= 500:
            raise SearchProviderError(f"NewsAPI server error ({response.status_code}).")
        else:
            logger.warning(f"NewsAPI status {response.status_code} for query '{clean_q}'")

        # Fallback to top-headlines if everything returned 0
        if not articles and clean_q:
            keyword = clean_q.split()[0]
            hl_params = {
                "q": keyword,
                "apiKey": self.api_key,
                "pageSize": 5,
                "language": "en",
            }
            hl_resp = await client.get(self.top_headlines_url, params=hl_params)
            if hl_resp.status_code == 200:
                articles = hl_resp.json().get("articles", [])

        parsed: List[Dict[str, Any]] = []
        for art in articles:
            if self._is_removed_article(art):
                continue
            url = art["url"].strip()
            source_info = art.get("source") or {}

            content_parts = []
            if art.get("description"):
                content_parts.append(art["description"].strip())
            if art.get("content"):
                raw_c = re.sub(r"\[\+\d+ chars\]$", "", art["content"]).strip()
                if raw_c and raw_c not in content_parts:
                    content_parts.append(raw_c)

            full_content = " ".join(content_parts) or art.get("title", "").strip()
            parsed.append({
                "title": art.get("title", "").strip(),
                "url": url,
                "source_name": source_info.get("name") or "Unknown",
                "author": art.get("author"),
                "published_at": art.get("publishedAt"),
                "content": full_content,
                "description": art.get("description") or "",
                "search_provider": "newsapi",
                "matched_query": clean_q,
            })
        return parsed

    async def search(self, queries: List[str]) -> List[Dict[str, Any]]:
        """
        Execute precision searches across generated queries concurrently.
        Returns a deduplicated list of raw article dictionaries.
        """
        if not self.is_configured():
            logger.info("NewsAPI key not configured; skipping NewsAPI search.")
            return []
        if not self.breaker.allow_request():
            raise SearchProviderError("NewsAPI circuit breaker is open due to recent rate limit or auth errors.")

        clean_queries = []
        seen_q = set()
        for q in queries[:3]:
            cq = self._clean_query(q)
            if cq and len(cq) >= 3 and cq.lower() not in seen_q:
                seen_q.add(cq.lower())
                clean_queries.append(cq)

        if not clean_queries:
            return []

        # NewsAPI free tier allows up to ~30 days lookback
        lookback_days = min(settings.EVIDENCE_FRESHNESS_DAYS, 28)
        from_date = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).strftime("%Y-%m-%d")

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            results = await asyncio.gather(
                *(self._search_single_query(client, cq, from_date) for cq in clean_queries),
                return_exceptions=True,
            )

        all_articles: List[Dict[str, Any]] = []
        seen_urls = set()
        errors: List[Exception] = []

        for res in results:
            if isinstance(res, list):
                for art in res:
                    if art["url"] not in seen_urls:
                        seen_urls.add(art["url"])
                        all_articles.append(art)
            elif isinstance(res, Exception):
                errors.append(res)
                logger.warning(f"NewsAPI query failed: {res}")

        if not all_articles and len(errors) == len(clean_queries):
            msg = str(errors[0])
            is_auth_or_limit = "401" in msg or "429" in msg
            self.breaker.record_failure(msg, open_immediately=is_auth_or_limit, cooldown_seconds=180.0 if is_auth_or_limit else 60.0)
            raise SearchProviderError(f"All NewsAPI queries failed: {errors[0]}")

        self.breaker.record_success()
        logger.info(f"NewsAPI retrieved {len(all_articles)} unique articles across {len(clean_queries)} queries.")
        return all_articles
