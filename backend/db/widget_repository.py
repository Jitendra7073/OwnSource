"""Owner-isolated PostgreSQL repository for embeddable widgets, origins, versions, and visitor sessions."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from core.widget_config import default_widget_config_dict
from core.widget_security import (
    generate_public_widget_id,
    generate_session_token,
    hash_session_token,
    is_origin_allowed,
)
from db.pool import pool
from db.repository import ensure_personal_tenant


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _fetch_widget_relations(connection, widget_id: UUID) -> tuple[list[UUID], list[dict]]:
    doc_rows = connection.execute(
        "SELECT wd.document_id FROM widget_documents wd "
        "JOIN documents d ON d.id = wd.document_id "
        "WHERE wd.widget_id = %s AND d.deleted_at IS NULL "
        "ORDER BY wd.created_at ASC",
        (widget_id,),
    ).fetchall()
    origins = connection.execute(
        "SELECT id, widget_id, origin_pattern, match_type, is_dev, is_enabled, label, created_at "
        "FROM widget_origins WHERE widget_id = %s ORDER BY created_at ASC",
        (widget_id,),
    ).fetchall()
    return [row["document_id"] for row in doc_rows], origins


def _validate_owner_documents(
    connection,
    owner_id: UUID,
    document_ids: list[UUID],
    *,
    require_public_approved: bool = False,
) -> list[UUID]:
    if not document_ids:
        return []
    unique_ids = list(dict.fromkeys(document_ids))
    if require_public_approved:
        rows = connection.execute(
            "SELECT id FROM documents WHERE id = ANY(%s) AND owner_id = %s "
            "AND deleted_at IS NULL AND lifecycle_state = 'active' "
            "AND state = 'ready' AND retrieval_enabled = true "
            "AND classification = 'L0_PUBLIC' AND public_approved = true",
            (unique_ids, owner_id),
        ).fetchall()
    else:
        rows = connection.execute(
            "SELECT id FROM documents WHERE id = ANY(%s) AND owner_id = %s "
            "AND deleted_at IS NULL AND lifecycle_state = 'active'",
            (unique_ids, owner_id),
        ).fetchall()
    found = {row["id"] for row in rows}
    missing = [str(d) for d in unique_ids if d not in found]
    if missing:
        if require_public_approved:
            raise ValueError(
                "All widget documents must be ready, active, classified L0_PUBLIC, and explicitly approved for public release"
            )
        raise ValueError("One or more selected documents do not belong to you or are in trash/quarantine")
    return unique_ids


# ---------------------------------------------------------------------------
# Authenticated Widget Management
# ---------------------------------------------------------------------------

def list_widgets(owner_id: UUID, *, include_archived: bool = False) -> list[dict]:
    where = "WHERE w.owner_id = %s" if include_archived else "WHERE w.owner_id = %s AND w.status != 'archived'"
    with pool().connection() as connection:
        rows = connection.execute(
            "SELECT w.*, "
            "(SELECT COUNT(*)::int FROM widget_documents wd JOIN documents d ON d.id = wd.document_id WHERE wd.widget_id = w.id AND d.deleted_at IS NULL) AS document_count, "
            "(SELECT COUNT(*)::int FROM widget_origins wo WHERE wo.widget_id = w.id AND wo.is_enabled = true) AS origin_count, "
            "(SELECT COUNT(*)::int FROM widget_sessions ws WHERE ws.widget_id = w.id AND ws.is_active = true AND ws.revoked_at IS NULL AND ws.expires_at > now()) AS active_session_count "
            f"FROM widgets w {where} ORDER BY w.updated_at DESC",
            (owner_id,),
        ).fetchall()
        return rows


def create_widget(
    owner_id: UUID,
    *,
    name: str,
    description: str = "",
    system_instructions: str = "",
    draft_config: dict | None = None,
    document_ids: list[UUID] | None = None,
    retrieval_k: int = 4,
    allow_localhost_dev: bool = False,
    rate_limit_rpm: int = 30,
) -> dict:
    widget_id = uuid4()
    public_id = generate_public_widget_id()
    cfg = draft_config if draft_config is not None else default_widget_config_dict()
    with pool().connection() as connection:
        tenant_id = ensure_personal_tenant(connection, owner_id)
        valid_docs = _validate_owner_documents(connection, owner_id, document_ids or [])
        row = connection.execute(
            "INSERT INTO widgets ("
            "id, tenant_id, owner_id, public_id, name, description, system_instructions, "
            "draft_config, retrieval_k, allow_localhost_dev, rate_limit_rpm"
            ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            "RETURNING *",
            (
                widget_id,
                tenant_id,
                owner_id,
                public_id,
                name.strip(),
                (description or "").strip(),
                (system_instructions or "").strip(),
                Jsonb(cfg),
                retrieval_k,
                allow_localhost_dev,
                rate_limit_rpm,
            ),
        ).fetchone()
        for doc_id in valid_docs:
            connection.execute(
                "INSERT INTO widget_documents (widget_id, document_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (widget_id, doc_id),
            )
        return {**row, "document_ids": valid_docs, "origins": []}


def get_widget(owner_id: UUID, widget_id: UUID) -> dict | None:
    with pool().connection() as connection:
        row = connection.execute(
            "SELECT * FROM widgets WHERE id = %s AND owner_id = %s",
            (widget_id, owner_id),
        ).fetchone()
        if not row:
            return None
        doc_ids, origins = _fetch_widget_relations(connection, widget_id)
        return {**row, "document_ids": doc_ids, "origins": origins}


def update_widget(
    owner_id: UUID,
    widget_id: UUID,
    *,
    name: str | None = None,
    description: str | None = None,
    system_instructions: str | None = None,
    draft_config: dict | None = None,
    document_ids: list[UUID] | None = None,
    retrieval_k: int | None = None,
    allow_localhost_dev: bool | None = None,
    rate_limit_rpm: int | None = None,
) -> dict | None:
    with pool().connection() as connection:
        existing = connection.execute(
            "SELECT * FROM widgets WHERE id = %s AND owner_id = %s FOR UPDATE",
            (widget_id, owner_id),
        ).fetchone()
        if not existing:
            return None

        updates: list[str] = []
        params: list = []
        if name is not None:
            updates.append("name=%s")
            params.append(name.strip())
        if description is not None:
            updates.append("description=%s")
            params.append(description.strip())
        if system_instructions is not None:
            updates.append("system_instructions=%s")
            params.append(system_instructions.strip())
        if draft_config is not None:
            updates.append("draft_config=%s")
            params.append(Jsonb(draft_config))
        if retrieval_k is not None:
            updates.append("retrieval_k=%s")
            params.append(retrieval_k)
        if allow_localhost_dev is not None:
            updates.append("allow_localhost_dev=%s")
            params.append(allow_localhost_dev)
        if rate_limit_rpm is not None:
            updates.append("rate_limit_rpm=%s")
            params.append(rate_limit_rpm)

        if updates:
            updates.append("updated_at=now()")
            params.extend([widget_id, owner_id])
            row = connection.execute(
                f"UPDATE widgets SET {', '.join(updates)} WHERE id = %s AND owner_id = %s RETURNING *",
                tuple(params),
            ).fetchone()
        else:
            row = existing

        if document_ids is not None:
            valid_docs = _validate_owner_documents(connection, owner_id, document_ids)
            connection.execute("DELETE FROM widget_documents WHERE widget_id = %s", (widget_id,))
            for doc_id in valid_docs:
                connection.execute(
                    "INSERT INTO widget_documents (widget_id, document_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    (widget_id, doc_id),
                )
            connection.execute("UPDATE widgets SET updated_at=now() WHERE id=%s", (widget_id,))

        doc_ids, origins = _fetch_widget_relations(connection, widget_id)
        return {**row, "document_ids": doc_ids, "origins": origins}


def publish_widget(owner_id: UUID, widget_id: UUID) -> dict | None:
    """Atomically snapshot config, instructions, and approved L0_PUBLIC doc versions into an immutable release (F01)."""
    with pool().connection() as connection:
        existing = connection.execute(
            "SELECT * FROM widgets WHERE id = %s AND owner_id = %s FOR UPDATE",
            (widget_id, owner_id),
        ).fetchone()
        if not existing:
            return None
        if existing.get("status") == "archived":
            return None
        # Validate every linked document is explicitly approved L0_PUBLIC before publishing.
        linked = connection.execute(
            "SELECT d.id, d.content_version, d.policy_version, d.classification, "
            "d.public_approved, d.lifecycle_state, d.state, d.deleted_at, d.retrieval_enabled "
            "FROM widget_documents wd JOIN documents d ON d.id = wd.document_id "
            "WHERE wd.widget_id = %s AND d.owner_id = %s",
            (widget_id, owner_id),
        ).fetchall()
        approved_manifest: list[dict] = []
        for doc in linked:
            if (
                doc.get("deleted_at") is not None
                or doc.get("lifecycle_state") != "active"
                or doc.get("state") != "ready"
                or not doc.get("retrieval_enabled")
                or doc.get("classification") != "L0_PUBLIC"
                or not doc.get("public_approved")
            ):
                raise ValueError(
                    "Cannot publish widget: every linked document must be active, ready, "
                    "classified L0_PUBLIC, and explicitly approved for public exposure"
                )
            approved_manifest.append({
                "document_id": str(doc["id"]),
                "content_version": int(doc.get("content_version") or 1),
                "policy_version": int(doc.get("policy_version") or 1),
            })

        next_version = int(existing["published_version"] or 0) + 1
        next_epoch = int(existing.get("security_epoch") or 1) + 1
        release_id = uuid4()
        tenant_id = existing.get("tenant_id") or owner_id
        draft = existing["draft_config"] or default_widget_config_dict()
        connection.execute(
            "INSERT INTO widget_releases ("
            "id, tenant_id, widget_id, version, security_epoch, config, "
            "system_instructions, approved_documents, published_by"
            ") VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                release_id,
                tenant_id,
                widget_id,
                next_version,
                next_epoch,
                Jsonb(draft),
                existing.get("system_instructions") or "",
                Jsonb(approved_manifest),
                owner_id,
            ),
        )
        row = connection.execute(
            "UPDATE widgets SET "
            "published_config = %s, published_version = %s, published_at = now(), "
            "active_release_id = %s, security_epoch = %s, "
            "status = 'published', revoked_at = NULL, is_enabled = true, updated_at = now() "
            "WHERE id = %s AND owner_id = %s RETURNING *",
            (Jsonb(draft), next_version, release_id, next_epoch, widget_id, owner_id),
        ).fetchone()
        connection.execute(
            "INSERT INTO widget_config_versions (id, widget_id, version, config, published_by) "
            "VALUES (%s, %s, %s, %s, %s)",
            (uuid4(), widget_id, next_version, Jsonb(draft), owner_id),
        )
        doc_ids, origins = _fetch_widget_relations(connection, widget_id)
        return {**row, "document_ids": doc_ids, "origins": origins}


def list_widget_versions(owner_id: UUID, widget_id: UUID, limit: int = 30) -> list[dict] | None:
    with pool().connection() as connection:
        owner_ok = connection.execute(
            "SELECT id FROM widgets WHERE id = %s AND owner_id = %s",
            (widget_id, owner_id),
        ).fetchone()
        if not owner_ok:
            return None
        return connection.execute(
            "SELECT id, widget_id, version, config, published_by, published_at "
            "FROM widget_config_versions WHERE widget_id = %s ORDER BY version DESC LIMIT %s",
            (widget_id, limit),
        ).fetchall()


def rollback_widget_version(
    owner_id: UUID,
    widget_id: UUID,
    version: int,
    *,
    also_update_draft: bool = True,
) -> dict | None:
    with pool().connection() as connection:
        existing = connection.execute(
            "SELECT * FROM widgets WHERE id = %s AND owner_id = %s FOR UPDATE",
            (widget_id, owner_id),
        ).fetchone()
        if not existing or existing.get("status") == "archived":
            return None
        target = connection.execute(
            "SELECT config FROM widget_config_versions WHERE widget_id = %s AND version = %s",
            (widget_id, version),
        ).fetchone()
        if not target:
            raise LookupError(f"Version {version} not found")
        # Re-validate every linked document is still approved L0_PUBLIC before rolling back live release.
        linked = connection.execute(
            "SELECT d.id, d.content_version, d.policy_version, d.classification, "
            "d.public_approved, d.lifecycle_state, d.state, d.deleted_at, d.retrieval_enabled "
            "FROM widget_documents wd JOIN documents d ON d.id = wd.document_id "
            "WHERE wd.widget_id = %s AND d.owner_id = %s",
            (widget_id, owner_id),
        ).fetchall()
        approved_manifest: list[dict] = []
        for doc in linked:
            if (
                doc.get("deleted_at") is not None
                or doc.get("lifecycle_state") != "active"
                or doc.get("state") != "ready"
                or not doc.get("retrieval_enabled")
                or doc.get("classification") != "L0_PUBLIC"
                or not doc.get("public_approved")
            ):
                raise ValueError(
                    "Cannot rollback widget: every linked document must be active, ready, "
                    "classified L0_PUBLIC, and explicitly approved for public exposure"
                )
            approved_manifest.append({
                "document_id": str(doc["id"]),
                "content_version": int(doc.get("content_version") or 1),
                "policy_version": int(doc.get("policy_version") or 1),
            })

        cfg = target["config"]
        next_version = int(existing["published_version"] or 0) + 1
        next_epoch = int(existing.get("security_epoch") or 1) + 1
        release_id = uuid4()
        tenant_id = existing.get("tenant_id") or owner_id
        connection.execute(
            "INSERT INTO widget_releases ("
            "id, tenant_id, widget_id, version, security_epoch, config, "
            "system_instructions, approved_documents, published_by"
            ") VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                release_id,
                tenant_id,
                widget_id,
                next_version,
                next_epoch,
                Jsonb(cfg),
                existing.get("system_instructions") or "",
                Jsonb(approved_manifest),
                owner_id,
            ),
        )
        if also_update_draft:
            row = connection.execute(
                "UPDATE widgets SET draft_config = %s, published_config = %s, "
                "published_version = %s, published_at = now(), active_release_id = %s, "
                "security_epoch = %s, status = 'published', updated_at = now() "
                "WHERE id = %s AND owner_id = %s RETURNING *",
                (Jsonb(cfg), Jsonb(cfg), next_version, release_id, next_epoch, widget_id, owner_id),
            ).fetchone()
        else:
            row = connection.execute(
                "UPDATE widgets SET published_config = %s, published_version = %s, "
                "published_at = now(), active_release_id = %s, security_epoch = %s, "
                "status = 'published', updated_at = now() "
                "WHERE id = %s AND owner_id = %s RETURNING *",
                (Jsonb(cfg), next_version, release_id, next_epoch, widget_id, owner_id),
            ).fetchone()
        connection.execute(
            "INSERT INTO widget_config_versions (id, widget_id, version, config, published_by) "
            "VALUES (%s, %s, %s, %s, %s)",
            (uuid4(), widget_id, next_version, Jsonb(cfg), owner_id),
        )
        doc_ids, origins = _fetch_widget_relations(connection, widget_id)
        return {**row, "document_ids": doc_ids, "origins": origins}


def set_widget_enabled(owner_id: UUID, widget_id: UUID, enabled: bool) -> dict | None:
    guard = (
        "AND status != 'archived' AND revoked_at IS NULL"
        if enabled
        else "AND status != 'archived'"
    )
    with pool().connection() as connection:
        row = connection.execute(
            f"UPDATE widgets SET is_enabled = %s, updated_at = now() "
            f"WHERE id = %s AND owner_id = %s {guard} RETURNING *",
            (enabled, widget_id, owner_id),
        ).fetchone()
        if not row:
            return None
        doc_ids, origins = _fetch_widget_relations(connection, widget_id)
        return {**row, "document_ids": doc_ids, "origins": origins}


def revoke_widget(owner_id: UUID, widget_id: UUID) -> dict | None:
    """Disable widget immediately and revoke every active visitor session."""
    with pool().connection() as connection:
        row = connection.execute(
            "UPDATE widgets SET is_enabled = false, revoked_at = now(), updated_at = now() "
            "WHERE id = %s AND owner_id = %s RETURNING *",
            (widget_id, owner_id),
        ).fetchone()
        if not row:
            return None
        connection.execute(
            "UPDATE widget_sessions SET is_active = false, revoked_at = now() "
            "WHERE widget_id = %s AND is_active = true",
            (widget_id,),
        )
        doc_ids, origins = _fetch_widget_relations(connection, widget_id)
        return {**row, "document_ids": doc_ids, "origins": origins}


def delete_widget(owner_id: UUID, widget_id: UUID, *, permanent: bool = False) -> tuple[str | None, bool]:
    """Archive (soft-delete) or permanently delete a widget and its sessions/threads."""
    with pool().connection() as connection:
        existing = connection.execute(
            "SELECT id, public_id FROM widgets WHERE id = %s AND owner_id = %s FOR UPDATE",
            (widget_id, owner_id),
        ).fetchone()
        if not existing:
            return None, False
        public_id = str(existing["public_id"])
        if permanent:
            # Break circular FK references (widgets.active_release_id / widget_sessions.release_id -> widget_releases)
            # before deleting widget (which cascades into widget_releases).
            connection.execute("UPDATE widgets SET active_release_id = NULL WHERE id = %s AND owner_id = %s", (widget_id, owner_id))
            connection.execute("UPDATE widget_sessions SET release_id = NULL WHERE widget_id = %s", (widget_id,))
            connection.execute("DELETE FROM chat_threads WHERE widget_id = %s AND source = 'widget'", (widget_id,))
            connection.execute("DELETE FROM widgets WHERE id = %s AND owner_id = %s", (widget_id, owner_id))
        else:
            connection.execute(
                "UPDATE widgets SET status = 'archived', is_enabled = false, revoked_at = now(), updated_at = now() "
                "WHERE id = %s AND owner_id = %s",
                (widget_id, owner_id),
            )
            connection.execute(
                "UPDATE widget_sessions SET is_active = false, revoked_at = now() "
                "WHERE widget_id = %s AND is_active = true",
                (widget_id,),
            )
        return public_id, True


def get_widget_analytics(owner_id: UUID, widget_id: UUID) -> dict | None:
    with pool().connection() as connection:
        exists = connection.execute(
            "SELECT id FROM widgets WHERE id = %s AND owner_id = %s",
            (widget_id, owner_id),
        ).fetchone()
        if not exists:
            return None
        stats = connection.execute(
            "SELECT "
            "(SELECT COUNT(*)::int FROM widget_sessions ws WHERE ws.widget_id = %s) AS total_sessions, "
            "(SELECT COUNT(*)::int FROM widget_sessions ws WHERE ws.widget_id = %s AND ws.is_active = true AND ws.revoked_at IS NULL AND ws.expires_at > now()) AS active_sessions, "
            "(SELECT COUNT(*)::int FROM chat_threads t WHERE t.widget_id = %s AND t.source = 'widget') AS total_conversations, "
            "(SELECT COUNT(*)::int FROM chat_messages m JOIN chat_threads t ON t.id = m.thread_id WHERE t.widget_id = %s AND t.source = 'widget' AND m.role = 'user') AS visitor_messages, "
            "(SELECT COUNT(*)::int FROM chat_messages m JOIN chat_threads t ON t.id = m.thread_id WHERE t.widget_id = %s AND t.source = 'widget' AND m.role = 'assistant') AS assistant_messages",
            (widget_id, widget_id, widget_id, widget_id, widget_id),
        ).fetchone()
        return stats


# ---------------------------------------------------------------------------
# Origin Allowlist Management
# ---------------------------------------------------------------------------

def list_widget_origins(owner_id: UUID, widget_id: UUID) -> list[dict] | None:
    with pool().connection() as connection:
        exists = connection.execute(
            "SELECT id FROM widgets WHERE id = %s AND owner_id = %s",
            (widget_id, owner_id),
        ).fetchone()
        if not exists:
            return None
        return connection.execute(
            "SELECT id, widget_id, origin_pattern, match_type, is_dev, is_enabled, label, created_at "
            "FROM widget_origins WHERE widget_id = %s ORDER BY created_at ASC",
            (widget_id,),
        ).fetchall()


def add_widget_origin(
    owner_id: UUID,
    widget_id: UUID,
    *,
    origin_pattern: str,
    match_type: str,
    is_dev: bool,
    label: str = "",
) -> tuple[dict | None, str | None]:
    with pool().connection() as connection:
        w = connection.execute(
            "SELECT id, public_id FROM widgets WHERE id = %s AND owner_id = %s",
            (widget_id, owner_id),
        ).fetchone()
        if not w:
            return None, None
        row = connection.execute(
            "INSERT INTO widget_origins (id, widget_id, origin_pattern, match_type, is_dev, is_enabled, label) "
            "VALUES (%s, %s, %s, %s, %s, true, %s) "
            "ON CONFLICT (widget_id, origin_pattern) DO UPDATE SET is_enabled = true, label = EXCLUDED.label "
            "RETURNING id, widget_id, origin_pattern, match_type, is_dev, is_enabled, label, created_at",
            (uuid4(), widget_id, origin_pattern, match_type, is_dev, (label or "").strip()[:80]),
        ).fetchone()
        connection.execute("UPDATE widgets SET updated_at = now() WHERE id = %s", (widget_id,))
        return row, str(w["public_id"])


def update_widget_origin(
    owner_id: UUID,
    widget_id: UUID,
    origin_id: UUID,
    *,
    is_enabled: bool | None = None,
    label: str | None = None,
) -> tuple[dict | None, str | None]:
    with pool().connection() as connection:
        w = connection.execute(
            "SELECT id, public_id FROM widgets WHERE id = %s AND owner_id = %s",
            (widget_id, owner_id),
        ).fetchone()
        if not w:
            return None, None
        updates: list[str] = []
        params: list = []
        if is_enabled is not None:
            updates.append("is_enabled=%s")
            params.append(is_enabled)
        if label is not None:
            updates.append("label=%s")
            params.append(label.strip()[:80])
        if not updates:
            return None, str(w["public_id"])
        params.extend([origin_id, widget_id])
        row = connection.execute(
            f"UPDATE widget_origins SET {', '.join(updates)} WHERE id = %s AND widget_id = %s "
            "RETURNING id, widget_id, origin_pattern, match_type, is_dev, is_enabled, label, created_at",
            tuple(params),
        ).fetchone()
        if row:
            connection.execute("UPDATE widgets SET updated_at = now() WHERE id = %s", (widget_id,))
        return row, str(w["public_id"])


def delete_widget_origin(owner_id: UUID, widget_id: UUID, origin_id: UUID) -> tuple[bool, str | None]:
    with pool().connection() as connection:
        w = connection.execute(
            "SELECT id, public_id FROM widgets WHERE id = %s AND owner_id = %s",
            (widget_id, owner_id),
        ).fetchone()
        if not w:
            return False, None
        deleted = connection.execute(
            "DELETE FROM widget_origins WHERE id = %s AND widget_id = %s",
            (origin_id, widget_id),
        ).rowcount
        if deleted:
            connection.execute("UPDATE widgets SET updated_at = now() WHERE id = %s", (widget_id,))
        return deleted > 0, str(w["public_id"])


# ---------------------------------------------------------------------------
# Public Widget Runtime & Session Lifecycle
# ---------------------------------------------------------------------------

def get_public_widget_record(public_id: str) -> dict | None:
    """Fetch widget runtime record + active origins for public bootstrap & CSP."""
    with pool().connection() as connection:
        row = connection.execute(
            "SELECT id, owner_id, tenant_id, public_id, status, is_enabled, revoked_at, "
            "published_config, published_version, published_at, active_release_id, security_epoch, "
            "allow_localhost_dev, rate_limit_rpm, retrieval_k "
            "FROM widgets WHERE public_id = %s",
            (public_id,),
        ).fetchone()
        if not row:
            return None
        origins = connection.execute(
            "SELECT origin_pattern, match_type, is_dev, is_enabled "
            "FROM widget_origins WHERE widget_id = %s AND is_enabled = true",
            (row["id"],),
        ).fetchall()
        return {**row, "origins": origins}


def get_active_widget_document_ids(widget_id: UUID, owner_id: UUID) -> list[UUID]:
    """Return ONLY approved L0_PUBLIC document IDs pinned in the active immutable widget release (F01).

    Draft edits to `widget_documents` NEVER alter live anonymous visitor access.
    """
    with pool().connection() as connection:
        rel = connection.execute(
            "SELECT r.approved_documents FROM widgets w "
            "JOIN widget_releases r ON r.id = w.active_release_id "
            "WHERE w.id = %s AND w.owner_id = %s AND w.status = 'published' "
            "AND w.is_enabled = true AND w.revoked_at IS NULL",
            (widget_id, owner_id),
        ).fetchone()
        if not rel or not rel.get("approved_documents"):
            return []
        pinned: dict[UUID, tuple[int, int]] = {}
        for item in rel["approved_documents"]:
            try:
                doc_id = UUID(str(item["document_id"]))
                pinned[doc_id] = (int(item.get("content_version") or 1), int(item.get("policy_version") or 1))
            except Exception:
                continue
        if not pinned:
            return []
        rows = connection.execute(
            "SELECT id, content_version, policy_version FROM documents "
            "WHERE id = ANY(%s) AND owner_id = %s "
            "AND state = 'ready' AND deleted_at IS NULL AND lifecycle_state = 'active' "
            "AND retrieval_enabled = true AND classification = 'L0_PUBLIC' AND public_approved = true",
            (list(pinned.keys()), owner_id),
        ).fetchall()
        authorized: list[UUID] = []
        for row in rows:
            expected_cv, expected_pv = pinned[row["id"]]
            if int(row["content_version"]) == expected_cv and int(row["policy_version"]) == expected_pv:
                authorized.append(row["id"])
        return authorized


def create_visitor_session(
    *,
    widget_id: UUID,
    owner_id: UUID,
    parent_origin: str,
    ip_hash: str,
    config_version: int,
    ttl_sec: int,
    release_id: UUID | None = None,
    security_epoch: int = 1,
) -> tuple[dict, str]:
    raw_token, token_hash = generate_session_token()
    session_id = uuid4()
    thread_id = uuid4()
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=ttl_sec)
    with pool().connection() as connection:
        tenant_id = ensure_personal_tenant(connection, owner_id)
        connection.execute(
            "INSERT INTO chat_threads (id, tenant_id, owner_id, title, is_pinned, source, widget_id) "
            "VALUES (%s, %s, %s, %s, false, 'widget', %s)",
            (thread_id, tenant_id, owner_id, f"Widget visitor ({parent_origin})"[:120], widget_id),
        )
        row = connection.execute(
            "INSERT INTO widget_sessions ("
            "id, widget_id, thread_id, token_hash, parent_origin, ip_hash, config_version, "
            "release_id, security_epoch, expires_at"
            ") VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "RETURNING id, widget_id, thread_id, parent_origin, config_version, release_id, security_epoch, expires_at, created_at",
            (
                session_id,
                widget_id,
                thread_id,
                token_hash,
                parent_origin,
                ip_hash,
                config_version,
                release_id,
                int(security_epoch or 1),
                expires_at,
            ),
        ).fetchone()
        return row, raw_token


def resolve_valid_session(raw_token: str) -> tuple[dict | None, str]:
    """Validate visitor session token AND live widget/origin/dev-flag status.

    Returns `(session_bundle, error_reason)`.
    """
    token = (raw_token or "").strip()
    if not token or not token.startswith("wgs_"):
        return None, "missing_token"
    token_hash = hash_session_token(token)
    with pool().connection() as connection:
        row = connection.execute(
            "SELECT s.id AS session_id, s.widget_id, s.thread_id, s.parent_origin, "
            "s.config_version AS session_config_version, s.release_id AS session_release_id, "
            "s.security_epoch AS session_security_epoch, s.is_active, s.revoked_at AS session_revoked_at, "
            "s.expires_at, "
            "w.owner_id, w.tenant_id, w.public_id, w.status, w.is_enabled, w.revoked_at AS widget_revoked_at, "
            "w.published_config, w.published_version, w.allow_localhost_dev, w.rate_limit_rpm, "
            "w.retrieval_k, w.active_release_id, "
            "COALESCE(r.system_instructions, '') AS system_instructions, "
            "COALESCE(r.security_epoch, w.security_epoch) AS security_epoch "
            "FROM widget_sessions s "
            "JOIN widgets w ON w.id = s.widget_id "
            "LEFT JOIN widget_releases r ON r.id = w.active_release_id "
            "WHERE s.token_hash = %s",
            (token_hash,),
        ).fetchone()
        if not row:
            return None, "invalid_session"
        if not row["is_active"] or row["session_revoked_at"] is not None:
            return None, "session_revoked"
        now = datetime.now(timezone.utc)
        expires = row["expires_at"]
        if expires is None or (expires.tzinfo is None and expires.replace(tzinfo=timezone.utc) <= now) or (expires.tzinfo is not None and expires <= now):
            return None, "session_expired"
        if row["status"] != "published" or not row["is_enabled"] or row["widget_revoked_at"] is not None or not row["published_config"]:
            return None, "widget_unavailable"

        # Live origin allowlist & allow_localhost_dev re-verification so origin removal
        # or toggling localhost dev off IMMEDIATELY invalidates existing sessions.
        origins = connection.execute(
            "SELECT origin_pattern, match_type, is_dev, is_enabled "
            "FROM widget_origins WHERE widget_id = %s AND is_enabled = true",
            (row["widget_id"],),
        ).fetchall()
        if not is_origin_allowed(
            row["parent_origin"],
            origins,
            allow_localhost_dev=bool(row["allow_localhost_dev"]),
        ):
            return None, "origin_revoked"

        connection.execute(
            "UPDATE widget_sessions SET last_seen_at = now() "
            "WHERE id = %s AND last_seen_at < now() - interval '60 seconds'",
            (row["session_id"],),
        )
        return {**row, "origins": origins}, ""


def get_session_messages(thread_id: UUID, *, limit: int = 80) -> list[dict]:
    with pool().connection() as connection:
        rows = connection.execute(
            "SELECT id, ordinal, role, content, error, sources, source_provenance, provenance_verified, created_at "
            "FROM chat_messages WHERE thread_id = %s ORDER BY ordinal DESC LIMIT %s",
            (thread_id, max(1, min(200, limit))),
        ).fetchall()
        rows.reverse()
        return rows


def get_recent_session_messages(thread_id: UUID, *, limit: int = 10) -> list[dict]:
    with pool().connection() as connection:
        rows = connection.execute(
            "SELECT ordinal, role, content, mode, error, source_provenance, provenance_verified "
            "FROM chat_messages WHERE thread_id = %s ORDER BY ordinal DESC LIMIT %s",
            (thread_id, max(1, min(30, limit))),
        ).fetchall()
        rows.reverse()
        return rows


def append_session_message(
    thread_id: UUID,
    *,
    role: str,
    content: str,
    error: str = "",
    sources: list | None = None,
    source_provenance: list | None = None,
) -> dict:
    msg_id = uuid4()
    prov = list(source_provenance or [])
    with pool().connection() as connection:
        connection.execute("SELECT id FROM chat_threads WHERE id = %s FOR UPDATE", (thread_id,))
        next_ord = connection.execute(
            "SELECT COALESCE(MAX(ordinal) + 1, 0) AS next_ord FROM chat_messages WHERE thread_id = %s",
            (thread_id,),
        ).fetchone()["next_ord"]
        row = connection.execute(
            "INSERT INTO chat_messages ("
            "id, thread_id, ordinal, role, content, mode, error, sources, source_provenance, provenance_verified"
            ") VALUES (%s, %s, %s, %s, %s, 'answers', %s, %s, %s, %s) "
            "RETURNING id, ordinal, role, content, error, sources, source_provenance, provenance_verified, created_at",
            (msg_id, thread_id, next_ord, role, content, error, Jsonb(sources or []), Jsonb(prov), bool(prov)),
        ).fetchone()
        connection.execute("UPDATE chat_threads SET updated_at = now() WHERE id = %s", (thread_id,))
        return row


def reset_visitor_conversation(session_id: UUID, widget_id: UUID, owner_id: UUID, parent_origin: str) -> UUID:
    """Attach a brand-new `source='widget'` thread to the session without deleting old audit records."""
    new_thread_id = uuid4()
    with pool().connection() as connection:
        tenant_id = ensure_personal_tenant(connection, owner_id)
        connection.execute(
            "INSERT INTO chat_threads (id, tenant_id, owner_id, title, is_pinned, source, widget_id) "
            "VALUES (%s, %s, %s, %s, false, 'widget', %s)",
            (new_thread_id, tenant_id, owner_id, f"Widget visitor ({parent_origin})"[:120], widget_id),
        )
        connection.execute(
            "UPDATE widget_sessions SET thread_id = %s, last_seen_at = now() WHERE id = %s",
            (new_thread_id, session_id),
        )
    return new_thread_id


def revoke_visitor_session(session_id: UUID) -> None:
    with pool().connection() as connection:
        connection.execute(
            "UPDATE widget_sessions SET is_active = false, revoked_at = now() WHERE id = %s",
            (session_id,),
        )
