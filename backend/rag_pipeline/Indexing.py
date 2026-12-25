"""Load transcripts with timestamps, split documents by structure & token budget, and create embeddings."""

from functools import lru_cache
import logging

from langchain_core.documents import Document
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter
from youtube_transcript_api import YouTubeTranscriptApi

logger = logging.getLogger(__name__)

# Matches chunks.embedding vector(384) schema & HNSW index with zero migration downtime.
# For multilingual/enterprise upgrades requiring re-indexing, migrate schema to vector(1024) + BAAI/bge-m3.
EMBEDDING_MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
# all-MiniLM-L6-v2 truncates silently at 256 wordpiece tokens. Reserve ~36 tokens for
# [CLS]/[SEP] and lightweight `[source | section]` contextual embedding prefix.
MAX_EMBEDDING_TOKENS = 220


def load_transcript(video_id):
    """Backward-compatible flat transcript string loader."""
    transcript_list = YouTubeTranscriptApi().fetch(video_id)
    return " ".join(chunk.text for chunk in transcript_list)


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
        model_kwargs={"device": "cpu"},
        show_progress=False,
        encode_kwargs={"normalize_embeddings": True},
    )


@lru_cache(maxsize=1)
def _embedding_token_len():
    """Return a tokenizer-based length function matching MiniLM, or None if unavailable offline."""
    try:
        from transformers import AutoTokenizer

        tokenizer = AutoTokenizer.from_pretrained(EMBEDDING_MODEL_NAME)
        return lambda text: len(tokenizer.encode(text, add_special_tokens=False, truncation=False))
    except Exception:
        logger.warning("Could not load tokenizer for %s; falling back to char-bounded chunking", EMBEDDING_MODEL_NAME)
        return None


def _is_heading_only(text: str) -> bool:
    """Return True when a chunk contains only Markdown heading line(s) and no body text."""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    if not lines:
        return True
    return all(line.startswith("#") for line in lines)


def _merge_orphan_chunks(chunks: list[Document], *, measure, max_size: int) -> list[Document]:
    """Attach heading-only chunks forward to their body so headings never become orphan vectors."""
    if len(chunks) <= 1:
        return chunks
    merged: list[Document] = []
    pending_header: Document | None = None

    for chunk in chunks:
        text = (chunk.page_content or "").strip()
        if not text:
            continue
        if pending_header is not None:
            same_doc = (
                pending_header.metadata.get("document_id") == chunk.metadata.get("document_id")
                and pending_header.metadata.get("source") == chunk.metadata.get("source")
            )
            combined = f"{pending_header.page_content.strip()}\n\n{text}"
            if same_doc and measure(combined) <= max_size:
                chunk = Document(page_content=combined, metadata={**pending_header.metadata, **chunk.metadata})
                pending_header = None
            elif same_doc and _is_heading_only(text):
                # Chain consecutive headings cleanly instead of dropping one.
                pending_header = Document(page_content=combined, metadata={**pending_header.metadata, **chunk.metadata})
                continue
            else:
                merged.append(pending_header)
                pending_header = None

        if _is_heading_only(text):
            pending_header = Document(page_content=text, metadata=dict(chunk.metadata))
        else:
            merged.append(chunk)

    if pending_header is not None:
        merged.append(pending_header)
    return merged


def chunk_documents(documents, chunk_size=800, chunk_overlap=120):
    """Split documents along heading/paragraph boundaries within MiniLM's token budget.

    Never emits orphan heading-only chunks (e.g., standalone `## Projects` detached
    from the project descriptions below it) and preserves source/page/timestamp metadata.
    """
    token_len = _embedding_token_len()
    if token_len is not None:
        # Map caller's char-based chunk_size into a safe token budget capped at MAX_EMBEDDING_TOKENS.
        max_size = max(64, min(MAX_EMBEDDING_TOKENS, int(chunk_size) // 4))
        overlap = max(0, min(max_size // 3, int(chunk_overlap) // 4))
        measure = token_len
    else:
        max_size = max(200, min(800, int(chunk_size)))
        overlap = max(0, min(max_size // 3, int(chunk_overlap)))
        measure = len

    splitter = RecursiveCharacterTextSplitter(
        chunk_size=max_size,
        chunk_overlap=overlap,
        length_function=measure,
        separators=["\n## ", "\n### ", "\n# ", "\n\n", "\n| ", "\n- ", "\n", ". ", " ", ""],
    )
    raw_chunks = splitter.split_documents(documents)
    # Keep header metadata when a chunk starts with a Markdown heading, without
    # splitting sibling flat `##` headings (common in Docling PDF output) into orphans.
    chunks = _merge_orphan_chunks(raw_chunks, measure=measure, max_size=max_size)
    return chunks
