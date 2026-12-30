"""Shared RAG pipeline service reused by both Studio chat and public embeddable widgets.

Ensures zero duplication of query rewriting, intent routing, exact cosine retrieval,
prompt construction, and LLM answer generation (including safe streaming).
"""

from __future__ import annotations

import logging
import math
import re
from typing import Callable, Iterator
from uuid import UUID

from fastapi import HTTPException

from core.config import get_settings
from core.output_guard import (
    SAFE_UNAVAILABLE_MESSAGE,
    validate_citation_snippet,
    validate_output_text,
)
from rag_pipeline.Generation import generate_answer
from core.policy import build_source_provenance, filter_authorized_history
from db import repository

logger = logging.getLogger(__name__)

_EXHAUSTIVE_QUERY_RE = re.compile(
    r"\b("
    r"all\s+(the\s+)?(items|entries|sections|chapters|topics|details|points|links|urls|references|sources|records|clauses|requirements|steps|rules|terms|endpoints|features|findings|options|authors|methods|metrics|benchmarks|tools|models)|"
    r"every\s+(single\s+)?(item|entry|section|chapter|topic|detail|point|link|url|reference|source|record|clause|requirement|step|rule|term|endpoint|feature|finding|option|author|method|metric)|"
    r"list\s+(all|every|each|the)|"
    r"how\s+many\b|"
    r"count\s+(of|the|all|every)\b|"
    r"total\s+number\s+of\b|"
    r"give\s+me\s+(all|every|a\s+complete|a\s+full)|"
    r"entire\s+(document|file|pdf|report|manual|guide|text|article)|"
    r"whole\s+(document|file|pdf|report|manual|guide|text|article)|"
    r"summarize\s+(this|the)\s+(document|file|pdf|report|manual|guide|text|article)|"
    r"kitne\b|sabhi\b"
    r")\b",
    re.IGNORECASE,
)

# Retrieval uses pgvector HNSW + Okapi BM25 + RRF (k=60); see core/rrf.py & services/bm25_search.py.


def is_exhaustive_query(query: str) -> bool:
    """Detect queries requesting complete lists/summaries/counts where dense top-k drops items."""
    return bool(_EXHAUSTIVE_QUERY_RE.search((query or "").strip()))


def _is_heading_only_text(text: str) -> bool:
    """Detect Markdown `#` headings and short standalone plain-text PDF/DOCX headings."""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    if not lines:
        return False
    if all(line.startswith("#") for line in lines):
        return True
    if len(lines) == 1 and len(lines[0]) <= 80:
        line = lines[0]
        if line.endswith((".", "?", "!")):
            return False
        if re.match(r"^(?:[IVXLC]+\.|[A-Z]\.|\d+(?:\.\d+)*[.)]?)\s+\S+", line):
            return True
    return False


def build_neighbor_expansion_ranges(rows: list[dict], *, heading_forward: int = 1) -> list[tuple[UUID, int, int]]:
    """Expand orphan headings, trailing headings, and colon lead-ins forward by `heading_forward` chunk(s).

    Avoids unconditional ±1 neighbor expansion while preventing cut-off headings/lead-ins
    (common in PDF/DOCX extraction where headings lack Markdown `#` prefixes).
    """
    ranges: list[tuple[UUID, int, int]] = []
    step = max(1, int(heading_forward))
    trailing_md_heading = re.compile(r"(?m)^#{1,6}\s+[^\n]+\s*\Z")
    trailing_plain_heading = re.compile(
        r"(?m)^(?:[IVXLC]+\.|[A-Z]\.|\d+(?:\.\d+)*[.)]?)\s+[^\n.?!]{1,75}\s*\Z"
    )
    trailing_table_title = re.compile(r"(?m)^TABLE\s+[IVXLC\d]+\b[^\n]{0,80}\s*\Z", re.IGNORECASE)
    for row in rows:
        doc_id = row["document_id"]
        ord_i = int(row["ordinal"])
        content = str(row.get("content") or "").strip()
        if not content:
            continue
        meta = row.get("metadata") or {}
        is_title_cat = isinstance(meta, dict) and meta.get("category") == "Title"
        lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
        is_trailing_colon = bool(lines) and lines[-1].endswith(":") and len(lines[-1]) <= 180
        if (
            is_title_cat
            or _is_heading_only_text(content)
            or trailing_md_heading.search(content)
            or (len(lines) >= 2 and trailing_plain_heading.search(lines[-1]))
            or trailing_table_title.search(content)
            or is_trailing_colon
        ):
            ranges.append((doc_id, ord_i, ord_i + step))
    return ranges


def extract_text(raw) -> str:
    if isinstance(raw, str):
        return raw
    return "\n".join(
        block.get("text", "")
        for block in (raw or [])
        if isinstance(block, dict) and block.get("type") == "text"
    )


