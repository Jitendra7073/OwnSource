"""Multi-user FastAPI gateway secured by Supabase Auth JWTs, embeddable widgets, and rate limiting."""

from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from api.routes import auth, chats, documents, health, jobs, query, widget_public, widgets
from core.config import clear_settings_cache, get_settings
from core.rate_limiter import TokenBucketRateLimitMiddleware, close_shared_limiter
from db.pool import pool

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    clear_settings_cache()
    settings = get_settings()
    if not settings.supabase_url or not settings.supabase_anon_key:
        logger.warning("SUPABASE_URL / SUPABASE_ANON_KEY not set — auth endpoints will return 503 until configured.")
    yield
    close_shared_limiter()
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


def create_app() -> FastAPI:
    application = FastAPI(title="RAG Studio API", version="2.0.0", lifespan=lifespan)
    # Register rate limiter FIRST so CORSMiddleware wraps OUTSIDE it (429s keep CORS headers).
    application.add_middleware(TokenBucketRateLimitMiddleware)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=_allowed_cors_origins(),
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Widget-Session", "Accept"],
        expose_headers=["X-RateLimit-Limit", "X-RateLimit-Remaining", "X-RateLimit-Reset", "Retry-After", "ETag"],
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