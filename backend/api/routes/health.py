"""Liveness and readiness probes."""

from functools import lru_cache

from fastapi import APIRouter, HTTPException

from api.dependencies import protected
from core.config import get_settings
from db.pool import pool

router = APIRouter(tags=["health"])


@lru_cache(maxsize=1)
def _redis_client():
    from redis import Redis

    return Redis.from_url(
        get_settings().redis_url,
        socket_connect_timeout=2,
        socket_timeout=2,
    )


def close_redis_client() -> None:
    if _redis_client.cache_info().currsize:
        try:
            _redis_client().close()
        finally:
            _redis_client.cache_clear()


@router.get("/health/live")
def live():
    return {"status": "alive"}


@router.get("/health/ready", dependencies=protected)
def ready():
    try:
        with pool().connection() as connection:
            connection.execute("SELECT 1 FROM schema_migrations LIMIT 1")
        _redis_client().ping()
    except Exception:
        raise HTTPException(503, "Database or queue is unavailable") from None
    return {
        "status": "ready",
        "scope": "supabase postgres and redis broker",
    }
