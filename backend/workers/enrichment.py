"""Isolated, durable Celery worker task for trusted Gemini Vision asset enrichment.

Runs on the dedicated `enrich` queue so the untrusted document-parser worker stays
100% free of `GOOGLE_API_KEY` (F06 least privilege).
"""

from __future__ import annotations

import logging
from uuid import UUID

import psycopg

from core.config import get_settings
from db.pool import CONNECTION_KWARGS, pool
from workers.celery_app import celery_app

logger = logging.getLogger(__name__)

_MAX_ENRICHMENT_ATTEMPTS = 3


@celery_app.task(name="rag.enrich_assets")
def enrich_assets(document_id: str) -> None:
    doc_id = UUID(document_id)
    # Dedicated session advisory lock prevents duplicate enrichment of the same document.
    with psycopg.connect(get_settings().database_url, autocommit=True, **CONNECTION_KWARGS) as guard:
        locked = guard.execute(
            "SELECT pg_try_advisory_lock(hashtextextended(%s, 0)) AS acquired",
            (f"enrich:{doc_id}",),
        ).fetchone()["acquired"]
        if not locked:
            return

        with pool().connection() as conn:
            doc = conn.execute(
                "UPDATE documents SET "
                "asset_enrichment_state='running', "
                "asset_enrichment_attempts=asset_enrichment_attempts+1, "
                "asset_enrichment_heartbeat_at=now(), "
                "asset_enrichment_error=NULL "
                "WHERE id=%s AND deleted_at IS NULL AND lifecycle_state='active' "
                "AND asset_enrichment_state='pending' AND asset_enrichment_available_at<=now() "
                "RETURNING id, owner_id, asset_enrichment_attempts",
                (doc_id,),
            ).fetchone()
            if not doc:
                return

        attempts = int(doc["asset_enrichment_attempts"])
        try:
            from services.asset_enrichment import enrich_document_assets

            stats = enrich_document_assets(doc["owner_id"], doc_id)
            total = int(stats.get("total") or 0)
            failed = int(stats.get("failed") or 0)
            enriched = int(stats.get("enriched") or 0)
            skipped = int(stats.get("skipped") or 0)

            # Complete when nothing failed (including total==0 or DLP-skipped rows).
            if failed == 0 or (enriched > 0 and enriched + skipped + failed == total and failed < total):
                next_state = "ready"
                err_msg = None if failed == 0 else f"{failed}/{total} asset(s) could not be enriched"
            else:
                next_state = "failed" if attempts >= _MAX_ENRICHMENT_ATTEMPTS else "pending"
                err_msg = f"Asset enrichment failed for {failed}/{total} visual(s)"

            with pool().connection() as conn:
                conn.execute(
                    "UPDATE documents SET "
                    "asset_enrichment_state=%s, "
                    "asset_enrichment_error=%s, "
                    "asset_enrichment_dispatched_at=CASE WHEN %s='pending' THEN NULL ELSE asset_enrichment_dispatched_at END, "
                    "asset_enrichment_available_at=CASE WHEN %s='pending' THEN now()+interval '60 seconds' ELSE asset_enrichment_available_at END "
                    "WHERE id=%s AND asset_enrichment_attempts=%s AND asset_enrichment_state='running'",
                    (next_state, err_msg, next_state, next_state, doc_id, attempts),
                )
        except Exception as exc:
            logger.exception("Asset enrichment task failed for document %s", doc_id)
            is_terminal = attempts >= _MAX_ENRICHMENT_ATTEMPTS
            next_state = "failed" if is_terminal else "pending"
            with pool().connection() as conn:
                conn.execute(
                    "UPDATE documents SET "
                    "asset_enrichment_state=%s, "
                    "asset_enrichment_error=%s, "
                    "asset_enrichment_dispatched_at=NULL, "
                    "asset_enrichment_available_at=now()+interval '60 seconds' "
                    "WHERE id=%s AND asset_enrichment_attempts=%s AND asset_enrichment_state='running'",
                    (next_state, f"{type(exc).__name__}: enrichment failed", doc_id, attempts),
                )
