"""Owner-isolated Conversational RAG retrieval & answer generation with query rewriting and intent routing."""

import logging

from fastapi import APIRouter, HTTPException

from api.dependencies import CurrentUser, acquire_slot, protected
from api.schemas import AnswerResponse, RetrievalRequest, SourceChunk
from core.config import get_settings
from db import repository

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1", tags=["query"], dependencies=protected)


def _extract_text(raw) -> str:
    if isinstance(raw, str):
        return raw
    return "\n".join(
        block.get("text", "")
        for block in (raw or [])
        if isinstance(block, dict) and block.get("type") == "text"
    )


def _load_and_prepare_context(owner_id, body: RetrievalRequest, llm_model=None):
    """Load bounded DB history, rewrite follow-ups into standalone queries, and classify intent."""
    from rag_pipeline.Augmentation import (
        create_query_rewrite_prompt,
        format_conversation_history,
        parse_rewrite_response,
    )
    from rag_pipeline.Generation import generate_answer

    if not body.thread_id:
        return "needs_rag", body.question, "No prior conversation.", None

    settings = get_settings()
    recent = repository.get_recent_chat_messages(
        owner_id, body.thread_id, limit=max(2, settings.chat_history_turns + 1)
    )
    if recent is None:
        raise HTTPException(404, "Chat thread not found")

    # Exclude the latest user message if the frontend already saved it before calling /v1/answers.
    if recent and recent[-1]["role"] == "user" and recent[-1]["content"].strip() == body.question:
        recent = recent[:-1]

    if not recent:
        # First turn in thread: skip rewrite LLM call completely (0 extra latency/cost).
        return "needs_rag", body.question, "No prior conversation.", None

    history_text = format_conversation_history(recent[-settings.chat_history_turns:])
    if llm_model is None:
        from services.models import llm
        llm_model = llm()

    try:
        rewrite_prompt = create_query_rewrite_prompt().invoke(
            {"history": history_text, "question": body.question}
        )
        raw_rewrite = generate_answer(llm_model, rewrite_prompt)
        intent, standalone_query = parse_rewrite_response(raw_rewrite, body.question)
    except Exception:
        logger.warning("Query rewrite failed for thread %s; falling back to raw question", body.thread_id)
        return "needs_rag", body.question, history_text, None

    rewritten_display = standalone_query if standalone_query.lower() != body.question.lower() else None
    return intent, standalone_query, history_text, rewritten_display


def _retrieve_chunks(owner_id, search_query: str, document_ids, k: int, *, apply_cutoff: bool = True):
    from services.models import embedding_lock, embeddings

    with embedding_lock:
        vector = embeddings().embed_query(search_query)
    try:
        rows = repository.search_chunks(owner_id, vector, document_ids, k)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc

    if not apply_cutoff or not rows:
        return rows
    max_distance = get_settings().max_retrieval_distance
    filtered = [row for row in rows if float(row["distance"]) <= max_distance]
    return filtered


@router.post("/retrieve", response_model=list[SourceChunk])
def retrieve_endpoint(user: CurrentUser, body: RetrievalRequest):
    with acquire_slot("retrieve"):
        _, standalone_query, _, _ = _load_and_prepare_context(user.user_id, body)
        return _retrieve_chunks(user.user_id, standalone_query, body.document_ids, body.k, apply_cutoff=False)


@router.post("/answers", response_model=AnswerResponse)
def answer_endpoint(user: CurrentUser, body: RetrievalRequest):
    from services.models import llm
    from rag_pipeline.Augmentation import build_final_prompt, create_prompt_template
    from rag_pipeline.Generation import generate_answer

    with acquire_slot("answer"):
        try:
            llm_model = llm()
        except Exception:
            logger.exception("LLM initialization failed")
            raise HTTPException(503, "Model provider is not configured") from None

        intent, standalone_query, history_text, rewritten_display = _load_and_prepare_context(
            user.user_id, body, llm_model=llm_model
        )

        if intent == "needs_rag":
            sources = _retrieve_chunks(user.user_id, standalone_query, body.document_ids, body.k, apply_cutoff=True)
            if not sources:
                return {
                    "answer": "No relevant material was found in the selected documents for that question.",
                    "sources": [],
                    "rewritten_query": rewritten_display,
                    "intent": intent,
                }
            context = "\n\n".join(
                f"[Source: {row['metadata'].get('source', row['document_id'])}; "
                f"chunk: {row['ordinal']}]\n{row['content']}"
                for row in sources
            )
        else:
            # memory_only or chitchat: skip pgvector search for speed & zero noise.
            sources = []
            context = (
                "No new document retrieval was performed for this turn because the user is "
                "referring to the existing conversation or sending a brief conversational reply."
            )

        prompt = build_final_prompt(
            create_prompt_template(),
            context,
            body.question,
            history=history_text,
        )
        try:
            answer = _extract_text(generate_answer(llm_model, prompt))
        except Exception:
            logger.exception("Answer generation failed")
            raise HTTPException(
                502, "Model provider failed; retry or inspect provider quota"
            ) from None
        return {
            "answer": answer,
            "sources": sources,
            "rewritten_query": rewritten_display,
            "intent": intent,
        }
