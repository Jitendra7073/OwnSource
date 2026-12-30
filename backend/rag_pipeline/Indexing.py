"""Load transcripts with timestamps, chunk elements via Unstructured `chunk_by_title`, and create embeddings."""

from functools import lru_cache
import logging
import os
import re

from langchain_core.documents import Document
from scripts.prewarm_models import MODEL_REVISIONS
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter
from youtube_transcript_api import YouTubeTranscriptApi

from services.embedding_batches import build_embedding_prefix

logger = logging.getLogger(__name__)

# Matches chunks.embedding vector(384) schema & HNSW index with zero migration downtime.
# For multilingual/enterprise upgrades requiring re-indexing, set EMBEDDING_MODEL_NAME=BAAI/bge-m3
# and EMBEDDING_DIM=1024 alongside a vector(1024) schema migration.
EMBEDDING_MODEL_NAME = (
    os.getenv("EMBEDDING_MODEL_NAME", "sentence-transformers/all-MiniLM-L6-v2").strip()
    or "sentence-transformers/all-MiniLM-L6-v2"
)
# all-MiniLM-L6-v2 silently truncates beyond 256 wordpiece tokens (including [CLS]/[SEP]).
MAX_EMBEDDING_TOKENS = 220 if "minilm" in EMBEDDING_MODEL_NAME.lower() else 512
_MINILM_CONTENT_TOKEN_CEILING = 250 if "minilm" in EMBEDDING_MODEL_NAME.lower() else 1024

_MAJOR_HEADING_RE = re.compile(
    r"^(?:#\s+(.+)|([IVXLC]{1,6}\.\s+[A-Z][A-Z0-9\s&/\-:,]{2,70})|(REFERENCES|BIBLIOGRAPHY|APPENDIX|ACKNOWLEDG(?:E)?MENTS|ABSTRACT|CONCLUSION))\s*$"
)
_SUB_HEADING_RE = re.compile(
    r"^(?:#{2,4}\s+(.+)|([A-Z]\.\s+[A-Z][A-Za-z0-9\s&/\-:]{2,75}))\s*$"
)


def load_transcript_documents(video_id, *, window_chars: int = 750) -> list[Document]:
    """Load YouTube transcript grouped into timestamped Documents so citations keep `start`/`end`."""
    transcript_list = YouTubeTranscriptApi().fetch(video_id)
    docs: list[Document] = []
    buf: list[str] = []
    buf_len = 0
    win_start: float | None = None
    win_end: float = 0.0

    for item in transcript_list:
        text = str(getattr(item, "text", "") or "").strip()
        if not text:
            continue
        start = float(getattr(item, "start", 0.0) or 0.0)
        duration = float(getattr(item, "duration", 0.0) or 0.0)
        if win_start is None:
            win_start = start
        buf.append(text)
        buf_len += len(text) + 1
        win_end = max(win_end, start + duration)
        if buf_len >= window_chars:
            docs.append(
                Document(
                    page_content=" ".join(buf),
                    metadata={
                        "start": int(win_start),
                        "end": int(win_end),
                        "content_type": "transcript",
                    },
                )
            )
            buf = []
            buf_len = 0
            win_start = None
            win_end = 0.0

    if buf and win_start is not None:
        docs.append(
            Document(
                page_content=" ".join(buf),
                metadata={
                    "start": int(win_start),
                    "end": int(win_end),
                    "content_type": "transcript",
                },
            )
        )
    return docs


def create_embeddings():
    return HuggingFaceEmbeddings(
        model_name=EMBEDDING_MODEL_NAME,
        model_kwargs={"device": "cpu", "revision": MODEL_REVISIONS.get(EMBEDDING_MODEL_NAME)},
        show_progress=False,
        encode_kwargs={"normalize_embeddings": True},
    )


