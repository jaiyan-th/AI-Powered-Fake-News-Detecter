"""
AI News Verification System - FastAPI Main Application
"""

import os
import re
import uuid
import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from backend.core.config import settings
from backend.core.exceptions import (
    NewsVerificationException,
    news_verification_exception_handler,
    unhandled_exception_handler,
)
from backend.core.rate_limit import SlidingWindowRateLimiter, client_ip_from_request
from backend.db import database
from backend.api.routes.verification import router as verification_router
from backend.api.routes.health import router as health_router
from backend.api.routes.auth import router as auth_router
from backend.api.routes.history import router as history_router

# Configure logging
logging.basicConfig(
    level=logging.INFO if not settings.DEBUG else logging.DEBUG,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)
logger = logging.getLogger("news_verification.main")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info(f"Starting {settings.APP_NAME} v{settings.APP_VERSION}")
    # Initialize database tables
    database.init_db()
    logger.info("Database tables initialized successfully.")

    logger.info(f"Groq API Key configured: {bool(settings.GROQ_API_KEY)}")
    logger.info(f"NewsAPI Key configured: {bool(settings.NEWS_API_KEY)}")
    logger.info(f"SerpAPI Key configured: {bool(settings.SERPAPI_KEY)}")
    logger.info(f"Firecrawl Key configured: {bool(settings.FIRECRAWL_API_KEY)}")
    logger.info(f"Semantic Vector Search: FastEmbed ({settings.EMBEDDING_MODEL})")
    # Model downloads and ONNX initialization can compete with the web server
    # for RAM on small production instances. Keep startup lightweight by default.
    warmup = settings.EMBEDDING_WARMUP_ON_STARTUP
    if warmup is None:
        warmup = not settings.PRODUCTION
    if warmup:
        from backend.api.deps import get_embedding_service
        get_embedding_service().warm_up_async()
    else:
        logger.info("FastEmbed startup warm-up disabled; model will load on demand.")
    try:
        yield
    finally:
        if database.engine is not None:
            database.engine.dispose()
        logger.info(f"Shutting down {settings.APP_NAME}")


# Initialize FastAPI Application
app = FastAPI(
    title=settings.APP_NAME,
    version=settings.APP_VERSION,
    lifespan=lifespan,
    description=(
        "Production-grade evidence-based News Verification API.\n\n"
        "Features JWT Authentication, User Verification History, real-time news retrieval (NewsAPI & SerpAPI), "
        "FastEmbed semantic vector embeddings, in-memory cosine similarity search, and Groq LLMs for grounded claim verification."
    ),
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json"
)

# The bundled frontend is served from the same origin.
if settings.CORS_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )

# Register Custom Exception Handlers
app.add_exception_handler(NewsVerificationException, news_verification_exception_handler)
app.add_exception_handler(Exception, unhandled_exception_handler)

rate_limiter = SlidingWindowRateLimiter()
_REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


@app.middleware("http")
async def production_security_middleware(request: Request, call_next):
    incoming_id = request.headers.get("x-request-id", "").strip()
    request_id = incoming_id if _REQUEST_ID_PATTERN.match(incoming_id) else str(uuid.uuid4())
    request.state.request_id = request_id

    if settings.RATE_LIMIT_ENABLED and request.method == "POST":
        path = request.url.path
        client_ip = client_ip_from_request(request, trust_proxy=settings.TRUST_PROXY_HEADERS)
        limit = 0
        bucket_prefix = ""
        if path == "/api/v1/verify":
            limit = settings.RATE_LIMIT_VERIFY_PER_MINUTE
            bucket_prefix = "verify"
        elif path in ("/api/v1/auth/login", "/api/v1/auth/register"):
            limit = settings.RATE_LIMIT_AUTH_PER_MINUTE
            bucket_prefix = "auth"

        if limit > 0:
            allowed, retry_after = rate_limiter.allow(f"{bucket_prefix}:{client_ip}", limit=limit, window_seconds=60)
            if not allowed:
                return JSONResponse(
                    status_code=429,
                    content={
                        "error": "RateLimitExceeded",
                        "message": "Too many requests. Please wait a moment before trying again.",
                    },
                    headers={
                        "Retry-After": str(retry_after),
                        "X-Request-ID": request_id,
                    },
                )

    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if settings.PRODUCTION:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


# Include Routers
app.include_router(verification_router)
app.include_router(auth_router)
app.include_router(history_router)
app.include_router(health_router)

# Mount Frontend static files if available
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONTEND_DIR = os.path.join(BASE_DIR, "frontend")

if os.path.isdir(FRONTEND_DIR):
    app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")

    def _serve_frontend_page(filename: str):
        page_path = os.path.join(FRONTEND_DIR, filename)
        if os.path.exists(page_path):
            return FileResponse(page_path, headers={"Cache-Control": "no-cache"})
        return {"message": f"{settings.APP_NAME} API is running. Visit /docs for Swagger UI."}

    @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
    async def serve_index():
        return _serve_frontend_page("index.html")

    @app.api_route("/app", methods=["GET", "HEAD"], include_in_schema=False)
    async def serve_app():
        return _serve_frontend_page("app.html")

    @app.api_route("/history", methods=["GET", "HEAD"], include_in_schema=False)
    async def serve_history():
        return _serve_frontend_page("history.html")

    @app.api_route("/signin", methods=["GET", "HEAD"], include_in_schema=False)
    async def serve_signin():
        return _serve_frontend_page("signin.html")

    @app.api_route("/signup", methods=["GET", "HEAD"], include_in_schema=False)
    async def serve_signup():
        return _serve_frontend_page("signup.html")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.main:app", host=settings.HOST, port=settings.PORT, reload=settings.DEBUG)
