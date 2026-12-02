# 🔍 AI News Verification System

[![Python](https://img.shields.io/badge/Python-3.12-blue.svg)](https://python.org)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110+-009688.svg)](https://fastapi.tiangolo.com)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-Neon_Serverless-4169E1.svg)](https://neon.tech)
[![Vector RAG](https://img.shields.io/badge/Vector_RAG-FastEmbed-818cf8.svg)](https://github.com/qdrant/fastembed)
[![Groq](https://img.shields.io/badge/Groq-LLM_Inference-f97316.svg)](https://groq.com)
[![License](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

An **LLM + RAG-based evidence verification system** that verifies news URLs and viral text claims against real-time reporting from global and regional news sources, live web scraping, and curated RSS feeds—without relying on a traditional supervised fake-news classifier.

---

## 🎯 Core Product Objective

When encountering a suspicious claim on social media or browsing the web, users should not have to manually visit multiple news portals one by one.

**VerifyNews** automates this multi-source investigation:
1. **Ingests** a news article URL (with SSRF protection, JSON-LD parsing, **Firecrawl** fallback for bot-protected/JS-rendered sites, and URL-slug fallback) or pasted text claim.
2. **Extracts** the core verifiable claim(s) and named entities using **Groq LLM** (with automatic model fallback chain and heuristic fallback).
3. **Formulates** targeted search queries across multiple angles.
4. **Retrieves** real-time reporting concurrently from **NewsAPI**, **Google News (RSS / SerpAPI)**, **Online Web Search (Firecrawl, DuckDuckGo, Bing News RSS)**, and **Curated Indian Express RSS Feeds**.
5. **Deduplicates** cross-publisher syndicated wire stories and **enriches** top candidate URLs with full scraped article text.
6. **Indexes & Semantically Searches** evidence using **FastEmbed (`BAAI/bge-small-en-v1.5`)** and in-memory cosine similarity search (with keyword-ranking fallback).
7. **Evaluates** stance (`SUPPORT`, `CONTRADICT`, `NEUTRAL`) grounded in source quotes using Groq LLM.
8. **Synthesizes** a transparent verdict (`REAL`, `FALSE`, `MISLEADING`, `UNVERIFIED`) with evidence snippets, limitations, and confidence breakdown, persisting user history in **Neon PostgreSQL**.

---

## 🏗️ Architecture

```
USER INPUT (URL or Text)
       │
       ▼
 FastAPI Backend (/api/v1/verify)  ──► 5-min TTL Response Cache & Rate Limiter
       │
       ├─► [If URL] SSRF-Safe Article Extractor (newspaper3k + bs4 + JSON-LD)
       │              └─► Firecrawl Fallback (for 403/JS sites) / URL-Slug Fallback
       ▼
 Groq LLM — Claim Extraction (Primary claim, Sub-claims, Entities)
       │
       ▼
 Groq LLM — Search Query Generation (3-5 targeted queries)
       │
       ├──────────────────────┬───────────────────────┬────────────────────────┐
       ▼                      ▼                       ▼                        ▼
  NewsAPI Search     Google News (RSS/SerpAPI)   Online Web Scraper    Indian Express RSS
                                                (Firecrawl/DDG/Bing)
       │                      │                       │                        │
       └──────────────────────┴───────────────────────┴────────────────────────┘
                                              ▼
                       Source Normalization & Wire Deduplication
                                              ▼
                       Online Content Scraping Enrichment (Top Candidates)
                                              ▼
                       FastEmbed (384-dim Vectors) & Semantic Retrieval (Top-K)
                                              ▼
                       Groq LLM — Stance & Nuance Analysis (SUPPORT / CONTRADICT / NEUTRAL)
                                              ▼
                       Groq LLM — Final Verdict & Transparent Synthesis
                                              │
                                              ▼
                       REAL / FALSE / MISLEADING / UNVERIFIED
                                              │
                                              ▼
                       Neon PostgreSQL (Users & History) + Web UI
```

---

## 🏷️ Verdict Definitions

- **`REAL`**: Multiple authoritative retrieved sources independently confirm and support the central claim.
- **`FALSE`**: Authoritative retrieved evidence directly contradicts or refutes the central claim.
- **`MISLEADING`**: The claim contains partial truth but has missing context, exaggerates numbers, or presents outdated events as current.
- **`UNVERIFIED`**: Retrieved evidence is insufficient, inconclusive, or completely neutral.

---

## 🚀 Quick Start

### 1. Prerequisites
- Python 3.12+
- [Neon PostgreSQL](https://neon.tech) (or any PostgreSQL 14+ database)
- [Groq API Key](https://console.groq.com)
- [NewsAPI Key](https://newsapi.org)
- (Optional) [Firecrawl API Key](https://firecrawl.dev) for protected/JS-rendered site scraping and web search
- (Optional) [SerpAPI Key](https://serpapi.com)

### 2. Installation
```bash
git clone https://github.com/jaiyan-th/AI-Powered-Fake-News-Detecter.git
cd AI-Powered-Fake-News-Detecter

# Install dependencies
python -m pip install -r requirements.txt
```

### 3. Environment Configuration
Copy `.env.example` to `.env` and fill in your values:
```env
DATABASE_URL=postgresql://neondb_owner:password@ep-example-pooler.us-east-2.aws.neon.tech/neondb?sslmode=require
GROQ_API_KEY=your-groq-api-key
NEWS_API_KEY=your-news-api-key
FIRECRAWL_API_KEY=your-firecrawl-api-key-optional
SERPAPI_KEY=your-serpapi-key-optional
```

### 4. Start the Application
```bash
# Start FastAPI backend & UI
uvicorn backend.main:app --reload --port 8000
```

The Windows launcher is `START_HERE.bat`. On port conflicts, start Uvicorn with an available `--port`.

Open your browser at:
- **Interactive UI:** [http://localhost:8000](http://localhost:8000)
- **Swagger / OpenAPI Documentation:** [http://localhost:8000/docs](http://localhost:8000/docs)
- **System Health Diagnostics:** [http://localhost:8000/api/v1/health](http://localhost:8000/api/v1/health) (pass `?live=true` to test live Groq, NewsAPI, and Firecrawl connectivity)

---

## 🛡️ Production Deployment

VerifyNews serves the UI and API from the same FastAPI process, backed by **Neon PostgreSQL** (`psycopg3` with automatic SSL for `*.neon.tech` and cold-start retry backoff) and per-provider circuit breakers.

- Set `PRODUCTION=true`, `DEBUG=false`, and `TRUST_PROXY_HEADERS=true` (when behind Render/reverse proxy).
- Set `DATABASE_URL` to your PostgreSQL / Neon connection string. SQLite is not supported.
- Configure a stable `JWT_SECRET_KEY` generated with `python -c "import secrets; print(secrets.token_urlsafe(48))"`. Rotating that key signs users out.
- Set `GROQ_API_KEY`, `NEWS_API_KEY` (also accepts `NEWSAPI_KEY` / `News-API`), and optionally `FIRECRAWL_API_KEY` and `SERPAPI_KEY`.
- Use `GET /api/v1/health` as the health check (`503` if PostgreSQL is unreachable) and `GET /api/v1/health?live=true` for live upstream verification.
- The default frontend is same-origin. Set `CORS_ORIGINS` to a JSON list of permitted origins if you host a separate frontend.

### Docker Compose
Set `DATABASE_URL`, `JWT_SECRET_KEY`, and provider keys in `.env`, then run:
```bash
docker compose up --build -d
```
Compose binds to `127.0.0.1:8000` for use behind a reverse proxy.

### Render
Use `render.yaml` for the build command, Uvicorn start command, proxy header configuration, and `/api/v1/health` check. Set `DATABASE_URL`, `GROQ_API_KEY`, `NEWS_API_KEY`, and `FIRECRAWL_API_KEY` in the Render Environment tab.

---

## 📡 API Reference

### `POST /api/v1/verify`
Verify a news URL or text claim.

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
    "timeframe": "Recent"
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

---

## 🧪 Running Tests
```bash
python -m pip install -r requirements-dev.txt
python -m pytest backend/tests/ -v
```

---

## 📄 License
MIT License. Created for AI-powered news verification and claim investigation.
