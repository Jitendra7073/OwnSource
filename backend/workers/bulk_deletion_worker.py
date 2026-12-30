"""Scalable, crash-recoverable PostgreSQL worker for bulk soft/permanent document deletion.

Design invariants:
- Bounded keyset batches (default 200 rows; zero OFFSET).
- Short DB transactions; NO DB transaction is held open during external storage calls.
- Deterministic row-locking order (`documents ORDER BY id` then `jobs`) prevents deadlocks.
- Fair round-robin claiming (`FOR UPDATE SKIP LOCKED`) ensures large ops never starve smaller ops or ingestion.
- Stale-claim recovery reclaims abandoned `processing` rows after worker crash/restart.
- Revalidates ownership, lifecycle state, and version at processing time; skips stale targets safely.
- Tombstone-first durable cleanup via existing `deletion_jobs` outbox; never reports complete while cleanup is pending.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID, uuid4

import psycopg
from psycopg.types.json import Jsonb

from core.audit import emit_audit_event
from core.config import get_settings
from core.reliability import compute_backoff_seconds
from db.pool import pool
from services.fetch_cache import fetch_cache
from workers.deletion_worker import MAX_DELETION_ATTEMPTS, process_due_deletion_jobs

logger = logging.getLogger(__name__)

_TRANSIENT_SQLSTATES = frozenset({
    "40P01",  # deadlock_detected
    "40001",  # serialization_failure
    "55P03",  # lock_not_available
    "57014",  # query_canceled / statement_timeout
    "53300",  # too_many_connections
    "08000",  # connection_exception
    "08003",
    "08006",
})


def _is_transient_db_error(exc: Exception) -> bool:
    if isinstance(exc, (psycopg.OperationalError, psycopg.InterfaceError)):
        return True
    sqlstate = getattr(exc, "sqlstate", None)
    return bool(sqlstate and sqlstate in _TRANSIENT_SQLSTATES)


def _needs_external_cleanup(doc: dict, asset_keys: list[dict]) -> bool:
    if doc.get("source_type") != "file":
        return False
    if doc.get("cloud_public_id"):
        return True
    parts = doc.get("storage_parts") or []
    if isinstance(parts, list) and len(parts) > 0:
        return True
    if asset_keys:
        return True
    source_ref = str(doc.get("source_ref") or "").strip()
    return bool(source_ref)


def _reclaim_stale_operations() -> int:
    with pool().connection() as connection:
        res = connection.execute(
            "UPDATE bulk_operations "
            "SET attempts = attempts + 1, state = CASE WHEN attempts + 1 >= max_attempts THEN 'failed' ELSE 'queued' END, "
            "    last_error = 'stale_worker_claim_recovered', "
            "    worker_claimed_at = NULL, "
            "    heartbeat_at = NULL, "
            "    available_at = now(), "
            "    updated_at = now() "
            "WHERE state = 'processing' "
            "  AND COALESCE(heartbeat_at, worker_claimed_at, updated_at) < now() - interval '2 minutes'"
        )
        return int(res.rowcount or 0)


def _claim_next_operation() -> dict | None:
    """Claim one due bulk operation fairly using `FOR UPDATE SKIP LOCKED`."""
    with pool().connection() as connection:
        row = connection.execute(
            "SELECT * FROM bulk_operations "
            "WHERE state = 'queued' AND available_at <= now() "
            "ORDER BY updated_at ASC, created_at ASC "
            "LIMIT 1 FOR UPDATE SKIP LOCKED"
        ).fetchone()
        if not row:
            return None
        return connection.execute(
            "UPDATE bulk_operations "
            "SET state='processing', worker_claimed_at=now(), heartbeat_at=now(), updated_at=now() "
            "WHERE id=%s RETURNING *",
            (row["id"],),
        ).fetchone()


def _recompute_counters(connection, op_id: UUID) -> dict:
    return connection.execute(
        "SELECT "
        "COUNT(*)::int AS total, "
        "COUNT(*) FILTER (WHERE state='pending')::int AS pending, "
        "COUNT(*) FILTER (WHERE state='succeeded')::int AS succeeded, "
        "COUNT(*) FILTER (WHERE state='skipped')::int AS skipped, "
        "COUNT(*) FILTER (WHERE state='failed')::int AS failed, "
        "COUNT(*) FILTER (WHERE state='pending_cleanup')::int AS pending_cleanup "
        "FROM bulk_operation_items WHERE operation_id=%s",
        (op_id,),
    ).fetchone()


def _finalize_operation(connection, op_id: UUID, *, owner_id: UUID, action: str) -> dict:
    counts = _recompute_counters(connection, op_id)
    pending = int(counts["pending"])
    pending_cleanup = int(counts["pending_cleanup"])
    failed = int(counts["failed"])
    succeeded = int(counts["succeeded"])
    skipped = int(counts["skipped"])
    processed = succeeded + skipped + failed + pending_cleanup

    if pending > 0:
        next_state = "queued"
        completed_sql = "NULL"
    elif pending_cleanup > 0:
        next_state = "pending_cleanup"
        completed_sql = "NULL"
    elif failed > 0:
        next_state = "completed_with_errors"
        completed_sql = "now()"
    else:
        next_state = "completed"
        completed_sql = "now()"

    updated = connection.execute(
        "UPDATE bulk_operations "
        f"SET state=%s, total_count=%s, processed_count=%s, succeeded_count=%s, "
        f"skipped_count=%s, failed_count=%s, pending_cleanup_count=%s, "
        f"worker_claimed_at=NULL, heartbeat_at=NULL, updated_at=now(), completed_at={completed_sql} "
        "WHERE id=%s RETURNING *",
        (
            next_state,
            counts["total"],
            processed,
            succeeded,
            skipped,
            failed,
            pending_cleanup,
            op_id,
        ),
    ).fetchone()
    if next_state in {"completed", "completed_with_errors"}:
        emit_audit_event(
            "bulk_document_operation_finished",
            decision="tombstone" if action == "permanent_delete" else "allow",
            tenant_id=owner_id,
            resource_type="bulk_operation",
            resource_id=op_id,
            metadata={
                "action": action,
                "state": next_state,
                "total": int(counts["total"]),
                "succeeded": succeeded,
                "skipped": skipped,
                "failed": failed,
                "pending_cleanup": pending_cleanup,
            },
        )
    return updated


def _process_soft_delete_items(connection, op_id: UUID, owner_id: UUID, items: list[dict]) -> dict[str, int]:
    """Set-based soft delete for a bounded batch of items (zero N+1 queries)."""
    item_by_id = {row["document_id"]: row for row in items}
    candidate_ids = sorted(item_by_id.keys())

    # Deterministic lock order: documents first (sorted by id), then jobs.
    locked_docs = connection.execute(
        "SELECT id, deleted_at, lifecycle_state, content_version, policy_version "
        "FROM documents "
        "WHERE owner_id=%s AND id=ANY(%s) "
        "ORDER BY id ASC FOR UPDATE",
        (owner_id, candidate_ids),
    ).fetchall()
    doc_by_id = {r["id"]: r for r in locked_docs}

    eligible_ids: list[UUID] = []
    skipped_rows: list[tuple[str, str, UUID, UUID]] = []
    for doc_id in candidate_ids:
        item = item_by_id[doc_id]
        doc = doc_by_id.get(doc_id)
        if not doc:
            skipped_rows.append(("not_found", "Document no longer exists or is inaccessible.", op_id, doc_id))
            continue
        if doc.get("deleted_at") is not None or doc.get("lifecycle_state") == "tombstoned":
            skipped_rows.append(("already_trashed", "Document is already in Trash.", op_id, doc_id))
            continue
        exp_cv = item.get("expected_content_version")
        if exp_cv is not None and int(doc.get("content_version") or 0) != int(exp_cv):
            skipped_rows.append(("stale_version", "Document content changed after selection.", op_id, doc_id))
            continue
        eligible_ids.append(doc_id)

    succeeded_count = 0
    if eligible_ids:
        updated_docs = connection.execute(
            "UPDATE documents SET deleted_at=now(), lifecycle_state='tombstoned', "
            "retrieval_enabled=false, public_approved=false, policy_version=policy_version+1 "
            "WHERE owner_id=%s AND id=ANY(%s) AND deleted_at IS NULL "
            "RETURNING id, policy_version",
            (owner_id, eligible_ids),
        ).fetchall()
        updated_ids = [r["id"] for r in updated_docs]
        if updated_ids:
            connection.execute(
                "UPDATE chunks c SET policy_version = d.policy_version "
                "FROM documents d WHERE c.document_id = d.id AND d.id = ANY(%s)",
                (updated_ids,),
            )
            connection.execute(
                "UPDATE document_assets a SET policy_version = d.policy_version "
                "FROM documents d WHERE a.document_id = d.id AND d.id = ANY(%s)",
                (updated_ids,),
            )
            connection.execute(
                "UPDATE jobs SET state='failed', error='Document moved to trash', updated_at=now() "
                "WHERE document_id = ANY(%s) AND state='queued'",
                (updated_ids,),
            )
            connection.execute(
                "UPDATE bulk_operation_items SET state='succeeded', error_code=NULL, "
                "error_message=NULL, attempts=attempts+1, updated_at=now() "
                "WHERE operation_id=%s AND document_id=ANY(%s)",
                (op_id, updated_ids),
            )
            succeeded_count = len(updated_ids)

    if skipped_rows:
        with connection.cursor() as cur:
            cur.executemany(
                "UPDATE bulk_operation_items SET state='skipped', error_code=%s, "
                "error_message=%s, attempts=attempts+1, updated_at=now() "
                "WHERE operation_id=%s AND document_id=%s",
                skipped_rows,
            )

    skipped_count = len(skipped_rows)
    processed_delta = succeeded_count + skipped_count
    connection.execute(
        "UPDATE bulk_operations SET processed_count=processed_count+%s, "
        "succeeded_count=succeeded_count+%s, skipped_count=skipped_count+%s, "
        "heartbeat_at=now(), updated_at=now() WHERE id=%s",
        (processed_delta, succeeded_count, skipped_count, op_id),
    )
    return {"succeeded": succeeded_count, "skipped": skipped_count, "pending_cleanup": 0}


def _process_permanent_delete_items(connection, op_id: UUID, owner_id: UUID, items: list[dict]) -> dict[str, int]:
    """Tombstone-first set-based permanent deletion with durable cleanup outbox (no external calls in txn)."""
    item_by_id = {row["document_id"]: row for row in items}
    candidate_ids = sorted(item_by_id.keys())

    # Deterministic lock order: documents first (sorted by id).
    locked_docs = connection.execute(
        "SELECT id, tenant_id, owner_id, source_type, source_ref, cloud_public_id, "
        "storage_mode, storage_parts, deleted_at, lifecycle_state, content_version, policy_version "
        "FROM documents "
        "WHERE owner_id=%s AND id=ANY(%s) "
        "ORDER BY id ASC FOR UPDATE",
        (owner_id, candidate_ids),
    ).fetchall()
    doc_by_id = {r["id"]: r for r in locked_docs}

    eligible_docs: list[dict] = []
    skipped_rows: list[tuple[str, str, UUID, UUID]] = []
    for doc_id in candidate_ids:
        item = item_by_id[doc_id]
        doc = doc_by_id.get(doc_id)
        if not doc:
            skipped_rows.append(("already_deleted", "Document was already deleted.", op_id, doc_id))
            continue
        # STRICT lifecycle protection: NEVER force-delete active documents!
        if doc.get("deleted_at") is None:
            skipped_rows.append(("restored_or_active", "Document was restored and is no longer in Trash.", op_id, doc_id))
            continue
        exp_cv = item.get("expected_content_version")
        if exp_cv is not None and int(doc.get("content_version") or 0) != int(exp_cv):
            skipped_rows.append(("stale_version", "Document changed after selection.", op_id, doc_id))
            continue
        exp_del = item.get("expected_deleted_at")
        if exp_del is not None and doc.get("deleted_at") != exp_del:
            skipped_rows.append(("stale_state", "Document was restored and re-trashed after selection.", op_id, doc_id))
            continue
        eligible_docs.append(doc)

    succeeded_count = 0
    pending_cleanup_count = 0

    if eligible_docs:
        eligible_ids = [d["id"] for d in eligible_docs]
        # Fetch asset storage keys in ONE set-based query (zero N+1).
        asset_rows = connection.execute(
            "SELECT document_id, storage_backend, storage_key "
            "FROM document_assets WHERE document_id=ANY(%s) AND storage_key <> ''",
            (eligible_ids,),
        ).fetchall()
        assets_by_doc: dict[UUID, list[dict]] = {}
        for ar in asset_rows:
            assets_by_doc.setdefault(ar["document_id"], []).append({
                "storage_backend": ar["storage_backend"],
                "storage_key": ar["storage_key"],
            })

        # Step 1: Commit tombstone state first.
        connection.execute(
            "UPDATE documents SET lifecycle_state='tombstoned', retrieval_enabled=false, "
            "public_approved=false, policy_version=policy_version+1 "
            "WHERE owner_id=%s AND id=ANY(%s) AND deleted_at IS NOT NULL",
            (owner_id, eligible_ids),
        )

        # Step 2: Persist durable cleanup manifests into existing `deletion_jobs` BEFORE removing rows.
        del_job_params: list[tuple] = []
        item_updates: list[tuple] = []
        for doc in eligible_docs:
            doc_id = doc["id"]
            dj_id = uuid4()
            asset_keys = assets_by_doc.get(doc_id, [])
            needs_cleanup = _needs_external_cleanup(doc, asset_keys)
            dj_state = "pending" if needs_cleanup else "completed"
            del_job_params.append((
                dj_id,
                doc.get("tenant_id") or owner_id,
                doc_id,
                owner_id,
                doc["source_type"],
                doc.get("source_ref"),
                doc.get("cloud_public_id"),
                Jsonb(list(doc.get("storage_parts") or [])),
                Jsonb(asset_keys),
                dj_state,
                needs_cleanup,
            ))
            item_state = "pending_cleanup" if needs_cleanup else "succeeded"
            if needs_cleanup:
                pending_cleanup_count += 1
            else:
                succeeded_count += 1
            item_updates.append((item_state, dj_id, op_id, doc_id))

        with connection.cursor() as cur:
            cur.executemany(
                "INSERT INTO deletion_jobs ("
                "id, tenant_id, document_id, owner_id, source_type, source_ref, "
                "cloud_public_id, storage_parts, asset_storage_keys, state, completed_at, updated_at"
                ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,CASE WHEN %s THEN NULL ELSE now() END,now())",
                del_job_params,
            )

        # Step 3: Remove chunks, jobs, and documents (cascades document_assets) atomically.
        connection.execute("DELETE FROM chunks WHERE document_id=ANY(%s)", (eligible_ids,))
        connection.execute("DELETE FROM jobs WHERE document_id=ANY(%s)", (eligible_ids,))
        connection.execute(
            "DELETE FROM documents WHERE owner_id=%s AND id=ANY(%s) AND deleted_at IS NOT NULL",
            (owner_id, eligible_ids),
        )

        with connection.cursor() as cur:
            cur.executemany(
                "UPDATE bulk_operation_items SET state=%s, deletion_job_id=%s, error_code=NULL, "
                "error_message=NULL, attempts=attempts+1, updated_at=now() "
                "WHERE operation_id=%s AND document_id=%s",
                item_updates,
            )

    if skipped_rows:
        with connection.cursor() as cur:
            cur.executemany(
                "UPDATE bulk_operation_items SET state='skipped', error_code=%s, "
                "error_message=%s, attempts=attempts+1, updated_at=now() "
                "WHERE operation_id=%s AND document_id=%s",
                skipped_rows,
            )

    skipped_count = len(skipped_rows)
    processed_delta = succeeded_count + skipped_count + pending_cleanup_count
    connection.execute(
        "UPDATE bulk_operations SET processed_count=processed_count+%s, "
        "succeeded_count=succeeded_count+%s, skipped_count=skipped_count+%s, "
        "pending_cleanup_count=pending_cleanup_count+%s, "
        "heartbeat_at=now(), updated_at=now() WHERE id=%s",
        (processed_delta, succeeded_count, skipped_count, pending_cleanup_count, op_id),
    )
    return {
        "succeeded": succeeded_count,
        "skipped": skipped_count,
        "pending_cleanup": pending_cleanup_count,
    }


def _isolate_batch_items(op_id: UUID, owner_id: UUID, action: str, item_ids: list[UUID]) -> None:
    """Fallback isolation: process each item in its own short txn so one bad row never poisons the batch."""
    for doc_id in item_ids:
        try:
            with pool().connection() as connection:
                item = connection.execute(
                    "SELECT operation_id, document_id, expected_content_version, expected_policy_version, expected_deleted_at "
                    "FROM bulk_operation_items WHERE operation_id=%s AND document_id=%s AND state='pending' "
                    "FOR UPDATE SKIP LOCKED",
                    (op_id, doc_id),
                ).fetchone()
                if not item:
                    continue
                if action == "move_to_trash":
                    _process_soft_delete_items(connection, op_id, owner_id, [item])
                else:
                    _process_permanent_delete_items(connection, op_id, owner_id, [item])
        except Exception as exc:
            if _is_transient_db_error(exc):
                raise
            logger.exception("Isolated bulk item %s in op %s failed", doc_id, op_id)
            with pool().connection() as connection:
                connection.execute(
                    "UPDATE bulk_operation_items SET state='failed', error_code=%s, "
                    "error_message=%s, attempts=attempts+1, updated_at=now() "
                    "WHERE operation_id=%s AND document_id=%s AND state='pending'",
                    (type(exc).__name__[:60], "Item processing failed; retry when ready.", op_id, doc_id),
                )
                connection.execute(
                    "UPDATE bulk_operations SET processed_count=processed_count+1, "
                    "failed_count=failed_count+1, updated_at=now() WHERE id=%s",
                    (op_id,),
                )


def process_one_bulk_batch(*, batch_size: int | None = None) -> dict[str, Any]:
    """Claim one queued operation and process at most one bounded keyset batch (fair scheduling)."""
    settings = get_settings()
    effective_batch = max(10, min(500, int(batch_size or settings.bulk_delete_batch_size)))

    op = _claim_next_operation()
    if not op:
        return {"claimed": False}

    op_id = op["id"]
    owner_id = op["owner_id"]
    action = op["action"]
    item_ids: list[UUID] = []

    try:
        with pool().connection() as connection:
            items = connection.execute(
                "SELECT operation_id, document_id, expected_content_version, expected_policy_version, expected_deleted_at "
                "FROM bulk_operation_items "
                "WHERE operation_id=%s AND state='pending' "
                "ORDER BY document_id ASC "
                "LIMIT %s FOR UPDATE SKIP LOCKED",
                (op_id, effective_batch),
            ).fetchall()
            if not items:
                finalized = _finalize_operation(connection, op_id, owner_id=owner_id, action=action)
                return {"claimed": True, "operation_id": str(op_id), "batch_processed": 0, "state": finalized["state"]}

            item_ids = [r["document_id"] for r in items]
            if action == "move_to_trash":
                stats = _process_soft_delete_items(connection, op_id, owner_id, items)
            else:
                stats = _process_permanent_delete_items(connection, op_id, owner_id, items)

            remaining = connection.execute(
                "SELECT 1 FROM bulk_operation_items WHERE operation_id=%s AND state='pending' LIMIT 1",
                (op_id,),
            ).fetchone()
            if remaining:
                connection.execute(
                    "UPDATE bulk_operations SET state='queued', worker_claimed_at=NULL, heartbeat_at=NULL, "
                    "attempts=0, available_at=now(), updated_at=now() WHERE id=%s",
                    (op_id,),
                )
                next_state = "queued"
            else:
                finalized = _finalize_operation(connection, op_id, owner_id=owner_id, action=action)
                next_state = finalized["state"]

        fetch_cache.invalidate_many([
            ("documents", owner_id),
            ("chats", owner_id),
            ("widgets", owner_id),
            ("jobs", owner_id),
        ])
        return {
            "claimed": True,
            "operation_id": str(op_id),
            "action": action,
            "batch_processed": len(items),
            "state": next_state,
            **stats,
        }
    except Exception as exc:
        if _is_transient_db_error(exc):
            attempt = int(op.get("attempts") or 0) + 1
            max_attempts = int(op.get("max_attempts") or 5)
            delay_sec = compute_backoff_seconds(attempt, base_sec=2.0, cap_sec=60.0, jitter=True)
            next_state = "failed" if attempt >= max_attempts else "queued"
            logger.warning(
                "Transient DB error in bulk op %s (attempt %d/%d, %s); setting state=%s retry_in=%ds",
                op_id, attempt, max_attempts, type(exc).__name__, next_state, delay_sec,
            )
            with pool().connection() as connection:
                connection.execute(
                    "UPDATE bulk_operations SET state=%s, attempts=%s, last_error=%s, "
                    "worker_claimed_at=NULL, heartbeat_at=NULL, "
                    "available_at=now() + (%s || ' seconds')::interval, updated_at=now() "
                    "WHERE id=%s",
                    (next_state, attempt, type(exc).__name__[:120], str(delay_sec), op_id),
                )
            return {"claimed": True, "operation_id": str(op_id), "state": next_state, "error": type(exc).__name__}

        # Non-transient unexpected error: isolate individual items in this batch so good docs proceed.
        logger.exception("Unexpected error processing batch for bulk op %s; isolating items", op_id)
        try:
            if item_ids:
                _isolate_batch_items(op_id, owner_id, action, item_ids)
            with pool().connection() as connection:
                _finalize_operation(connection, op_id, owner_id=owner_id, action=action)
            fetch_cache.invalidate_many([
                ("documents", owner_id),
                ("chats", owner_id),
                ("widgets", owner_id),
                ("jobs", owner_id),
            ])
        except Exception:
            logger.exception("Failed to isolate batch for bulk op %s", op_id)
            with pool().connection() as connection:
                connection.execute(
                    "UPDATE bulk_operations SET state='queued', attempts=attempts+1, last_error=%s, "
                    "worker_claimed_at=NULL, heartbeat_at=NULL, available_at=now()+interval '10 seconds', updated_at=now() "
                    "WHERE id=%s",
                    (type(exc).__name__[:120], op_id),
                )
        return {"claimed": True, "operation_id": str(op_id), "error": type(exc).__name__}


def sync_pending_cleanup_operations(*, limit: int = 20) -> int:
    """Sync bulk operation items waiting on durable `deletion_jobs` external storage cleanup."""
    synced_ops = 0
    with pool().connection() as connection:
        ops = connection.execute(
            "SELECT id, owner_id, action FROM bulk_operations "
            "WHERE state='pending_cleanup' "
            "ORDER BY updated_at ASC LIMIT %s FOR UPDATE SKIP LOCKED",
            (max(1, min(100, limit)),),
        ).fetchall()
        for op in ops:
            op_id = op["id"]
            # Items whose durable cleanup completed -> succeeded.
            c1 = connection.execute(
                "UPDATE bulk_operation_items boi "
                "SET state='succeeded', error_code=NULL, error_message=NULL, updated_at=now() "
                "FROM deletion_jobs dj "
                "WHERE boi.operation_id=%s AND boi.state='pending_cleanup' "
                "  AND boi.deletion_job_id = dj.id AND dj.state='completed'",
                (op_id,),
            ).rowcount
            # Items whose durable cleanup exhausted all retry attempts -> failed.
            c2 = connection.execute(
                "UPDATE bulk_operation_items boi "
                "SET state='failed', error_code='storage_cleanup_exhausted', "
                "    error_message='External storage cleanup failed after maximum retries.', updated_at=now() "
                "FROM deletion_jobs dj "
                "WHERE boi.operation_id=%s AND boi.state='pending_cleanup' "
                "  AND boi.deletion_job_id = dj.id AND dj.state='failed' AND dj.attempts >= %s",
                (op_id, MAX_DELETION_ATTEMPTS),
            ).rowcount
            if c1 or c2:
                _finalize_operation(connection, op_id, owner_id=op["owner_id"], action=op["action"])
                synced_ops += 1
            else:
                # Defensive check if all pending_cleanup items were somehow already settled.
                rem = connection.execute(
                    "SELECT 1 FROM bulk_operation_items WHERE operation_id=%s AND state IN ('pending', 'pending_cleanup') LIMIT 1",
                    (op_id,),
                ).fetchone()
                if not rem:
                    _finalize_operation(connection, op_id, owner_id=op["owner_id"], action=op["action"])
                    synced_ops += 1
    return synced_ops


def has_active_bulk_work() -> bool:
    with pool().connection() as connection:
        row = connection.execute(
            "SELECT 1 FROM bulk_operations "
            "WHERE state IN ('queued', 'pending_cleanup') AND available_at <= now() LIMIT 1"
        ).fetchone()
        return bool(row)


def run_bulk_worker_tick(*, max_batches: int = 3) -> dict[str, Any]:
    """One fair dispatcher tick: reclaim stale claims, run bounded batches, drain cleanup, sync states."""
    settings = get_settings()
    reclaimed = _reclaim_stale_operations()
    batches_run = 0
    for _ in range(max(1, max_batches)):
        res = process_one_bulk_batch(batch_size=settings.bulk_delete_batch_size)
        if not res.get("claimed"):
            break
        batches_run += 1

    cleanup_res = {"processed": 0, "completed": 0, "requeued": 0}
    with pool().connection() as connection:
        has_due_cleanup = connection.execute(
            "SELECT 1 FROM deletion_jobs WHERE state IN ('pending', 'failed') "
            "AND attempts < %s AND available_at <= now() LIMIT 1",
            (MAX_DELETION_ATTEMPTS,),
        ).fetchone()
    if has_due_cleanup:
        cleanup_res = process_due_deletion_jobs(limit=settings.bulk_delete_cleanup_batch_size)

    synced = sync_pending_cleanup_operations(limit=20)
    return {
        "reclaimed": reclaimed,
        "batches_run": batches_run,
        "cleanup": cleanup_res,
        "synced_ops": synced,
    }
