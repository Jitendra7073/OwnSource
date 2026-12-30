"""Trusted worker Gemini Vision enrichment for document assets.

Keeps the untrusted parser worker free of `GOOGLE_API_KEY` (F06 least privilege)
while still upgrading `metadata_only` / `ocr_only` extracted visuals with real
Gemini Vision classification, titles, descriptions, OCR, tags, and refreshed
MiniLM chunk embeddings.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from uuid import UUID

from services.storage import cloudinary_download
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
        with candidate.open("rb") as src:
            data = src.read(get_settings().max_asset_bytes + 1)
        return data if len(data) <= get_settings().max_asset_bytes else None
    if storage_backend != "cloudinary":
        return None
    signed = sign_asset_url(
        document_id=row["document_id"],
        asset_id=row["id"],
        owner_id=owner_id,
        storage_backend=storage_backend,
        storage_key=storage_key,
        expires_in_sec=300,
    )
    data = bytearray()
    with cloudinary_download(signed["url"]) as resp:
        resp.raise_for_status()
        for chunk in resp.iter_bytes(65536):
            if len(data) + len(chunk) > get_settings().max_asset_bytes:
                return None
            data.extend(chunk)
    return bytes(data)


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
                if not conn.execute(
                    "SELECT id FROM documents WHERE id=%s AND owner_id=%s AND deleted_at IS NULL "
                    "AND lifecycle_state='active' AND content_version=%s AND policy_version=%s FOR UPDATE",
                    (document_id, owner_id, doc["content_version"], doc["policy_version"]),
                ).fetchone():
                    raise RuntimeError("Document changed during enrichment")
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
                "asset_enrich failed doc=%s asset=%s (%s)",
                document_id,
                row["id"],
                type(exc).__name__,
            )

    if stats["enriched"] > 0:
        fetch_cache.invalidate_namespace("documents", scope=owner_id)
    logger.info("asset_enrich summary doc=%s model=%s %s", document_id, model_name, stats)
    return stats
