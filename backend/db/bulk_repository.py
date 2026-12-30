"""Owner-isolated PostgreSQL repository for bulk document operations and frozen snapshots."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from core.config import get_settings
from core.reliability import request_payload_hash
from core.security import sign_selection_token, verify_selection_token
from db.pool import pool
from db.repository import build_document_filter_sql, ensure_personal_tenant


class BulkOperationError(Exception):
    def __init__(self, code: str, message: str, http_status: int = 400, extra: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status
        self.extra = extra or {}


def canonical_bulk_request_hash(action: str, selection: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 hash so duplicate submissions replay safely and conflicts reject."""
    mode = selection["mode"]
    if mode == "explicit":
        normalized = {
            "action": action,
            "mode": mode,
            "document_ids": sorted({str(x) for x in selection.get("document_ids") or []}),
        }
    else:
        normalized = {
            "action": action,
            "mode": mode,
            "selection_token": str(selection.get("selection_token") or ""),
            "excluded_ids": sorted({str(x) for x in selection.get("excluded_ids") or []}),
        }
    return request_payload_hash(json.dumps(normalized, separators=(",", ":"), sort_keys=True))


def _serialize_operation(row: dict | None) -> dict | None:
    if not row:
        return None
    total = int(row.get("total_count") or 0)
    processed = int(row.get("processed_count") or 0)
    succeeded = int(row.get("succeeded_count") or 0)
    skipped = int(row.get("skipped_count") or 0)
    failed = int(row.get("failed_count") or 0)
    pending_cleanup = int(row.get("pending_cleanup_count") or 0)
    return {
        "operation_id": row["id"],
        "action": row["action"],
        "selection_mode": row["selection_mode"],
        "state": row["state"],
        "status": row["state"],
        "total": total,
        "processed": processed,
        "succeeded": succeeded,
        "skipped": skipped,
        "failed": failed,
        "pending_cleanup": pending_cleanup,
        "attempts": int(row.get("attempts") or 0),
        "last_error": row.get("last_error"),
        "created_at": row.get("created_at"),
        "updated_at": row.get("updated_at"),
        "completed_at": row.get("completed_at"),
    }


def issue_selection_token(
    owner_id: UUID,
    *,
    view: str,
    search: str = "",
    state: str = "all",
    secret: str | None = None,
    ttl_sec: int | None = None,
) -> dict:
    """Issue a signed selection-scope token pinned to a DB snapshot timestamp and exact count."""
    settings = get_settings()
    clean_view = (view or "active").strip().lower()
    if clean_view not in {"active", "trash"}:
        raise BulkOperationError("INVALID_VIEW", "view must be 'active' or 'trash'", 422)
    clean_state = (state or "all").strip().lower()
    if clean_view == "trash":
        clean_state = "all"
    elif clean_state not in {"all", "ready", "pending", "failed"}:
        raise BulkOperationError("INVALID_STATE_FILTER", "state must be all, ready, pending, or failed", 422)
    clean_search = (search or "").strip()[:120]

    only_deleted = clean_view == "trash"
    where, params, _ = build_document_filter_sql(
        owner_id,
        only_deleted=only_deleted,
        search=clean_search,
        state=clean_state,
    )
    with pool().connection() as connection:
        row = connection.execute(
            f"SELECT now() AS snapshot_at, COUNT(*)::int AS total FROM documents d {where}",
            tuple(params),
        ).fetchone()
    snapshot_at = row["snapshot_at"].isoformat()
    total = int(row["total"] or 0)
    token, exp = sign_selection_token(
        owner_id=owner_id,
        view=clean_view,
        search=clean_search,
        state_filter=clean_state,
        snapshot_at=snapshot_at,
        expected_count=total,
        secret=secret or settings.widget_hmac_secret,
        ttl_sec=ttl_sec or settings.bulk_selection_token_ttl_sec,
    )
    return {
        "selection_token": token,
        "view": clean_view,
        "search": clean_search,
        "state": clean_state,
        "count": total,
        "snapshot_at": snapshot_at,
        "expires_at": exp,
    }


