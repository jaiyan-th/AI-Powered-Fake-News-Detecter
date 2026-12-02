"""
Tests for GroqService, NewsAPIService, ArticleExtractor JSON-LD/Compression,
WebScraperService, Pipeline Integration, and Live Health Diagnostics.
"""

import gzip
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.core.exceptions import LLMServiceError, SearchProviderError
from backend.core.pipeline import VerificationPipeline
from backend.main import app
from backend.schemas.verification import ClaimInfo, VerificationRequest
from backend.services.article_extractor import ArticleExtractor, ExtractedArticle, _decode_body
from backend.services.groq_service import GroqService, _extract_json_object
from backend.services.newsapi_service import NewsAPIService
from backend.services.source_credibility import SourceCredibilityService
from backend.services.source_normalizer import SourceNormalizer
from backend.services.web_scraper_service import WebScraperService


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_extract_json_object_handles_fences_and_prose():
    raw = 'Here is the result:\n```json\n{"verdict": "REAL", "summary": "Confirmed"}\n```'
    parsed = _extract_json_object(raw)
    assert parsed["verdict"] == "REAL"
    assert parsed["summary"] == "Confirmed"


def test_groq_service_model_fallback_and_retry(monkeypatch):
    service = GroqService(api_key="test-key")
    mock_client = MagicMock()
    service.client = mock_client

    # First attempt raises generic error, second succeeds with fallback model
    good_resp = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"ok": true}'))]
    )
    mock_client.chat.completions.create.side_effect = [
        RuntimeError("Primary model overloaded"),
        good_resp,
    ]
    monkeypatch.setattr("backend.services.groq_service.time.sleep", lambda *_: None)

    result = service.generate_json("sys", "user")
    assert result == {"ok": True}
    assert mock_client.chat.completions.create.call_count == 2
    first_model = mock_client.chat.completions.create.call_args_list[0].kwargs["model"]
    second_model = mock_client.chat.completions.create.call_args_list[1].kwargs["model"]
    assert first_model != second_model


def test_groq_service_fails_fast_on_auth_error():
    from groq import AuthenticationError

    service = GroqService(api_key="bad-key")
    mock_client = MagicMock()
    service.client = mock_client

    req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    resp = httpx.Response(401, request=req)
    mock_client.chat.completions.create.side_effect = AuthenticationError(
        "Invalid API key", response=resp, body={"error": {"message": "Invalid API key"}}
    )

    with pytest.raises(LLMServiceError, match="authentication failed"):
        service.generate_json("sys", "user")
    assert mock_client.chat.completions.create.call_count == 1


@pytest.mark.anyio
async def test_newsapi_filters_removed_and_runs_concurrently(monkeypatch):
    service = NewsAPIService(api_key="test-news-key")

    async def fake_get(self, url, params=None, **kwargs):
        req = httpx.Request("GET", url, params=params)
        if "everything" in str(url):
            return httpx.Response(
                200,
                request=req,
                json={
                    "status": "ok",
                    "articles": [
                        {
                            "title": "[Removed]",
                            "url": "https://removed.com",
                            "source": {"name": "[Removed]"},
                            "description": "[Removed]",
                        },
                        {
                            "title": "ISRO launches new earth observation satellite",
                            "url": "https://www.thehindu.com/sci-tech/isro-launch",
                            "source": {"name": "The Hindu"},
                            "description": "ISRO successfully launched the satellite from Sriharikota.",
                            "content": "ISRO successfully launched the satellite from Sriharikota. [+1200 chars]",
                            "publishedAt": "2026-11-01T10:00:00Z",
                        },
                    ],
                },
            )
        return httpx.Response(200, request=req, json={"status": "ok", "articles": []})

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)
    articles = await service.search(["ISRO satellite launch", "Sriharikota rocket"])

    assert len(articles) == 1
    assert articles[0]["source_name"] == "The Hindu"
    assert "[+1200 chars]" not in articles[0]["content"]


@pytest.mark.anyio
async def test_newsapi_raises_on_unauthorized_key(monkeypatch):
    service = NewsAPIService(api_key="invalid-key")

    async def fake_get(self, url, params=None, **kwargs):
        req = httpx.Request("GET", url)
        return httpx.Response(401, request=req, json={"status": "error", "message": "apiKeyInvalid"})

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)
    with pytest.raises(SearchProviderError, match="authentication failed"):
        await service.search(["climate summit"])


