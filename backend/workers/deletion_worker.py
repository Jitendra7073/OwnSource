"""Durable deletion retry worker and backup-restore tombstone replay helper (F07 / T8)."""

from __future__ import annotations

import logging

from core.audit import emit_audit_event
from core.reliability import compute_backoff_seconds
from db.pool import pool
from services.storage import delete_original

logger = logging.getLogger(__name__)

MAX_DELETION_ATTEMPTS = 8


def process_due_deletion_jobs(*, limit: int = 10) -> dict[str, int]:
    """Claim and retry pending/failed `deletion_jobs` with bounded exponential backoff + jitter."""
    processed = 0
    completed = 0
    requeued = 0

    with pool().connection() as connection:
        # Reclaim stale in_progress claims if an inline purge or prior worker crashed.
        connection.execute(
            "UPDATE deletion_jobs SET state='failed', last_error='stale_claim_recovered', "
            "available_at=now(), updated_at=now() "
            "WHERE state='in_progress' AND updated_at < now() - interval '5 minutes' "
            "AND attempts < %s",
            (MAX_DELETION_ATTEMPTS,),
        )
        rows = connection.execute(
            "SELECT id, tenant_id, document_id, source_type, source_ref, cloud_public_id, "
            "storage_parts, asset_storage_keys, attempts "
            "FROM deletion_jobs "
            "WHERE state IN ('pending', 'failed') "
            "AND attempts < %s "
            "AND available_at <= now() "
            "ORDER BY requested_at ASC "
            "LIMIT %s FOR UPDATE SKIP LOCKED",
            (MAX_DELETION_ATTEMPTS, max(1, min(100, limit))),
        ).fetchall()
        for row in rows:
            connection.execute(
                "UPDATE deletion_jobs SET state='in_progress', updated_at=now(), attempts=attempts+1 WHERE id=%s",
                (row["id"],),
            )

    for row in rows:
        processed += 1
        job_id = row["id"]
        attempt = int(row.get("attempts") or 0) + 1
        cleanup_ok = True
        err_msg = ""
        if row.get("source_type") == "file":
            try:
                asset_keys = list(row.get("asset_storage_keys") or [])
                res = delete_original(
                    row.get("cloud_public_id"),
                    row.get("source_ref"),
                    storage_parts=row.get("storage_parts"),
                    asset_storage_keys=asset_keys,
                    document_id=row.get("document_id"),
                )
                has_cloud_assets = any(
                    isinstance(k, dict) and k.get("storage_backend") == "cloudinary" and k.get("storage_key")
                    for k in asset_keys
                )
                needs_cloud = bool(row.get("cloud_public_id") or row.get("storage_parts") or has_cloud_assets)
                cleanup_ok = (not needs_cloud) or bool(res.get("cloud_deleted"))
                if not cleanup_ok:
                    err_msg = "external_object_delete_incomplete"
            except Exception as exc:
                cleanup_ok = False
                err_msg = type(exc).__name__

        if cleanup_ok:
            with pool().connection() as connection:
                connection.execute(
                    "UPDATE deletion_jobs SET state='completed', completed_at=now(), updated_at=now(), last_error=NULL WHERE id=%s",
                    (job_id,),
                )
            completed += 1
            emit_audit_event(
                "deletion_cleanup_completed",
                decision="tombstone",
                tenant_id=row.get("tenant_id"),
                resource_type="document",
                resource_id=row.get("document_id"),
                metadata={"deletion_job_id": str(job_id), "attempts": attempt},
            )
        else:
            delay_sec = compute_backoff_seconds(attempt, base_sec=30.0, cap_sec=3600.0, jitter=True)
            with pool().connection() as connection:
                connection.execute(
                    "UPDATE deletion_jobs SET state='failed', last_error=%s, updated_at=now(), "
                    "available_at=now() + (%s || ' seconds')::interval WHERE id=%s",
                    (err_msg[:500], str(delay_sec), job_id),
                )
            requeued += 1
            emit_audit_event(
                "deletion_cleanup_retry_scheduled",
                decision="tombstone",
                tenant_id=row.get("tenant_id"),
                resource_type="document",
                resource_id=row.get("document_id"),
                metadata={"deletion_job_id": str(job_id), "attempts": attempt, "retry_in_sec": delay_sec},
            )

    return {"processed": processed, "completed": completed, "requeued": requeued}


def replay_tombstones_after_restore() -> int:
    """Re-apply `deletion_jobs` tombstones after restoring a database backup (T8).

    Ensures previously deleted documents and chunks can never resurrect after PITR/backup restore.
    """
    removed = 0
    with pool().connection() as connection:
        tombstones = connection.execute(
            "SELECT DISTINCT document_id FROM deletion_jobs"
        ).fetchall()
        doc_ids = [r["document_id"] for r in tombstones]
        if not doc_ids:
            return 0
        connection.execute("DELETE FROM chunks WHERE document_id = ANY(%s)", (doc_ids,))
        connection.execute("DELETE FROM document_assets WHERE document_id = ANY(%s)", (doc_ids,))
        connection.execute("DELETE FROM jobs WHERE document_id = ANY(%s)", (doc_ids,))
        removed = connection.execute(
            "DELETE FROM documents WHERE id = ANY(%s)", (doc_ids,)
        ).rowcount
    emit_audit_event(
        "tombstone_replay_complete",
        decision="tombstone",
        metadata={"tombstone_count": len(doc_ids), "documents_removed": removed},
    )
    return removed