def create_bulk_operation(
    owner_id: UUID,
    *,
    action: str,
    selection: dict[str, Any],
    idempotency_key: str,
    confirmed_count: int | None = None,
    secret: str | None = None,
) -> tuple[dict, bool]:
    """Atomically snapshot target documents and persist a durable bulk operation.

    Returns `(serialized_operation, replayed)`.
    """
    settings = get_settings()
    clean_action = (action or "").strip().lower()
    if clean_action not in {"move_to_trash", "permanent_delete"}:
        raise BulkOperationError("INVALID_ACTION", "action must be 'move_to_trash' or 'permanent_delete'", 422)

    clean_key = (idempotency_key or "").strip()
    if not clean_key or len(clean_key) > 128:
        raise BulkOperationError("INVALID_IDEMPOTENCY_KEY", "Idempotency-Key header is required (1-128 chars)", 422)

    mode = selection.get("mode")
    if mode not in {"explicit", "all_matching"}:
        raise BulkOperationError("INVALID_SELECTION_MODE", "selection.mode must be 'explicit' or 'all_matching'", 422)

    req_hash = canonical_bulk_request_hash(clean_action, selection)
    max_targets = settings.bulk_delete_max_targets
    max_explicit = settings.bulk_delete_max_explicit_ids

    with pool().connection() as connection:
        existing = connection.execute(
            "SELECT * FROM bulk_operations WHERE owner_id=%s AND idempotency_key=%s",
            (owner_id, clean_key),
        ).fetchone()
        if existing:
            if existing["request_hash"] != req_hash:
                raise BulkOperationError(
                    "IDEMPOTENCY_CONFLICT",
                    "This Idempotency-Key was already used with a different request payload.",
                    409,
                )
            return _serialize_operation(existing), True

        tenant_id = ensure_personal_tenant(connection, owner_id)
        op_id = uuid4()
        scope_meta: dict[str, Any] = {}

        if mode == "explicit":
            raw_ids = selection.get("document_ids") or []
            deduped_ids = list(dict.fromkeys(raw_ids))
            if not deduped_ids:
                raise BulkOperationError("EMPTY_SELECTION", "Select at least one document.", 422)
            if len(deduped_ids) > max_explicit:
                raise BulkOperationError(
                    "PAYLOAD_TOO_LARGE",
                    f"Explicit selection exceeds maximum limit of {max_explicit:,} documents. Use Select All matching instead.",
                    413,
                )
            scope_meta = {"explicit_count": len(deduped_ids)}

            # Check owner's own documents strictly to avoid cross-tenant existence disclosure.
            if clean_action == "permanent_delete":
                active_owned = connection.execute(
                    "SELECT COUNT(*)::int AS cnt FROM documents "
                    "WHERE owner_id=%s AND id=ANY(%s) AND deleted_at IS NULL",
                    (owner_id, deduped_ids),
                ).fetchone()
                if active_owned and int(active_owned["cnt"]) > 0:
                    raise BulkOperationError(
                        "ACTIVE_DOCUMENT_PROTECTED",
                        "Permanent bulk deletion only accepts trashed documents. Move active documents to Trash first.",
                        409,
                    )

            inserted_op = connection.execute(
                "INSERT INTO bulk_operations ("
                "id, tenant_id, owner_id, action, selection_mode, selection_scope, "
                "idempotency_key, request_hash, state, total_count"
                ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'queued',0) "
                "ON CONFLICT (owner_id, idempotency_key) DO NOTHING "
                "RETURNING id",
                (op_id, tenant_id, owner_id, clean_action, mode, Jsonb(scope_meta), clean_key, req_hash),
            ).fetchone()
            if not inserted_op:
                existing = connection.execute(
                    "SELECT * FROM bulk_operations WHERE owner_id=%s AND idempotency_key=%s",
                    (owner_id, clean_key),
                ).fetchone()
                if existing and existing["request_hash"] != req_hash:
                    raise BulkOperationError(
                        "IDEMPOTENCY_CONFLICT",
                        "This Idempotency-Key was already used with a different request payload.",
                        409,
                    )
                return _serialize_operation(existing), True

            if clean_action == "move_to_trash":
                snap_res = connection.execute(
                    "INSERT INTO bulk_operation_items ("
                    "operation_id, document_id, document_name, state, expected_content_version, expected_policy_version, expected_deleted_at"
                    ") "
                    "SELECT %s, d.id, d.name, 'pending', d.content_version, d.policy_version, d.deleted_at "
                    "FROM documents d "
                    "WHERE d.owner_id=%s AND d.id=ANY(%s) AND d.deleted_at IS NULL "
                    "ORDER BY d.id ASC",
                    (op_id, owner_id, deduped_ids),
                )
            else:
                snap_res = connection.execute(
                    "INSERT INTO bulk_operation_items ("
                    "operation_id, document_id, document_name, state, expected_content_version, expected_policy_version, expected_deleted_at"
                    ") "
                    "SELECT %s, d.id, d.name, 'pending', d.content_version, d.policy_version, d.deleted_at "
                    "FROM documents d "
                    "WHERE d.owner_id=%s AND d.id=ANY(%s) AND d.deleted_at IS NOT NULL "
                    "ORDER BY d.id ASC",
                    (op_id, owner_id, deduped_ids),
                )
            total_count = int(snap_res.rowcount or 0)
            if total_count == 0:
                connection.rollback()
                raise BulkOperationError(
                    "EMPTY_SELECTION",
                    "No eligible documents found for this operation.",
                    422,
                )
            if confirmed_count is not None and total_count != int(confirmed_count):
                connection.rollback()
                raise BulkOperationError(
                    "SELECTION_CHANGED",
                    f"The selection changed ({total_count:,} eligible now vs {int(confirmed_count):,} confirmed). Please review and confirm again.",
                    409,
                    extra={"current_count": total_count},
                )
        else:
            token = str(selection.get("selection_token") or "")
            claims = verify_selection_token(token, owner_id, secret or settings.widget_hmac_secret)
            if not claims:
                raise BulkOperationError(
                    "INVALID_SELECTION_TOKEN",
                    "Your selection has expired or is invalid. Please re-select and try again.",
                    409,
                )
            token_view = claims["v"]
            if clean_action == "move_to_trash" and token_view != "active":
                raise BulkOperationError(
                    "ACTION_VIEW_MISMATCH",
                    "Move to Trash can only be used on the Active documents selection.",
                    422,
                )
            if clean_action == "permanent_delete" and token_view != "trash":
                raise BulkOperationError(
                    "ACTIVE_DOCUMENT_PROTECTED",
                    "Permanent bulk deletion only accepts trashed documents.",
                    409,
                )
            excluded_ids = list(dict.fromkeys(selection.get("excluded_ids") or []))
            if len(excluded_ids) > max_explicit:
                raise BulkOperationError(
                    "PAYLOAD_TOO_LARGE",
                    f"Excluded IDs list exceeds maximum limit of {max_explicit:,}.",
                    413,
                )
            snapshot_cutoff = str(claims["t"])
            search_val = str(claims.get("q") or "")
            state_val = str(claims.get("s") or "all")
            scope_meta = {
                "view": token_view,
                "search": search_val,
                "state": state_val,
                "snapshot_at": snapshot_cutoff,
                "excluded_count": len(excluded_ids),
            }
            where, params, _ = build_document_filter_sql(
                owner_id,
                only_deleted=(token_view == "trash"),
                search=search_val,
                state=state_val,
                snapshot_cutoff=snapshot_cutoff,
                excluded_ids=excluded_ids,
            )
            current_row = connection.execute(
                f"SELECT COUNT(*)::int AS total FROM documents d {where}",
                tuple(params),
            ).fetchone()
            current_count = int(current_row["total"] or 0)
            if current_count == 0:
                raise BulkOperationError(
                    "EMPTY_SELECTION",
                    "No eligible documents remain in this selection.",
                    422,
                )
            if current_count > max_targets:
                raise BulkOperationError(
                    "OPERATION_TOO_LARGE",
                    f"Selection has {current_count:,} documents, exceeding the maximum of {max_targets:,} per operation. Narrow your search or filter first.",
                    413,
                )
            if confirmed_count is not None and current_count != int(confirmed_count):
                raise BulkOperationError(
                    "SELECTION_CHANGED",
                    f"The matching set changed ({current_count:,} eligible now vs {int(confirmed_count):,} confirmed). Please review and confirm again.",
                    409,
                    extra={"current_count": current_count},
                )

            inserted_op = connection.execute(
                "INSERT INTO bulk_operations ("
                "id, tenant_id, owner_id, action, selection_mode, selection_scope, "
                "idempotency_key, request_hash, state, total_count"
                ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'queued',0) "
                "ON CONFLICT (owner_id, idempotency_key) DO NOTHING "
                "RETURNING id",
                (op_id, tenant_id, owner_id, clean_action, mode, Jsonb(scope_meta), clean_key, req_hash),
            ).fetchone()
            if not inserted_op:
                existing = connection.execute(
                    "SELECT * FROM bulk_operations WHERE owner_id=%s AND idempotency_key=%s",
                    (owner_id, clean_key),
                ).fetchone()
                if existing and existing["request_hash"] != req_hash:
                    raise BulkOperationError(
                        "IDEMPOTENCY_CONFLICT",
                        "This Idempotency-Key was already used with a different request payload.",
                        409,
                    )
                return _serialize_operation(existing), True

            # Set-based frozen snapshot inside the same transaction (zero Python memory fan-out).
            snap_res = connection.execute(
                "INSERT INTO bulk_operation_items ("
                "operation_id, document_id, document_name, state, expected_content_version, expected_policy_version, expected_deleted_at"
                ") "
                "SELECT %s, d.id, d.name, 'pending', d.content_version, d.policy_version, d.deleted_at "
                f"FROM documents d {where} "
                "ORDER BY d.id ASC "
                "LIMIT %s",
                (op_id, *params, max_targets + 1),
            )
            total_count = int(snap_res.rowcount or 0)
            if total_count != current_count:
                raise BulkOperationError("SELECTION_CHANGED", "Selection changed. Review and confirm again.", 409)
            if total_count == 0:
                connection.rollback()
                raise BulkOperationError(
                    "EMPTY_SELECTION",
                    "No eligible documents remain in this selection.",
                    422,
                )

        updated = connection.execute(
            "UPDATE bulk_operations SET total_count=%s, updated_at=now() WHERE id=%s RETURNING *",
            (total_count, op_id),
        ).fetchone()
    return _serialize_operation(updated), False