def format_sources_context(sources: list[dict]) -> str:
    """Format retrieved chunks for the LLM, surfacing structured table HTML when available."""
    blocks: list[str] = []
    seen_html: set[str] = set()
    for row in sources:
        meta = row.get("metadata") or {}
        if not isinstance(meta, dict):
            meta = {}
        parts = [f"Source: {meta.get('source', row['document_id'])}"]
        section_label = " > ".join(
            str(meta.get(key) or "").strip()
            for key in ("section", "subsection")
            if str(meta.get(key) or "").strip()
        )
        if section_label:
            parts.append(f"section: {section_label}")
        if meta.get("page") is not None:
            parts.append(f"page: {meta['page']}")
        if meta.get("figure") is not None:
            parts.append(f"figure: {meta['figure']}")
        if meta.get("start") is not None:
            parts.append(f"timestamp: {meta['start']}s")
        if meta.get("content_type"):
            parts.append(f"type: {meta['content_type']}")

        body = str(row.get("content") or "")
        raw_html = meta.get("text_as_html")
        if isinstance(raw_html, str) and "<table" in raw_html.lower():
            compact_html = raw_html.strip()
            # Deduplicate identical HTML duplicated across split TableChunk rows.
            if compact_html not in seen_html and len(compact_html) <= 4000:
                seen_html.add(compact_html)
                parts.append("format: html_table")
                body = f"{compact_html}\n{body}" if body and len(body) <= 600 else compact_html
        blocks.append(f"[{'; '.join(parts)}]\n{body}")
    return "\n\n".join(blocks)


def sanitize_public_sources(sources: list[dict], *, include_snippets: bool = True) -> list[dict]:
    """Strip internal owner/document identifiers and screen snippets through DLP before release."""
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
        label_check = validate_output_text(label, public_channel=True)
        if not label_check.allowed:
            label = "Document"
        else:
            label = label_check.text
        ordinal = int(row.get("ordinal") or 0)
        key = (label, ordinal)
        if key in seen_labels:
            continue
        seen_labels.add(key)
        page = next(
            (meta[k] for k in ("page", "page_label", "start") if meta.get(k) is not None),
            None,
        )
        entry: dict = {"source": label, "ordinal": ordinal}
        if include_snippets:
            raw_snippet = str(row.get("content") or "").strip()[:320]
            keep, safe_snippet = validate_citation_snippet(raw_snippet, public_channel=True)
            if not keep:
                # Drop snippet text completely when high-confidence secrets are detected.
                entry["snippet"] = ""
            else:
                entry["snippet"] = safe_snippet
        else:
            entry["snippet"] = ""
        if page is not None:
            entry["page"] = str(page)[:32]
        safe.append(entry)
    return safe


_INTERNAL_ASSET_TAG_RE = re.compile(r"\[Visual Asset(?::[^\]]*)?\]\s*", re.IGNORECASE)
_LEAKED_UI_ASSET_NOTE_RE = re.compile(
    r"\s*\*?\(\s*(?:note\s*:\s*)?[^)]*visual\s+asset[^)]*displayed[^)]*\)\*?\s*",
    re.IGNORECASE,
)


def _clean_internal_asset_tags(text: str, assets: list[dict]) -> str:
    """Strip internal `[Visual Asset: ...]` markers and leaked app-UI meta-notes anywhere in output."""
    if not text:
        return text
    cleaned = _INTERNAL_ASSET_TAG_RE.sub("", text)
    cleaned = _LEAKED_UI_ASSET_NOTE_RE.sub("\n\n", cleaned).strip()
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    if assets and (not cleaned or cleaned.startswith("(")):
        first = assets[0]
        label = str(first.get("title") or "the matching visual").strip()
        page = f" (page {first['page']})" if first.get("page") is not None else ""
        doc = str(first.get("document_name") or "").strip()
        doc_part = f" from {doc}" if doc else ""
        return f"Here is {label}{page}{doc_part}."
    return cleaned


def _check_reauthorization(
    reauthorize_fn: Callable[[str], bool] | None,
    stage: str,
) -> bool:
    """Fail-closed reauthorization gate evaluated before model dispatch and before delivery."""
    if reauthorize_fn is None:
        return True
    try:
        return bool(reauthorize_fn(stage))
    except Exception:
        logger.exception("Reauthorization check failed at stage=%s; denying fail-closed", stage)
        return False


_HINGLISH_MARKER_RE = re.compile(
    r"\b(kya|kaise|nahi|nahin|mein|hai|hain|agar|toh|chahiye|kitne|kitna|batao|kaun|kyun|kab|kahan|samjhao|dikhaye|dikhao|iska|iske|uska|uske|wali|wale)\b",
    re.IGNORECASE,
)


def _needs_turn1_rewrite(question: str) -> bool:
    """Run query normalization on turn 1 when configured globally, non-ASCII, or romanized non-English."""
    q = (question or "").strip()
    if not q:
        return False
    if get_settings().always_rewrite_turn1:
        return True
    if any(ord(ch) > 127 for ch in q):
        return True
    if _HINGLISH_MARKER_RE.search(q):
        return True
    return False


