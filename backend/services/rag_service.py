"""Shared RAG pipeline service reused by both Studio chat and public embeddable widgets.

Ensures zero duplication of query rewriting, intent routing, exact cosine retrieval,
prompt construction, and LLM answer generation (including safe streaming).
"""

from __future__ import annotations

import logging
from typing import Iterator
from uuid import UUID

from fastapi import HTTPException

from core.config import get_settings
from db import repository

logger = logging.getLogger(__name__)


def extract_text(raw) -> str:
    if isinstance(raw, str):
        return raw
    return "\n".join(
        block.get("text", "")
        for block in (raw or [])
        if isinstance(block, dict) and block.get("type") == "text"
    )


def format_sources_context(sources: list[dict]) -> str:
    blocks: list[str] = []
    for row in sources:
        meta = row.get("metadata") or {}
        if not isinstance(meta, dict):
            meta = {}
        parts = [f"Source: {meta.get('source', row['document_id'])}", f"chunk: {row['ordinal']}"]
        if meta.get("page") is not None:
            parts.append(f"page: {meta['page']}")
        if meta.get("figure") is not None:
            parts.append(f"figure: {meta['figure']}")
        if meta.get("start") is not None:
            parts.append(f"timestamp: {meta['start']}s")
        if meta.get("content_type"):
            parts.append(f"type: {meta['content_type']}")
        blocks.append(f"[{'; '.join(parts)}]\n{row['content']}")
    return "\n\n".join(blocks)


def sanitize_public_sources(sources: list[dict]) -> list[dict]:
    """Strip internal owner/document identifiers while keeping helpful visitor citations."""
    safe: list[dict] = []
    seen_labels: set[tuple[str, int]] = set()
    for row in sources or []:
        meta = row.get("metadata") or {}
        if not isinstance(meta, dict):
            meta = {}
        label = str(meta.get("source") or meta.get("title") or "Document").strip()[:120]
        # Strip filesystem paths if a legacy document stored a local path as source.
        if "/" in label or "\\" in label:
            label = label.replace("\\", "/").rsplit("/", 1)[-1]
        ordinal = int(row.get("ordinal") or 0)
        key = (label, ordinal)
        if key in seen_labels:
            continue
        seen_labels.add(key)
        page = next(
            (meta[k] for k in ("page", "page_label", "start") if meta.get(k) is not None),
            None,
        )
        snippet = str(row.get("content") or "").strip()[:320]
        entry: dict = {"source": label, "ordinal": ordinal, "snippet": snippet}
        if page is not None:
            entry["page"] = str(page)[:32]
        safe.append(entry)
    return safe


def load_and_prepare_context(
    owner_id: UUID,
    question: str,
    thread_id: UUID | None,
    *,
    llm_model=None,
    recent_messages: list[dict] | None = None,
) -> tuple[str, str, str, str | None]:
    """Load bounded history, rewrite follow-ups into standalone queries, and classify intent."""
    from rag_pipeline.Augmentation import (
        create_query_rewrite_prompt,
        format_conversation_history,
        parse_rewrite_response,
    )
    from rag_pipeline.Generation import generate_answer

    if recent_messages is None:
        if not thread_id:
            return "needs_rag", question, "No prior conversation.", None
        settings = get_settings()
        recent = repository.get_recent_chat_messages(
            owner_id, thread_id, limit=max(2, settings.chat_history_turns + 1)
        )
        if recent is None:
            raise HTTPException(404, "Chat thread not found")
    else:
        settings = get_settings()
        recent = list(recent_messages)

    # Exclude the latest user message if already persisted before invoking RAG.
    if recent and recent[-1]["role"] == "user" and (recent[-1].get("content") or "").strip() == question.strip():
        recent = recent[:-1]

    if not recent:
        return "needs_rag", question, "No prior conversation.", None

    history_text = format_conversation_history(recent[-settings.chat_history_turns:])
    if llm_model is None:
        from services.models import llm
        llm_model = llm()

    try:
        from rag_pipeline.Augmentation import escape_prompt_delimiters
        rewrite_prompt = create_query_rewrite_prompt().invoke({
            "history": escape_prompt_delimiters(history_text),
            "question": escape_prompt_delimiters(question),
        })
        raw_rewrite = generate_answer(llm_model, rewrite_prompt)
        intent, standalone_query = parse_rewrite_response(raw_rewrite, question)
    except Exception:
        logger.warning("Query rewrite failed for thread %s; falling back to raw question", thread_id)
        return "needs_rag", question, history_text, None

    rewritten_display = standalone_query if standalone_query.lower() != question.lower() else None
    return intent, standalone_query, history_text, rewritten_display


def retrieve_chunks(
    owner_id: UUID,
    search_query: str,
    document_ids: list[UUID],
    k: int,
    *,
    apply_cutoff: bool = True,
) -> list[dict]:
    from services.models import embedding_lock, embeddings

    if not document_ids:
        return []
    with embedding_lock:
        vector = embeddings().embed_query(search_query)
    try:
        rows = repository.search_chunks(owner_id, vector, document_ids, k)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc

    if not apply_cutoff or not rows:
        return rows
    max_distance = get_settings().max_retrieval_distance
    return [row for row in rows if float(row["distance"]) <= max_distance]