def get_bulk_operation(owner_id: UUID, operation_id: UUID) -> dict | None:
    with pool().connection() as connection:
        row = connection.execute(
            "SELECT * FROM bulk_operations WHERE id=%s AND owner_id=%s",
            (operation_id, owner_id),
        ).fetchone()
    return _serialize_operation(row)


def list_bulk_operations(owner_id: UUID, *, limit: int = 10) -> list[dict]:
    safe_limit = max(1, min(50, int(limit)))
    with pool().connection() as connection:
        rows = connection.execute(
            "SELECT * FROM bulk_operations "
            "WHERE owner_id=%s "
            "ORDER BY "
            "  CASE WHEN state IN ('queued', 'processing', 'pending_cleanup') THEN 0 ELSE 1 END ASC, "
            "  updated_at DESC "
            "LIMIT %s",
            (owner_id, safe_limit),
        ).fetchall()
    return [_serialize_operation(r) for r in rows if r]


def list_bulk_operation_items(
    owner_id: UUID,
    operation_id: UUID,
    *,
    state: str = "failed",
    limit: int = 50,
    after_document_id: UUID | None = None,
) -> dict | None:
    clean_state = (state or "failed").strip().lower()
    if clean_state not in {"all", "pending", "succeeded", "skipped", "failed", "pending_cleanup"}:
        raise BulkOperationError("INVALID_STATE_FILTER", "Invalid item state filter", 422)
    safe_limit = max(1, min(200, int(limit)))
    with pool().connection() as connection:
        op = connection.execute(
            "SELECT id, state FROM bulk_operations WHERE id=%s AND owner_id=%s",
            (operation_id, owner_id),
        ).fetchone()
        if not op:
            return None
        clauses = ["boi.operation_id=%s"]
        params: list[Any] = [operation_id]
        if clean_state != "all":
            clauses.append("boi.state=%s")
            params.append(clean_state)
        if after_document_id is not None:
            clauses.append("boi.document_id > %s")
            params.append(after_document_id)
        params.append(safe_limit)
        rows = connection.execute(
            "SELECT boi.document_id, COALESCE(d.name, boi.document_name) AS document_name, boi.state, boi.error_code, "
            "boi.error_message, boi.attempts, boi.deletion_job_id, boi.updated_at "
            "FROM bulk_operation_items boi "
            "LEFT JOIN documents d ON d.id = boi.document_id "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY boi.document_id ASC LIMIT %s",
            tuple(params),
        ).fetchall()
        next_cursor = str(rows[-1]["document_id"]) if len(rows) == safe_limit else None
    return {"operation_id": operation_id, "items": rows, "next_cursor": next_cursor}


