"""
Verification Pipeline Orchestrator
Coordinates all pipeline stages: Article Extraction -> Claim Extraction -> Search ->
Normalization & Deduplication -> Vector Embedding & Semantic Retrieval -> Stance Analysis -> Verdict Synthesis.
"""

import asyncio
import logging
import re
import time
import uuid
from typing import List, Optional
from urllib.parse import urlsplit
from starlette.concurrency import run_in_threadpool
from backend.schemas.verification import (
    VerificationRequest, VerificationResponse, PipelineStage
)
from backend.services.article_extractor import ArticleExtractor, ExtractedArticle
from backend.core.exceptions import ArticleExtractionError
from backend.core.resilience import TTLCache
from backend.services.claim_extractor import ClaimExtractor
from backend.services.query_generator import QueryGenerator
from backend.services.newsapi_service import NewsAPIService
from backend.services.serpapi_service import SerpAPIService
from backend.services.web_scraper_service import WebScraperService
from backend.services.source_normalizer import SourceNormalizer
from backend.services.vector_service import VectorSearchService
from backend.services.evidence_analyzer import EvidenceAnalyzer
from backend.services.verdict_generator import VerdictGenerator
from backend.services.evidence_cache_service import EvidenceCacheService
from backend.core.config import settings

logger = logging.getLogger("news_verification.pipeline")