def _build_augmented_prompt(context: str, question: str, history_text: str, system_instructions: str = ""):
    from rag_pipeline.Augmentation import build_final_prompt, create_prompt_template

    extra = (system_instructions or "").strip()[:2000] or "None."
    return build_final_prompt(
        create_prompt_template(),
        context,
        question,
        history=history_text,
        guidance=extra,
    )


def run_rag_answer(
    owner_id: UUID,
    question: str,
    document_ids: list[UUID],
    k: int,
    *,
    thread_id: UUID | None = None,
    recent_messages: list[dict] | None = None,
    system_instructions: str = "",
    empty_message: str = "No relevant material was found in the selected documents for that question.",
) -> dict:
    """Execute full synchronous Conversational RAG turn."""
    from services.models import llm
    from rag_pipeline.Generation import generate_answer

    try:
        llm_model = llm()
    except Exception:
        logger.exception("LLM initialization failed")
        raise HTTPException(503, "Model provider is not configured") from None

    intent, standalone_query, history_text, rewritten_display = load_and_prepare_context(
        owner_id,
        question,
        thread_id,
        llm_model=llm_model,
        recent_messages=recent_messages,
    )

    if intent == "needs_rag":
        if not document_ids:
            return {
                "answer": empty_message,
                "sources": [],
                "rewritten_query": rewritten_display,
                "intent": intent,
            }
        sources = retrieve_chunks(owner_id, standalone_query, document_ids, k, apply_cutoff=True)
        if not sources:
            return {
                "answer": empty_message,
                "sources": [],
                "rewritten_query": rewritten_display,
                "intent": intent,
            }
        context = format_sources_context(sources)
    else:
        sources = []
        context = (
            "No new document retrieval was performed for this turn because the user is "
            "referring to the existing conversation or sending a brief conversational reply."
        )

    prompt = _build_augmented_prompt(context, question, history_text, system_instructions)
    try:
        answer = extract_text(generate_answer(llm_model, prompt))
    except Exception:
        logger.exception("Answer generation failed")
        raise HTTPException(502, "Model provider failed; retry or inspect provider quota") from None

    return {
        "answer": answer,
        "sources": sources,
        "rewritten_query": rewritten_display,
        "intent": intent,
    }


def iter_rag_answer_chunks(
    owner_id: UUID,
    question: str,
    document_ids: list[UUID],
    k: int,
    *,
    thread_id: UUID | None = None,
    recent_messages: list[dict] | None = None,
    system_instructions: str = "",
    empty_message: str = "I couldn't find relevant information in the knowledge base for that question.",
) -> Iterator[tuple[str, dict | str]]:
    """Yield `(event_type, payload)` tuples for SSE streaming without holding DB connections.

    Event types: `'meta'`, `'token'`, `'done'`, `'error'`.
    """
    from services.models import llm

    try:
        llm_model = llm()
    except Exception:
        logger.exception("LLM initialization failed during widget stream")
        yield "error", {"detail": "Model provider is currently unavailable."}
        return

    intent, standalone_query, history_text, rewritten_display = load_and_prepare_context(
        owner_id,
        question,
        thread_id,
        llm_model=llm_model,
        recent_messages=recent_messages,
    )

    if intent == "needs_rag":
        if not document_ids:
            yield "meta", {"sources": [], "intent": intent}
            yield "token", empty_message
            yield "done", {"answer": empty_message, "sources": [], "intent": intent}
            return
        try:
            sources = retrieve_chunks(owner_id, standalone_query, document_ids, k, apply_cutoff=True)
        except HTTPException as exc:
            yield "error", {"detail": str(exc.detail)}
            return
        except Exception:
            logger.exception("Widget retrieval failed")
            yield "error", {"detail": "Knowledge base lookup failed. Please try again."}
            return
        if not sources:
            yield "meta", {"sources": [], "intent": intent}
            yield "token", empty_message
            yield "done", {"answer": empty_message, "sources": [], "intent": intent}
            return
        context = format_sources_context(sources)
    else:
        sources = []
        context = (
            "No new document retrieval was performed for this turn because the user is "
            "referring to the existing conversation or sending a brief conversational reply."
        )

    yield "meta", {
        "sources": sanitize_public_sources(sources),
        "intent": intent,
        "rewritten_query": rewritten_display,
    }

    prompt = _build_augmented_prompt(context, question, history_text, system_instructions)
    parts: list[str] = []
    try:
        if hasattr(llm_model, "stream"):
            for chunk in llm_model.stream(prompt):
                text = extract_text(getattr(chunk, "content", chunk))
                if text:
                    parts.append(text)
                    yield "token", text
        else:
            from rag_pipeline.Generation import generate_answer
            full = extract_text(generate_answer(llm_model, prompt))
            parts.append(full)
            yield "token", full
    except GeneratorExit:
        raise
    except Exception:
        logger.exception("Streaming answer generation failed")
        yield "error", {"detail": "The assistant encountered an error generating a response. Please retry."}
        return

    full_answer = "".join(parts).strip()
    if not full_answer:
        full_answer = empty_message
        yield "token", full_answer
    yield "done", {
        "answer": full_answer,
        "sources": sanitize_public_sources(sources),
        "raw_sources": sources,
        "intent": intent,
    }