@lru_cache(maxsize=1)
def _embedding_token_len():
    """Return a tokenizer-based length function matching MiniLM, or None if unavailable offline."""
    try:
        from transformers import AutoTokenizer

        tokenizer = AutoTokenizer.from_pretrained(EMBEDDING_MODEL_NAME, revision=MODEL_REVISIONS.get(EMBEDDING_MODEL_NAME))
        return lambda text: len(tokenizer.encode(text, add_special_tokens=False, truncation=False))
    except Exception:
        logger.warning("Could not load tokenizer for %s; falling back to char-bounded chunking", EMBEDDING_MODEL_NAME)
        return None


def _clean_chunk_meta(metadata: dict) -> dict:
    """Strip transient Unstructured staging payloads before persisting chunk metadata."""
    return {
        k: v for k, v in (metadata or {}).items()
        if k not in {"unstructured_element", "orig_elements", "coordinates"}
        and v is not None
    }


def _extract_section_from_chunk(unstructured_chunk, fallback_section: str = "") -> str:
    """Read the leading/active `Title` element text from Unstructured `orig_elements`."""
    meta = getattr(unstructured_chunk, "metadata", None)
    orig = getattr(meta, "orig_elements", None) if meta is not None else None
    if orig:
        for el in orig:
            if str(getattr(el, "category", "") or "") == "Title":
                title = str(getattr(el, "text", "") or "").strip()
                if title:
                    return title[:120]
    return fallback_section


def _documents_to_elements(docs: list[Document]):
    """Rehydrate LangChain Documents into native Unstructured Element objects."""
    from unstructured.partition.md import partition_md
    from unstructured.partition.text import partition_text
    from unstructured.staging.base import elements_from_dicts

    elements = []
    for doc in docs:
        raw_el = (doc.metadata or {}).get("unstructured_element")
        if isinstance(raw_el, dict):
            elements.extend(elements_from_dicts([raw_el]))
            continue
        text = str(doc.page_content or "").strip()
        if not text:
            continue
        fmt = str((doc.metadata or {}).get("format") or "").lower()
        if fmt in {".md", ".markdown"} or "#" in text:
            parsed = partition_md(text=text)
        else:
            parsed = partition_text(text=text)
        # Preserve caller metadata (page/start/end/content_type) on partitioned elements.
        for el in parsed:
            el_meta = getattr(el, "metadata", None)
            if el_meta is not None:
                page = (doc.metadata or {}).get("page")
                if page is not None and getattr(el_meta, "page_number", None) is None:
                    el_meta.page_number = page
        elements.extend(parsed)
    return elements


def _update_section_hierarchy(text: str, section: str, subsection: str) -> tuple[str, str]:
    """Detect major/sub headings inside chunk text so `section` and `subsection` stay accurate."""
    cur_sec, cur_sub = section, subsection
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or len(line) > 100 or line.endswith("."):
            continue
        if line.startswith("# "):
            cur_sec = line.lstrip("#").strip()[:120]
            cur_sub = ""
            continue
        if line.startswith("##"):
            cur_sub = line.lstrip("#").strip()[:120]
            continue
        if _MAJOR_HEADING_RE.match(line):
            cur_sec = line[:120]
            cur_sub = ""
            continue
        if _SUB_HEADING_RE.match(line):
            cur_sub = line[:120]
    return cur_sec, cur_sub