def test_article_extractor_json_ld_and_gzip_decode(monkeypatch):
    body = b"Hello world! " * 20
    gz = gzip.compress(body)
    assert _decode_body(gz, "gzip") == body

    ld_payload = json.dumps({
        "@context": "https://schema.org",
        "@type": "NewsArticle",
        "headline": "Central Bank Holds Rates Steady",
        "articleBody": (
            "The central bank voted unanimously to hold benchmark interest rates steady at 5.25 percent "
            "amid moderating inflation and steady labor market growth across the region."
        ),
        "datePublished": "2026-11-15T08:00:00Z",
        "author": {"@type": "Person", "name": "A. Reporter"},
    })
    html = (
        f"<html><head><title>Fallback</title>"
        f'<script type="application/ld+json">{ld_payload}</script>'
        f"</head><body><div>JS App Shell</div></body></html>"
    )
    extractor = ArticleExtractor(min_length=80)
    monkeypatch.setattr(extractor, "_download", lambda url: ("https://www.reuters.com/markets/rates", html.encode()))

    extracted = extractor.extract("https://reuters.com/markets/rates")
    assert extracted.title == "Central Bank Holds Rates Steady"
    assert "benchmark interest rates steady" in extracted.content
    assert extracted.author == "A. Reporter"
    assert extracted.published_date == "2026-11-15T08:00:00Z"


@pytest.mark.anyio
async def test_web_scraper_parses_ddg_and_enriches_articles():
    ddg_html = """
    <div class="result">
      <a class="result__a" href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fapnews.com%2Farticle%2Fsolar-grid">
        AP News: Solar Grid Expansion Approved
      </a>
      <a class="result__snippet">
        Regulators approved a major solar grid expansion across three states on Tuesday morning.
      </a>
    </div>
    """
    parsed = WebScraperService._parse_ddg_html(ddg_html, "solar grid expansion")
    assert len(parsed) == 1
    assert parsed[0]["url"] == "https://apnews.com/article/solar-grid"
    assert parsed[0]["search_provider"] == "web_scraper"

    mock_extractor = MagicMock()
    mock_extractor.extract.return_value = ExtractedArticle(
        url="https://apnews.com/article/solar-grid",
        title="AP News: Solar Grid Expansion Approved",
        content=(
            "Full scraped article text: Regulators approved a $2.4 billion solar grid expansion "
            "across three states on Tuesday morning, adding 4 gigawatts of clean capacity."
        ),
        publisher="apnews.com",
        published_date="2026-11-20T09:30:00Z",
        author="Jane Doe",
    )

    scraper = WebScraperService(article_extractor=mock_extractor)
    enriched = await scraper.enrich_articles(parsed)
    assert enriched[0]["scraped_online"] is True
    assert "Full scraped article text" in enriched[0]["content"]
    assert enriched[0]["author"] == "Jane Doe"


