"""Liveness and readiness probes."""

from functools import lru_cache

from fastapi import APIRouter, HTTPException

from core.config import get_settings
from db.pool import pool

router = APIRouter(tags=["health"])


@lru_cache(maxsize=2)
def _redis_client(url):
    from redis import Redis

    return Redis.from_url(
        url,
        socket_connect_timeout=2,
        socket_timeout=2,
    )


def close_redis_client() -> None:
    if _redis_client.cache_info().currsize:
        try:
            for url in {get_settings().redis_url, get_settings().redis_cache_url}:
                _redis_client(url).close()
        finally:
            _redis_client.cache_clear()


@router.get("/health/live")
def live():
    return {"status": "alive"}


@router.get("/health/ready")
def ready():
    try:
        with pool().connection() as connection:
            connection.execute("SELECT 1 FROM schema_migrations LIMIT 1")
        for url in {get_settings().redis_url, get_settings().redis_cache_url}:
            _redis_client(url).ping()
    except Exception:
        raise HTTPException(503, "Database or queue is unavailable") from None
    return {
        "status": "ready",
    }
