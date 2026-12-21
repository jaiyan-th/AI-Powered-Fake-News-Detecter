# 🔍 Verify With Me — AI News Verification System

[![Python](https://img.shields.io/badge/Python-3.12-blue.svg)](https://python.org)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110+-009688.svg)](https://fastapi.tiangolo.com)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-Neon_Serverless-4169E1.svg)](https://neon.tech)
[![Vector RAG](https://img.shields.io/badge/Vector_RAG-FastEmbed-818cf8.svg)](https://github.com/qdrant/fastembed)
[![Groq](https://img.shields.io/badge/Groq-LLM_Inference-f97316.svg)](https://groq.com)
[![License](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**Verify With Me** (`AI News Verification System v2.0.0`) is an **LLM + Vector RAG evidence-based fact-checking application** that verifies news article URLs and viral text claims against real-time reporting from global and regional newsrooms, live web search, and curated RSS feeds—without relying on a traditional supervised fake-news classifier.

---

## 🎯 Core Product Objective

When encountering a suspicious claim on social media or browsing the web, users should not have to manually cross-check multiple news portals one by one.

**Verify With Me** automates this multi-source investigation end-to-end:
1. **Ingests** a public news URL (with SSRF protection, JSON-LD parsing, **Firecrawl** fallback for bot-protected/JS-rendered sites, and URL-slug fallback on HTTP `401`/`403`/`429`) or a pasted text claim (up to 12,000 characters).
2. **Extracts** the core verifiable claim, secondary assertions, named entities, and temporal context using **Groq LLM** (with an automatic multi-model fallback chain, circuit breaker, and heuristic fallback).
3. **Formulates** targeted multi-angle search queries.
4. **Retrieves** real-time reporting concurrently across **NewsAPI**, **Google News (SerpAPI / RSS)**, **Online Web Search (DuckDuckGo HTML, Bing News RSS, Firecrawl)**, and a **Topic-Aware Curated RSS Registry** (26 verified feeds including The Indian Express, The Hindu, BBC News, NDTV, Times of India, Hindustan Times, PIB, RBI, WHO, Alt News, and BOOM Live).
5. **Deduplicates & Enriches** cross-publisher syndicated wire stories, checks the **PostgreSQL Evidence Cache** (6-hour TTL), and concurrently scrapes top candidate URLs for full-text context.
6. **Indexes & Semantically Searches** chunked passages using **FastEmbed (`BAAI/bge-small-en-v1.5`, 384-dim)** and request-scoped cosine similarity with credibility-tier boosts (with keyword-ranking fallback).
7. **Evaluates** source stance (`SUPPORT`, `CONTRADICT`, `NEUTRAL`) grounded in extracted quotes via Groq LLM.
8. **Synthesizes** a transparent verdict (`REAL`, `FALSE`, `MISLEADING`, `UNVERIFIED`) with confidence score, source agreement percentage, evidence snippets, limitations, and per-stage latency telemetry—persisting user history in **Neon PostgreSQL**.

---

## 🏗️ System Architecture

```text
USER INPUT (Claim Text or Article URL via Web UI / REST API)
       │
       ▼
FastAPI Backend (/api/v1/verify)
  ├─► Security Middleware (Request ID, Security Headers, Sliding-Window Rate Limiter)
  └─► 5-min In-Memory TTL Response Cache
       │
       ├─► [If URL] SSRF-Safe Article Extractor (BS4 + JSON-LD + newspaper3k)
       │              └─► Firecrawl Fallback (403/JS sites) / URL-Slug Fallback
       ▼
Stage 2: Groq LLM — Claim & Entity Extraction (Primary + Fallback Models)
       │
       ▼
Stage 3: Groq LLM — Multi-Angle Search Query Generation
       │
       ├──────────────────────┬───────────────────────┬────────────────────────┐
       ▼                      ▼                       ▼                        ▼
  NewsAPI Search     Google News (SerpAPI/RSS)   Online Web Search      Curated RSS Registry
                                               (DDG / Bing / Firecrawl)  (26 Verified Feeds)
       │                      │                       │                        │
       └──────────────────────┴───────────────────────┴────────────────────────┘
                                      │
                                      ▼
Stage 5A: Source Normalization & Wire Deduplication
                                      │
                                      ▼
Stage 5B: PostgreSQL Evidence Cache Lookup + Concurrent Full-Text Scraping Enrichment
                                      │
                                      ▼
Stage 6: Token-Aware Chunking + FastEmbed (384-dim) + Cosine Similarity Retrieval (Top-K)
                                      │
                                      ▼
Stage 7: Groq LLM — Evidence Stance Analysis (SUPPORT / CONTRADICT / NEUTRAL)
                                      │
                                      ▼
Stage 8: Groq LLM — Final Verdict Synthesis (REAL / FALSE / MISLEADING / UNVERIFIED)
                                      │
                                      ▼
Neon PostgreSQL (users, verification_history, article_evidence_cache) + Web UI
```

---

## 🖥️ Frontend Architecture (`frontend/`)

The frontend is a **zero-build, same-origin multi-page web application** built with semantic HTML5, modular CSS (`styles.css`, `pages.css`), and vanilla ES6+ JavaScript (`app.js`, `auth.js`, `history.js`), served directly by FastAPI:

| Route | File | Purpose & Key Capabilities |
| :--- | :--- | :--- |
| `/` | `frontend/index.html` | Landing page with session-aware navigation (`auth.js`), 4-step pipeline overview, capability highlights, and guest/account CTAs. |
| `/app` | `frontend/app.html` | **Verification Workspace** (`app.js`): collapsible & draggable-resizable sidebar (`Verify & Samples`, `History`, `How to Use`, `How It Works`), Claim Text vs. Article URL toggle, live signal-strength meter, `Ctrl + Enter` shortcut, 4-stage live progress tracker, rich report view (verdict badge, confidence, entities, evidence counts, telemetry, limitations, source cards), built-in sample claims, Copy/Print/Share modal, and in-workspace Account dialog. |
| `/history` | `frontend/history.html` | **Saved History Manager** (`history.js`): day-grouped timeline (`Today`, `Yesterday`, date), live keyword search, verdict filter rail (`All`, `Supported`, `Misleading`, `False`, `Unverified`), pagination, one-click report replay in `/app`, single-item deletion, and bulk clear. |
| `/signin` | `frontend/signin.html` | Sign-in page with password visibility toggle and ARIA live-region validation. |
| `/signup` | `frontend/signup.html` | Registration page with password visibility toggle and ARIA live-region validation. |

---

## ⚙️ Backend Architecture (`backend/`)

### Directory Structure

```text
backend/
├── main.py                         # FastAPI app, lifespan (DB init + FastEmbed warmup), middleware, page routes
├── api/
│   ├── deps.py                     # Dependency injection singletons & JWT user resolution
│   └── routes/
│       ├── verification.py         # POST /api/v1/verify (+ auto-save history for authenticated users)
│       ├── auth.py                 # Register, Login, Profile GET/PUT (/api/v1/auth/*)
│       ├── history.py              # Paginated history list, detail replay, delete, clear (/api/v1/history/*)
│       └── health.py               # GET/HEAD /api/v1/health (?live=true upstream diagnostics)
├── core/
│   ├── config.py                   # Pydantic Settings & production validation rules
│   ├── exceptions.py               # Custom domain exceptions & structured JSON error handlers
│   ├── pipeline.py                 # 9-stage async VerificationPipeline orchestrator & 5-min TTLCache
│   ├── rate_limit.py               # Thread-safe SlidingWindowRateLimiter (verify: 20/min, auth: 30/min)
│   └── resilience.py               # Thread-safe CircuitBreaker & bounded TTLCache
├── db/
│   ├── database.py                 # SQLAlchemy 2.0 + psycopg3 engine (Neon SSL & cold-start retry)
│   └── models.py                   # ORM models: User, VerificationHistory, ArticleEvidenceCache
├── schemas/                        # Pydantic request/response contracts (auth, health, history, verification)
├── services/
│   ├── article_extractor.py        # SSRF-safe URL fetcher (private IP block, 4-hop redirect limit, 5 MB cap)
│   ├── auth_service.py             # bcrypt hashing & HS256 JWT creation/verification
│   ├── claim_extractor.py          # Groq LLM claim, sub-claim, entity & timeframe extraction
│   ├── embedding_service.py        # FastEmbed (BAAI/bge-small-en-v1.5) wrapper & async warmup
│   ├── evidence_analyzer.py        # Groq LLM stance evaluation (SUPPORT / CONTRADICT / NEUTRAL)
│   ├── evidence_cache_service.py   # PostgreSQL 6-hour TTL article excerpt cache
│   ├── firecrawl_service.py        # Firecrawl scraping & web search integration
│   ├── groq_service.py             # Groq client with JSON mode, fallback model chain & circuit breaker
│   ├── history_service.py          # User history persistence, stats aggregation & replay formatting
│   ├── newsapi_service.py          # Async NewsAPI client
│   ├── query_generator.py          # Groq LLM search query formulation
│   ├── rss_feed_service.py         # Topic-aware 26-feed curated RSS registry & parser
│   ├── serpapi_service.py          # SerpAPI Google News search + Google News RSS fallback
│   ├── source_credibility.py       # Domain tiering (Institutional, Wire, Established, General)
│   ├── source_normalizer.py        # URL canonicalization & cross-publisher wire deduplication
│   ├── vector_service.py           # Token-aware chunking & cosine similarity retrieval
│   ├── verdict_generator.py        # Groq LLM verdict synthesis & confidence scoring
│   └── web_scraper_service.py      # Concurrent DDG/Bing/Firecrawl/RSS search & full-text enrichment
└── tests/                          # Pytest suite covering routes, auth, history, resilience, and verdict logic
```

---

## 🏷️ Verdict Definitions

| Backend Enum | Workspace Label | Meaning |
| :--- | :--- | :--- |
| `REAL` | **Supported** | Multiple authoritative retrieved sources independently confirm and support the central claim. |
| `FALSE` | **False / Contradicted** | Authoritative retrieved evidence directly contradicts or refutes the central claim. |
| `MISLEADING` | **Misleading / Mixed** | The claim contains partial truth but omits key context, exaggerates numbers, or presents outdated events as current. |
| `UNVERIFIED` | **Unverified** | Retrieved evidence is insufficient, inconclusive, or entirely neutral. |

---

## 🚀 Quick Start

### 1. Prerequisites
- **Python 3.12+**
- **[Neon PostgreSQL](https://neon.tech)** (or any PostgreSQL 14+ database — SQLite is not supported)
- **[Groq API Key](https://console.groq.com)** (for LLM claim extraction, query generation, stance analysis, and verdict synthesis)
- **[NewsAPI Key](https://newsapi.org)** (for real-time news search)
- *(Optional)* **[Firecrawl API Key](https://firecrawl.dev)** (for JS-rendered / bot-protected site scraping and web search)
- *(Optional)* **[SerpAPI Key](https://serpapi.com)** (for Google News search; falls back to Google News RSS when omitted)

### 2. Installation
```bash
git clone https://github.com/jaiyan-th/AI-Powered-Fake-News-Detecter.git
cd AI-Powered-Fake-News-Detecter

python -m pip install -r requirements.txt
```

### 3. Environment Configuration
Copy `.env.example` to `.env` and configure your keys:
```env
DATABASE_URL=postgresql://neondb_owner:password@ep-example-pooler.us-east-2.aws.neon.tech/neondb?sslmode=require
GROQ_API_KEY=your-groq-api-key
NEWS_API_KEY=your-news-api-key
FIRECRAWL_API_KEY=your-firecrawl-api-key-optional
SERPAPI_KEY=your-serpapi-key-optional
```

### 4. Start the Application
```bash
uvicorn backend.main:app --reload --port 8000
```
On Windows, you can also run `START_HERE.bat`. If port `8000` is in use, pass a different `--port`.

Open your browser at:
- **Landing Page:** [http://localhost:8000](http://localhost:8000)
- **Verification Workspace:** [http://localhost:8000/app](http://localhost:8000/app)
- **Swagger / OpenAPI Docs:** [http://localhost:8000/docs](http://localhost:8000/docs)
- **System Health Diagnostics:** [http://localhost:8000/api/v1/health](http://localhost:8000/api/v1/health) (append `?live=true` to test live Groq, NewsAPI, and Firecrawl connectivity)

---

## 🛡️ Production Deployment

Verify With Me serves both the UI and API from a single FastAPI process, backed by **PostgreSQL** (`psycopg3` with automatic `sslmode=require` for `*.neon.tech` and cold-start retry backoff) and per-provider circuit breakers.

- Set `PRODUCTION=true`, `DEBUG=false`, and `TRUST_PROXY_HEADERS=true` (when behind Render or a reverse proxy).
- Set `DATABASE_URL` to your PostgreSQL / Neon connection string.
- Set a stable `JWT_SECRET_KEY` (minimum 32 bytes; required when `PRODUCTION=true`):
  ```bash
  python -c "import secrets; print(secrets.token_urlsafe(48))"
  ```
- Configure `GROQ_API_KEY`, `NEWS_API_KEY` (also accepts `NEWSAPI_KEY` or `News-API`), and optionally `FIRECRAWL_API_KEY` and `SERPAPI_KEY`.
- Set `CORS_ORIGINS` as a JSON array (e.g., `["https://your-frontend.example.com"]`) only if hosting a separate frontend origin (`*` is rejected in production).
- Health check endpoint: `GET /api/v1/health` (returns HTTP `503` if PostgreSQL is unreachable).

### Docker Compose
Set `DATABASE_URL`, `JWT_SECRET_KEY`, and provider keys in `.env`, then run:
```bash
docker compose up --build -d
```
The container runs as a non-root user (`10001:10001`) and binds to `127.0.0.1:8000` for reverse-proxy deployments.

### Render
`render.yaml` is preconfigured with the build command, Uvicorn start command (`--workers 1 --limit-concurrency 32`), `TRUST_PROXY_HEADERS=true`, and `/api/v1/health` check. Set `DATABASE_URL`, `GROQ_API_KEY`, `NEWS_API_KEY`, and `FIRECRAWL_API_KEY` in the Render Environment tab.

Production starts without eagerly downloading or loading FastEmbed; the model initializes on demand. Set `EMBEDDING_WARMUP_ON_STARTUP=true` only when the host has enough memory and you want to preload the model. The first verification may take longer with on-demand loading.

---

## 📡 API Reference

### Verification
- **`POST /api/v1/verify`** — Verify a news URL (`url`) or text claim (`text`) (mutually exclusive). Optionally pass `Authorization: Bearer <token>` to auto-save the report to user history.

<details>
<summary>Example Request & Response (<code>POST /api/v1/verify</code>)</summary>

**Request Body:**
```json
{
  "url": "https://reuters.com/world/india/example-article",
  "text": null
}
```

**Response (`200 OK`):**
```json
{
  "verdict": "REAL",
  "confidence": 88,
  "confidence_label": "Verification Confidence",
  "claim": {
    "primary_claim": "India launched new solar energy initiative.",
    "secondary_claims": [],
    "entities": ["India", "Solar Mission"],
    "timeframe": "Recent",
    "extraction_status": "EXTRACTED",
    "evidence_quality": "FULL_TEXT"
  },
  "summary": "Multiple reputable sources confirm the government announcement.",
  "explanation": "Reuters and The Hindu both report that the cabinet approved the solar outlay today.",
  "evidence_summary": {
    "supporting": 2,
    "contradicting": 0,
    "neutral": 1,
    "total_sources_evaluated": 3
  },
  "sources": [
    {
      "source_name": "Reuters",
      "domain": "reuters.com",
      "title": "Cabinet Clears Solar Plan",
      "url": "https://reuters.com/...",
      "stance": "SUPPORT",
      "relevance_score": 0.94,
      "evidence_snippet": "The government approved the funding.",
      "credibility_tier": "WIRE_AND_PRIMARY_AGENCY"
    }
  ],
  "source_agreement_percentage": 100.0,
  "limitations": [
    "Analysis based on English-language articles available at query time."
  ],
  "pipeline_stages": [
    { "stage": "article_extraction", "status": "COMPLETED", "duration_ms": 350 },
    { "stage": "claim_extraction", "status": "COMPLETED", "duration_ms": 480 },
    { "stage": "query_generation", "status": "COMPLETED", "duration_ms": 210 },
    { "stage": "multi_source_search", "status": "COMPLETED", "duration_ms": 1100 },
    { "stage": "normalization_and_deduplication", "status": "COMPLETED", "duration_ms": 15 },
    { "stage": "online_content_scraping", "status": "COMPLETED", "duration_ms": 820 },
    { "stage": "semantic_vector_retrieval", "status": "COMPLETED", "duration_ms": 120 },
    { "stage": "evidence_stance_analysis", "status": "COMPLETED", "duration_ms": 410 },
    { "stage": "verdict_synthesis", "status": "COMPLETED", "duration_ms": 650 }
  ],
  "processing_time_ms": 4155
}
```
</details>

### Authentication & Profile
- `POST /api/v1/auth/register` — Create an account and receive a 7-day JWT Bearer token.
- `POST /api/v1/auth/login` — Authenticate with email & password and receive a JWT Bearer token.
- `GET /api/v1/auth/me` — Retrieve authenticated user profile and verdict statistics.
- `PUT /api/v1/auth/me` — Update full name or change password.

### Verification History *(Requires Bearer Token)*
- `GET /api/v1/history` — Paginated history (`?page=1&page_size=10&verdict=REAL`).
- `GET /api/v1/history/{history_id}` — Retrieve full saved verification report for replay.
- `DELETE /api/v1/history/{history_id}` — Delete a single history record.
- `DELETE /api/v1/history` — Clear all verification history for the current user.

### Health & Diagnostics
- `GET / HEAD /api/v1/health` — Returns service and database status (`?live=true` tests live Groq, NewsAPI, and Firecrawl connectivity).

---

## 🧪 Running Tests
```bash
python -m pip install -r requirements-dev.txt
python -m pytest backend/tests/ -v
```

---

## 📄 License
MIT License. See [LICENSE](LICENSE) for details.
