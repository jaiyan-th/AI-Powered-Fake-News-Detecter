"""
Health Check and Diagnostics Route Handler: GET /api/v1/health
"""

import asyncio
from datetime import datetime, timezone
import logging
from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from backend.schemas.health import HealthResponse
from backend.core.config import settings
from backend.db.models import User, VerificationHistory
from backend.services.groq_service import GroqService
from backend.services.newsapi_service import NewsAPIService
from backend.services.serpapi_service import SerpAPIService
from backend.services.firecrawl_service import FirecrawlService
from backend.services.rss_feed_service import RssFeedService
from backend.services.web_scraper_service import WebScraperService
from backend.services.vector_service import VectorSearchService
from backend.api.deps import (
    get_db,
    get_groq_service,
    get_newsapi_service,
    get_serpapi_service,
    get_firecrawl_service,
    get_rss_feed_service,
    get_web_scraper_service,
    get_vector_service,
)

router = APIRouter(prefix="/api/v1", tags=["Health"])
logger = logging.getLogger(__name__)


@router.api_route(
    "/health",
    methods=["GET", "HEAD"],
    response_model=HealthResponse,
    summary="System Health and Diagnostics",
    description=(
        "Returns status of the FastAPI backend application and its core services "
        "(Groq, NewsAPI, SerpAPI, Online Web Scraper, Vector Search Engine). "
        "Pass ?live=true to verify live API connectivity against Groq and NewsAPI."
    ),
)
def check_system_health(
    response: Response,
    live: bool = Query(default=False, description="Verify live external API connectivity (Groq & NewsAPI)"),
    db: Session = Depends(get_db),
    groq_service: GroqService = Depends(get_groq_service),
    newsapi_service: NewsAPIService = Depends(get_newsapi_service),
    serpapi_service: SerpAPIService = Depends(get_serpapi_service),
    firecrawl_service: FirecrawlService = Depends(get_firecrawl_service),
    rss_feed_service: RssFeedService = Depends(get_rss_feed_service),
    web_scraper_service: WebScraperService = Depends(get_web_scraper_service),
    vector_service: VectorSearchService = Depends(get_vector_service),
) -> HealthResponse:
    groq_ok = groq_service.is_available()
    newsapi_ok = newsapi_service.is_configured()
    serpapi_ok = serpapi_service.is_configured()
    firecrawl_ok = firecrawl_service.is_configured()
    rss_ok = rss_feed_service.is_configured()
    web_scraper_ok = web_scraper_service.is_configured()
    vector_ok = vector_service.is_available()

    try:
        db.execute(select(User.id).limit(1)).first()
        db.execute(select(VerificationHistory.id).limit(1)).first()
        database_ok = True
    except SQLAlchemyError:
        logger.exception("Database health check failed")
        database_ok = False
        response.status_code = 503

    groq_live = None
    newsapi_live = None
    firecrawl_live = None
    if live:
        groq_live = groq_service.check_live_connectivity()
        newsapi_live = asyncio.run(newsapi_service.check_live_connectivity())
        if firecrawl_ok:
            firecrawl_live = asyncio.run(firecrawl_service.check_live_connectivity())
        if not groq_live.get("ok"):
            groq_ok = False
        if newsapi_ok and not newsapi_live.get("ok"):
            newsapi_ok = False

    overall_status = "healthy" if groq_ok and vector_ok else "degraded"
    if not database_ok:
        overall_status = "unavailable"

    groq_dep = {
        "status": "operational" if groq_ok else "unconfigured_or_unavailable",
        "role": "Claim extraction, query generation, stance analysis, verdict synthesis",
        "model": settings.GROQ_MODEL,
    }
    if groq_live is not None:
        groq_dep["live_check"] = groq_live

    news_dep = {
        "status": "operational" if newsapi_ok else "unconfigured",
        "role": "Real-time news retrieval",
    }
    if newsapi_live is not None:
        news_dep["live_check"] = newsapi_live

    dependencies = {
        "database": {"status": "operational" if database_ok else "unavailable"},
        "groq_llm": groq_dep,
        "news_api": news_dep,
        "serp_api": {
            "status": "operational" if serpapi_ok else "unconfigured",
            "role": "Google News broad search",
        },
        "web_scraper": {
            "status": "operational" if web_scraper_ok else "disabled",
            "role": "Online web search & full-article content scraping",
        },
        "firecrawl": {
            "status": "operational" if firecrawl_ok else "unconfigured",
            "role": "Protected/JS-rendered article scraping & web search",
            **({"live_check": firecrawl_live} if firecrawl_live is not None else {}),
        },
        "rss_feeds": {
            "status": "operational" if rss_ok else "disabled",
            "role": "Topic-aware curated RSS feeds (newsrooms, agencies, fact-checkers)",
        },
        "vector_search_engine": {
            "status": "operational" if vector_ok else "unavailable",
            "role": "In-memory semantic vector index & similarity retrieval",
        },
        "embedding_engine": {
            "status": "initialized_on_demand",
            "model": settings.EMBEDDING_MODEL,
            "dimension": settings.EMBEDDING_DIM,
        },
    }

    return HealthResponse(
        status=overall_status,
        application="running",
        dependencies=dependencies,
        timestamp=datetime.now(timezone.utc).isoformat(),
    )