def _is_orphan_heading(text: str) -> bool:
    """True when a chunk holds only a heading/title line with no body content."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return True
    if all(ln.startswith("#") for ln in lines):
        return True
    if len(lines) == 1 and len(lines[0]) <= 80 and not lines[0].endswith((".", "?", "!")):
        line = lines[0]
        if _MAJOR_HEADING_RE.match(line) or _SUB_HEADING_RE.match(line):
            return True
        if re.match(r"^(?:[IVXLC]+\.|[A-Z]\.|\d+(?:\.\d+)*[.)]?)\s+\S+", line):
            return True
    return False


def _trim_leading_midword_overlap(prev_text: str, cur_text: str) -> str:
    """If character-level overlap cut mid-word, drop only the already-duplicated partial word prefix."""
    if not prev_text or not cur_text:
        return cur_text
    max_ov = min(len(prev_text), len(cur_text), 250)
    for k in range(max_ov, 14, -1):
        prefix = cur_text[:k]
        if prev_text.endswith(prefix):
            cut_pos = len(prev_text) - k
            if cut_pos > 0 and prev_text[cut_pos - 1].isalnum():
                # Advance past the partial word fragment that is already intact in `prev_text`.
                m = re.search(r"\s+", cur_text)
                if m and m.start() < k:
                    trimmed = cur_text[m.end():].lstrip()
                    if trimmed:
                        return trimmed
            return cur_text
    return cur_text


def _merge_orphan_headings(chunks: list[Document], *, max_chars: int) -> list[Document]:
    """Fold standalone heading-only chunks into the next chunk (or previous if trailing)."""
    if len(chunks) <= 1:
        return chunks
    merged: list[Document] = []
    i = 0
    while i < len(chunks):
        cur = chunks[i]
        if _is_orphan_heading(cur.page_content):
            if i + 1 < len(chunks):
                nxt = chunks[i + 1]
                combined = f"{cur.page_content.strip()}\n\n{nxt.page_content.strip()}"
                if len(combined) <= max_chars + 120:
                    chunks[i + 1] = Document(page_content=combined, metadata=dict(nxt.metadata))
                    i += 1
                    continue
            elif merged:
                prev = merged[-1]
                combined = f"{prev.page_content.strip()}\n\n{cur.page_content.strip()}"
                if len(combined) <= max_chars + 120:
                    merged[-1] = Document(page_content=combined, metadata=dict(prev.metadata))
                    i += 1
                    continue
        merged.append(cur)
        i += 1
    return merged


def _split_oversized_for_minilm(chunk: Document, *, measure, max_size: int, overlap: int) -> list[Document]:
    """Safety net so dense chunks (tables/URLs/code/diagrams) never silently truncate past MiniLM's window."""
    prefix = build_embedding_prefix(chunk.metadata)
    prefix_tokens = measure(f"[{prefix}]\n") if prefix else 0
    body_max = max(64, min(max_size, _MINILM_CONTENT_TOKEN_CEILING - prefix_tokens))
    if measure(chunk.page_content) <= body_max:
        return [chunk]
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=body_max,
        chunk_overlap=min(overlap, body_max // 3),
        length_function=measure,
        separators=["\n\n", "\n| ", "\n- ", "\n", ". ", " ", ""],
    )
    parts = splitter.split_documents([chunk])
    # Keep `text_as_html` only on the first split part so table HTML isn't duplicated N times.
    if len(parts) > 1 and "text_as_html" in (parts[0].metadata or {}):
        for p in parts[1:]:
            p.metadata.pop("text_as_html", None)
    return parts


