"""Okapi BM25 lexical scoring via `rank-bm25` (Wikipedia formula: IDF, TF saturation k1, length norm b)."""

from __future__ import annotations

import math
import re

from rank_bm25 import BM25Okapi

# Standard Wikipedia / Lucene Okapi BM25 defaults.
DEFAULT_BM25_K1 = 1.5
DEFAULT_BM25_B = 0.75
# Epsilon floor prevents zero/negative IDF when a query term appears in >= 50% of chunks
# (common when scoring compact single documents with ~5–20 chunks).
DEFAULT_BM25_EPSILON = 0.25

# Unicode-aware tokenization preserving Devanagari combining marks alongside Latin/digits.
_TOKEN_RE = re.compile(r"[\w\u0900-\u097f]+", re.UNICODE)

# Minimal English + Hinglish function/conversational stopword set so filler terms don't distort IDF.
_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "can", "could", "did",
    "do", "does", "for", "from", "get", "give", "had", "has", "have", "he", "her",
    "here", "him", "his", "how", "i", "if", "in", "into", "is", "it", "its", "just",
    "me", "more", "most", "my", "no", "not", "of", "on", "or", "our", "out", "please",
    "she", "should", "show", "so", "some", "tell", "than", "that", "the", "their",
    "them", "then", "there", "these", "they", "this", "those", "to", "us", "was",
    "we", "were", "what", "when", "where", "which", "who", "whom", "why", "will",
    "with", "would", "you", "your",
    # Common Hinglish / romanized Hindi filler words
    "agar", "aur", "batao", "chahiye", "hai", "hain", "hota", "hote", "hoti", "ka",
    "kab", "kahan", "kaise", "kaun", "ke", "ki", "kitna", "kitne", "ko", "kya",
    "kyun", "liye", "mein", "nahi", "nahin", "par", "se", "tha", "the", "thi",
    "toh", "wala", "wale", "ye", "yeh", "woh",
})


def _light_normalize(tok: str) -> str:
    """Lightweight suffix normalization so Porter-stemmed GIN hits match BM25 scoring."""
    if not tok.isascii() or len(tok) <= 4 or tok.isdigit():
        return tok
    if tok.endswith("ies") and len(tok) > 5:
        return tok[:-3] + "y"
    if tok.endswith("ing") and len(tok) > 6:
        return tok[:-3]
    if tok.endswith("es") and len(tok) > 5 and tok[-3] in "sxzho":
        return tok[:-2]
    if tok.endswith("ed") and len(tok) > 5:
        return tok[:-2]
    if tok.endswith("s") and not tok.endswith("ss"):
        return tok[:-1]
    return tok


def tokenize_bm25(text: str) -> list[str]:
    """Unicode-aware lowercase tokenization with stopword removal and light normalization."""
    tokens: list[str] = []
    for raw in _TOKEN_RE.findall((text or "").lower()):
        if raw in _STOPWORDS:
            continue
        if len(raw) <= 1 and not raw.isdigit():
            continue
        norm = _light_normalize(raw)
        if norm and norm not in _STOPWORDS:
            tokens.append(norm)
    return tokens


def _chunk_index_text(row: dict) -> str:
    """Combine structural heading metadata (`section`/`subsection`/`topic`) with body text."""
    meta = row.get("metadata") or {}
    if not isinstance(meta, dict):
        meta = {}
    parts = [
        str(meta.get("section") or "").strip(),
        str(meta.get("subsection") or "").strip(),
        str(meta.get("topic") or "").strip(),
        str(row.get("content") or ""),
    ]
    return " ".join(p for p in parts if p)


def rank_bm25_chunks(
    query: str,
    candidates: list[dict],
    *,
    k1: float = DEFAULT_BM25_K1,
    b: float = DEFAULT_BM25_B,
    epsilon: float = DEFAULT_BM25_EPSILON,
    limit: int | None = None,
) -> list[dict]:
    """Score authorized candidate chunks with `BM25Okapi`, returning positive matches descending."""
    if not candidates or not (query or "").strip():
        return []
    query_tokens = tokenize_bm25(query)
    if not query_tokens:
        return []

    corpus_tokens = [tokenize_bm25(_chunk_index_text(row)) for row in candidates]
    if not any(corpus_tokens):
        return []

    bm25 = BM25Okapi(corpus_tokens, k1=k1, b=b, epsilon=epsilon)
    # `rank_bm25.BM25Okapi` uses ln((N - n + 0.5)/(n + 0.5)), which yields 0.0 when
    # n == N/2 (e.g., 1 of 2 or 5 of 10 chunks). Apply the Wikipedia/Lucene non-negative
    # IDF formula ln((N - n + 0.5)/(n + 0.5) + 1) while reusing BM25Okapi scoring.
    n_docs = len(corpus_tokens)
    df: dict[str, int] = {}
    for tokens in corpus_tokens:
        for tok in set(tokens):
            df[tok] = df.get(tok, 0) + 1
    bm25.idf = {tok: math.log(((n_docs - freq + 0.5) / (freq + 0.5)) + 1.0) for tok, freq in df.items()}
    scores = bm25.get_scores(query_tokens)

    ranked: list[dict] = []
    for row, raw_score in zip(candidates, scores):
        score = float(raw_score)
        if score <= 0.0:
            continue
        ranked.append({**row, "bm25_score": score, "kw_score": score})

    ranked.sort(key=lambda r: (-r["bm25_score"], float(r.get("distance") or 1.0)))
    if limit is not None and limit > 0:
        return ranked[:limit]
    return ranked