def extract_prf_terms(
    query: str,
    rows: list[dict],
    *,
    max_terms: int = 6,
    max_feedback_docs: int = 5,
) -> list[str]:
    """Select corpus-grounded feedback terms using RM3-inspired score-weighted TF*DF weighting.

    Ranks candidate terms from the top pseudo-relevant chunks by
    `sum_d(weight_d * P(t|d)) * (1 + log(df_t))`, excluding original query tokens and
    reusing `bm25_search.tokenize_bm25` (zero domain word lists).
    """
    if not rows or max_terms <= 0:
        return []
    from services.bm25_search import tokenize_bm25

    query_tokens = set(tokenize_bm25(query))
    feedback_rows = rows[:max(1, int(max_feedback_docs))]
    rm_scores: dict[str, float] = {}
    doc_freq: dict[str, int] = {}

    for row in feedback_rows:
        text = str(row.get("content") or "")
        tokens = tokenize_bm25(text)
        if not tokens:
            continue
        dl = len(tokens)
        # Weight each feedback doc using bounded similarity/rank proxy (RM3 feedback prior).
        dist = max(0.0, min(1.5, float(row.get("distance") if row.get("distance") is not None else 0.75)))
        doc_weight = max(0.1, 1.5 - dist)
        counts: dict[str, int] = {}
        for tok in tokens:
            if tok in query_tokens or (tok.isdigit() and len(tok) <= 1):
                continue
            counts[tok] = counts.get(tok, 0) + 1
        for tok, tf in counts.items():
            rm_scores[tok] = rm_scores.get(tok, 0.0) + doc_weight * (tf / dl)
            doc_freq[tok] = doc_freq.get(tok, 0) + 1

    if not rm_scores:
        return []
    ranked = sorted(
        rm_scores.items(),
        key=lambda kv: (kv[1] * (1.0 + math.log(doc_freq[kv[0]])), doc_freq[kv[0]], kv[0]),
        reverse=True,
    )
    return [tok for tok, _ in ranked[:max_terms]]


def prepare_context_with_queries(
    owner_id: UUID,
    question: str,
    thread_id: UUID | None,
    *,
    llm_model=None,
    recent_messages: list[dict] | None = None,
    authorized_doc_versions: dict[str, tuple[int, int]] | None = None,
    strict_provenance: bool = False,
) -> tuple[str, str, str, str | None, list[str]]:
    """Load bounded history, strip revoked assistant turns (F04), rewrite query + optional extra queries."""
    from rag_pipeline.Augmentation import (
        create_query_rewrite_prompt,
        escape_prompt_delimiters,
        format_conversation_history,
        parse_rewrite_with_queries,
    )

    if recent_messages is None:
        if not thread_id:
            if not _needs_turn1_rewrite(question):
                return "needs_rag", question, "No prior conversation.", None, []
            recent = []
            settings = get_settings()
        else:
            settings = get_settings()
            history_limit = max(2, settings.chat_history_turns + 1)
            from services.fetch_cache import fetch_cache

            recent = fetch_cache.fetch(
                namespace="chats",
                scope=owner_id,
                key=f"recent:{thread_id}:{history_limit}",
                loader=lambda: repository.get_recent_chat_messages(
                    owner_id, thread_id, limit=history_limit
                ),
            )
            if recent is None:
                raise HTTPException(404, "Chat thread not found")
    else:
        settings = get_settings()
        recent = list(recent_messages)

    # Exclude the latest user message if already persisted before invoking RAG.
    if recent and recent[-1]["role"] == "user" and (recent[-1].get("content") or "").strip() == question.strip():
        recent = recent[:-1]

    # F04: Strip any historical assistant message whose source provenance is missing or revoked.
    if authorized_doc_versions is not None or strict_provenance:
        recent = filter_authorized_history(
            recent,
            authorized_doc_versions,
            strict_missing=strict_provenance,
        )

    is_turn1 = not recent
    if is_turn1 and not _needs_turn1_rewrite(question):
        return "needs_rag", question, "No prior conversation.", None, []

    history_text = "No prior conversation." if is_turn1 else format_conversation_history(recent[-settings.chat_history_turns:])
    if llm_model is None:
        try:
            from services.models import llm
            llm_model = llm()
        except Exception:
            if is_turn1:
                return "needs_rag", question, history_text, None, []
            raise

    try:
        rewrite_prompt = create_query_rewrite_prompt().invoke({
            "history": escape_prompt_delimiters(history_text),
            "question": escape_prompt_delimiters(question),
        })
        raw_rewrite = generate_answer(llm_model, rewrite_prompt)
        intent, standalone_query, extra_queries = parse_rewrite_with_queries(raw_rewrite, question)
    except Exception:
        logger.warning("Query rewrite failed for thread %s; falling back to raw question", thread_id)
        return "needs_rag", question, history_text, None, []

    if is_turn1 and intent == "memory_only":
        # There is no prior assistant answer on turn 1 to restate.
        intent = "needs_rag"

    if not settings.multi_query_enabled:
        extra_queries = []

    rewritten_display = standalone_query if standalone_query.lower() != question.lower() else None
    return intent, standalone_query, history_text, rewritten_display, extra_queries


def load_and_prepare_context(
    owner_id: UUID,
    question: str,
    thread_id: UUID | None,
    *,
    llm_model=None,
    recent_messages: list[dict] | None = None,
    authorized_doc_versions: dict[str, tuple[int, int]] | None = None,
    strict_provenance: bool = False,
) -> tuple[str, str, str, str | None]:
    """Backward-compatible 4-tuple wrapper around `prepare_context_with_queries()`."""
    intent, standalone_query, history_text, rewritten_display, _ = prepare_context_with_queries(
        owner_id,
        question,
        thread_id,
        llm_model=llm_model,
        recent_messages=recent_messages,
        authorized_doc_versions=authorized_doc_versions,
        strict_provenance=strict_provenance,
    )
    return intent, standalone_query, history_text, rewritten_display


