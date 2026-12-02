"""
Neon PostgreSQL Evidence Cache Service
Stores and retrieves article metadata and permitted evidence excerpts with TTL expiration,
reducing redundant scraping across repeated or overlapping verifications.
"""

import hashlib
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.db.models import ArticleEvidenceCache

logger = logging.getLogger("news_verification.evidence_cache")

MAX_STORED_EXCERPT_CHARS = 1800


class EvidenceCacheService:
    def __init__(self, ttl_hours: int = 6):
        self.ttl_hours = ttl_hours

    @staticmethod
    def _ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
        if dt is None:
            return None
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)

    def get_valid_excerpts(self, db: Optional[Session], canonical_urls: List[str]) -> Dict[str, Dict[str, Any]]:
        """Fetch non-expired cached metadata/excerpts keyed by canonical_url."""
        if db is None or not canonical_urls:
            return {}
        now = datetime.now(timezone.utc)
        try:
            rows = (
                db.query(ArticleEvidenceCache)
                .filter(
                    ArticleEvidenceCache.canonical_url.in_(canonical_urls),
                    ArticleEvidenceCache.expires_at > now,
                )
                .all()
            )
            cached: Dict[str, Dict[str, Any]] = {}
            for row in rows:
                cached[row.canonical_url] = {
                    "title": row.title,
                    "author": row.author,
                    "published_at": row.published_at,
                    "retrieved_at": self._ensure_utc(row.retrieved_at).isoformat(),
                    "content": row.excerpt,
                    "content_hash": row.content_hash,
                    "extraction_method": f"cache:{row.extraction_method}",
                    "extraction_status": row.extraction_status,
                    "evidence_quality": row.evidence_quality,
                    "scraped_online": True,
                }
            return cached
        except Exception as exc:
            logger.debug(f"Evidence cache lookup skipped ({type(exc).__name__})")
            return {}

    def store_excerpts(self, db: Optional[Session], articles: List[Dict[str, Any]]) -> int:
        """Persist newly scraped article metadata and permitted excerpts to PostgreSQL."""
        if db is None or not articles:
            return 0
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(hours=self.ttl_hours)
        stored = 0

        try:
            for art in articles:
                if not art.get("scraped_online"):
                    continue
                c_url = str(art.get("canonical_url") or art.get("url") or "").strip()
                excerpt = str(art.get("content") or "").strip()[:MAX_STORED_EXCERPT_CHARS]
                if not c_url or len(excerpt) < 120:
                    continue

                c_hash = art.get("content_hash") or hashlib.sha256(excerpt.encode("utf-8")).hexdigest()
                existing = (
                    db.query(ArticleEvidenceCache)
                    .filter(ArticleEvidenceCache.canonical_url == c_url)
                    .first()
                )
                if existing:
                    existing.title = str(art.get("title") or existing.title)
                    existing.excerpt = excerpt
                    existing.content_hash = c_hash
                    existing.retrieved_at = now
                    existing.expires_at = expires_at
                    existing.extraction_method = str(art.get("extraction_method") or "html").removeprefix("cache:")
                    existing.extraction_status = str(art.get("extraction_status") or "EXTRACTED")
                    existing.evidence_quality = str(art.get("evidence_quality") or "FULL_TEXT")
                else:
                    db.add(ArticleEvidenceCache(
                        canonical_url=c_url[:2048],
                        original_url=str(art.get("url") or c_url)[:2048],
                        domain=str(art.get("domain") or "")[:255],
                        title=str(art.get("title") or ""),
                        author=str(art.get("author"))[:255] if art.get("author") else None,
                        published_at=str(art.get("published_at"))[:128] if art.get("published_at") else None,
                        retrieved_at=now,
                        excerpt=excerpt,
                        content_hash=c_hash,
                        extraction_method=str(art.get("extraction_method") or "html").removeprefix("cache:"),
                        extraction_status=str(art.get("extraction_status") or "EXTRACTED"),
                        evidence_quality=str(art.get("evidence_quality") or "FULL_TEXT"),
                        expires_at=expires_at,
                    ))
                stored += 1
            if stored:
                db.commit()
        except Exception as exc:
            db.rollback()
            logger.debug(f"Evidence cache write skipped ({type(exc).__name__})")
            return 0
        return stored

    def purge_expired(self, db: Optional[Session]) -> int:
        """Delete expired cache rows."""
        if db is None:
            return 0
        try:
            deleted = (
                db.query(ArticleEvidenceCache)
                .filter(ArticleEvidenceCache.expires_at <= datetime.now(timezone.utc))
                .delete(synchronize_session=False)
            )
            db.commit()
            return int(deleted or 0)
        except Exception:
            db.rollback()
            return 0
