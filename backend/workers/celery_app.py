"""Celery transports job IDs only; PostgreSQL owns all job state."""

from celery import Celery
from celery.signals import worker_process_init

from core.config import get_settings

celery_app = Celery(
    "rag",
    broker=get_settings().redis_url,
    include=["workers.ingestion", "workers.enrichment"],
)
celery_app.conf.update(
    worker_enable_remote_control=False,
    task_serializer="json",
    accept_content=["json"],
    task_ignore_result=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    broker_transport_options={"visibility_timeout": 15000, "socket_connect_timeout": 3, "socket_timeout": 10},
    task_annotations={"rag.enrich_assets": {"soft_time_limit": 1650, "time_limit": 1800}},
    task_soft_time_limit=14000,
    task_time_limit=14400,
    # Route Gemini Vision enrichment onto its own queue so the untrusted parser
    # worker (which has GOOGLE_API_KEY="") never consumes LLM enrichment tasks.
    task_routes={
        "rag.enrich_assets": {"queue": "enrich"},
    },
)


@worker_process_init.connect
def configure_worker_cache(**kwargs):
    from services.fetch_cache import fetch_cache

    settings = get_settings()
    if settings.fetch_cache_enabled and settings.fetch_cache_backend in {"auto", "redis"}:
        fetch_cache.configure_redis(settings.redis_cache_url)