@pytest.mark.anyio
async def test_pipeline_runs_web_scraper_and_enrichment():
    mock_extractor = MagicMock()
    mock_extractor.extract.return_value = ExtractedArticle(
        url="https://bbc.com/news/science-123",
        title="New Battery Breakthrough Reported",
        content=(
            "Scientists at the national laboratory demonstrated a solid-state battery prototype "
            "capable of 1,000 charge cycles without measurable capacity degradation."
        ),
        publisher="bbc.com",
    )
    mock_claim_extractor = MagicMock()
    claim = ClaimInfo(primary_claim="Scientists demonstrated a solid-state battery prototype.", entities=["BBC"])
    setattr(claim, "_cached_queries", ["solid state battery prototype"])
    mock_claim_extractor.extract_claims.return_value = claim

    mock_newsapi = MagicMock()
    mock_newsapi.search = AsyncMock(return_value=[])
    mock_serpapi = MagicMock()
    mock_serpapi.search_google_news = AsyncMock(return_value=[])
    mock_web_scraper = WebScraperService(article_extractor=mock_extractor)
    mock_web_scraper.search_web = AsyncMock(return_value=[
        {
            "title": "New Battery Breakthrough Reported",
            "url": "https://bbc.com/news/science-123",
            "source_name": "BBC",
            "content": "Short snippet about battery prototype breakthrough.",
            "search_provider": "web_scraper",
        }
    ])

    mock_vector = MagicMock()
    mock_vector.search.return_value = []
    mock_analyzer = MagicMock()
    mock_analyzer.analyze_evidence_sources.return_value = []

    from backend.services.verdict_generator import VerdictGenerator
    mock_groq = MagicMock()
    verdict_gen = VerdictGenerator(mock_groq)

    pipeline = VerificationPipeline(
        article_extractor=mock_extractor,
        claim_extractor=mock_claim_extractor,
        query_generator=MagicMock(),
        newsapi_service=mock_newsapi,
        serpapi_service=mock_serpapi,
        source_normalizer=SourceNormalizer(SourceCredibilityService()),
        vector_service=mock_vector,
        evidence_analyzer=mock_analyzer,
        verdict_generator=verdict_gen,
        web_scraper_service=mock_web_scraper,
    )

    response = await pipeline.verify(VerificationRequest(text="Scientists demonstrated a solid-state battery prototype."))
    stage_names = [s.stage for s in response.pipeline_stages]
    assert "online_content_scraping" in stage_names
    scrape_stage = next(s for s in response.pipeline_stages if s.stage == "online_content_scraping")
    assert scrape_stage.details["enriched_articles"] == 1


def test_health_live_diagnostics_endpoint(monkeypatch):
    from backend.api.deps import get_groq_service, get_newsapi_service

    mock_groq = MagicMock()
    mock_groq.is_available.return_value = True
    mock_groq.check_live_connectivity.return_value = {"ok": True, "status": "operational"}

    mock_news = MagicMock()
    mock_news.is_configured.return_value = True
    mock_news.check_live_connectivity = AsyncMock(return_value={"ok": True, "status": "operational"})

    monkeypatch.setitem(app.dependency_overrides, get_groq_service, lambda: mock_groq)
    monkeypatch.setitem(app.dependency_overrides, get_newsapi_service, lambda: mock_news)

    client = TestClient(app)
    resp = client.get("/api/v1/health?live=true")
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "healthy"
    assert data["dependencies"]["groq_llm"]["live_check"]["ok"] is True
    assert data["dependencies"]["news_api"]["live_check"]["ok"] is True
    assert data["dependencies"]["web_scraper"]["status"] == "operational"


def test_postgres_database_url_normalization_rejects_sqlite():
    from backend.db.database import normalize_database_url

    assert normalize_database_url("postgres://u:p@host:5432/db") == "postgresql+psycopg://u:p@host:5432/db"
    assert normalize_database_url("postgresql://u:p@host:5432/db") == "postgresql+psycopg://u:p@host:5432/db"
    assert (
        normalize_database_url("postgresql://u:p@ep-cool-123.us-east-2.aws.neon.tech/neondb")
        == "postgresql+psycopg://u:p@ep-cool-123.us-east-2.aws.neon.tech/neondb?sslmode=require"
    )
    with pytest.raises(ValueError, match="SQLite is not supported"):
        normalize_database_url("sqlite:///news.db")


