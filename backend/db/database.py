"""
Neon PostgreSQL Database Engine & Session Management using SQLAlchemy
"""

import logging
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import declarative_base, sessionmaker
from backend.core.config import settings

logger = logging.getLogger("news_verification.database")


def normalize_database_url(raw_url: str) -> str:
    """Normalize PostgreSQL connection URLs (including Neon) for SQLAlchemy + psycopg3."""
    url = (raw_url or "").strip()
    if not url:
        raise ValueError("DATABASE_URL is required and must point to a PostgreSQL database.")
    lowered = url.lower()
    if lowered.startswith("sqlite"):
        raise ValueError("SQLite is not supported. Configure a PostgreSQL DATABASE_URL.")
    if lowered.startswith("postgres://"):
        url = "postgresql+psycopg://" + url[len("postgres://"):]
    elif lowered.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    elif not lowered.startswith("postgresql+"):
        raise ValueError("Unsupported database scheme. Configure a PostgreSQL DATABASE_URL.")

    # Ensure SSL is enabled for Neon serverless PostgreSQL hosts if not explicitly set
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if host.endswith(".neon.tech"):
        query_params = dict(parse_qsl(parsed.query, keep_blank_values=True))
        if "sslmode" not in query_params:
            query_params["sslmode"] = "require"
            url = urlunsplit(parsed._replace(query=urlencode(query_params)))
    return url


def build_engine(raw_url: str):
    """Create a production-ready SQLAlchemy PostgreSQL engine tuned for Neon serverless."""
    normalized_url = normalize_database_url(raw_url)
    return create_engine(
        normalized_url,
        pool_pre_ping=True,
        pool_size=3,
        max_overflow=5,
        pool_recycle=300,
        connect_args={"connect_timeout": 10},
        echo=settings.DEBUG,
        hide_parameters=True,
    )


engine = build_engine(settings.DATABASE_URL) if settings.DATABASE_URL else None

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def get_db_session():
    """Dependency generator for FastAPI routes with automatic rollback on error."""
    if SessionLocal.kw.get("bind") is None and engine is None:
        raise RuntimeError(
            "DATABASE_URL is not configured. Set a PostgreSQL connection string in .env or environment variables."
        )
    db = SessionLocal()
    try:
        yield db
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def init_db(max_attempts: int = 4):
    """Create all database tables on startup with retry for Neon serverless cold-starts."""
    if SessionLocal.kw.get("bind") is None and engine is None:
        raise RuntimeError(
            "DATABASE_URL is not configured. Set a PostgreSQL connection string in .env or environment variables."
        )
    import backend.db.models  # Ensure models are imported
    target_engine = SessionLocal.kw.get("bind") or engine
    for attempt in range(max_attempts):
        try:
            Base.metadata.create_all(bind=target_engine)
            return
        except OperationalError as exc:
            if attempt == max_attempts - 1:
                raise
            delay = 2 ** attempt
            logger.warning(f"Database init attempt {attempt + 1}/{max_attempts} failed ({exc}); retrying in {delay}s...")
            time.sleep(delay)