def _passes_retrieval_cutoff(row: dict, max_distance: float, min_bm25_score: float = 0.8) -> bool:
    """Keep dense semantic matches, strong cross-encoder hits, or meaningful Okapi BM25 lexical hits."""
    if float(row.get("distance") or 1.0) <= max_distance:
        return True
    rerank_score = row.get("rerank_score")
    if rerank_score is not None and float(rerank_score) >= 0.0:
        return True
    bm25_score = float(row.get("bm25_score") if row.get("bm25_score") is not None else (row.get("kw_score") or 0.0))
    return bm25_score >= min_bm25_score


def _log_retrieval_telemetry(
    *,
    doc_count: int,
    k: int,
    query_len: int,
    expand_context: bool,
    apply_cutoff: bool,
    raw_rows: list[dict],
    cutoff_dropped: int,
    returned_rows: list[dict],
    mode: str,
    pool_count: int | None = None,
    reranked: bool = False,
    prf_used: bool = False,
    q_count: int = 1,
) -> None:
    """Log metadata-only retrieval rankings; never log raw queries, chunk text, or secrets."""
    bm25_hits = sum(
        1 for r in raw_rows
        if float(r.get("bm25_score") if r.get("bm25_score") is not None else (r.get("kw_score") or 0.0)) > 0.0
    )
    top_candidates = [
        {
            "ord": int(r.get("ordinal") or 0),
            "dist": round(float(r.get("distance") or 0.0), 4),
            "bm25": round(float(r.get("bm25_score") if r.get("bm25_score") is not None else (r.get("kw_score") or 0.0)), 4),
            "rrf": round(float(r.get("rrf_score") or 0.0), 5),
            "rrk": round(float(r["rerank_score"]), 3) if r.get("rerank_score") is not None else None,
            "d_rnk": r.get("dense_rank"),
            "b_rnk": r.get("bm25_rank"),
        }
        for r in raw_rows[:min(len(raw_rows), 8)]
    ]
    effective_pool = len(raw_rows) if pool_count is None else int(pool_count)
    logger.info(
        "retrieval mode=%s docs=%d k=%d qlen=%d qcount=%d prf=%s expand=%s cutoff=%s "
        "pool=%d reranked=%s raw=%d bm25_hits=%d dropped=%d returned=%d top=%s",
        mode,
        doc_count,
        k,
        query_len,
        q_count,
        prf_used,
        expand_context,
        apply_cutoff,
        effective_pool,
        reranked,
        len(raw_rows),
        bm25_hits,
        cutoff_dropped,
        len(returned_rows),
        top_candidates,
    )