@pytest.mark.anyio
async def test_pipeline_falls_back_to_url_slug_on_publisher_403():
    from backend.core.exceptions import ArticleExtractionError
    from backend.services.verdict_generator import VerdictGenerator

    mock_extractor = MagicMock()
    mock_extractor.extract.side_effect = ArticleExtractionError(
        "The article could not be opened.", details={"http_status": 403}
    )
    mock_claim_extractor = MagicMock()
    claim = ClaimInfo(primary_claim="Rajya Sabha debates delimitation bill and women's reservation bill")
    setattr(claim, "_cached_queries", ["delimitation bill rajya sabha"])
    mock_claim_extractor.extract_claims.return_value = claim

    mock_newsapi = MagicMock()
    mock_newsapi.search = AsyncMock(return_value=[])
    mock_serpapi = MagicMock()
    mock_serpapi.search_google_news = AsyncMock(return_value=[])
    mock_web_scraper = WebScraperService(article_extractor=mock_extractor)
    mock_web_scraper.search_web = AsyncMock(return_value=[])

    mock_vector = MagicMock()
    mock_vector.search.return_value = []
    mock_analyzer = MagicMock()
    mock_analyzer.analyze_evidence_sources.return_value = []

    pipeline = VerificationPipeline(
        article_extractor=mock_extractor,
        claim_extractor=mock_claim_extractor,
        query_generator=MagicMock(),
        newsapi_service=mock_newsapi,
        serpapi_service=mock_serpapi,
        source_normalizer=SourceNormalizer(SourceCredibilityService()),
        vector_service=mock_vector,
        evidence_analyzer=mock_analyzer,
        verdict_generator=VerdictGenerator(MagicMock()),
        web_scraper_service=mock_web_scraper,
    )

    ndtv_url = (
        "https://www.ndtv.com/india-news/"
        "delimitation-bill-live-updates-rajya-sabha-debate-voting-parliament-session-12405003"
    )
    response = await pipeline.verify(VerificationRequest(url=ndtv_url))
    stage = next(s for s in response.pipeline_stages if s.stage == "article_extraction")
    assert stage.status == "DEGRADED"
    assert stage.details["fallback"] == "url_slug"
    assert any("HTTP 403" in lim for lim in response.limitations)


def test_article_extractor_falls_back_to_firecrawl_on_403(monkeypatch):
    import socket
    from backend.core.exceptions import ArticleExtractionError
    from backend.services.firecrawl_service import FirecrawlService

    mock_fc = MagicMock(spec=FirecrawlService)
    mock_fc.is_configured.return_value = True
    mock_fc.scrape_url.return_value = {
        "url": "https://www.ndtv.com/india-news/parliament-debate-123",
        "title": "Parliament Debates Delimitation Bill",
        "content": (
            "Members of Parliament debated the delimitation and reservation bill in the Rajya Sabha "
            "during a marathon session on Tuesday afternoon with multiple party leaders speaking."
        ),
        "publisher": "ndtv.com",
        "published_date": "2026-12-01T12:00:00Z",
        "author": "NDTV Staff",
    }

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", port))],
    )
    extractor = ArticleExtractor(firecrawl_service=mock_fc)
    monkeypatch.setattr(
        extractor,
        "_download",
        MagicMock(side_effect=ArticleExtractionError("Blocked", details={"http_status": 403})),
    )

    article = extractor.extract("https://www.ndtv.com/india-news/parliament-debate-123")
    assert article.title == "Parliament Debates Delimitation Bill"
    assert article.publisher == "ndtv.com"
    assert "Rajya Sabha" in article.content
    mock_fc.scrape_url.assert_called_once()


