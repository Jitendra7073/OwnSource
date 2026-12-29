"""Trusted API-side Gemini Vision enrichment for document assets.

Keeps the untrusted parser worker free of `GOOGLE_API_KEY` (F06 least privilege)
while still upgrading `metadata_only` / `ocr_only` extracted visuals with real
Gemini Vision classification, titles, descriptions, OCR, tags, and refreshed
MiniLM chunk embeddings.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from threading import Lock, Thread
from time import monotonic
from uuid import UUID

import httpx
from psycopg.types.json import Jsonb

from core.config import get_settings
from core.ingestion_guard import screen_extracted_text
from core.policy import Classification
from db.pool import pool
from services.asset_describer import _describe_with_gemini, format_asset_chunk_text
from services.asset_extractor import ExtractedAsset
from services.embedding_batches import build_embedding_input
from services.fetch_cache import fetch_cache
from services.models import embedding_lock, embeddings
from services.storage import sign_asset_url

logger = logging.getLogger(__name__)

_ENRICHABLE_STATUSES = frozenset({"metadata_only", "ocr_only"})
_COOLDOWN_SEC = 300.0
_state_lock = Lock()
_in_flight: set[UUID] = set()
_retry_after: dict[UUID, float] = {}


def should_schedule_enrichment(rows: list[dict]) -> bool:
    """Return True when Gemini Vision is configured in this trusted process and rows need it."""
    if not rows:
        return False
    settings = get_settings()
    if settings.asset_vision_backend != "gemini":
        return False
    if not os.getenv("GOOGLE_API_KEY", "").strip():
        return False
    return any(
        (r.get("storage_status") == "stored")
        and (r.get("description_status") in _ENRICHABLE_STATUSES)
        for r in rows
    )


def _download_asset_bytes(owner_id: UUID, row: dict) -> bytes | None:
    storage_backend = str(row.get("storage_backend") or "")
    storage_key = str(row.get("storage_key") or "")
    if not storage_key:
        return None
    if storage_backend == "local":
        base = get_settings().storage_dir.resolve()
        candidate = (base / storage_key).resolve()
        if not candidate.is_relative_to(base) or not candidate.is_file():
            return None
        return candidate.read_bytes()
    signed = sign_asset_url(
        document_id=row["document_id"],
        asset_id=row["id"],
        owner_id=owner_id,
        storage_backend=storage_backend,
        storage_key=storage_key,
        expires_in_sec=300,
    )
    resp = httpx.get(signed["url"], timeout=20.0)
    resp.raise_for_status()
    return resp.content


def enrich_document_assets(
    owner_id: UUID,
    document_id: UUID,
    *,
    circuit_breaker_limit: int = 3,
) -> dict[str, int]:
    """Enrich unlabelled stored visuals via Gemini Vision and update DB + chunk vectors."""
    from rag_pipeline.Indexing import EMBEDDING_MODEL_NAME

    stats = {"total": 0, "enriched": 0, "skipped": 0, "failed": 0}
    if not os.getenv("GOOGLE_API_KEY", "").strip():
        return stats

    with pool().connection() as conn:
        doc = conn.execute(
            "SELECT id, name, tenant_id, classification, content_version, policy_version, "
            "deleted_at, lifecycle_state "
            "FROM documents WHERE id=%s AND owner_id=%s",
            (document_id, owner_id),
        ).fetchone()
        if not doc or doc.get("deleted_at") is not None or doc.get("lifecycle_state") in {"tombstoned", "quarantined"}:
            return stats
        rows = conn.execute(
            "SELECT * FROM document_assets "
            "WHERE document_id=%s AND owner_id=%s AND storage_status='stored' "
            "AND description_status IN ('metadata_only', 'ocr_only') "
            "ORDER BY asset_index ASC",
            (document_id, owner_id),
        ).fetchall()

    stats["total"] = len(rows)
    if not rows:
        return stats

    model_name = (os.getenv("VISION_MODEL") or os.getenv("GEMINI_MODEL") or "gemini-2.5-flash").strip()
    assigned_class = Classification.parse(doc.get("classification") or "L1_INTERNAL")
    consecutive_failures = 0
    doc_name = str(doc.get("name") or "")

    for row in rows:
        if consecutive_failures >= circuit_breaker_limit:
            stats["skipped"] += 1
            continue
        try:
            raw_bytes = _download_asset_bytes(owner_id, row)
            if not raw_bytes:
                stats["failed"] += 1
                continue
            asset = ExtractedAsset(
                asset_index=int(row["asset_index"]),
                data=raw_bytes,
                mime_type=str(row.get("mime_type") or "image/png"),
                width=int(row.get("width") or 0),
                height=int(row.get("height") or 0),
                byte_size=len(raw_bytes),
                sha256=str(row.get("sha256") or ""),
                dhash=str(row.get("dhash") or ""),
                page=row.get("page"),
                occurrences=list(row.get("occurrences") or []),
                section=str(row.get("section") or ""),
                source_extractor=str(row.get("source_extractor") or "unknown"),
                caption_hint=str(row.get("title") or ""),
            )
            context_hint = " | ".join(
                p for p in (doc_name, asset.section, asset.caption_hint, f"page {asset.page}" if asset.page else "") if p
            )
            desc = _describe_with_gemini(asset, model_name=model_name, context_hint=context_hint)
            if desc is None:
                consecutive_failures += 1
                stats["failed"] += 1
                continue
            consecutive_failures = 0

            # F06: Screen Gemini output before storing or embedding.
            screen = screen_extracted_text(
                [f"{desc.title}\n{desc.description}\n{desc.visible_text}"],
                assigned_classification=assigned_class,
            )
            if screen.verdict == "quarantined":
                logger.warning(
                    "Skipping Gemini enrichment for asset %s in doc %s due to DLP findings=%s",
                    row["id"],
                    document_id,
                    ",".join(screen.findings),
                )
                stats["skipped"] += 1
                continue

            is_retrievable = not desc.is_decorative
            chunk_text = format_asset_chunk_text(asset, desc)
            vector = None
            if is_retrievable:
                meta_for_embed = {
                    "source": doc_name,
                    "section": asset.section,
                }
                embed_input = build_embedding_input(chunk_text, meta_for_embed)
                with embedding_lock:
                    vector = embeddings().embed_documents([embed_input])[0]

            with pool().connection() as conn:
                conn.execute(
                    "UPDATE document_assets SET "
                    "asset_type=%s, title=%s, description=%s, visible_text=%s, "
                    "search_tags=%s, is_retrievable=%s, description_status='gemini' "
                    "WHERE id=%s AND document_id=%s AND owner_id=%s",
                    (
                        desc.asset_type,
                        desc.title,
                        desc.description,
                        desc.visible_text,
                        Jsonb(list(desc.search_tags)),
                        is_retrievable,
                        row["id"],
                        document_id,
                        owner_id,
                    ),
                )
                existing_chunk = conn.execute(
                    "SELECT ordinal, metadata FROM chunks "
                    "WHERE document_id=%s AND metadata->>'asset_id'=%s",
                    (document_id, str(row["id"])),
                ).fetchone()
                if not is_retrievable and existing_chunk:
                    conn.execute(
                        "DELETE FROM chunks WHERE document_id=%s AND ordinal=%s",
                        (document_id, existing_chunk["ordinal"]),
                    )
                elif is_retrievable and vector is not None:
                    if existing_chunk:
                        new_meta = dict(existing_chunk["metadata"] or {})
                        new_meta["asset_type"] = desc.asset_type
                        new_meta["title"] = desc.title
                        conn.execute(
                            "UPDATE chunks SET content=%s, metadata=%s, embedding=%s::vector, embedding_model=%s "
                            "WHERE document_id=%s AND ordinal=%s",
                            (
                                chunk_text,
                                Jsonb(new_meta),
                                str(vector),
                                EMBEDDING_MODEL_NAME,
                                document_id,
                                existing_chunk["ordinal"],
                            ),
                        )
                    else:
                        next_ord = conn.execute(
                            "SELECT COALESCE(MAX(ordinal), -1) + 1 AS n FROM chunks WHERE document_id=%s",
                            (document_id,),
                        ).fetchone()["n"]
                        new_meta = {
                            "source": doc_name,
                            "document_id": str(document_id),
                            "content_type": "image_asset",
                            "asset_id": str(row["id"]),
                            "asset_type": desc.asset_type,
                            "title": desc.title,
                            "format": Path(doc_name).suffix.lower(),
                        }
                        if asset.page is not None:
                            new_meta["page"] = asset.page
                        if asset.section:
                            new_meta["section"] = asset.section
                        conn.execute(
                            "INSERT INTO chunks("
                            "document_id, ordinal, content, metadata, embedding, embedding_model, "
                            "tenant_id, classification, content_version, policy_version"
                            ") VALUES (%s,%s,%s,%s,%s::vector,%s,%s,%s,%s,%s)",
                            (
                                document_id,
                                next_ord,
                                chunk_text,
                                Jsonb(new_meta),
                                str(vector),
                                EMBEDDING_MODEL_NAME,
                                doc["tenant_id"],
                                doc["classification"],
                                int(doc["content_version"]),
                                int(doc["policy_version"]),
                            ),
                        )
            stats["enriched"] += 1
            logger.info(
                "asset_enrich doc=%s asset=%s page=%s type=%s title=%r",
                document_id,
                row["id"],
                row.get("page"),
                desc.asset_type,
                desc.title[:80],
            )
        except Exception as exc:
            consecutive_failures += 1
            stats["failed"] += 1
            logger.warning(
                "asset_enrich failed doc=%s asset=%s (%s: %s)",
                document_id,
                row["id"],
                type(exc).__name__,
                str(exc)[:200],
            )

    if stats["enriched"] > 0:
        if stats["failed"] == 0:
            with pool().connection() as conn:
                conn.execute(
                    "UPDATE documents SET asset_enrichment_state='ready', asset_enrichment_error=NULL "
                    "WHERE id=%s AND owner_id=%s AND asset_enrichment_state IN ('none', 'pending', 'running')",
                    (document_id, owner_id),
                )
        fetch_cache.invalidate_namespace("documents", scope=owner_id)
    logger.info("asset_enrich summary doc=%s model=%s %s", document_id, model_name, stats)
    return stats


def schedule_asset_enrichment(owner_id: UUID, document_id: UUID) -> bool:
    """Kick off a deduplicated daemon enrichment pass in the trusted API process."""
    now = monotonic()
    with _state_lock:
        if document_id in _in_flight:
            return False
        if _retry_after.get(document_id, 0.0) > now:
            return False
        _in_flight.add(document_id)

    def _run() -> None:
        stats = {"failed": 0, "enriched": 0}
        try:
            stats = enrich_document_assets(owner_id, document_id)
        except Exception:
            logger.exception("Background asset enrichment crashed for doc=%s", document_id)
        finally:
            with _state_lock:
                _in_flight.discard(document_id)
                if stats.get("failed", 0) > 0 and stats.get("enriched", 0) == 0:
                    _retry_after[document_id] = monotonic() + _COOLDOWN_SEC

    Thread(target=_run, name=f"asset-enrich-{str(document_id)[:8]}", daemon=True).start()
    return True
