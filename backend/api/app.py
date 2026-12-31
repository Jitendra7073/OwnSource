"""Multi-user FastAPI gateway secured by Supabase Auth JWTs, embeddable widgets, and rate limiting."""

from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

from api.routes import auth, chats, documents, health, jobs, query, widget_public, widgets
from core.config import clear_settings_cache, get_settings
from core.rate_limiter import TokenBucketRateLimitMiddleware, close_shared_limiter
from core.session_store import revocation_store
from db.pool import pool
from services.fetch_cache import fetch_cache

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    clear_settings_cache()
    settings = get_settings()
    if settings.rate_limit_backend == "redis" and settings.redis_url:
        revocation_store.configure_redis(settings.redis_url)
    if settings.fetch_cache_enabled and settings.fetch_cache_backend in {"auto", "redis"} and settings.redis_cache_url:
        if settings.fetch_cache_backend == "redis" or settings.rate_limit_backend == "redis":
            fetch_cache.configure_redis(settings.redis_cache_url)
    if not settings.supabase_url or not settings.supabase_anon_key:
        logger.warning("SUPABASE_URL / SUPABASE_ANON_KEY not set — auth endpoints will return 503 until configured.")
    yield
    fetch_cache.close()
    close_shared_limiter()
    revocation_store.close()
    health.close_redis_client()
    if pool.cache_info().currsize:
        pool().close()
        pool.cache_clear()


def _allowed_cors_origins() -> list[str]:
    from urllib.parse import urlsplit

    settings = get_settings()
    origins = [settings.frontend_base_url, settings.public_widget_base_url]
    # Add loopback pairs in local dev only (exact hostname match, never substring).
    fe_host = (urlsplit(settings.frontend_base_url).hostname or "").lower()
    wgt_host = (urlsplit(settings.public_widget_base_url).hostname or "").lower()
    if fe_host in {"localhost", "127.0.0.1"}:
        origins.extend(["http://localhost:3000", "http://127.0.0.1:3000"])
    if wgt_host in {"localhost", "127.0.0.1"}:
        origins.extend(["http://localhost:8000", "http://127.0.0.1:8000"])
    deduped: list[str] = []
    for o in origins:
        cleaned = (o or "").strip().rstrip("/")
        if cleaned and cleaned not in deduped:
            deduped.append(cleaned)
    return deduped


def _configure_logging() -> None:
    """Ensure metadata-only retrieval telemetry INFO logs appear under uvicorn."""
    audit = logging.getLogger("rag.security.audit")
    if not audit.handlers:
        audit.addHandler(logging.StreamHandler())
    audit.setLevel(logging.INFO)
    audit.propagate = False
    target = logging.getLogger("services.rag_service")
    target.setLevel(logging.INFO)
    if not logging.getLogger().handlers and not target.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s:%(name)s: %(message)s"))
        target.addHandler(handler)
        target.propagate = False


def create_app() -> FastAPI:
    _configure_logging()
    application = FastAPI(title="Queriport API", version="2.0.0", lifespan=lifespan)
    # Register GZip inside rate limiter & CORS so large text/font responses compress cleanly.
    application.add_middleware(GZipMiddleware, minimum_size=500)
    # Register rate limiter FIRST so CORSMiddleware wraps OUTSIDE it (429s keep CORS headers).
    application.add_middleware(TokenBucketRateLimitMiddleware)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=_allowed_cors_origins(),
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Widget-Session", "X-CSRF-Token", "Idempotency-Key", "Accept"],
        expose_headers=["X-RateLimit-Limit", "X-RateLimit-Remaining", "X-RateLimit-Reset", "Retry-After", "ETag", "X-Cache"],
        max_age=600,
    )
    application.include_router(health.router)
    application.include_router(auth.router)
    application.include_router(documents.router)
    application.include_router(jobs.router)
    application.include_router(query.router)
    application.include_router(chats.router)
    application.include_router(widgets.router)
    application.include_router(widget_public.router)
    return application


app = create_app()