"""Multi-user FastAPI gateway secured by Supabase Auth JWTs and global token bucket rate limiting."""

from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI

from api.routes import auth, chats, documents, health, jobs, query
from core.config import clear_settings_cache, get_settings
from core.rate_limiter import TokenBucketRateLimitMiddleware
from db.pool import pool

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    clear_settings_cache()
    settings = get_settings()
    if not settings.supabase_url or not settings.supabase_anon_key:
        logger.warning("SUPABASE_URL / SUPABASE_ANON_KEY not set — auth endpoints will return 503 until configured.")
    yield
    health.close_redis_client()
    if pool.cache_info().currsize:
        pool().close()
        pool.cache_clear()


def create_app() -> FastAPI:
    application = FastAPI(title="RAG Studio API", version="2.0.0", lifespan=lifespan)
    application.add_middleware(TokenBucketRateLimitMiddleware)
    application.include_router(health.router)
    application.include_router(auth.router)
    application.include_router(documents.router)
    application.include_router(jobs.router)
    application.include_router(query.router)
    application.include_router(chats.router)
    return application


app = create_app()