def _attach_ambient_chunks(
    owner_id: UUID,
    rows: list[dict],
    document_ids: list[UUID],
    *,
    max_context_chars: int,
    public_only: bool,
) -> list[dict]:
    """Append bounded non-duplicate glossary + intro (`ordinal=0`) chunks without crowding top-k hits."""
    settings = get_settings()
    if not getattr(settings, "ambient_context_enabled", False) or int(getattr(settings, "ambient_max_chars", 0)) <= 0 or not document_ids:
        return rows
    ambient_budget = min(int(getattr(settings, "ambient_max_chars", 0)), max(0, int(max_context_chars) // 4))
    if ambient_budget <= 0:
        return rows
    try:
        ambient_rows = repository.get_ambient_chunks(
            owner_id,
            document_ids,
            public_only=public_only,
        )
    except Exception as exc:
        logger.warning("Ambient chunk lookup skipped (%s)", type(exc).__name__)
        return rows
    if not ambient_rows:
        return rows

    seen = {(str(r["document_id"]), int(r["ordinal"])) for r in rows}
    used_total = sum(len(str(r.get("content") or "")) for r in rows)
    used_ambient = 0
    out = list(rows)
    for item in ambient_rows:
        key = (str(item["document_id"]), int(item["ordinal"]))
        if key in seen:
            continue
        clen = len(str(item.get("content") or ""))
        if used_ambient + clen > ambient_budget or used_total + clen > max_context_chars:
            continue
        seen.add(key)
        out.append(item)
        used_ambient += clen
        used_total += clen
    return out


def retrieve_chunks(
    owner_id: UUID,
    search_query: str,
    document_ids: list[UUID],
    k: int,
    *,
    apply_cutoff: bool = True,
    max_context_chars: int = 16000,
    public_only: bool = False,
    expand_context: bool = True,
    extra_queries: list[str] | None = None,
) -> list[dict]:
    from services.models import embedding_lock, embeddings

    if not document_ids:
        return []

    # For exhaustive list/summary queries on compact docs, top-k vector search
    # cannot guarantee completeness; return all authorized chunks in order.
    if expand_context and is_exhaustive_query(search_query):
        try:
            full_rows = repository.get_all_document_chunks_if_small(
                owner_id,
                document_ids,
                max_total_chars=max_context_chars,
                public_only=public_only,
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        if full_rows:
            _log_retrieval_telemetry(
                doc_count=len(document_ids),
                k=k,
                query_len=len(search_query or ""),
                expand_context=expand_context,
                apply_cutoff=apply_cutoff,
                raw_rows=full_rows,
                cutoff_dropped=0,
                returned_rows=full_rows,
                mode="exhaustive_compact",
            )
            return full_rows

    settings = get_settings()
    use_reranker = bool(getattr(settings, "reranker_enabled", False))
    pool_limit = max(k, int(getattr(settings, "reranker_candidate_pool", 24))) if use_reranker else k

    # Build deduplicated query list (extra_queries only used for answer-generation context).
    query_list: list[str] = [search_query]
    if expand_context and extra_queries and getattr(settings, "multi_query_enabled", True):
        seen_q = {search_query.strip().lower()}
        for eq in extra_queries:
            clean_eq = str(eq or "").strip()
            if clean_eq and clean_eq.lower() not in seen_q:
                seen_q.add(clean_eq.lower())
                query_list.append(clean_eq)
                if len(query_list) >= 3:
                    break

    def _run_search_for(q_text: str) -> list[dict]:
        with embedding_lock:
            vec = embeddings().embed_query(q_text)
        try:
            return repository.search_chunks(
                owner_id,
                vec,
                document_ids,
                pool_limit,
                query_text=q_text,
                public_only=public_only,
            )
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    ranked_lists: list[list[dict]] = []
    for q_text in query_list:
        res = _run_search_for(q_text)
        if res:
            ranked_lists.append(res)

    if not ranked_lists:
        _log_retrieval_telemetry(
            doc_count=len(document_ids),
            k=k,
            query_len=len(search_query or ""),
            expand_context=expand_context,
            apply_cutoff=apply_cutoff,
            raw_rows=[],
            cutoff_dropped=0,
            returned_rows=[],
            mode="hybrid",
            q_count=len(query_list),
        )
        return []

    if len(ranked_lists) > 1:
        from core.rrf import DEFAULT_RRF_K, reciprocal_rank_fusion

        rows = reciprocal_rank_fusion(ranked_lists, k=DEFAULT_RRF_K, limit=pool_limit)
    else:
        rows = ranked_lists[0]

    # Layer 3b: Conditional RM3-inspired Pseudo-Relevance Feedback (Pass 2) when Pass 1 is low-confidence.
    prf_used = False
    if expand_context and getattr(settings, "prf_enabled", False) and rows:
        best_dist = min(float(r.get("distance") if r.get("distance") is not None else 1.0) for r in rows)
        if best_dist > float(getattr(settings, "prf_trigger_distance", 0.45)):
            prf_terms = extract_prf_terms(
                search_query,
                rows,
                max_terms=int(getattr(settings, "prf_max_terms", 6)),
            )
            if prf_terms:
                prf_query = f"{search_query} {' '.join(prf_terms)}"
                pass2_rows = _run_search_for(prf_query)
                if pass2_rows:
                    from core.rrf import DEFAULT_RRF_K, reciprocal_rank_fusion

                    rows = reciprocal_rank_fusion(
                        [rows, pass2_rows],
                        k=DEFAULT_RRF_K,
                        limit=pool_limit,
                    )
                    prf_used = True

    pool_count = len(rows)
    reranked = False
    if use_reranker and len(rows) > 1:
        try:
            from services.models import rerank as _rerank

            rows = _rerank(search_query, rows, limit=k)
            reranked = any(r.get("rerank_score") is not None for r in rows)
        except Exception as exc:
            logger.warning("Reranker step skipped (%s); using RRF order", type(exc).__name__)
            rows = rows[:k]
    else:
        rows = rows[:k]

    raw_rows = list(rows)
    cutoff_dropped = 0
    if apply_cutoff:
        max_distance = get_settings().max_retrieval_distance
        rows = [row for row in raw_rows if _passes_retrieval_cutoff(row, max_distance)]
        cutoff_dropped = len(raw_rows) - len(rows)
        if not rows:
            _log_retrieval_telemetry(
                doc_count=len(document_ids),
                k=k,
                query_len=len(search_query or ""),
                expand_context=expand_context,
                apply_cutoff=apply_cutoff,
                raw_rows=raw_rows,
                cutoff_dropped=cutoff_dropped,
                returned_rows=[],
                mode="hybrid",
                pool_count=pool_count,
                reranked=reranked,
            )
            return []

    # Source Search presents ranked matches, not the expanded context assembled
    # for answer generation. Neighbors must not displace the strongest hits.
    if not expand_context:
        _log_retrieval_telemetry(
            doc_count=len(document_ids),
            k=k,
            query_len=len(search_query or ""),
            expand_context=expand_context,
            apply_cutoff=apply_cutoff,
            raw_rows=raw_rows,
            cutoff_dropped=cutoff_dropped,
            returned_rows=rows,
            mode="hybrid",
            pool_count=pool_count,
            reranked=reranked,
        )
        return rows

    # Attach continuation chunk(s) only for orphan/trailing-heading hits, preserving rank order.
    expanded_ranges = build_neighbor_expansion_ranges(rows)
    if expanded_ranges:
        neighbor_rows = repository.get_chunks_by_ranges(
            owner_id,
            expanded_ranges,
            public_only=public_only,
        )
        neighbors_by_doc: dict[str, dict[int, dict]] = {}
        for nr in neighbor_rows:
            neighbors_by_doc.setdefault(str(nr["document_id"]), {})[int(nr["ordinal"])] = nr
        seen: set[tuple[str, int]] = set()
        merged: list[dict] = []
        used_chars = 0

        def _append_if_room(item: dict) -> bool:
            nonlocal used_chars
            key = (str(item["document_id"]), int(item["ordinal"]))
            if key in seen:
                return True
            clen = len(str(item.get("content") or ""))
            if merged and used_chars + clen > max_context_chars:
                return False
            seen.add(key)
            merged.append(item)
            used_chars += clen
            return True

        # Keep ranked hits in relevance order; insert a heading's continuation right after it.
        expand_set = {(str(d), int(lo)) for d, lo, _ in expanded_ranges}
        for r in rows:
            if not _append_if_room(r):
                break
            doc_key = str(r["document_id"])
            ord_i = int(r["ordinal"])
            if (doc_key, ord_i) in expand_set:
                cont = neighbors_by_doc.get(doc_key, {}).get(ord_i + 1)
                if cont is not None:
                    _append_if_room(cont)
        merged = _attach_ambient_chunks(
            owner_id,
            merged,
            document_ids,
            max_context_chars=max_context_chars,
            public_only=public_only,
        )
        _log_retrieval_telemetry(
            doc_count=len(document_ids),
            k=k,
            query_len=len(search_query or ""),
            expand_context=expand_context,
            apply_cutoff=apply_cutoff,
            raw_rows=raw_rows,
            cutoff_dropped=cutoff_dropped,
            returned_rows=merged,
            mode="hybrid_expanded",
            pool_count=pool_count,
            reranked=reranked,
            prf_used=prf_used,
            q_count=len(query_list),
        )
        return merged

    # Enforce max_context_chars even when no neighbor expansion ranges triggered.
    bounded: list[dict] = []
    used_chars = 0
    for r in rows:
        clen = len(str(r.get("content") or ""))
        if bounded and used_chars + clen > max_context_chars:
            break
        bounded.append(r)
        used_chars += clen

    bounded = _attach_ambient_chunks(
        owner_id,
        bounded,
        document_ids,
        max_context_chars=max_context_chars,
        public_only=public_only,
    )
    _log_retrieval_telemetry(
        doc_count=len(document_ids),
        k=k,
        query_len=len(search_query or ""),
        expand_context=expand_context,
        apply_cutoff=apply_cutoff,
        raw_rows=raw_rows,
        cutoff_dropped=cutoff_dropped,
        returned_rows=bounded,
        mode="hybrid",
        pool_count=pool_count,
        reranked=reranked,
        prf_used=prf_used,
        q_count=len(query_list),
    )
    return bounded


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


_TRANSIENT_LLM_MARKERS = (
    "503",
    "429",
    "500",
    "502",
    "504",
    "unavailable",
    "resource_exhausted",
    "deadline_exceeded",
    "high demand",
    "overloaded",
    "rate limit",
    "quota",
    "temporarily",
)

BUSY_MODEL_MESSAGE = (
    "The AI model is temporarily experiencing high demand. "
    "Please try again in a few seconds."
)


def _is_transient_llm_error(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if status in {429, 500, 502, 503, 504}:
        return True
    msg = str(exc).lower()
    return any(marker in msg for marker in _TRANSIENT_LLM_MARKERS)


def _call_llm_once(model_obj, prompt, *, stream: bool) -> str:
    if stream and hasattr(model_obj, "stream"):
        parts: list[str] = []
        for chunk in model_obj.stream(prompt):
            text = extract_text(getattr(chunk, "content", chunk))
            if text:
                parts.append(text)
        return "".join(parts)
    return extract_text(generate_answer(model_obj, prompt))


def _invoke_llm_with_resilience(primary_llm, prompt, *, stream: bool) -> str:
    """Retry transient 503/429 spikes with backoff + jitter, then fail over to GEMINI_FALLBACK_MODELS."""
    import random
    import time

    from services import models

    candidates: list[tuple[str, object, int]] = [("primary", primary_llm, 2)]
    for fb_name, fb_model in models.fallback_llms():
        candidates.append((fb_name, fb_model, 1))

    last_exc: Exception | None = None
    for label, model_obj, retries in candidates:
        for attempt in range(retries + 1):
            try:
                return _call_llm_once(model_obj, prompt, stream=stream)
            except GeneratorExit:
                raise
            except Exception as exc:
                last_exc = exc
                if not _is_transient_llm_error(exc):
                    raise
                if attempt < retries:
                    delay = (0.6 * (2 ** attempt)) + random.uniform(0.05, 0.35)
                    logger.warning(
                        "Transient LLM error on model=%s attempt=%d/%d (%s); retrying in %.2fs",
                        label,
                        attempt + 1,
                        retries + 1,
                        type(exc).__name__,
                        delay,
                    )
                    time.sleep(delay)
                else:
                    logger.warning(
                        "Model=%s exhausted %d attempt(s) on transient error (%s); trying next fallback if configured",
                        label,
                        retries + 1,
                        type(exc).__name__,
                    )
    assert last_exc is not None
    raise last_exc


def _answer_provenance(sources, assets, versions):
    rows = list(sources)
    for asset in assets:
        doc_id = str(asset["document_id"])
        if doc_id not in versions:
            raise HTTPException(409, "Document changed during retrieval")
        content, policy = versions[doc_id]
        rows.append({"document_id": doc_id, "content_version": content, "policy_version": policy})
    return build_source_provenance(rows)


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
    public_channel: bool = False,
    reauthorize_fn: Callable[[str], bool] | None = None,
) -> dict:
    """Execute full synchronous Conversational RAG turn with fail-closed validation gates."""
    from services.models import llm

    if get_settings().generation_kill_switch:
        raise HTTPException(503, "Answer generation is temporarily paused")

    if not _check_reauthorization(reauthorize_fn, "before_prepare"):
        return {
            "answer": SAFE_UNAVAILABLE_MESSAGE,
            "sources": [],
            "rewritten_query": None,
            "intent": "denied",
            "blocked": True,
        }

    try:
        llm_model = llm()
    except HTTPException:
        raise
    except Exception:
        logger.exception("LLM initialization failed")
        raise HTTPException(503, "Model provider is not configured") from None

    versions = repository.get_document_versions_map(owner_id, document_ids) if document_ids else {}
    intent, standalone_query, history_text, rewritten_display, extra_queries = prepare_context_with_queries(
        owner_id,
        question,
        thread_id,
        llm_model=llm_model,
        recent_messages=recent_messages,
        authorized_doc_versions=versions,
        strict_provenance=True,
    )

    if intent == "needs_rag":
        if not document_ids:
            return {
                "answer": empty_message,
                "sources": [],
                "assets": [],
                "source_provenance": [{"kind": "no_source"}],
                "rewritten_query": rewritten_display,
                "intent": intent,
            }
        sources = retrieve_chunks(
            owner_id,
            standalone_query,
            document_ids,
            k,
            apply_cutoff=True,
            public_only=public_channel,
            extra_queries=extra_queries,
        )
        if not sources:
            fallback_assets: list[dict] = []
            try:
                from services.asset_service import collect_and_sign_assets, is_visual_query

                if is_visual_query(standalone_query) or is_visual_query(question):
                    fallback_assets = collect_and_sign_assets(
                        owner_id,
                        standalone_query,
                        [],
                        document_ids,
                        public_only=public_channel,
                        raw_query=question,
                    )
            except Exception:
                logger.warning("Visual asset fallback lookup failed", exc_info=True)
            if not fallback_assets:
                return {
                    "answer": empty_message,
                    "sources": [],
                    "assets": [],
                    "source_provenance": [{"kind": "no_source"}],
                    "rewritten_query": rewritten_display,
                    "intent": intent,
                }
            asset_list_desc = ", ".join(
                f"{a['title']}" + (f" (page {a['page']})" if a.get("page") is not None else "")
                for a in fallback_assets
            )
            return {
                "answer": f"Here are the matching visual assets found in the selected documents: {asset_list_desc}.",
                "sources": [],
                "assets": fallback_assets,
                "source_provenance": _answer_provenance([], fallback_assets, versions),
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

    if not _check_reauthorization(reauthorize_fn, "before_dispatch"):
        return {
            "answer": SAFE_UNAVAILABLE_MESSAGE,
            "sources": [],
            "assets": [],
            "rewritten_query": None,
            "intent": "denied",
            "blocked": True,
        }

    prompt = _build_augmented_prompt(context, question, history_text, system_instructions)
    try:
        raw_answer = _invoke_llm_with_resilience(llm_model, prompt, stream=False)
    except Exception as exc:
        logger.exception("Answer generation failed")
        if _is_transient_llm_error(exc):
            raise HTTPException(503, BUSY_MODEL_MESSAGE) from None
        raise HTTPException(502, "Model provider failed; retry or inspect provider quota") from None

    validation = validate_output_text(raw_answer, public_channel=public_channel)
    if not _check_reauthorization(reauthorize_fn, "before_delivery"):
        return {
            "answer": SAFE_UNAVAILABLE_MESSAGE,
            "sources": [],
            "assets": [],
            "rewritten_query": None,
            "intent": "denied",
            "blocked": True,
        }

    if not validation.allowed:
        return {
            "answer": validation.text,
            "sources": [],
            "assets": [],
            "rewritten_query": None,
            "intent": intent,
            "blocked": True,
        }

    matched_assets: list[dict] = []
    if intent == "needs_rag" and document_ids:
        try:
            from services.asset_service import collect_and_sign_assets

            matched_assets = collect_and_sign_assets(
                owner_id,
                standalone_query,
                sources,
                document_ids,
                public_only=public_channel,
                raw_query=question,
            )
        except Exception:
            logger.warning("Asset signing failed; returning answer without visual attachments", exc_info=True)

    prov = _answer_provenance(sources, matched_assets, versions)
    if not prov and intent == "chitchat":
        prov = [{"kind": "no_source"}]
    answer_text = _clean_internal_asset_tags(validation.text, matched_assets)
    return {
        "answer": answer_text,
        "sources": sources,
        "assets": matched_assets,
        "source_provenance": prov,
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
    public_channel: bool = True,
    reauthorize_fn: Callable[[str], bool] | None = None,
) -> Iterator[tuple[str, dict | str]]:
    """Yield SSE events WITHOUT releasing answer tokens or citations prior to validation.

    Security invariant (F02 / T3):
    - Only content-free `'progress'` events are emitted before generation completes.
    - Full answer text is privately buffered, screened by the fail-closed DLP/output gate,
      citations are sanitized, and live authorization is re-checked before ANY `'meta'`,
      `'token'`, or `'done'` event is yielded.
    - Provider failures, DLP blocks, or revoked access emit ZERO answer/citation bytes.
    """
    from services.models import llm

    if get_settings().generation_kill_switch:
        yield "error", {"detail": "The assistant is temporarily paused. Please try again later."}
        return

    if not _check_reauthorization(reauthorize_fn, "before_prepare"):
        yield "error", {"detail": SAFE_UNAVAILABLE_MESSAGE}
        return

    try:
        llm_model = llm()
    except HTTPException as exc:
        yield "error", {"detail": str(exc.detail)}
        return
    except Exception:
        logger.exception("LLM initialization failed during widget stream")
        yield "error", {"detail": "Model provider is currently unavailable."}
        return

    yield "progress", {"stage": "retrieving"}
    versions = repository.get_document_versions_map(owner_id, document_ids) if document_ids else {}
    intent, standalone_query, history_text, rewritten_display, extra_queries = prepare_context_with_queries(
        owner_id,
        question,
        thread_id,
        llm_model=llm_model,
        recent_messages=recent_messages,
        authorized_doc_versions=versions,
        strict_provenance=True,
    )

    if intent == "needs_rag":
        if not document_ids:
            if not _check_reauthorization(reauthorize_fn, "before_delivery"):
                yield "error", {"detail": SAFE_UNAVAILABLE_MESSAGE}
                return
            yield "meta", {"sources": [], "intent": intent}
            yield "token", empty_message
            yield "done", {"answer": empty_message, "sources": [], "source_provenance": [{"kind": "no_source"}], "intent": intent}
            return
        try:
            sources = retrieve_chunks(
                owner_id,
                standalone_query,
                document_ids,
                k,
                apply_cutoff=True,
                public_only=public_channel,
                extra_queries=extra_queries,
            )
        except HTTPException as exc:
            yield "error", {"detail": str(exc.detail)}
            return
        except Exception:
            logger.exception("Widget retrieval failed")
            yield "error", {"detail": "Knowledge base lookup failed. Please try again."}
            return
        if not sources:
            fallback_assets: list[dict] = []
            try:
                from services.asset_service import collect_and_sign_assets, is_visual_query

                if is_visual_query(standalone_query) or is_visual_query(question):
                    fallback_assets = collect_and_sign_assets(
                        owner_id,
                        standalone_query,
                        [],
                        document_ids,
                        public_only=public_channel,
                        raw_query=question,
                    )
            except Exception:
                logger.warning("Visual asset fallback lookup failed during stream", exc_info=True)
            if not _check_reauthorization(reauthorize_fn, "before_delivery"):
                yield "error", {"detail": SAFE_UNAVAILABLE_MESSAGE}
                return
            if not fallback_assets:
                yield "meta", {"sources": [], "intent": intent}
                yield "token", empty_message
                yield "done", {"answer": empty_message, "sources": [], "source_provenance": [{"kind": "no_source"}], "intent": intent}
                return
            asset_list_desc = ", ".join(
                f"{a['title']}" + (f" (page {a['page']})" if a.get("page") is not None else "")
                for a in fallback_assets
            )
            msg = f"Here are the matching visuals from your documents: {asset_list_desc}."
            yield "meta", {"sources": [], "assets": fallback_assets, "intent": intent}
            yield "token", msg
            yield "done", {"answer": msg, "sources": [], "assets": fallback_assets, "source_provenance": _answer_provenance([], fallback_assets, versions), "intent": intent}
            return
        context = format_sources_context(sources)
    else:
        sources = []
        context = (
            "No new document retrieval was performed for this turn because the user is "
            "referring to the existing conversation or sending a brief conversational reply."
        )

    if not _check_reauthorization(reauthorize_fn, "before_dispatch"):
        yield "error", {"detail": SAFE_UNAVAILABLE_MESSAGE}
        return

    yield "progress", {"stage": "generating"}
    prompt = _build_augmented_prompt(context, question, history_text, system_instructions)
    try:
        full_answer = _invoke_llm_with_resilience(llm_model, prompt, stream=True).strip() or empty_message
    except GeneratorExit:
        raise
    except Exception as exc:
        logger.exception("Streaming answer generation failed")
        detail = BUSY_MODEL_MESSAGE if _is_transient_llm_error(exc) else "The assistant encountered an error generating a response. Please retry."
        yield "error", {"detail": detail}
        return

    yield "progress", {"stage": "validating"}
    validation = validate_output_text(full_answer, public_channel=public_channel)
    if not _check_reauthorization(reauthorize_fn, "before_delivery"):
        yield "error", {"detail": SAFE_UNAVAILABLE_MESSAGE}
        return

    if not validation.allowed:
        yield "error", {"detail": validation.text}
        return

    safe_sources = sanitize_public_sources(sources) if public_channel else sources
    safe_assets: list[dict] = []
    if intent == "needs_rag" and document_ids:
        try:
            from services.asset_service import collect_and_sign_assets

            safe_assets = collect_and_sign_assets(
                owner_id,
                standalone_query,
                sources,
                document_ids,
                public_only=public_channel,
                raw_query=question,
            )
        except Exception:
            logger.warning("Asset signing failed during stream; continuing without attachments", exc_info=True)
    approved_answer = _clean_internal_asset_tags(validation.text, safe_assets)
    yield "meta", {
        "sources": safe_sources,
        "assets": safe_assets,
        "intent": intent,
        "rewritten_query": None if public_channel else rewritten_display,
    }
    yield "token", approved_answer
    prov = _answer_provenance(sources, safe_assets, versions)
    if not prov and intent == "chitchat":
        prov = [{"kind": "no_source"}]
    yield "done", {
        "answer": approved_answer,
        "sources": safe_sources,
        "assets": safe_assets,
        "source_provenance": prov,
        "intent": intent,
    }
