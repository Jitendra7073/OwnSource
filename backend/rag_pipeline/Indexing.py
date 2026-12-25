"""Load transcripts with timestamps, split documents by structure & token budget, and create embeddings."""

from functools import lru_cache
import logging

from langchain_core.documents import Document
from langchain_huggingface import HuggingFaceEmbeddings
from langchain_text_splitters import MarkdownHeaderTextSplitter, RecursiveCharacterTextSplitter
from youtube_transcript_api import YouTubeTranscriptApi

logger = logging.getLogger(__name__)

# Matches chunks.embedding vector(384) schema & HNSW index with zero migration downtime.
# For multilingual/enterprise upgrades requiring re-indexing, migrate schema to vector(1024) + BAAI/bge-m3.
EMBEDDING_MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
# all-MiniLM-L6-v2 truncates silently at 256 wordpiece tokens. Reserve ~36 tokens for
# [CLS]/[SEP] and lightweight `[source | section]` contextual embedding prefix.
MAX_EMBEDDING_TOKENS = 220

_MD_HEADERS = [
    ("#", "section"),
    ("##", "subsection"),
    ("###", "topic"),
]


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


def chunk_documents(documents, chunk_size=800, chunk_overlap=120):
    """Split documents by Markdown headings first, then enforce MiniLM's token window.

    Preserves source/page/timestamp metadata and prevents silent embedding truncation.
    """
    header_splitter = MarkdownHeaderTextSplitter(
        headers_to_split_on=_MD_HEADERS,
        strip_headers=False,
    )
    structured_docs: list[Document] = []
    for doc in documents:
        content = doc.page_content or ""
        if any(line.lstrip().startswith("#") for line in content.splitlines()[:200]):
            try:
                sections = header_splitter.split_text(content)
                for sec in sections:
                    merged_meta = {**doc.metadata, **sec.metadata}
                    structured_docs.append(Document(page_content=sec.page_content, metadata=merged_meta))
                continue
            except Exception:
                pass
        structured_docs.append(doc)

    token_len = _embedding_token_len()
    if token_len is not None:
        # Map caller's char-based chunk_size into a safe token budget capped at MAX_EMBEDDING_TOKENS.
        token_size = max(64, min(MAX_EMBEDDING_TOKENS, int(chunk_size) // 4))
        token_overlap = max(0, min(token_size // 3, int(chunk_overlap) // 4))
        splitter = RecursiveCharacterTextSplitter(
            chunk_size=token_size,
            chunk_overlap=token_overlap,
            length_function=token_len,
            separators=["\n\n", "\n| ", "\n", ". ", " ", ""],
        )
    else:
        safe_size = max(200, min(800, int(chunk_size)))
        safe_overlap = max(0, min(safe_size // 3, int(chunk_overlap)))
        splitter = RecursiveCharacterTextSplitter(
            chunk_size=safe_size,
            chunk_overlap=safe_overlap,
            length_function=len,
            separators=["\n\n", "\n| ", "\n", ". ", " ", ""],
        )
    return splitter.split_documents(structured_docs)
