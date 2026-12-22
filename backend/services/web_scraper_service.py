"""
Online Web Scraping & Discovery Service
1. Searches the live web (DuckDuckGo HTML, Bing News RSS, Curated RSS Registry, Firecrawl Search).
2. Ranks candidate URLs by relevance & credibility, then concurrently enriches top candidates
   with full readable article text using a shared async HTTPX pool and per-domain concurrency limits.
"""

import asyncio
import inspect
import logging
import re
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx
from bs4 import BeautifulSoup
from starlette.concurrency import run_in_threadpool

from backend.core.config import settings
from backend.services.article_extractor import ArticleExtractor
from backend.services.firecrawl_service import FirecrawlService
from backend.services.rss_feed_service import RssFeedService

logger = logging.getLogger("news_verification.web_scraper")

_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

_TIER_WEIGHTS = {
    "INSTITUTIONAL_OFFICIAL": 0.35,
    "WIRE_AND_PRIMARY_AGENCY": 0.30,
    "ESTABLISHED_NEWS_ORGANIZATION": 0.25,
    "GENERAL_WEB_SOURCE": 0.05,
}


class WebScraperService:
    def __init__(
        self,
        article_extractor: Optional[ArticleExtractor] = None,
        firecrawl_service: Optional[FirecrawlService] = None,
        rss_feed_service: Optional[RssFeedService] = None,
    ):
        self.firecrawl_service = firecrawl_service or FirecrawlService()
        self.rss_feed_service = rss_feed_service or RssFeedService()
        self.article_extractor = article_extractor or ArticleExtractor(
            timeout=settings.SCRAPE_TIMEOUT_SECONDS,
            min_length=120,
            firecrawl_service=self.firecrawl_service,
        )
        self.ddg_html_url = "https://html.duckduckgo.com/html/"
        self.bing_news_rss_url = "https://www.bing.com/news/search"
        self.timeout = settings.REQUEST_TIMEOUT_SECONDS

    def is_configured(self) -> bool:
        return bool(settings.WEB_SCRAPING_ENABLED)

    @staticmethod
    def _unwrap_ddg_url(href: str) -> str:
        """Extract the real destination URL from DuckDuckGo redirect links."""
        if not href:
            return ""
        if href.startswith("//"):
            href = "https:" + href
        parsed = urllib.parse.urlparse(href)
        if "duckduckgo.com" in (parsed.hostname or "") and parsed.path.startswith("/l/"):
            qs = urllib.parse.parse_qs(parsed.query)
            uddg = qs.get("uddg")
            if uddg:
                return uddg[0]
        return href

    @staticmethod
    def _parse_ddg_html(html: str, query: str) -> List[Dict[str, Any]]:
        soup = BeautifulSoup(html, "html.parser")
        results: List[Dict[str, Any]] = []
        for card in soup.select("div.result"):
            link_tag = card.select_one("a.result__a")
            if not link_tag:
                continue
            raw_href = str(link_tag.get("href") or "").strip()
            url = WebScraperService._unwrap_ddg_url(raw_href)
            if not url.startswith(("http://", "https://")):
                continue

            title = link_tag.get_text(" ", strip=True)
            snippet_tag = card.select_one("a.result__snippet, div.result__snippet")
            snippet = snippet_tag.get_text(" ", strip=True) if snippet_tag else ""
            if not title or len(snippet) < 25:
                continue

            domain = urllib.parse.urlparse(url).netloc.lower().removeprefix("www.")
            results.append({
                "title": title,
                "url": url,
                "source_name": domain or "Web",
                "domain": domain,
                "author": None,
                "published_at": None,
                "content": snippet,
                "description": snippet,
                "search_provider": "web_scraper",
                "matched_query": query,
            })
        return results

    @staticmethod
    def _parse_bing_news_rss(xml_bytes: bytes, query: str) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        try:
            root = ET.fromstring(xml_bytes)
        except ET.ParseError:
            return results

        for item in root.findall(".//item")[: settings.WEB_SEARCH_LIMIT]:
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            description = (item.findtext("description") or "").strip()
            pub_date = (item.findtext("pubDate") or "").strip() or None
            if not title or not link:
                continue

            parsed = urllib.parse.urlparse(link)
            qs = urllib.parse.parse_qs(parsed.query)
            if "url" in qs and qs["url"]:
                link = qs["url"][0]
            if not link.startswith(("http://", "https://")):
                continue

            domain = urllib.parse.urlparse(link).netloc.lower().removeprefix("www.")
            source_name = domain
            for child in item:
                if child.tag.lower().endswith("source") and child.text:
                    source_name = child.text.strip()
                    break

            clean_desc = BeautifulSoup(description, "html.parser").get_text(" ", strip=True) if description else ""
            content = clean_desc if len(clean_desc) >= 30 else f"{title}. Reported by {source_name}."

            results.append({
                "title": title,
                "url": link,
                "source_name": source_name,
                "domain": domain,
                "author": None,
                "published_at": pub_date,
                "content": content,
                "description": clean_desc or title,
                "search_provider": "web_scraper",
                "matched_query": query,
            })
        return results

    async def _fetch_ddg(self, client: httpx.AsyncClient, query: str) -> List[Dict[str, Any]]:
        try:
            async with client.stream(
                "POST",
                self.ddg_html_url,
                data={"q": query, "kl": "wt-wt"},
                headers={**_BROWSER_HEADERS, "Content-Type": "application/x-www-form-urlencoded"},
            ) as resp:
                if resp.status_code == 200:
                    data = bytearray()
                    async for chunk in resp.aiter_bytes():
                        data.extend(chunk)
                        if len(data) >= settings.MAX_SEARCH_RESPONSE_BYTES:
                            break
                    if data:
                        text = bytes(data[: settings.MAX_SEARCH_RESPONSE_BYTES]).decode(resp.encoding or "utf-8", errors="replace")
                        return self._parse_ddg_html(text, query)[: settings.WEB_SEARCH_LIMIT]
        except Exception as exc:
            logger.debug(f"DuckDuckGo web search failed for '{query}': {exc}")
        return []

    async def _fetch_bing_news(self, client: httpx.AsyncClient, query: str) -> List[Dict[str, Any]]:
        try:
            async with client.stream(
                "GET",
                self.bing_news_rss_url,
                params={"q": query, "format": "rss", "mkt": "en-US"},
                headers=_BROWSER_HEADERS,
            ) as resp:
                if resp.status_code == 200:
                    data = bytearray()
                    async for chunk in resp.aiter_bytes():
                        data.extend(chunk)
                        if len(data) >= settings.MAX_SEARCH_RESPONSE_BYTES:
                            break
                    if data:
                        return self._parse_bing_news_rss(bytes(data[: settings.MAX_SEARCH_RESPONSE_BYTES]), query)
        except Exception as exc:
            logger.debug(f"Bing News RSS search failed for '{query}': {exc}")
        return []

    async def search_web(self, queries: List[str]) -> List[Dict[str, Any]]:
        """Perform zero-key online web, RSS, and optional Firecrawl search concurrently."""
        if not self.is_configured() or not queries:
            return []

        clean_queries = [q.strip() for q in queries[:3] if q and len(q.strip()) >= 3]
        if not clean_queries:
            return []

        limits = httpx.Limits(max_connections=12, max_keepalive_connections=6)
        async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=True, limits=limits) as client:
            tasks = []
            for q in clean_queries:
                tasks.append(self._fetch_ddg(client, q))
                tasks.append(self._fetch_bing_news(client, q))
            if self.rss_feed_service.is_configured():
                tasks.append(self.rss_feed_service.search(clean_queries))
            if self.firecrawl_service.is_configured():
                tasks.append(self.firecrawl_service.search(clean_queries))
            batches = await asyncio.gather(*tasks, return_exceptions=True)

        results: List[Dict[str, Any]] = []
        seen_urls = set()
        for batch in batches:
            if isinstance(batch, list):
                for art in batch:
                    url = art.get("url", "").strip()
                    if url and url not in seen_urls:
                        seen_urls.add(url)
                        results.append(art)

        logger.info(f"Online web scraper discovered {len(results)} unique URLs across {len(clean_queries)} queries.")
        return results

    @staticmethod
    def _rank_candidates_for_scraping(
        articles: List[Dict[str, Any]], claim_text: str = "", entities: Optional[List[str]] = None
    ) -> List[Dict[str, Any]]:
        """Rank articles by claim/entity overlap + credibility tier before selecting scrape targets."""
        tokens = {w for w in re.findall(r"[a-zA-Z0-9]{3,}", (claim_text or "").lower())}
        entity_tokens = {e.lower() for e in (entities or []) if len(e) >= 2}

        def score(art: Dict[str, Any]) -> float:
            haystack = f"{art.get('title', '')} {art.get('content', '')}".lower()
            kw_score = sum(1 for t in tokens if t in haystack) / max(1, len(tokens)) if tokens else 0.0
            ent_score = sum(1 for e in entity_tokens if e in haystack) / max(1, len(entity_tokens)) if entity_tokens else 0.0
            tier_score = _TIER_WEIGHTS.get(art.get("credibility_tier", ""), 0.05)
            return kw_score + (0.5 * ent_score) + tier_score

        return sorted(articles, key=score, reverse=True)

    async def enrich_articles(
        self,
        articles: List[Dict[str, Any]],
        claim_text: str = "",
        entities: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        """
        Rank candidates and concurrently scrape full article text using a shared async HTTPX pool
        and per-domain concurrency limits. Gracefully falls back to snippets on failure.
        """
        if not self.is_configured() or not articles:
            return articles

        now_iso = datetime.now(timezone.utc).isoformat()
        for art in articles:
            art.setdefault("retrieved_at", now_iso)
            art.setdefault("extraction_method", "search_snippet")
            art.setdefault("extraction_status", "SNIPPET_ONLY")
            art.setdefault(
                "evidence_quality",
                "FULL_TEXT" if len(str(art.get("content") or "")) >= 500 else "SNIPPET_ONLY",
            )

        ranked = self._rank_candidates_for_scraping(articles, claim_text=claim_text, entities=entities)
        candidates: List[Dict[str, Any]] = []
        for art in ranked:
            url = str(art.get("url") or "").strip()
            content = str(art.get("content") or "")
            if not url.startswith(("http://", "https://")):
                continue
            if "news.google.com/rss/" in url:
                continue
            if len(content) >= 500:
                art["extraction_status"] = "EXTRACTED"
                art["evidence_quality"] = "FULL_TEXT"
                continue
            candidates.append(art)
            if len(candidates) >= settings.SCRAPE_ENRICH_MAX_URLS:
                break

        if not candidates:
            return articles

        global_sem = asyncio.Semaphore(settings.SCRAPE_MAX_CONCURRENCY)
        domain_sems: Dict[str, asyncio.Semaphore] = {}
        direct_only_extractor = ArticleExtractor(
            timeout=settings.SCRAPE_TIMEOUT_SECONDS,
            min_length=120,
            firecrawl_service=None,
        )

        limits = httpx.Limits(max_connections=12, max_keepalive_connections=6)
        async with httpx.AsyncClient(timeout=settings.SCRAPE_TIMEOUT_SECONDS, limits=limits) as client:

            async def _scrape_one(art: Dict[str, Any]) -> bool:
                url = art["url"]
                domain = (urllib.parse.urlsplit(url).hostname or "unknown").lower()
                domain_sem = domain_sems.setdefault(domain, asyncio.Semaphore(2))

                async with global_sem:
                    async with domain_sem:
                        try:
                            if inspect.iscoroutinefunction(getattr(direct_only_extractor, "extract_async", None)):
                                extracted = await asyncio.wait_for(
                                    direct_only_extractor.extract_async(url, client=client, allow_firecrawl=False),
                                    timeout=settings.SCRAPE_TIMEOUT_SECONDS + 1.0,
                                )
                            else:
                                extracted = await asyncio.wait_for(
                                    run_in_threadpool(direct_only_extractor.extract, url),
                                    timeout=settings.SCRAPE_TIMEOUT_SECONDS + 1.0,
                                )
                            if extracted and len(extracted.content) > len(str(art.get("content") or "")):
                                art["content"] = extracted.content[:4000]
                                art["scraped_online"] = True
                                art["canonical_url"] = extracted.canonical_url or art.get("canonical_url") or url
                                art["extraction_method"] = extracted.extraction_method
                                art["extraction_status"] = "EXTRACTED"
                                art["evidence_quality"] = "FULL_TEXT"
                                if not art.get("published_at") and extracted.published_date:
                                    art["published_at"] = extracted.published_date
                                if not art.get("author") and extracted.author:
                                    art["author"] = extracted.author
                                return True
                        except Exception as exc:
                            logger.debug(f"Online scrape enrichment skipped for {url}: {type(exc).__name__}")
                        return False

            tasks = [asyncio.create_task(_scrape_one(art)) for art in candidates]
            done, pending = await asyncio.wait(tasks, timeout=settings.SCRAPE_STAGE_TIMEOUT_SECONDS)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

        enriched_count = sum(1 for task in done if not task.cancelled() and task.exception() is None and task.result() is True)
        logger.info(
            f"Online web scraper enriched {enriched_count}/{len(candidates)} candidate articles with full text "
            f"({len(pending)} timed out within budget)."
        )
        return articles