@pytest.mark.anyio
async def test_firecrawl_search_and_indian_express_rss(monkeypatch):
    from backend.services.firecrawl_service import FirecrawlService
    from backend.services.rss_feed_service import RssFeedService

    fc = FirecrawlService(api_key="fc-test-key")

    async def fake_post(self, url, **kwargs):
        req = httpx.Request("POST", url)
        return httpx.Response(
            200,
            request=req,
            json={
                "success": True,
                "data": [
                    {
                        "url": "https://indianexpress.com/article/india/solar-grid-999/",
                        "title": "India expands solar grid capacity",
                        "description": "Grid capacity expansion announced.",
                        "markdown": "# India expands solar grid capacity\n\n" + ("Solar capacity grew rapidly. " * 6),
                        "metadata": {"author": "IE Desk"},
                    }
                ],
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    fc_results = await fc.search(["solar grid capacity"])
    assert len(fc_results) == 1
    assert fc_results[0]["search_provider"] == "firecrawl"
    assert fc_results[0]["scraped_online"] is True

    rss_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">
      <channel>
        <item>
          <title>Parliament passes key AI governance framework</title>
          <link>https://indianexpress.com/article/technology/ai-governance-framework-123/</link>
          <description>&lt;p&gt;Lawmakers approved the national artificial intelligence governance framework.&lt;/p&gt;</description>
          <pubDate>Tue, 02 Dec 2026 08:00:00 +0000</pubDate>
          <dc:creator>Express Tech</dc:creator>
        </item>
        <item>
          <title>Unrelated local cricket match rained out</title>
          <link>https://indianexpress.com/article/sports/cricket-rain-456/</link>
          <description>Heavy rain stopped play.</description>
        </item>
      </channel>
    </rss>"""

    async def fake_get(self, url, **kwargs):
        req = httpx.Request("GET", url)
        return httpx.Response(200, request=req, content=rss_xml)

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)
    rss = RssFeedService()
    rss_results = await rss.search(["artificial intelligence governance parliament"])
    assert len(rss_results) == 1
    assert rss_results[0]["source_name"] == "The Indian Express"
    assert rss_results[0]["search_provider"].startswith("rss:")
    assert rss_results[0]["author"] == "Express Tech"


def test_circuit_breaker_opens_and_recovers(monkeypatch):
    from backend.core.resilience import CircuitBreaker

    now = [100.0]
    monkeypatch.setattr("backend.core.resilience.time.monotonic", lambda: now[0])

    cb = CircuitBreaker("test", failure_threshold=2, recovery_seconds=30.0)
    assert cb.allow_request() is True
    cb.record_failure("err1")
    assert cb.allow_request() is True
    cb.record_failure("err2")
    assert cb.allow_request() is False
    assert cb.status()["state"] == "open"

    # Advance past cooldown -> half-open probe allowed -> success closes circuit
    now[0] = 131.0
    assert cb.allow_request() is True
    cb.record_success()
    assert cb.status()["state"] == "closed"


@pytest.mark.anyio
async def test_pipeline_survives_vector_search_failure():
    from backend.services.verdict_generator import VerdictGenerator

    mock_extractor = MagicMock()
    mock_claim_extractor = MagicMock()
    claim = ClaimInfo(primary_claim="Government approved solar grid funding")
    setattr(claim, "_cached_queries", ["solar grid funding"])
    mock_claim_extractor.extract_claims.return_value = claim

    mock_newsapi = MagicMock()
    mock_newsapi.search = AsyncMock(return_value=[
        {
            "title": "Cabinet clears solar grid funding package",
            "url": "https://reuters.com/solar-grid-funding",
            "source_name": "Reuters",
            "content": "The government approved a major solar grid funding package on Tuesday.",
            "search_provider": "newsapi",
        }
    ])
    mock_serpapi = MagicMock()
    mock_serpapi.search_google_news = AsyncMock(return_value=[])
    mock_web_scraper = MagicMock()
    mock_web_scraper.search_web = AsyncMock(return_value=[])
    mock_web_scraper.enrich_articles = AsyncMock(side_effect=lambda arts: arts)

    mock_vector = MagicMock()
    mock_vector.search.side_effect = RuntimeError("ONNX OOM")

    mock_analyzer = MagicMock()
    mock_analyzer.analyze_evidence_sources.return_value = []

    pipeline = VerificationPipeline(
        article_extractor=mock_extractor,
        claim_extractor=mock_claim_extractor,
        query_generator=MagicMock(),
        newsapi_service=mock_newsapi,
        serpapi_service=mock_serpapi,
        source_normalizer=SourceNormalizer(SourceCredibilityService()),
        vector_service=mock_vector,
        evidence_analyzer=mock_analyzer,
        verdict_generator=VerdictGenerator(MagicMock()),
        web_scraper_service=mock_web_scraper,
    )

    response = await pipeline.verify(VerificationRequest(text="Government approved solar grid funding"))
    vec_stage = next(s for s in response.pipeline_stages if s.stage == "semantic_vector_retrieval")
    assert vec_stage.status == "DEGRADED"
    assert vec_stage.details["top_k_retrieved"] == 1


def test_topic_aware_rss_selection_and_near_duplicate_filtering():
    from backend.services.rss_feed_service import RssFeedService

    rss = RssFeedService()
    assert "finance" in rss.detect_topics(["RBI repo rate inflation bank"])
    assert "health" in rss.detect_topics(["WHO vaccine outbreak"])
    assert "tamil_nadu" in rss.detect_topics(["Chennai Tamil Nadu cyclone"])

    selected_finance = [s.key for s in rss._select_feeds(["RBI repo rate inflation"])]
    assert "rbi" in selected_finance

    normalizer = SourceNormalizer(SourceCredibilityService())
    articles = [
        {
            "title": "Cabinet approves national solar grid funding plan",
            "url": "https://reuters.com/world/solar-plan-1",
            "source_name": "Reuters",
            "content": "The cabinet approved the national solar grid funding plan on Tuesday.",
        },
        {
            "title": "Cabinet approves national solar grid funding plan today",
            "url": "https://apnews.com/article/solar-plan-2",
            "source_name": "AP News",
            "content": "Different wording but same wire story about the cabinet solar grid funding.",
        },
        {
            "title": "Internal admin leak",
            "url": "http://127.0.0.1:8080/secret",
            "source_name": "Internal",
            "content": "Should be rejected by SSRF guard in SourceNormalizer.",
        },
    ]
    deduped = normalizer.normalize_and_deduplicate(articles)
    assert len(deduped) == 1
    assert deduped[0]["source_name"] == "Reuters"


def test_evidence_cache_service_stores_retrieves_and_expires(test_database):
    from datetime import datetime, timedelta, timezone
    from backend.db.database import SessionLocal
    from backend.db.models import ArticleEvidenceCache
    from backend.services.evidence_cache_service import EvidenceCacheService

    cache = EvidenceCacheService(ttl_hours=6)
    with SessionLocal() as db:
        stored = cache.store_excerpts(db, [
            {
                "url": "https://www.reuters.com/world/test-cache?utm_source=x",
                "canonical_url": "https://www.reuters.com/world/test-cache",
                "domain": "reuters.com",
                "title": "Cached Reuters Report",
                "author": "Wire Desk",
                "published_at": "2026-12-01T10:00:00Z",
                "content": "A" * 200,
                "extraction_method": "json_ld",
                "extraction_status": "EXTRACTED",
                "evidence_quality": "FULL_TEXT",
                "scraped_online": True,
            }
        ])
        assert stored == 1

        hits = cache.get_valid_excerpts(db, ["https://www.reuters.com/world/test-cache"])
        assert "https://www.reuters.com/world/test-cache" in hits
        assert hits["https://www.reuters.com/world/test-cache"]["extraction_method"] == "cache:json_ld"

        # Force expiration and verify purge
        row = db.query(ArticleEvidenceCache).first()
        row.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()
        assert cache.get_valid_excerpts(db, ["https://www.reuters.com/world/test-cache"]) == {}
        assert cache.purge_expired(db) == 1


def test_vector_service_passage_chunking_preserves_metadata():
    from backend.services.embedding_service import EmbeddingService
    from backend.services.vector_service import VectorSearchService

    emb = EmbeddingService()
    vec = VectorSearchService(emb)
    long_text = " ".join([f"Sentence {i} confirms the solar grid expansion in Tamil Nadu." for i in range(40)])
    chunks = vec._split_into_chunks(long_text, target_words=120, overlap_words=25)
    assert len(chunks) >= 2

    results = vec.search(
        "chunk-meta-test",
        [
            {
                "article_id": "a1",
                "source_name": "The Hindu",
                "domain": "thehindu.com",
                "title": "Solar Grid Expansion",
                "url": "https://thehindu.com/solar",
                "canonical_url": "https://thehindu.com/solar",
                "published_at": "2026-12-01",
                "content": long_text,
                "extraction_method": "json_ld",
                "extraction_status": "EXTRACTED",
                "evidence_quality": "FULL_TEXT",
                "credibility_tier": "ESTABLISHED_NEWS_ORGANIZATION",
                "search_provider": "rss:the_hindu",
            }
        ],
        "solar grid expansion in Tamil Nadu",
        top_k=1,
    )
    assert len(results) == 1
    assert results[0]["extraction_method"] == "json_ld"
    assert results[0]["evidence_quality"] == "FULL_TEXT"
    assert results[0]["canonical_url"] == "https://thehindu.com/solar"


def test_embedding_service_does_not_block_during_warmup():
    from backend.services.embedding_service import EmbeddingService

    emb = EmbeddingService()
    emb._warming = True
    vec = emb.embed_text("Solar grid expansion in Tamil Nadu")
    assert len(vec) == 384
    assert any(v != 0.0 for v in vec)