def split_document_for_embedding(doc: Document, *, chunk_size: int = 800, chunk_overlap: int = 120) -> list[Document]:
    """Bound any standalone document (e.g., visual asset descriptions) inside the embedder token budget."""
    token_len = _embedding_token_len()
    if token_len is None:
        return [doc]
    max_tokens = max(64, min(MAX_EMBEDDING_TOKENS, int(chunk_size) // 4))
    overlap_tokens = max(0, min(max_tokens // 3, int(chunk_overlap) // 4))
    return _split_oversized_for_minilm(doc, measure=token_len, max_size=max_tokens, overlap=overlap_tokens)


def chunk_documents(documents, chunk_size=800, chunk_overlap=120):
    """Chunk documents using Unstructured `chunk_by_title` while staying inside the embedder token budget.

    Groups consecutive document elements under their section/subsection hierarchy,
    keeps tables intact when possible, trims mid-word leading overlap fragments,
    preserves `page`/`section`/`subsection`/`category` provenance, and merges
    standalone orphan heading chunks.
    """
    from unstructured.chunking.title import chunk_by_title

    if not documents:
        return []

    raw_size = int(chunk_size)
    max_chars_cap = 800 if "minilm" in EMBEDDING_MODEL_NAME.lower() else 1600
    max_chars = max(200, min(max_chars_cap, raw_size))
    if raw_size > max_chars_cap:
        logger.info(
            "Clamping chunk_size=%d to %d chars for embedding model %s",
            raw_size,
            max_chars_cap,
            EMBEDDING_MODEL_NAME,
        )
    new_after_chars = max(120, int(max_chars * 0.8))
    combine_under_chars = max(50, int(max_chars * 0.25))
    overlap_chars = max(0, min(max_chars // 4, int(chunk_overlap)))

    token_len = _embedding_token_len()
    if token_len is not None:
        max_tokens = max(64, min(MAX_EMBEDDING_TOKENS, raw_size // 4))
        overlap_tokens = max(0, min(max_tokens // 3, int(chunk_overlap) // 4))
        measure = lru_cache(maxsize=4096)(token_len)
    else:
        max_tokens = max_chars
        overlap_tokens = overlap_chars
        measure = None

    # Group elements per logical document (and transcript window when `start` is set)
    # so `chunk_by_title` never merges across two files or loses timestamp provenance.
    grouped: dict[tuple[str, str, str], list[Document]] = {}
    for doc in documents:
        meta = doc.metadata or {}
        key = (
            str(meta.get("document_id") or ""),
            str(meta.get("source") or ""),
            "" if meta.get("start") is None else str(meta.get("start")),
        )
        grouped.setdefault(key, []).append(doc)

    chunks: list[Document] = []
    for docs_group in grouped.values():
        base_meta = _clean_chunk_meta(docs_group[0].metadata)
        # Keep only document-level shared keys; chunk-specific keys are attached below.
        for k in ("category", "element_id", "parent_id", "page", "text_as_html", "figure"):
            base_meta.pop(k, None)

        elements = _documents_to_elements(docs_group)
        if not elements:
            continue

        raw_chunks = chunk_by_title(
            elements,
            max_characters=max_chars,
            new_after_n_chars=new_after_chars,
            combine_text_under_n_chars=combine_under_chars,
            overlap=overlap_chars,
            overlap_all=False,
            include_orig_elements=True,
        )

        active_section = ""
        active_subsection = ""
        group_chunks: list[Document] = []
        for rc in raw_chunks:
            text = str(getattr(rc, "text", "") or "").strip()
            if not text:
                continue
            if group_chunks:
                text = _trim_leading_midword_overlap(group_chunks[-1].page_content, text)
                if not text:
                    continue
            orig_title = _extract_section_from_chunk(rc, fallback_section="")
            if orig_title:
                active_section, active_subsection = _update_section_hierarchy(
                    orig_title, active_section, active_subsection
                )
            active_section, active_subsection = _update_section_hierarchy(
                text, active_section, active_subsection
            )
            rc_meta = getattr(rc, "metadata", None)
            chunk_meta = dict(base_meta)
            chunk_meta["category"] = str(getattr(rc, "category", "") or "CompositeElement")
            if active_section:
                chunk_meta["section"] = active_section
            if active_subsection:
                chunk_meta["subsection"] = active_subsection
            page_no = getattr(rc_meta, "page_number", None) if rc_meta is not None else None
            if page_no is not None:
                chunk_meta["page"] = page_no
            text_as_html = getattr(rc_meta, "text_as_html", None) if rc_meta is not None else None
            if text_as_html:
                chunk_meta["text_as_html"] = str(text_as_html)

            group_chunks.append(Document(page_content=text, metadata=chunk_meta))

        group_chunks = _merge_orphan_headings(group_chunks, max_chars=max_chars)
        for doc_chunk in group_chunks:
            if measure is not None:
                chunks.extend(
                    _split_oversized_for_minilm(
                        doc_chunk, measure=measure, max_size=max_tokens, overlap=overlap_tokens
                    )
                )
            else:
                chunks.append(doc_chunk)
    return chunks
