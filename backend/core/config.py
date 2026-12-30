"""Environment-based configuration; never load ML models at import time.

All backend settings and credentials live in `.env` (gitignored). Real process
environment variables always take precedence over file values.
"""

from dataclasses import dataclass
from functools import lru_cache
import logging
import os
from pathlib import Path
import secrets

logger = logging.getLogger(__name__)
_EPHEMERAL_WIDGET_HMAC_SECRET = secrets.token_hex(32)
_EPHEMERAL_SECRET_WARNED = False

_PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _load_env_file(path: Path) -> None:
    """Minimal dependency-free dotenv loader that never overrides existing env vars."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key.startswith("export "):
            key = key[7:].strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def load_env_file() -> None:
    """Load backend `.env` file without overriding existing environment variables."""
    _load_env_file(_PROJECT_ROOT / ".env")


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_csv(name: str, default: str) -> tuple[str, ...]:
    raw = os.getenv(name, default)
    return tuple(item.strip().lower() for item in raw.split(",") if item.strip())


def _resolve_widget_hmac_secret() -> str:
    global _EPHEMERAL_SECRET_WARNED
    configured = os.getenv("WIDGET_HMAC_SECRET", "").strip()
    if configured:
        return configured
    if not _EPHEMERAL_SECRET_WARNED:
        logger.warning(
            "WIDGET_HMAC_SECRET is not set; using an ephemeral CSPRNG secret for this process. "
            "Set WIDGET_HMAC_SECRET in backend/.env for stable privacy-preserving IP hashes across restarts."
        )
        _EPHEMERAL_SECRET_WARNED = True
    return _EPHEMERAL_WIDGET_HMAC_SECRET


@dataclass(frozen=True)
class Settings:
    database_url: str
    redis_url: str
    redis_cache_url: str
    supabase_url: str
    supabase_anon_key: str
    supabase_jwt_secret: str
    oauth_enabled_providers: tuple[str, ...]
    frontend_base_url: str
    public_api_base_url: str
    public_widget_base_url: str
    widget_hmac_secret: str
    widget_session_ttl_sec: int
    widget_answer_concurrency: int
    widget_config_cache_ttl_sec: int
    public_widgets_enabled: bool
    generation_kill_switch: bool
    allowed_llm_models: tuple[str, ...]
    rate_limit_fail_closed_expensive: bool
    storage_dir: Path
    storage_backend: str
    max_upload_bytes: int
    max_raw_split_bytes: int
    db_pool_min_size: int
    db_pool_max_size: int
    retrieve_concurrency: int
    answer_concurrency: int
    max_retrieval_distance: float
    chat_history_turns: int
    embedding_model_name: str
    embedding_dim: int
    reranker_enabled: bool
    reranker_model: str
    reranker_candidate_pool: int
    auto_glossary_enabled: bool
    auto_glossary_use_llm: bool
    auto_glossary_max_entries: int
    ambient_context_enabled: bool
    ambient_max_chars: int
    prf_enabled: bool
    prf_max_terms: int
    prf_trigger_distance: float
    always_rewrite_turn1: bool
    multi_query_enabled: bool
    trust_proxy_headers: bool
    rate_limit_enabled: bool
    rate_limit_backend: str
    rate_limit_default_capacity: int
    rate_limit_default_refill_per_sec: float
    rate_limit_expensive_capacity: int
    rate_limit_expensive_refill_per_sec: float
    rate_limit_auth_capacity: int
    rate_limit_auth_refill_per_sec: float
    rate_limit_health_capacity: int
    rate_limit_health_refill_per_sec: float
    rate_limit_max_buckets: int
    rate_limit_bucket_ttl_sec: int
    fetch_cache_enabled: bool
    fetch_cache_backend: str
    fetch_cache_default_ttl_sec: int
    fetch_cache_max_entries: int
    fetch_cache_max_value_bytes: int
    max_assets_per_document: int
    max_asset_bytes: int
    min_asset_dimension_px: int
    asset_vision_backend: str
    asset_enable_local_vlm_fallback: bool
    asset_url_ttl_sec: int
    asset_extract_default: bool
    bulk_delete_batch_size: int
    bulk_delete_max_explicit_ids: int
    bulk_delete_max_targets: int
    bulk_selection_token_ttl_sec: int
    bulk_delete_cleanup_batch_size: int

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            database_url=os.getenv("DATABASE_URL", ""),
            redis_cache_url=os.getenv("REDIS_CACHE_URL") or os.getenv("REDIS_URL", "redis://localhost:6379/0"),
            redis_url=os.getenv("REDIS_URL", "redis://localhost:6379/0"),
            supabase_url=os.getenv("SUPABASE_URL", "").rstrip("/"),
            supabase_anon_key=os.getenv("SUPABASE_ANON_KEY", "").strip(),
            supabase_jwt_secret=os.getenv("SUPABASE_JWT_SECRET", "").strip(),
            oauth_enabled_providers=_env_csv("OAUTH_ENABLED_PROVIDERS", "google,github"),
            frontend_base_url=os.getenv("FRONTEND_BASE_URL", "http://localhost:3000").rstrip("/"),
            public_api_base_url=os.getenv("PUBLIC_API_BASE_URL", "http://127.0.0.1:8000").rstrip("/"),
            public_widget_base_url=os.getenv(
                "PUBLIC_WIDGET_BASE_URL",
                os.getenv("PUBLIC_API_BASE_URL", "http://127.0.0.1:8000"),
            ).rstrip("/"),
            widget_hmac_secret=_resolve_widget_hmac_secret(),
            widget_session_ttl_sec=max(300, int(os.getenv("WIDGET_SESSION_TTL_SEC", "3600"))),
            widget_answer_concurrency=max(1, int(os.getenv("WIDGET_ANSWER_CONCURRENCY", "4"))),
            widget_config_cache_ttl_sec=max(0, int(os.getenv("WIDGET_CONFIG_CACHE_TTL_SEC", "30"))),
            public_widgets_enabled=_env_bool("PUBLIC_WIDGETS_ENABLED", False),
            generation_kill_switch=_env_bool("GENERATION_KILL_SWITCH", False),
            allowed_llm_models=tuple(
                item.strip() for item in os.getenv("ALLOWED_LLM_MODELS", "").split(",") if item.strip()
            ),
            rate_limit_fail_closed_expensive=_env_bool("RATE_LIMIT_FAIL_CLOSED_EXPENSIVE", True),
            storage_dir=Path(os.getenv("RAG_STORAGE_DIR", "runtime/uploads")).resolve(),
            storage_backend=os.getenv("STORAGE_BACKEND", "cloudinary"),
            max_upload_bytes=int(os.getenv("MAX_UPLOAD_BYTES", "10485760")),
            max_raw_split_bytes=max(
                int(os.getenv("MAX_UPLOAD_BYTES", "10485760")),
                int(os.getenv("MAX_RAW_SPLIT_BYTES", "52428800")),
            ),
            db_pool_min_size=int(os.getenv("DB_POOL_MIN_SIZE", "1")),
            db_pool_max_size=int(os.getenv("DB_POOL_MAX_SIZE", "6")),
            retrieve_concurrency=int(os.getenv("RETRIEVE_CONCURRENCY", "4")),
            answer_concurrency=int(os.getenv("ANSWER_CONCURRENCY", "2")),
            max_retrieval_distance=float(os.getenv("MAX_RETRIEVAL_DISTANCE", "0.85")),
            chat_history_turns=int(os.getenv("CHAT_HISTORY_TURNS", "8")),
            embedding_model_name=os.getenv(
                "EMBEDDING_MODEL_NAME",
                "sentence-transformers/all-MiniLM-L6-v2",
            ).strip()
            or "sentence-transformers/all-MiniLM-L6-v2",
            embedding_dim=max(64, min(4096, int(os.getenv("EMBEDDING_DIM", "384")))),
            reranker_enabled=_env_bool("RERANKER_ENABLED", True),
            reranker_model=os.getenv(
                "RERANKER_MODEL",
                "cross-encoder/ms-marco-MiniLM-L-6-v2",
            ).strip()
            or "cross-encoder/ms-marco-MiniLM-L-6-v2",
            reranker_candidate_pool=max(5, min(80, int(os.getenv("RERANKER_CANDIDATE_POOL", "24")))),
            auto_glossary_enabled=_env_bool("AUTO_GLOSSARY_ENABLED", True),
            auto_glossary_use_llm=_env_bool("AUTO_GLOSSARY_USE_LLM", True),
            auto_glossary_max_entries=max(10, min(300, int(os.getenv("AUTO_GLOSSARY_MAX_ENTRIES", "80")))),
            ambient_context_enabled=_env_bool("AMBIENT_CONTEXT_ENABLED", True),
            ambient_max_chars=max(0, min(6000, int(os.getenv("AMBIENT_MAX_CHARS", "2000")))),
            prf_enabled=_env_bool("PRF_ENABLED", True),
            prf_max_terms=max(2, min(16, int(os.getenv("PRF_MAX_TERMS", "6")))),
            prf_trigger_distance=max(0.0, min(1.5, float(os.getenv("PRF_TRIGGER_DISTANCE", "0.45")))),
            always_rewrite_turn1=_env_bool("ALWAYS_REWRITE_TURN1", False),
            multi_query_enabled=_env_bool("MULTI_QUERY_ENABLED", True),
            trust_proxy_headers=_env_bool("TRUST_PROXY_HEADERS", False),
            rate_limit_enabled=_env_bool("RATE_LIMIT_ENABLED", True),
            rate_limit_backend=os.getenv("RATE_LIMIT_BACKEND", "memory").strip().lower(),
            rate_limit_default_capacity=int(os.getenv("RATE_LIMIT_DEFAULT_CAPACITY", "60")),
            rate_limit_default_refill_per_sec=float(os.getenv("RATE_LIMIT_DEFAULT_REFILL_PER_SEC", "1.0")),
            rate_limit_expensive_capacity=int(os.getenv("RATE_LIMIT_EXPENSIVE_CAPACITY", "15")),
            rate_limit_expensive_refill_per_sec=float(os.getenv("RATE_LIMIT_EXPENSIVE_REFILL_PER_SEC", "0.25")),
            rate_limit_auth_capacity=int(os.getenv("RATE_LIMIT_AUTH_CAPACITY", "12")),
            rate_limit_auth_refill_per_sec=float(os.getenv("RATE_LIMIT_AUTH_REFILL_PER_SEC", "0.2")),
            rate_limit_health_capacity=int(os.getenv("RATE_LIMIT_HEALTH_CAPACITY", "120")),
            rate_limit_health_refill_per_sec=float(os.getenv("RATE_LIMIT_HEALTH_REFILL_PER_SEC", "2.0")),
            rate_limit_max_buckets=int(os.getenv("RATE_LIMIT_MAX_BUCKETS", "10000")),
            rate_limit_bucket_ttl_sec=int(os.getenv("RATE_LIMIT_BUCKET_TTL_SEC", "600")),
            fetch_cache_enabled=_env_bool("FETCH_CACHE_ENABLED", True),
            fetch_cache_backend=os.getenv("FETCH_CACHE_BACKEND", "auto").strip().lower(),
            fetch_cache_default_ttl_sec=max(1, min(600, int(os.getenv("FETCH_CACHE_DEFAULT_TTL_SEC", "30")))),
            fetch_cache_max_entries=max(32, min(50_000, int(os.getenv("FETCH_CACHE_MAX_ENTRIES", "1024")))),
            fetch_cache_max_value_bytes=max(1024, min(2_097_152, int(os.getenv("FETCH_CACHE_MAX_VALUE_BYTES", "524288")))),
            max_assets_per_document=max(1, min(200, int(os.getenv("MAX_ASSETS_PER_DOCUMENT", "50")))),
            max_asset_bytes=max(262144, min(15728640, int(os.getenv("MAX_ASSET_BYTES", "5242880")))),
            min_asset_dimension_px=max(16, min(256, int(os.getenv("MIN_ASSET_DIMENSION_PX", "48")))),
            asset_vision_backend=os.getenv("ASSET_VISION_BACKEND", "gemini").strip().lower(),
            asset_enable_local_vlm_fallback=_env_bool("ASSET_ENABLE_LOCAL_VLM_FALLBACK", False),
            asset_url_ttl_sec=max(60, min(3600, int(os.getenv("ASSET_URL_TTL_SEC", "900")))),
            asset_extract_default=_env_bool("ASSET_EXTRACT_DEFAULT", True),
            bulk_delete_batch_size=max(10, min(500, int(os.getenv("BULK_DELETE_BATCH_SIZE", "200")))),
            bulk_delete_max_explicit_ids=max(10, min(50000, int(os.getenv("BULK_DELETE_MAX_EXPLICIT_IDS", "10000")))),
            bulk_delete_max_targets=max(10, min(100000, int(os.getenv("BULK_DELETE_MAX_TARGETS", "50000")))),
            bulk_selection_token_ttl_sec=max(60, min(3600, int(os.getenv("BULK_SELECTION_TOKEN_TTL_SEC", "900")))),
            bulk_delete_cleanup_batch_size=max(1, min(100, int(os.getenv("BULK_DELETE_CLEANUP_BATCH_SIZE", "25")))),
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return process-cached settings (call `clear_settings_cache()` in tests)."""
    load_env_file()
    return Settings.from_env()


def clear_settings_cache() -> None:
    get_settings.cache_clear()
