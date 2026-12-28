"""Reciprocal Rank Fusion (RRF): rank-based merging across incompatible retrieval scales.

Formula: RRF(d) = sum(1 / (k + rank_r(d))) for each ranker r (1-indexed rank), default k=60.
Ignores raw score magnitudes so dense cosine distance and Okapi BM25 scores combine fairly.
"""

from __future__ import annotations

from typing import Callable, Hashable, Sequence

DEFAULT_RRF_K = 60


def _default_key(row: dict) -> tuple[str, int]:
    return (str(row["document_id"]), int(row["ordinal"]))


def reciprocal_rank_fusion(
    ranked_lists: Sequence[Sequence[dict]],
    *,
    k: int = DEFAULT_RRF_K,
    limit: int | None = None,
    key_fn: Callable[[dict], Hashable] = _default_key,
    list_names: Sequence[str] | None = None,
) -> list[dict]:
    """Fuse multiple ranked candidate lists using standard Reciprocal Rank Fusion (`k=60`)."""
    if k < 0:
        raise ValueError("RRF smoothing constant k must be non-negative")

    scores: dict[Hashable, float] = {}
    merged: dict[Hashable, dict] = {}
    names = list(list_names) if list_names is not None else [f"list_{i}" for i in range(len(ranked_lists))]

    for list_idx, rows in enumerate(ranked_lists):
        name = names[list_idx] if list_idx < len(names) else f"list_{list_idx}"
        seen_in_list: set[Hashable] = set()
        for rank, row in enumerate(rows, start=1):
            key = key_fn(row)
            if key in seen_in_list:
                continue
            seen_in_list.add(key)
            scores[key] = scores.get(key, 0.0) + (1.0 / (k + rank))
            if key not in merged:
                merged[key] = dict(row)
            else:
                # Preserve non-default numeric fields (e.g. real cosine distance / BM25 score).
                existing = merged[key]
                for field in ("distance", "bm25_score", "kw_score"):
                    if field in row and row[field] is not None:
                        if field == "distance":
                            # Prefer actual vector distance over placeholder 1.0.
                            cur = existing.get("distance")
                            if cur is None or (cur == 1.0 and float(row[field]) < 1.0):
                                existing[field] = row[field]
                        elif float(row[field]) > float(existing.get(field) or 0.0):
                            existing[field] = row[field]
            merged[key][f"{name}_rank"] = rank

    fused: list[dict] = []
    for key, item in merged.items():
        item["rrf_score"] = scores[key]
        item.setdefault("bm25_score", 0.0)
        item.setdefault("kw_score", float(item.get("bm25_score") or 0.0))
        item.setdefault("distance", 1.0)
        fused.append(item)

    fused.sort(
        key=lambda r: (
            -float(r["rrf_score"]),
            float(r.get("distance") or 1.0),
            -float(r.get("bm25_score") or 0.0),
        )
    )
    if limit is not None and limit > 0:
        return fused[:limit]
    return fused
