"""Reuse the existing model factories once per process."""

from functools import lru_cache
import os
from threading import Lock

embedding_lock = Lock()


@lru_cache(maxsize=1)
def embeddings():
    from rag_pipeline.Indexing import create_embeddings
    return create_embeddings()


def rerank(query: str, candidates: list[dict], *, limit: int | None = None) -> list[dict]:
    from core.config import get_settings
    from services.reranker import rerank_chunks

    settings = get_settings()
    if not settings.reranker_enabled:
        return candidates[:limit] if (limit is not None and limit > 0) else list(candidates)
    return rerank_chunks(
        query,
        candidates,
        model_name=settings.reranker_model,
        limit=limit,
    )


def llm_by_name(model_name: str, *, max_output_tokens: int = 4096):
    from core.config import get_settings

    settings = get_settings()
    if settings.generation_kill_switch:
        raise RuntimeError("Generation is disabled by GENERATION_KILL_SWITCH")
    model = (model_name or "").strip()
    if not model:
        raise ValueError("Model name is required")
    if settings.allowed_llm_models and model not in settings.allowed_llm_models:
        raise ValueError(f"Model '{model}' is not in ALLOWED_LLM_MODELS allowlist")
    return _cached_llm(model, max_output_tokens)


@lru_cache(maxsize=6)
def _cached_llm(model, max_output_tokens):
    from rag_pipeline.Augmentation import create_llm
    return create_llm(model, max_output_tokens)


def llm():
    model = (os.getenv("GEMINI_MODEL") or "").strip()
    if not model:
        raise ValueError("GEMINI_MODEL is required")
    return llm_by_name(model)


def fallback_llms() -> list[tuple[str, object]]:
    """Return configured fallback Gemini models for transient 503/429 spikes."""
    from core.config import get_settings

    settings = get_settings()
    primary = (os.getenv("GEMINI_MODEL") or "").strip()
    raw = os.getenv("GEMINI_FALLBACK_MODELS", "").strip()
    if not raw:
        return []
    out: list[tuple[str, object]] = []
    seen = {primary}
    for item in raw.split(","):
        name = item.strip()
        if not name or name in seen:
            continue
        if settings.allowed_llm_models and name not in settings.allowed_llm_models:
            continue
        seen.add(name)
        try:
            out.append((name, llm_by_name(name)))
        except Exception:
            continue
    return out
