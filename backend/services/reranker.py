"""Lightweight local cross-encoder reranker with graceful fallback to hybrid RRF order."""

from __future__ import annotations

import logging
from threading import Lock

logger = logging.getLogger(__name__)

_reranker_lock = Lock()
_reranker_model = None
_reranker_model_name: str | None = None
_reranker_unavailable: bool = False


def _load_cross_encoder(model_name: str):
    """Lazily load and cache a CrossEncoder model; return None if unavailable offline."""
    global _reranker_model, _reranker_model_name, _reranker_unavailable
    if _reranker_unavailable and _reranker_model_name == model_name:
        return None
    if _reranker_model is not None and _reranker_model_name == model_name:
        return _reranker_model
    with _reranker_lock:
        if _reranker_unavailable and _reranker_model_name == model_name:
            return None
        if _reranker_model is not None and _reranker_model_name == model_name:
            return _reranker_model
        try:
            from sentence_transformers import CrossEncoder

            logger.info("Loading cross-encoder reranker model=%s", model_name)
            from scripts.prewarm_models import MODEL_REVISIONS
            model = CrossEncoder(model_name, device="cpu", revision=MODEL_REVISIONS.get(model_name))
            _reranker_model = model
            _reranker_model_name = model_name
            _reranker_unavailable = False
            return model
        except Exception as exc:
            logger.warning(
                "Cross-encoder reranker %s unavailable (%s); falling back to RRF order",
                model_name,
                type(exc).__name__,
            )
            _reranker_model_name = model_name
            _reranker_unavailable = True
            return None


def _rerank_doc_text(row: dict, *, max_chars: int = 1200) -> str:
    meta = row.get("metadata") or {}
    if not isinstance(meta, dict):
        meta = {}
    header_parts = [
        str(meta.get("section") or "").strip(),
        str(meta.get("subsection") or "").strip(),
        str(meta.get("title") or "").strip(),
    ]
    header = " | ".join(p for p in header_parts if p)
    content = str(row.get("content") or "").strip()
    text = f"{header}\n{content}" if header else content
    return text[:max_chars]


def rerank_chunks(
    query: str,
    candidates: list[dict],
    *,
    model_name: str = "cross-encoder/ms-marco-MiniLM-L-6-v2",
    limit: int | None = None,
    batch_size: int = 16,
) -> list[dict]:
    """Rerank hybrid candidate chunks with a CrossEncoder; degrades gracefully to input order."""
    if not candidates or not (query or "").strip():
        return candidates[:limit] if (limit is not None and limit > 0) else list(candidates)
    if len(candidates) == 1:
        return list(candidates)

    model = _load_cross_encoder(model_name)
    if model is None:
        return candidates[:limit] if (limit is not None and limit > 0) else list(candidates)

    pairs = [(query.strip(), _rerank_doc_text(row)) for row in candidates]
    try:
        with _reranker_lock:
            raw_scores = model.predict(pairs, batch_size=batch_size, show_progress_bar=False)
    except Exception as exc:
        logger.warning("Reranker inference failed (%s); falling back to RRF order", type(exc).__name__)
        return candidates[:limit] if (limit is not None and limit > 0) else list(candidates)

    scored: list[dict] = []
    for row, score in zip(candidates, raw_scores, strict=True):
        scored.append({**row, "rerank_score": float(score)})

    scored.sort(
        key=lambda r: (
            -float(r["rerank_score"]),
            -float(r.get("rrf_score") or 0.0),
            float(r.get("distance") or 1.0),
        )
    )
    if limit is not None and limit > 0:
        return scored[:limit]
    return scored


def reset_reranker_cache() -> None:
    """Clear cached model state (used in tests)."""
    global _reranker_model, _reranker_model_name, _reranker_unavailable
    with _reranker_lock:
        _reranker_model = None
        _reranker_model_name = None
        _reranker_unavailable = False
