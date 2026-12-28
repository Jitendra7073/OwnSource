"""Reuse the existing model factories once per process."""

from functools import lru_cache
import os
from threading import Lock

embedding_lock = Lock()


@lru_cache(maxsize=1)
def embeddings():
    from rag_pipeline.Indexing import create_embeddings
    return create_embeddings()


@lru_cache(maxsize=1)
def llm():
    from core.config import get_settings
    from rag_pipeline.Augmentation import create_llm

    settings = get_settings()
    if settings.generation_kill_switch:
        raise RuntimeError("Generation is disabled by GENERATION_KILL_SWITCH")
    model = (os.getenv("GEMINI_MODEL") or "").strip()
    if not model:
        raise ValueError("GEMINI_MODEL is required")
    if settings.allowed_llm_models and model not in settings.allowed_llm_models:
        raise ValueError(f"GEMINI_MODEL '{model}' is not in ALLOWED_LLM_MODELS allowlist")
    result = create_llm(model)
    result.timeout = 90
    result.max_retries = 2
    return result