class VerificationPipeline:
    def __init__(
        self,
        article_extractor: ArticleExtractor,
        claim_extractor: ClaimExtractor,
        query_generator: QueryGenerator,
        newsapi_service: NewsAPIService,
        serpapi_service: SerpAPIService,
        source_normalizer: SourceNormalizer,
        vector_service: VectorSearchService,
        evidence_analyzer: EvidenceAnalyzer,
        verdict_generator: VerdictGenerator,
        web_scraper_service: Optional[WebScraperService] = None,
        evidence_cache_service: Optional[EvidenceCacheService] = None,
    ):
        self.article_extractor = article_extractor
        self.claim_extractor = claim_extractor
        self.query_generator = query_generator
        self.newsapi_service = newsapi_service
        self.serpapi_service = serpapi_service
        self.web_scraper_service = web_scraper_service or WebScraperService(article_extractor)
        self.source_normalizer = source_normalizer
        self.vector_service = vector_service
        self.evidence_analyzer = evidence_analyzer
        self.verdict_generator = verdict_generator
        self.evidence_cache_service = evidence_cache_service or EvidenceCacheService()
        self._response_cache = TTLCache(ttl_seconds=300.0, max_entries=128)

    async def verify(self, request: VerificationRequest, db=None) -> VerificationResponse:
        if request.url:
            cache_key = f"url:{request.url.strip()}"
        else:
            normalized_text = re.sub(r"\s+", " ", (request.text or "").strip()).lower()
            cache_key = f"text:{normalized_text}"
        cached_response = self._response_cache.get(cache_key)
        if cached_response is not None:
            return cached_response.model_copy(deep=True)

        verification_id = str(uuid.uuid4())
        pipeline_start = time.perf_counter()
        pipeline_stages: List[PipelineStage] = []

        logger.info(f"[{verification_id}] Starting news verification pipeline. (type={'URL' if request.url else 'TEXT'})")

        # STAGE 1: Content Extraction / Ingestion
        t0 = time.perf_counter()
        extracted_article = None
        extraction_limitation = None

        if request.url:
            try:
                extracted_article = await run_in_threadpool(self.article_extractor.extract, request.url)
                raw_text = extracted_article.content.replace('\u202f', ' ').replace('\xa0', ' ')
                article_title = extracted_article.title.replace('\u202f', ' ').replace('\xa0', ' ')
                stage_duration = round((time.perf_counter() - t0) * 1000, 2)
                pipeline_stages.append(PipelineStage(
                    stage="article_extraction",
                    status="COMPLETED",
                    duration_ms=stage_duration,
                    details={"verification_id": verification_id, "title": article_title, "chars": len(raw_text)}
                ))
            except ArticleExtractionError as exc:
                http_status = exc.details.get("http_status") if exc.details else None
                parsed_url = urlsplit(request.url)
                slug_segment = max((seg for seg in parsed_url.path.split("/") if seg), key=len, default="")
                slug_clean = re.sub(r"\.[a-z0-9]{2,5}$", "", slug_segment, flags=re.IGNORECASE)
                slug_clean = re.sub(r"[-_]\d+$", "", slug_clean)
                slug_words = [w for w in re.split(r"[-_]+", slug_clean) if w and any(c.isalpha() for c in w)]
                if http_status in (401, 403, 429) and len(slug_words) >= 4:
                    article_title = " ".join(slug_words)
                    publisher = (parsed_url.hostname or "publisher").removeprefix("www.")
                    raw_text = f"{article_title}."
                    extracted_article = ExtractedArticle(
                        url=request.url,
                        title=article_title,
                        content=raw_text,
                        publisher=publisher,
                        extraction_method="url_slug",
                        extraction_status="DEGRADED_URL_SLUG",
                        evidence_quality="URL_SLUG_ONLY",
                    )
                    extraction_limitation = (
                        f"Direct access to {publisher} was blocked by the publisher (HTTP {http_status}); "
                        "verification was performed using the article URL topic and public news search."
                    )
                    stage_duration = round((time.perf_counter() - t0) * 1000, 2)
                    pipeline_stages.append(PipelineStage(
                        stage="article_extraction",
                        status="DEGRADED",
                        duration_ms=stage_duration,
                        details={
                            "verification_id": verification_id,
                            "title": article_title,
                            "fallback": "url_slug",
                            "http_status": http_status,
                        },
                    ))
                else:
                    raise
        else:
            raw_text = request.text.replace('\u202f', ' ').replace('\xa0', ' ')
            article_title = raw_text.split("\n")[0][:120]
            stage_duration = round((time.perf_counter() - t0) * 1000, 2)
            pipeline_stages.append(PipelineStage(
                stage="text_ingestion",
                status="COMPLETED",
                duration_ms=stage_duration,
                details={"verification_id": verification_id, "chars": len(raw_text)}
            ))

        # STAGE 2: Claim Extraction (Groq)
        t0 = time.perf_counter()
        claim_info = await run_in_threadpool(self.claim_extractor.extract_claims, raw_text, title=article_title)
        if extracted_article is not None:
            claim_info.extraction_status = extracted_article.extraction_status
            claim_info.evidence_quality = extracted_article.evidence_quality
        else:
            claim_info.extraction_status = "TEXT_INPUT"
            claim_info.evidence_quality = "USER_TEXT"
        stage_duration = round((time.perf_counter() - t0) * 1000, 2)
        pipeline_stages.append(PipelineStage(
            stage="claim_extraction",
            status="COMPLETED",
            duration_ms=stage_duration,
            details={"primary_claim": claim_info.primary_claim, "entities": claim_info.entities}
        ))

        # STAGE 3: Universal Search Query Generation (Groq / Instant Cached)
        t0 = time.perf_counter()
        cached = getattr(claim_info, "_cached_queries", None)
        queries = cached or await run_in_threadpool(self.query_generator.generate_queries, claim_info)
        search_queries = [q.strip() for q in queries if q and len(q.strip()) >= 3]

        stage_duration = round((time.perf_counter() - t0) * 1000, 2)
        pipeline_stages.append(PipelineStage(
            stage="query_generation",
            status="COMPLETED",
            duration_ms=stage_duration,
            details={"generated_queries": search_queries}
        ))

        # STAGE 4: Multi-Provider Concurrent Search (NewsAPI + Google News + Online Web Scraper)
        t0 = time.perf_counter()
        raw_articles = []
        failed_providers = []

        search_timeout = settings.SEARCH_STAGE_TIMEOUT_SECONDS
        newsapi_res, serpapi_res, web_res = await asyncio.gather(
            asyncio.wait_for(self.newsapi_service.search(search_queries), timeout=search_timeout),
            asyncio.wait_for(self.serpapi_service.search_google_news(search_queries), timeout=search_timeout),
            asyncio.wait_for(self.web_scraper_service.search_web(search_queries), timeout=search_timeout),
            return_exceptions=True
        )

        for provider, result in (
            ("NewsAPI", newsapi_res),
            ("Google News", serpapi_res),
            ("Online Web Scraper", web_res),
        ):
            if isinstance(result, list):
                raw_articles.extend(result)
            else:
                failed_providers.append(provider)
                logger.warning("%s search failed (%s: %s)", provider, type(result).__name__, result)

        stage_duration = round((time.perf_counter() - t0) * 1000, 2)
        pipeline_stages.append(PipelineStage(
            stage="multi_source_search",
            status="DEGRADED" if failed_providers else "COMPLETED",
            duration_ms=stage_duration,
            details={"raw_sources_found": len(raw_articles), "failed_providers": failed_providers}
        ))

        # STAGE 5: Normalization & Deduplication
        t0 = time.perf_counter()
        submitted_urls = (request.url, extracted_article.url) if extracted_article else ()
        normalized_articles = self.source_normalizer.normalize_and_deduplicate(
            raw_articles, excluded_urls=submitted_urls
        )
        stage_duration = round((time.perf_counter() - t0) * 1000, 2)
        pipeline_stages.append(PipelineStage(
            stage="normalization_and_deduplication",
            status="COMPLETED",
            duration_ms=stage_duration,
            details={"unique_articles": len(normalized_articles)}
        ))

        # STAGE 5B: Online Content Scraping Enrichment (with PostgreSQL Evidence Cache)
        t0 = time.perf_counter()
        cache_hits = 0
        if db is not None and normalized_articles:
            canonical_urls = [str(a.get("canonical_url") or a.get("url") or "") for a in normalized_articles]
            cached_map = await run_in_threadpool(self.evidence_cache_service.get_valid_excerpts, db, canonical_urls)
            for art in normalized_articles:
                c_url = str(art.get("canonical_url") or art.get("url") or "")
                if c_url in cached_map:
                    cached_item = cached_map[c_url]
                    if len(cached_item["content"]) > len(str(art.get("content") or "")):
                        art.update(cached_item)
                        cache_hits += 1

        try:
            normalized_articles = await asyncio.wait_for(
                self.web_scraper_service.enrich_articles(
                    normalized_articles,
                    claim_text=claim_info.primary_claim,
                    entities=claim_info.entities,
                ),
                timeout=settings.SCRAPE_STAGE_TIMEOUT_SECONDS + 2.0,
            )
            scrape_status = "COMPLETED" if settings.WEB_SCRAPING_ENABLED else "SKIPPED"
        except Exception as exc:
            logger.warning("Online content enrichment timed out or failed (%s); continuing with snippets.", type(exc).__name__)
            scrape_status = "DEGRADED"

        if db is not None and normalized_articles:
            newly_scraped = [
                a for a in normalized_articles
                if a.get("scraped_online") and not str(a.get("extraction_method", "")).startswith("cache:")
            ]
            if newly_scraped:
                await run_in_threadpool(self.evidence_cache_service.store_excerpts, db, newly_scraped)

        enriched_count = sum(1 for art in normalized_articles if art.get("scraped_online"))
        full_text_count = sum(1 for art in normalized_articles if art.get("evidence_quality") == "FULL_TEXT")
        snippet_only_count = len(normalized_articles) - full_text_count
        stage_duration = round((time.perf_counter() - t0) * 1000, 2)
        pipeline_stages.append(PipelineStage(
            stage="online_content_scraping",
            status=scrape_status,
            duration_ms=stage_duration,
            details={
                "raw_discovered": len(raw_articles),
                "unique_articles": len(normalized_articles),
                "enriched_articles": enriched_count,
                "full_text_count": full_text_count,
                "snippet_only_count": snippet_only_count,
                "cache_hits": cache_hits,
            },
        ))

        # STAGE 6: Semantic Vector Indexing & Retrieval (with keyword fallback)
        t0 = time.perf_counter()
        vector_status = "COMPLETED"
        try:
            retrieved_evidence = await run_in_threadpool(
                self.vector_service.search, verification_id, normalized_articles,
                claim_info.primary_claim, settings.TOP_K_EVIDENCE
            )
        except Exception as exc:
            logger.warning("Vector search failed (%s); falling back to keyword ranking.", type(exc).__name__)
            vector_status = "DEGRADED"
            claim_tokens = {w for w in re.findall(r"[a-zA-Z0-9]{3,}", claim_info.primary_claim.lower())}
            scored = []
            for art in normalized_articles:
                text = f"{art.get('title', '')} {art.get('content', '')}".lower()
                overlap = sum(1 for tok in claim_tokens if tok in text)
                score = round(min(1.0, overlap / max(1, len(claim_tokens))), 3)
                scored.append((score, {
                    **art,
                    "content_snippet": (art.get("content") or art.get("title") or "")[:500],
                    "relevance_score": score,
                }))
            scored.sort(key=lambda pair: pair[0], reverse=True)
            retrieved_evidence = [item for _, item in scored[: settings.TOP_K_EVIDENCE]]

        stage_duration = round((time.perf_counter() - t0) * 1000, 2)
        pipeline_stages.append(PipelineStage(
            stage="semantic_vector_retrieval",
            status=vector_status,
            duration_ms=stage_duration,
            details={"top_k_retrieved": len(retrieved_evidence)}
        ))

        # STAGE 7: Evidence Stance Analysis (Groq)
        t0 = time.perf_counter()
        analyzed_sources = await run_in_threadpool(
            self.evidence_analyzer.analyze_evidence_sources, claim_info, retrieved_evidence
        )
        stage_duration = round((time.perf_counter() - t0) * 1000, 2)
        pipeline_stages.append(PipelineStage(
            stage="evidence_stance_analysis",
            status="COMPLETED",
            duration_ms=stage_duration,
            details={"analyzed_count": len(analyzed_sources)}
        ))

        # STAGE 8: Verdict Synthesis & Explanation (Groq)
        t0 = time.perf_counter()
        total_time_ms = round((time.perf_counter() - pipeline_start) * 1000, 2)

        verdict_response = await run_in_threadpool(
            self.verdict_generator.synthesize_verdict,
            claim_info=claim_info,
            analyzed_sources=analyzed_sources,
            pipeline_stages=pipeline_stages,
            processing_time_ms=total_time_ms
        )

        stage_duration = round((time.perf_counter() - t0) * 1000, 2)
        pipeline_stages.append(PipelineStage(
            stage="verdict_synthesis",
            status="COMPLETED",
            duration_ms=stage_duration,
            details={"verdict": verdict_response.verdict.value, "confidence": verdict_response.confidence}
        ))

        verdict_response.pipeline_stages = pipeline_stages
        if extraction_limitation:
            verdict_response.limitations.append(extraction_limitation)
        if failed_providers:
            verdict_response.limitations.append(
                f"Search failed for {', '.join(failed_providers)} during this verification."
            )

        # Update final elapsed time
        verdict_response.processing_time_ms = round((time.perf_counter() - pipeline_start) * 1000, 2)
        if verdict_response.sources and not failed_providers:
            self._response_cache.set(cache_key, verdict_response.model_copy(deep=True))
        logger.info(
            f"[{verification_id}] Completed verification: verdict={verdict_response.verdict.value} "
            f"confidence={verdict_response.confidence}% ({verdict_response.processing_time_ms}ms)"
        )
        return verdict_response
