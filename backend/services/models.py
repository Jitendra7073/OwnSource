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
    from rag_pipeline.Augmentation import create_llm
    model = os.getenv("GEMINI_MODEL")
    if not model:
        raise ValueError("GEMINI_MODEL is required")
    result = create_llm(model)
    result.timeout = 90
    result.max_retries = 2
    return result