def retry_failed_bulk_operation(owner_id: UUID, operation_id: UUID) -> dict | None:
    """Re-queue ONLY failed items in a bulk operation without repeating succeeded deletions."""
    with pool().connection() as connection:
        op = connection.execute(
            "SELECT * FROM bulk_operations WHERE id=%s AND owner_id=%s FOR UPDATE",
            (operation_id, owner_id),
        ).fetchone()
        if not op:
            return None
        if op["state"] not in ("failed", "completed_with_errors"):
            return _serialize_operation(op)
        # Re-queue failed items whose deletion_job also failed (or had no deletion_job yet).
        failed_with_jobs = connection.execute(
            "SELECT boi.document_id, boi.deletion_job_id "
            "FROM bulk_operation_items boi "
            "WHERE boi.operation_id=%s AND boi.state='failed'",
            (operation_id,),
        ).fetchall()
        if not failed_with_jobs:
            return _serialize_operation(op)

        job_ids = [r["deletion_job_id"] for r in failed_with_jobs if r.get("deletion_job_id")]
        if job_ids:
            # Items that already have durable deletion_jobs only need external storage cleanup retried.
            connection.execute(
                "UPDATE deletion_jobs SET state='pending', attempts=0, last_error=NULL, "
                "available_at=now(), updated_at=now() "
                "WHERE id=ANY(%s) AND state='failed'",
                (job_ids,),
            )
            requeued_cleanup = connection.execute(
                "UPDATE bulk_operation_items SET state='pending_cleanup', error_code=NULL, "
                "error_message=NULL, updated_at=now() "
                "WHERE operation_id=%s AND state='failed' AND deletion_job_id IS NOT NULL",
                (operation_id,),
            ).rowcount
        else:
            requeued_cleanup = 0

        requeued_pending = connection.execute(
            "UPDATE bulk_operation_items SET state='pending', error_code=NULL, "
            "error_message=NULL, attempts=0, updated_at=now() "
            "WHERE operation_id=%s AND state='failed' AND deletion_job_id IS NULL",
            (operation_id,),
        ).rowcount

        next_state = "queued" if requeued_pending > 0 else "pending_cleanup"
        # Recompute exact counters atomically from bulk_operation_items to prevent drift.
        counts = connection.execute(
            "SELECT "
            "COUNT(*)::int AS total, "
            "COUNT(*) FILTER (WHERE state='succeeded')::int AS succeeded, "
            "COUNT(*) FILTER (WHERE state='skipped')::int AS skipped, "
            "COUNT(*) FILTER (WHERE state='failed')::int AS failed, "
            "COUNT(*) FILTER (WHERE state='pending_cleanup')::int AS pending_cleanup "
            "FROM bulk_operation_items WHERE operation_id=%s",
            (operation_id,),
        ).fetchone()
        processed = (
            int(counts["succeeded"])
            + int(counts["skipped"])
            + int(counts["failed"])
            + int(counts["pending_cleanup"])
        )
        updated = connection.execute(
            "UPDATE bulk_operations SET state=%s, attempts=0, last_error=NULL, "
            "total_count=%s, processed_count=%s, succeeded_count=%s, skipped_count=%s, "
            "failed_count=%s, pending_cleanup_count=%s, available_at=now(), "
            "completed_at=NULL, worker_claimed_at=NULL, heartbeat_at=NULL, updated_at=now() "
            "WHERE id=%s RETURNING *",
            (
                next_state,
                counts["total"],
                processed,
                counts["succeeded"],
                counts["skipped"],
                counts["failed"],
                counts["pending_cleanup"],
                operation_id,
            ),
        ).fetchone()
        return _serialize_operation(updated)
