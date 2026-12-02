"""
Source Normalization and Multi-Factor Deduplication Service
Normalizes results from NewsAPI, SerpAPI, RSS, and scraped sources into a clean, canonical format.
Deduplicates identical links, content hashes, syndicated wire copies, and near-duplicate headlines,
while rejecting unsafe non-public literal URLs.
"""

import hashlib
import ipaddress
import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Set
from urllib.parse import urlparse

from backend.services.source_credibility import SourceCredibilityService

logger = logging.getLogger("news_verification.source_normalizer")

_TITLE_STOP = {"the", "a", "an", "in", "on", "at", "to", "for", "of", "and", "or", "is", "was", "are", "with", "by"}


class SourceNormalizer:
    def __init__(self, credibility_service: SourceCredibilityService):
        self.credibility_service = credibility_service

    def _normalize_title(self, title: str) -> str:
        """Strip source name suffixes (e.g., ' - BBC News', ' | Reuters') and punctuation."""
        title = re.sub(r"\s*[-|–—:]\s*[A-Za-z0-9\s.]+$", "", title)
        title = re.sub(r"[^\w\s]", "", title).lower().strip()
        return title

    @staticmethod
    def _is_safe_public_url(url: str) -> bool:
        """Fast lexical SSRF guard rejecting localhost, credentials, and private/reserved IP literals."""
        try:
            parsed = urlparse(url)
        except ValueError:
            return False
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None:
            return False
        host = parsed.hostname.lower().strip("[]")
        if host in ("localhost", "localhost.localdomain") or host.endswith((".local", ".internal")):
            return False
        try:
            ip = ipaddress.ip_address(host)
            if not ip.is_global or ip.is_multicast or ip.is_reserved:
                return False
        except ValueError:
            pass
        return True

    def _get_canonical_url(self, url: str) -> str:
        """Strip tracking parameters (utm_*, etc.) to find canonical URL."""
        if not url or not self._is_safe_public_url(url):
            return ""
        try:
            parsed = urlparse(url)
            host = parsed.hostname
            port = parsed.port
        except ValueError:
            return ""
        default_port = 443 if parsed.scheme == "https" else 80
        authority = host.removeprefix("www.")
        if ":" in authority:
            authority = f"[{authority}]"
        if port and port != default_port:
            authority = f"{authority}:{port}"
        return f"//{authority}{parsed.path}".rstrip("/")

    @staticmethod
    def _content_hash(text: str) -> str:
        normalized = re.sub(r"\s+", " ", (text or "").lower()).strip()
        return hashlib.sha256(normalized[:1500].encode("utf-8")).hexdigest()

    @staticmethod
    def _token_set(text: str) -> Set[str]:
        return {w for w in re.findall(r"[a-z0-9]{3,}", text.lower()) if w not in _TITLE_STOP}

    @staticmethod
    def _is_near_duplicate(tokens: Set[str], seen_token_sets: List[Set[str]], threshold: float = 0.80) -> bool:
        if len(tokens) < 4:
            return False
        for existing in seen_token_sets:
            union = len(tokens | existing)
            if union > 0 and (len(tokens & existing) / union) >= threshold:
                return True
        return False

    def normalize_and_deduplicate(
        self, raw_articles: List[Dict[str, Any]], *, excluded_urls: tuple[str, ...] = ()
    ) -> List[Dict[str, Any]]:
        """Merge, clean, normalize, and deduplicate articles from all providers."""
        seen_canonical_urls = {self._get_canonical_url(url) for url in excluded_urls}
        seen_title_hashes: Set[str] = set()
        seen_content_hashes: Set[str] = set()
        seen_title_token_sets: List[Set[str]] = []
        normalized_list: List[Dict[str, Any]] = []
        now_iso = datetime.now(timezone.utc).isoformat()

        for item in raw_articles:
            raw_url = str(item.get("url") or "").strip()
            title = str(item.get("title") or "").strip()
            content = str(item.get("content") or item.get("description") or "").strip()
            source_name = str(item.get("source_name") or "Unknown").strip()

            if not raw_url or not title or len(content) < 30:
                continue

            canonical_url = self._get_canonical_url(raw_url)
            if not canonical_url or canonical_url in seen_canonical_urls:
                continue

            norm_title = self._normalize_title(title)
            title_hash = hashlib.md5(norm_title.encode("utf-8")).hexdigest()
            if title_hash in seen_title_hashes:
                logger.debug(f"Skipping syndicated wire duplicate: {title}")
                continue

            c_hash = self._content_hash(content)
            if len(content) >= 80 and c_hash in seen_content_hashes:
                logger.debug(f"Skipping exact content-hash duplicate: {title}")
                continue

            title_tokens = self._token_set(norm_title)
            if self._is_near_duplicate(title_tokens, seen_title_token_sets, threshold=0.80):
                logger.debug(f"Skipping near-duplicate syndicated headline: {title}")
                continue

            seen_canonical_urls.add(canonical_url)
            seen_title_hashes.add(title_hash)
            seen_content_hashes.add(c_hash)
            if title_tokens:
                seen_title_token_sets.append(title_tokens)

            cred_info = self.credibility_service.get_source_metadata(source_name, raw_url)
            article_id = hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()[:16]

            normalized_list.append({
                "article_id": article_id,
                "source_name": source_name,
                "domain": cred_info["domain"],
                "credibility_tier": cred_info["tier"],
                "credibility_label": cred_info["label"],
                "title": title,
                "url": raw_url,
                "canonical_url": item.get("canonical_url") or raw_url,
                "published_at": item.get("published_at"),
                "retrieved_at": item.get("retrieved_at") or now_iso,
                "content": content,
                "content_hash": c_hash,
                "extraction_method": item.get("extraction_method", "search_snippet"),
                "extraction_status": item.get("extraction_status", "SNIPPET_ONLY"),
                "evidence_quality": item.get("evidence_quality", "FULL_TEXT" if len(content) >= 500 else "SNIPPET_ONLY"),
                "search_provider": item.get("search_provider", "web"),
                "matched_query": item.get("matched_query", ""),
            })

        logger.info(f"Normalized {len(raw_articles)} raw sources down to {len(normalized_list)} unique, deduplicated articles.")
        return normalized_list
