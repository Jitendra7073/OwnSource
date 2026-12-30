"""Owner-isolated PostgreSQL repository for documents, jobs, vector search, and chat history."""

from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from db.pool import pool


# ---------------------------------------------------------------------------
# Documents & Jobs (strictly scoped by owner_id)
# ---------------------------------------------------------------------------

def ensure_personal_tenant(connection, owner_id: UUID) -> UUID:
    """Guarantee a personal tenant + admin membership exist before tenant_id FK inserts (migration 005)."""
    slug = f"personal-{str(owner_id).replace('-', '')}"
    connection.execute(
        "INSERT INTO tenants (id, slug, name, kind) "
        "VALUES (%s, %s, 'Personal workspace', 'personal') "
        "ON CONFLICT (id) DO NOTHING",
        (owner_id, slug),
    )
    connection.execute(
        "INSERT INTO tenant_memberships (tenant_id, user_id, role, clearance, status) "
        "VALUES (%s, %s, 'admin', 'L2_CONFIDENTIAL', 'active') "
        "ON CONFLICT (tenant_id, user_id) DO NOTHING",
        (owner_id, owner_id),
    )
    return owner_id


def register_document(
    owner_id: UUID,
    name,
    source_type,
    source_ref,
    options,
    document_id=None,
    *,
    storage_mode: str = "single",
    storage_parts: list | None = None,
):
    document_id = document_id or uuid4()
    job_id = uuid4()
    # The job row is the durable outbox: both records commit, or neither does.
    with pool().connection() as connection:
        tenant_id = ensure_personal_tenant(connection, owner_id)
        connection.execute(
            "INSERT INTO documents (id,tenant_id,owner_id,name,source_type,source_ref,options,storage_mode,storage_parts) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (document_id, tenant_id, owner_id, name, source_type, source_ref, Jsonb(options), storage_mode, Jsonb(storage_parts or [])),
        )
        connection.execute(
            "INSERT INTO jobs (id,tenant_id,document_id) VALUES (%s,%s,%s)", (job_id, tenant_id, document_id)
        )
    return {"document_id": document_id, "job_id": job_id, "status_url": f"/v1/jobs/{job_id}"}


def get_document_counts(owner_id: UUID) -> dict:
    """Return aggregate active/trash document counts for accurate dashboard KPIs."""
    with pool().connection() as connection:
        row = connection.execute(
            "SELECT "
            "COUNT(*) FILTER (WHERE deleted_at IS NULL)::int AS active_total, "
            "COUNT(*) FILTER (WHERE deleted_at IS NULL AND state='ready')::int AS ready, "
            "COUNT(*) FILTER (WHERE deleted_at IS NULL AND state='pending')::int AS pending, "
            "COUNT(*) FILTER (WHERE deleted_at IS NULL AND state='failed')::int AS failed, "
            "COUNT(*) FILTER (WHERE deleted_at IS NOT NULL)::int AS trashed "
            "FROM documents WHERE owner_id=%s",
            (owner_id,),
        ).fetchone()
        return row or {"active_total": 0, "ready": 0, "pending": 0, "failed": 0, "trashed": 0}


def escape_ilike(raw: str) -> str:
    """Escape SQL LIKE/ILIKE wildcards so literal user searches never widen or break queries."""
    return (raw or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def build_document_filter_sql(
    owner_id: UUID,
    *,
    include_deleted: bool = False,
    only_deleted: bool = False,
    search: str | None = None,
    state: str | None = None,
    snapshot_cutoff: str | None = None,
    excluded_ids: list[UUID] | None = None,
    alias: str = "d",
) -> tuple[str, list, str]:
    """Build identical owner-scoped WHERE/ORDER SQL for list, count, selection token, and bulk delete."""
    prefix = f"{alias}." if alias else ""
    clauses = [f"{prefix}owner_id=%s"]
    params: list = [owner_id]

    if only_deleted:
        clauses.append(f"{prefix}deleted_at IS NOT NULL")
        order = f"ORDER BY {prefix}deleted_at DESC, {prefix}id DESC"
        if snapshot_cutoff:
            clauses.append(f"{prefix}deleted_at <= %s::timestamptz")
            params.append(snapshot_cutoff)
    elif include_deleted:
        order = f"ORDER BY {prefix}created_at DESC, {prefix}id DESC"
        if snapshot_cutoff:
            clauses.append(f"{prefix}created_at <= %s::timestamptz")
            params.append(snapshot_cutoff)
    else:
        clauses.append(f"{prefix}deleted_at IS NULL")
        order = f"ORDER BY {prefix}created_at DESC, {prefix}id DESC"
        if snapshot_cutoff:
            clauses.append(f"{prefix}created_at <= %s::timestamptz")
            params.append(snapshot_cutoff)

    clean_state = (state or "all").strip().lower()
    if not only_deleted and clean_state in {"ready", "pending", "failed"}:
        clauses.append(f"{prefix}state=%s")
        params.append(clean_state)

    clean_search = (search or "").strip()
    if clean_search:
        pattern = f"%{escape_ilike(clean_search)}%"
        clauses.append(
            f"({prefix}name ILIKE %s ESCAPE '\\' OR {prefix}id::text ILIKE %s ESCAPE '\\' OR {prefix}source_type ILIKE %s ESCAPE '\\')"
        )
        params.extend([pattern, pattern, pattern])

    if excluded_ids:
        clauses.append(f"NOT ({prefix}id = ANY(%s))")
        params.append(list(excluded_ids))

    return "WHERE " + " AND ".join(clauses), params, order


def count_documents(
    owner_id: UUID,
    *,
    include_deleted: bool = False,
    only_deleted: bool = False,
    search: str | None = None,
    state: str | None = None,
    snapshot_cutoff: str | None = None,
    excluded_ids: list[UUID] | None = None,
) -> int:
    where, params, _ = build_document_filter_sql(
        owner_id,
        include_deleted=include_deleted,
        only_deleted=only_deleted,
        search=search,
        state=state,
        snapshot_cutoff=snapshot_cutoff,
        excluded_ids=excluded_ids,
    )
    with pool().connection() as connection:
        row = connection.execute(
            f"SELECT COUNT(*)::int AS total FROM documents d {where}",
            tuple(params),
        ).fetchone()
        return int(row["total"]) if row else 0


def list_documents(
    owner_id: UUID,
    limit: int = 20,
    offset: int = 0,
    *,
    include_deleted: bool = False,
    only_deleted: bool = False,
    search: str | None = None,
    state: str | None = None,
):
    where, params, order = build_document_filter_sql(
        owner_id,
        include_deleted=include_deleted,
        only_deleted=only_deleted,
        search=search,
        state=state,
    )
    params.extend([limit, offset])
    with pool().connection() as connection:
        return connection.execute(
            "SELECT d.id,d.name,d.source_type,d.state,d.cloud_public_id,d.storage_mode,d.storage_parts,d.chunk_count,"
            "d.retrieval_enabled,d.classification,d.public_approved,d.lifecycle_state,d.content_version,d.policy_version,"
            "d.screening_status,d.deleted_at,d.created_at,"
            "j.id AS job_id, j.state AS job_state, j.stage AS job_stage, j.progress AS job_progress,"
            "j.progress_detail AS job_progress_detail, j.error AS job_error "
            "FROM documents d "
            "LEFT JOIN LATERAL ("
            "  SELECT id, state, stage, progress, progress_detail, error "
            "  FROM jobs WHERE document_id = d.id ORDER BY created_at DESC LIMIT 1"
            ") j ON TRUE "
            f"{where} {order} LIMIT %s OFFSET %s",
            tuple(params),
        ).fetchall()


def list_documents_with_meta(
    owner_id: UUID,
    limit: int = 20,
    offset: int = 0,
    *,
    include_deleted: bool = False,
    only_deleted: bool = False,
    search: str | None = None,
    state: str | None = None,
) -> dict:
    """Return paginated items + exact matching total + active bulk-operation lock IDs in one connection."""
    where, params, order = build_document_filter_sql(
        owner_id,
        include_deleted=include_deleted,
        only_deleted=only_deleted,
        search=search,
        state=state,
    )
    with pool().connection() as connection:
        total_row = connection.execute(
            f"SELECT COUNT(*)::int AS total FROM documents d {where}",
            tuple(params),
        ).fetchone()
        total = int(total_row["total"]) if total_row else 0
        page_params = [*params, limit, offset]
        items = connection.execute(
            "SELECT d.id,d.name,d.source_type,d.state,d.cloud_public_id,d.storage_mode,d.storage_parts,d.chunk_count,"
            "d.retrieval_enabled,d.classification,d.public_approved,d.lifecycle_state,d.content_version,d.policy_version,"
            "d.screening_status,d.deleted_at,d.created_at,"
            "j.id AS job_id, j.state AS job_state, j.stage AS job_stage, j.progress AS job_progress,"
            "j.progress_detail AS job_progress_detail, j.error AS job_error "
            "FROM documents d "
            "LEFT JOIN LATERAL ("
            "  SELECT id, state, stage, progress, progress_detail, error "
            "  FROM jobs WHERE document_id = d.id ORDER BY created_at DESC LIMIT 1"
            ") j ON TRUE "
            f"{where} {order} LIMIT %s OFFSET %s",
            tuple(page_params),
        ).fetchall()
        busy_ids: set[str] = set()
        if items:
            page_ids = [r["id"] for r in items]
            busy_rows = connection.execute(
                "SELECT DISTINCT boi.document_id FROM bulk_operation_items boi "
                "JOIN bulk_operations bo ON bo.id = boi.operation_id "
                "WHERE bo.owner_id = %s AND boi.document_id = ANY(%s) "
                "AND boi.state IN ('pending', 'pending_cleanup') "
                "AND bo.state IN ('queued', 'processing', 'pending_cleanup')",
                (owner_id, page_ids),
            ).fetchall()
            busy_ids = {str(r["document_id"]) for r in busy_rows}
        for row in items:
            row["bulk_busy"] = str(row["id"]) in busy_ids
    return {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": (offset + len(items)) < total,
    }


def job_status(owner_id: UUID, job_id: UUID):
    with pool().connection() as connection:
        return connection.execute(
            "SELECT j.*, d.cloud_public_id, d.name AS document_name, d.deleted_at "
            "FROM jobs j JOIN documents d ON d.id = j.document_id "
            "WHERE j.id = %s AND d.owner_id = %s",
            (job_id, owner_id),
        ).fetchone()


def document_status(owner_id: UUID, document_id: UUID):
    with pool().connection() as connection:
        return connection.execute(
            "SELECT id,owner_id,tenant_id,name,source_type,source_ref,state,options,cloud_public_id,"
            "storage_mode,storage_parts,chunk_count,retrieval_enabled,classification,public_approved,"
            "lifecycle_state,content_version,policy_version,screening_status,quarantine_reason,"
            "asset_enrichment_state,asset_enrichment_error,deleted_at,created_at "
            "FROM documents WHERE id=%s AND owner_id=%s",
            (document_id, owner_id),
        ).fetchone()


def get_document_chunks(owner_id: UUID, document_id: UUID):
    with pool().connection() as connection:
        return connection.execute(
            "SELECT c.ordinal, c.content, c.metadata "
            "FROM chunks c JOIN documents d ON d.id = c.document_id "
            "WHERE c.document_id=%s AND d.owner_id=%s "
            "AND d.deleted_at IS NULL AND d.lifecycle_state='active' "
            "ORDER BY c.ordinal ASC",
            (document_id, owner_id),
        ).fetchall()


def set_document_retrieval(owner_id: UUID, document_id: UUID, enabled: bool):
    with pool().connection() as connection:
        row = connection.execute(
            "UPDATE documents SET retrieval_enabled=%s, policy_version=policy_version+1 "
            "WHERE id=%s AND owner_id=%s AND deleted_at IS NULL AND lifecycle_state='active' "
            "RETURNING id,name,source_type,state,cloud_public_id,storage_mode,storage_parts,chunk_count,"
            "retrieval_enabled,classification,public_approved,content_version,policy_version,deleted_at,created_at",
            (enabled, document_id, owner_id),
        ).fetchone()
        if row:
            connection.execute(
                "UPDATE chunks SET policy_version=%s WHERE document_id=%s",
                (row["policy_version"], document_id),
            )
            connection.execute(
                "UPDATE document_assets SET policy_version=%s WHERE document_id=%s",
                (row["policy_version"], document_id),
            )
        return row


def set_document_classification(
    owner_id: UUID,
    document_id: UUID,
    *,
    classification: str,
    public_approved: bool,
):
    """Trusted server-side classification & L0 public-approval update; bumps policy_version (F01/F06)."""
    clean_class = (classification or "").strip().upper()
    if clean_class not in {"L0_PUBLIC", "L1_INTERNAL", "L2_CONFIDENTIAL"}:
        raise ValueError("Only L0_PUBLIC, L1_INTERNAL, or L2_CONFIDENTIAL are supported for launch")
    if public_approved and clean_class != "L0_PUBLIC":
        raise ValueError("Only L0_PUBLIC documents can be approved for public widget exposure")
    with pool().connection() as connection:
        row = connection.execute(
            "UPDATE documents SET "
            "classification=%s, public_approved=%s, "
            "public_approved_by=CASE WHEN %s THEN %s ELSE NULL END, "
            "public_approved_at=CASE WHEN %s THEN now() ELSE NULL END, "
            "policy_version=policy_version+1 "
            "WHERE id=%s AND owner_id=%s AND deleted_at IS NULL AND lifecycle_state='active' "
            "RETURNING id,name,classification,public_approved,content_version,policy_version,retrieval_enabled",
            (
                clean_class,
                public_approved,
                public_approved,
                owner_id,
                public_approved,
                document_id,
                owner_id,
            ),
        ).fetchone()
        if row:
            connection.execute(
                "UPDATE chunks SET classification=%s, policy_version=%s WHERE document_id=%s",
                (clean_class, row["policy_version"], document_id),
            )
            connection.execute(
                "UPDATE document_assets SET classification=%s, policy_version=%s WHERE document_id=%s",
                (clean_class, row["policy_version"], document_id),
            )
        return row


def soft_delete_document(owner_id: UUID, document_id: UUID):
    """Move a document to Trash (tombstoned) and immediately exclude it from retrieval & dispatch."""
    with pool().connection() as connection:
        row = connection.execute(
            "UPDATE documents SET deleted_at=now(), lifecycle_state='tombstoned', "
            "retrieval_enabled=false, public_approved=false, policy_version=policy_version+1 "
            "WHERE id=%s AND owner_id=%s AND deleted_at IS NULL "
            "RETURNING id,name,deleted_at,retrieval_enabled,policy_version",
            (document_id, owner_id),
        ).fetchone()
        if not row:
            return None
        connection.execute(
            "UPDATE chunks SET policy_version=%s WHERE document_id=%s",
            (row["policy_version"], document_id),
        )
        connection.execute(
            "UPDATE document_assets SET policy_version=%s WHERE document_id=%s",
            (row["policy_version"], document_id),
        )
        connection.execute(
            "UPDATE jobs SET state='failed', error='Document moved to trash', updated_at=now() "
            "WHERE document_id=%s AND state='queued'",
            (document_id,),
        )
        return row


def restore_document(owner_id: UUID, document_id: UUID):
    """Restore a trashed document back to active inventory (never auto-re-approves public exposure)."""
    with pool().connection() as connection:
        row = connection.execute(
            "UPDATE documents "
            "SET deleted_at=NULL, lifecycle_state='active', retrieval_enabled=(state='ready'), "
            "public_approved=false, policy_version=policy_version+1 "
            "WHERE id=%s AND owner_id=%s AND deleted_at IS NOT NULL "
            "RETURNING id,name,source_type,state,cloud_public_id,storage_mode,storage_parts,chunk_count,"
            "retrieval_enabled,classification,public_approved,policy_version,deleted_at,created_at",
            (document_id, owner_id),
        ).fetchone()
        if row:
            connection.execute(
                "UPDATE chunks SET policy_version=%s WHERE document_id=%s",
                (row["policy_version"], document_id),
            )
            connection.execute(
                "UPDATE document_assets SET policy_version=%s WHERE document_id=%s",
                (row["policy_version"], document_id),
            )
        return row


def permanently_delete_document(owner_id: UUID, document_id: UUID, *, require_trashed: bool = True):
    """Tombstone-first durable delete: enqueue cleanup manifest BEFORE removing document rows (F07).

    Keeps Cloudinary public IDs and storage_parts inside `deletion_jobs` so failed external
    deletes are never lost and can be retried reliably.
    """
    with pool().connection() as connection:
        doc = connection.execute(
            "SELECT id, tenant_id, owner_id, source_type, source_ref, cloud_public_id, "
            "storage_mode, storage_parts, deleted_at, lifecycle_state "
            "FROM documents WHERE id=%s AND owner_id=%s FOR UPDATE",
            (document_id, owner_id),
        ).fetchone()
        if not doc:
            return None, "not_found"
        if require_trashed and doc["deleted_at"] is None:
            return doc, "not_trashed"
        # Step 1: Commit tombstone state first so concurrent workers/queries deny immediately.
        connection.execute(
            "UPDATE documents SET deleted_at=COALESCE(deleted_at, now()), "
            "lifecycle_state='tombstoned', retrieval_enabled=false, public_approved=false, "
            "policy_version=policy_version+1 WHERE id=%s AND owner_id=%s",
            (document_id, owner_id),
        )
        # Step 2: Persist durable cleanup manifest BEFORE deleting metadata/chunks/assets.
        asset_rows = connection.execute(
            "SELECT storage_backend, storage_key FROM document_assets WHERE document_id=%s",
            (document_id,),
        ).fetchall()
        asset_storage_keys = [
            {"storage_backend": r["storage_backend"], "storage_key": r["storage_key"]}
            for r in asset_rows
            if r.get("storage_key")
        ]
        deletion_job_id = uuid4()
        tenant_id = doc.get("tenant_id") or owner_id
        from psycopg.types.json import Jsonb
        connection.execute(
            "INSERT INTO deletion_jobs ("
            "id, tenant_id, document_id, owner_id, source_type, source_ref, "
            "cloud_public_id, storage_parts, asset_storage_keys, state, updated_at"
            ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'in_progress',now())",
            (
                deletion_job_id,
                tenant_id,
                document_id,
                owner_id,
                doc["source_type"],
                doc.get("source_ref"),
                doc.get("cloud_public_id"),
                Jsonb(list(doc.get("storage_parts") or [])),
                Jsonb(asset_storage_keys),
            ),
        )
        # Step 3: Remove chunks, jobs, assets (cascade), and document atomically while retaining deletion_jobs manifest.
        deleted_chunks = connection.execute(
            "DELETE FROM chunks WHERE document_id=%s", (document_id,)
        ).rowcount
        connection.execute("DELETE FROM jobs WHERE document_id=%s", (document_id,))
        connection.execute("DELETE FROM documents WHERE id=%s AND owner_id=%s", (document_id, owner_id))
        return {
            **doc,
            "asset_storage_keys": asset_storage_keys,
            "deleted_chunks": deleted_chunks,
            "deletion_job_id": deletion_job_id,
        }, "deleted"


def mark_deletion_job_result(deletion_job_id: UUID, *, succeeded: bool, error: str | None = None) -> None:
    """Update durable cleanup outbox status after external object-store deletion attempt (F07)."""
    with pool().connection() as connection:
        if succeeded:
            connection.execute(
                "UPDATE deletion_jobs SET state='completed', completed_at=now(), updated_at=now(), "
                "attempts=attempts+1, last_error=NULL WHERE id=%s",
                (deletion_job_id,),
            )
        else:
            connection.execute(
                "UPDATE deletion_jobs SET state='failed', updated_at=now(), attempts=attempts+1, "
                "last_error=%s, available_at=now()+interval '5 minutes' WHERE id=%s",
                ((error or "external_cleanup_failed")[:500], deletion_job_id),
            )


def retry_job(owner_id: UUID, job_id: UUID):
    from psycopg.errors import UniqueViolation

    try:
        with pool().connection() as connection:
            job = connection.execute(
                "SELECT j.*, d.deleted_at FROM jobs j JOIN documents d ON d.id=j.document_id "
                "WHERE j.id=%s AND d.owner_id=%s FOR UPDATE OF j",
                (job_id, owner_id),
            ).fetchone()
            if not job or job["state"] != "failed" or job["deleted_at"] is not None:
                return False
            connection.execute(
                "UPDATE jobs SET state='queued',stage='queued',attempts=0,progress=0,error=NULL,"
                "progress_detail='{}'::jsonb,stage_started_at=NULL,heartbeat_at=NULL,"
                "available_at=now(),dispatched_at=NULL,updated_at=now() WHERE id=%s",
                (job_id,),
            )
            connection.execute(
                "UPDATE documents SET state='pending' WHERE id=%s AND owner_id=%s",
                (job["document_id"], owner_id),
            )
        return True
    except UniqueViolation:
        return False


_LAUNCH_CLASSIFICATIONS = ("L0_PUBLIC", "L1_INTERNAL", "L2_CONFIDENTIAL")


def _verify_ready_documents(
    connection,
    owner_id: UUID,
    document_ids,
    *,
    public_only: bool = False,
) -> None:
    if public_only:
        ready = connection.execute(
            "SELECT id FROM documents "
            "WHERE id=ANY(%s) AND owner_id=%s AND state='ready' "
            "AND deleted_at IS NULL AND lifecycle_state='active' AND retrieval_enabled=true "
            "AND classification='L0_PUBLIC' AND public_approved=true",
            (document_ids, owner_id),
        ).fetchall()
    else:
        ready = connection.execute(
            "SELECT id FROM documents "
            "WHERE id=ANY(%s) AND owner_id=%s AND state='ready' "
            "AND deleted_at IS NULL AND lifecycle_state='active' AND retrieval_enabled=true "
            "AND classification=ANY(%s)",
            (document_ids, owner_id, list(_LAUNCH_CLASSIFICATIONS)),
        ).fetchall()
    if {row["id"] for row in ready} != set(document_ids):
        raise ValueError(
            "All requested documents must belong to you, be finished, active, "
            "not in trash, enabled for retrieval, and permitted for this channel"
        )


def get_document_versions_map(owner_id: UUID, document_ids) -> dict[str, tuple[int, int]]:
    """Return `{str(doc_id): (content_version, policy_version)}` for currently retrievable docs (F04)."""
    if not document_ids:
        return {}
    with pool().connection() as connection:
        rows = connection.execute(
            "SELECT id, content_version, policy_version FROM documents "
            "WHERE id=ANY(%s) AND owner_id=%s AND state='ready' "
            "AND deleted_at IS NULL AND lifecycle_state='active' AND retrieval_enabled=true "
            "AND classification=ANY(%s)",
            (list(document_ids), owner_id, list(_LAUNCH_CLASSIFICATIONS)),
        ).fetchall()
        return {
            str(r["id"]): (int(r["content_version"]), int(r["policy_version"]))
            for r in rows
        }


def search_chunks(
    owner_id: UUID,
    vector,
    document_ids,
    k,
    *,
    query_text: str | None = None,
    embedding_model: str | None = None,
    public_only: bool = False,
):
    """Owner/tenant-isolated hybrid retrieval: pgvector HNSW + GIN/Okapi BM25 + RRF (k=60, F05)."""
    if embedding_model is None:
        from rag_pipeline.Indexing import EMBEDDING_MODEL_NAME
        embedding_model = EMBEDDING_MODEL_NAME
    class_filter = "AND d.classification='L0_PUBLIC' AND d.public_approved=true " if public_only else "AND d.classification=ANY(%s) "
    with pool().connection() as connection:
        _verify_ready_documents(connection, owner_id, document_ids, public_only=public_only)
        clean_q = (query_text or "").strip()
        if not clean_q:
            params = [str(vector), document_ids, embedding_model, k, owner_id]
            if not public_only:
                params.append(list(_LAUNCH_CLASSIFICATIONS))
            return connection.execute(
                "WITH topk AS ("
                "  SELECT document_id, ordinal, embedding <=> %s::vector AS distance "
                "  FROM chunks WHERE document_id=ANY(%s) AND embedding_model=%s "
                "  ORDER BY distance LIMIT %s"
                ") "
                "SELECT c.document_id, c.ordinal, c.content, c.metadata, t.distance, "
                "       d.classification, d.content_version, d.policy_version "
                "FROM topk t "
                "JOIN chunks c ON c.document_id = t.document_id AND c.ordinal = t.ordinal "
                "JOIN documents d ON d.id = c.document_id "
                "WHERE d.owner_id=%s AND d.state='ready' AND d.deleted_at IS NULL "
                f"AND d.lifecycle_state='active' AND d.retrieval_enabled=true {class_filter}"
                "ORDER BY t.distance ASC",
                tuple(params),
            ).fetchall()

        from core.rrf import DEFAULT_RRF_K, reciprocal_rank_fusion
        from services.bm25_search import rank_bm25_chunks

        pool_k = max(k * 5, 25)
        bm25_pool_limit = max(pool_k * 4, 100)

        # 1. Dense semantic ranking via pgvector HNSW cosine distance.
        dense_params: list = [str(vector), document_ids, embedding_model, pool_k, owner_id]
        if not public_only:
            dense_params.append(list(_LAUNCH_CLASSIFICATIONS))
        dense_rows = connection.execute(
            "WITH topk AS ("
            "  SELECT document_id, ordinal, embedding <=> %s::vector AS distance "
            "  FROM chunks WHERE document_id=ANY(%s) AND embedding_model=%s "
            "  ORDER BY distance ASC LIMIT %s"
            ") "
            "SELECT c.document_id, c.ordinal, c.content, c.metadata, t.distance, "
            "       d.classification, d.content_version, d.policy_version "
            "FROM topk t "
            "JOIN chunks c ON c.document_id = t.document_id AND c.ordinal = t.ordinal "
            "JOIN documents d ON d.id = c.document_id "
            "WHERE d.owner_id=%s AND d.state='ready' AND d.deleted_at IS NULL "
            f"AND d.lifecycle_state='active' AND d.retrieval_enabled=true {class_filter}"
            "ORDER BY t.distance ASC",
            tuple(dense_params),
        ).fetchall()

        # 2. Fast Postgres GIN pre-filter combining English stemming, multilingual 'simple',
        #    and index-accelerated pg_trgm word-similarity typo matching (scales to large corpora).
        lex_params: list = [
            clean_q,
            clean_q,
            str(vector),
            document_ids,
            embedding_model,
            owner_id,
        ]
        if not public_only:
            lex_params.append(list(_LAUNCH_CLASSIFICATIONS))
        lex_params.extend([clean_q, clean_q, clean_q, clean_q, bm25_pool_limit])
        lexical_candidates = connection.execute(
            "WITH query_or AS ("
            "  SELECT "
            "    (SELECT string_agg(quote_literal(lex), ' | ')::tsquery "
            "     FROM (SELECT lex FROM unnest(tsvector_to_array(to_tsvector('english', %s))) "
            "           WITH ORDINALITY AS t(lex, ord) ORDER BY ord LIMIT 24) en) AS q_en, "
            "    (SELECT string_agg(quote_literal(lex), ' | ')::tsquery "
            "     FROM (SELECT lex FROM unnest(tsvector_to_array(to_tsvector('simple', %s))) "
            "           WITH ORDINALITY AS t(lex, ord) ORDER BY ord LIMIT 24) sm) AS q_sm"
            ") "
            "SELECT c.document_id, c.ordinal, c.content, c.metadata, "
            "       (c.embedding <=> %s::vector) AS distance, "
            "       d.classification, d.content_version, d.policy_version "
            "FROM chunks c "
            "JOIN documents d ON d.id = c.document_id "
            "CROSS JOIN query_or "
            "WHERE c.document_id=ANY(%s) AND c.embedding_model=%s "
            "  AND d.owner_id=%s AND d.state='ready' AND d.deleted_at IS NULL "
            f"  AND d.lifecycle_state='active' AND d.retrieval_enabled=true {class_filter}"
            "  AND ("
            "    (query_or.q_en IS NOT NULL AND c.search_tsv @@ query_or.q_en) "
            "    OR (query_or.q_sm IS NOT NULL AND c.search_tsv_simple @@ query_or.q_sm) "
            "    OR (length(%s) BETWEEN 5 AND 80 AND %s <%% c.content)"
            "  ) "
            "ORDER BY ("
            "  COALESCE(ts_rank_cd(c.search_tsv, query_or.q_en), 0.0) + "
            "  COALESCE(ts_rank_cd(c.search_tsv_simple, query_or.q_sm), 0.0) + "
            "  CASE WHEN length(%s) BETWEEN 5 AND 80 THEN COALESCE(word_similarity(%s, c.content), 0.0) ELSE 0.0 END"
            ") DESC "
            "LIMIT %s",
            tuple(lex_params),
        ).fetchall()

        # Deduplicate pool across dense + GIN candidates so BM25 computes IDF over the union.
        bm25_pool_map: dict[tuple[str, int], dict] = {}
        for row in dense_rows:
            bm25_pool_map[(str(row["document_id"]), int(row["ordinal"]))] = row
        for row in lexical_candidates:
            key = (str(row["document_id"]), int(row["ordinal"]))
            if key not in bm25_pool_map:
                bm25_pool_map[key] = row

        bm25_rows = rank_bm25_chunks(clean_q, list(bm25_pool_map.values()), limit=pool_k)

        # 3. Fuse Dense + Okapi BM25 rankings using textbook Reciprocal Rank Fusion (k=60).
        fused = reciprocal_rank_fusion(
            [dense_rows, bm25_rows],
            k=DEFAULT_RRF_K,
            limit=max(k * 3, 15),
            list_names=("dense", "bm25"),
        )
        # Keep bibliography/reference-list chunks below body content unless the user asks about them.
        import re as _re
        asks_refs = bool(_re.search(
            r"\b(reference|references|bibliography|citation|citations|cite|cited|arxiv|works cited|doi|url|link|links)\b",
            clean_q,
            _re.IGNORECASE,
        ))
        if not asks_refs and len(fused) > k:
            _bib_re = _re.compile(r"^\s*(references|bibliography|works cited|citations)\s*$", _re.IGNORECASE)
            primary = [r for r in fused if not _bib_re.match(str((r.get("metadata") or {}).get("section") or ""))]
            secondary = [r for r in fused if _bib_re.match(str((r.get("metadata") or {}).get("section") or ""))]
            return (primary + secondary)[:k]
        return fused[:k]


def get_chunks_by_ranges(
    owner_id: UUID,
    doc_ordinal_ranges: list[tuple[UUID, int, int]],
    *,
    embedding_model: str | None = None,
    public_only: bool = False,
) -> list[dict]:
    """Fetch contiguous chunk windows using identical lifecycle, model, and classification predicates (F05)."""
    if not doc_ordinal_ranges:
        return []
    if embedding_model is None:
        from rag_pipeline.Indexing import EMBEDDING_MODEL_NAME
        embedding_model = EMBEDDING_MODEL_NAME
    clauses = []
    params: list = [owner_id, embedding_model]
    class_filter = "AND d.classification='L0_PUBLIC' AND d.public_approved=true " if public_only else "AND d.classification=ANY(%s) "
    if not public_only:
        params.append(list(_LAUNCH_CLASSIFICATIONS))
    for doc_id, lo, hi in doc_ordinal_ranges:
        clauses.append("(c.document_id=%s AND c.ordinal BETWEEN %s AND %s)")
        params.extend([doc_id, max(0, int(lo)), int(hi)])
    with pool().connection() as connection:
        return connection.execute(
            "SELECT c.document_id, c.ordinal, c.content, c.metadata, 0.0::float AS distance, "
            "       d.classification, d.content_version, d.policy_version "
            "FROM chunks c JOIN documents d ON d.id = c.document_id "
            "WHERE d.owner_id=%s AND d.state='ready' AND d.deleted_at IS NULL "
            "AND d.lifecycle_state='active' AND d.retrieval_enabled=true "
            f"AND c.embedding_model=%s {class_filter}"
            f"AND ({' OR '.join(clauses)}) "
            "ORDER BY c.document_id, c.ordinal ASC",
            tuple(params),
        ).fetchall()


def get_ambient_chunks(
    owner_id: UUID,
    document_ids,
    *,
    embedding_model: str | None = None,
    public_only: bool = False,
    max_glossary_per_doc: int = 2,
) -> list[dict]:
    """Fetch document glossary chunks and intro (`ordinal = 0`) with identical security predicates."""
    if not document_ids:
        return []
    if embedding_model is None:
        from rag_pipeline.Indexing import EMBEDDING_MODEL_NAME
        embedding_model = EMBEDDING_MODEL_NAME
    class_filter = (
        "AND d.classification='L0_PUBLIC' AND d.public_approved=true "
        if public_only
        else "AND d.classification=ANY(%s) "
    )
    params: list = [document_ids, owner_id, embedding_model]
    if not public_only:
        params.append(list(_LAUNCH_CLASSIFICATIONS))
    with pool().connection() as connection:
        rows = connection.execute(
            "SELECT c.document_id, c.ordinal, c.content, c.metadata, 0.0::float AS distance, "
            "       d.classification, d.content_version, d.policy_version "
            "FROM chunks c JOIN documents d ON d.id = c.document_id "
            "WHERE c.document_id=ANY(%s) AND d.owner_id=%s AND d.state='ready' "
            "AND d.deleted_at IS NULL AND d.lifecycle_state='active' AND d.retrieval_enabled=true "
            f"AND c.embedding_model=%s {class_filter}"
            "AND (c.ordinal = 0 OR c.metadata->>'content_type' = 'glossary') "
            "ORDER BY CASE WHEN c.metadata->>'content_type' = 'glossary' THEN 0 ELSE 1 END, "
            "c.document_id, c.ordinal ASC",
            tuple(params),
        ).fetchall()
    glossary_counts: dict[str, int] = {}
    bounded: list[dict] = []
    for row in rows:
        meta = row.get("metadata") or {}
        if isinstance(meta, dict) and meta.get("content_type") == "glossary":
            doc_key = str(row["document_id"])
            count = glossary_counts.get(doc_key, 0)
            if count >= max(0, int(max_glossary_per_doc)):
                continue
            glossary_counts[doc_key] = count + 1
        bounded.append(row)
    return bounded


def get_all_document_chunks_if_small(
    owner_id: UUID,
    document_ids,
    *,
    max_total_chars: int = 16000,
    embedding_model: str | None = None,
    public_only: bool = False,
) -> list[dict] | None:
    """Return every chunk in ordinal order with unified lifecycle/classification/model predicates (F05)."""
    if embedding_model is None:
        from rag_pipeline.Indexing import EMBEDDING_MODEL_NAME
        embedding_model = EMBEDDING_MODEL_NAME
    class_filter = "AND d.classification='L0_PUBLIC' AND d.public_approved=true " if public_only else "AND d.classification=ANY(%s) "
    with pool().connection() as connection:
        _verify_ready_documents(connection, owner_id, document_ids, public_only=public_only)
        total = connection.execute(
            "SELECT COALESCE(SUM(length(content)), 0)::int AS total_chars "
            "FROM chunks WHERE document_id=ANY(%s) AND embedding_model=%s",
            (document_ids, embedding_model),
        ).fetchone()["total_chars"]
        if total == 0 or total > max_total_chars:
            return None
        params: list = [document_ids, owner_id, embedding_model]
        if not public_only:
            params.append(list(_LAUNCH_CLASSIFICATIONS))
        return connection.execute(
            "SELECT c.document_id, c.ordinal, c.content, c.metadata, 0.0::float AS distance, "
            "       d.classification, d.content_version, d.policy_version "
            "FROM chunks c JOIN documents d ON d.id = c.document_id "
            "WHERE c.document_id=ANY(%s) AND d.owner_id=%s AND d.state='ready' "
            "AND d.deleted_at IS NULL AND d.lifecycle_state='active' AND d.retrieval_enabled=true "
            f"AND c.embedding_model=%s {class_filter}"
            "ORDER BY c.document_id, c.ordinal ASC",
            tuple(params),
        ).fetchall()


# ---------------------------------------------------------------------------
# Owner-isolated Persistent Chat History (Pin, Rename, Duplicate, Delete)
# ---------------------------------------------------------------------------

def list_chat_threads(owner_id: UUID, limit: int = 100):
    with pool().connection() as connection:
        return connection.execute(
            "SELECT t.id, t.title, t.is_pinned, t.created_at, t.updated_at, "
            "COUNT(m.id)::int AS message_count "
            "FROM chat_threads t "
            "LEFT JOIN chat_messages m ON m.thread_id = t.id "
            "WHERE t.owner_id = %s AND t.source = 'studio' "
            "GROUP BY t.id "
            "ORDER BY t.is_pinned DESC, t.updated_at DESC "
            "LIMIT %s",
            (owner_id, limit),
        ).fetchall()


def create_chat_thread(owner_id: UUID, title: str = "New chat", thread_id: UUID | None = None):
    thread_id = thread_id or uuid4()
    clean_title = (title or "New chat").strip()[:120] or "New chat"
    with pool().connection() as connection:
        tenant_id = ensure_personal_tenant(connection, owner_id)
        return connection.execute(
            "INSERT INTO chat_threads (id, tenant_id, owner_id, title, is_pinned, source) "
            "VALUES (%s, %s, %s, %s, false, 'studio') "
            "RETURNING id, title, is_pinned, created_at, updated_at, 0::int AS message_count",
            (thread_id, tenant_id, owner_id, clean_title),
        ).fetchone()


def update_chat_thread(owner_id: UUID, thread_id: UUID, *, title: str | None = None, is_pinned: bool | None = None):
    updates = []
    params: list = []
    if title is not None:
        updates.append("title=%s")
        params.append(title.strip()[:120] or "New chat")
    if is_pinned is not None:
        updates.append("is_pinned=%s")
        params.append(is_pinned)
    if not updates:
        return None
    updates.append("updated_at=now()")
    params.extend([thread_id, owner_id])
    with pool().connection() as connection:
        return connection.execute(
            f"UPDATE chat_threads SET {', '.join(updates)} "
            "WHERE id=%s AND owner_id=%s AND source='studio' "
            "RETURNING id, title, is_pinned, created_at, updated_at",
            tuple(params),
        ).fetchone()


def rename_chat_thread(owner_id: UUID, thread_id: UUID, title: str):
    return update_chat_thread(owner_id, thread_id, title=title)


def delete_chat_thread(owner_id: UUID, thread_id: UUID) -> bool:
    """Permanently delete a chat thread owned by `owner_id` (cascades to chat_messages)."""
    with pool().connection() as connection:
        removed = connection.execute(
            "DELETE FROM chat_threads WHERE id=%s AND owner_id=%s AND source='studio'",
            (thread_id, owner_id),
        ).rowcount
        return removed > 0


def duplicate_chat_thread(owner_id: UUID, thread_id: UUID):
    """Clone a chat thread and all its ordered messages under the same owner."""
    new_thread_id = uuid4()
    with pool().connection() as connection:
        orig = connection.execute(
            "SELECT id, title FROM chat_threads WHERE id=%s AND owner_id=%s AND source='studio'",
            (thread_id, owner_id),
        ).fetchone()
        if not orig:
            return None
        new_title = f"Copy of {orig['title']}"[:120]
        tenant_id = ensure_personal_tenant(connection, owner_id)
        created = connection.execute(
            "INSERT INTO chat_threads (id, tenant_id, owner_id, title, is_pinned, source) "
            "VALUES (%s, %s, %s, %s, false, 'studio') "
            "RETURNING id, title, is_pinned, created_at, updated_at",
            (new_thread_id, tenant_id, owner_id, new_title),
        ).fetchone()
        messages = connection.execute(
            "SELECT ordinal, role, content, mode, error, feedback, sources, assets, source_provenance, provenance_verified "
            "FROM chat_messages WHERE thread_id=%s ORDER BY ordinal ASC",
            (thread_id,),
        ).fetchall()
        for msg in messages:
            connection.execute(
                "INSERT INTO chat_messages ("
                "id, thread_id, ordinal, role, content, mode, error, feedback, sources, assets, source_provenance, provenance_verified"
                ") VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    uuid4(), new_thread_id, msg["ordinal"], msg["role"], msg["content"],
                    msg["mode"], msg["error"], msg["feedback"], Jsonb(msg["sources"] or []),
                    Jsonb(msg.get("assets") or []),
                    Jsonb(msg.get("source_provenance") or []), bool(msg.get("provenance_verified")),
                ),
            )
        return {**created, "message_count": len(messages)}


def get_chat_thread_with_messages(owner_id: UUID, thread_id: UUID):
    with pool().connection() as connection:
        thread = connection.execute(
            "SELECT id, title, is_pinned, created_at, updated_at FROM chat_threads "
            "WHERE id=%s AND owner_id=%s AND source='studio'",
            (thread_id, owner_id),
        ).fetchone()
        if not thread:
            return None
        messages = connection.execute(
            "SELECT id, thread_id, ordinal, role, content, mode, error, feedback, sources, assets, "
            "source_provenance, provenance_verified, created_at "
            "FROM chat_messages WHERE thread_id=%s ORDER BY ordinal ASC",
            (thread_id,),
        ).fetchall()
        return {**thread, "messages": messages}


def get_recent_chat_messages(owner_id: UUID, thread_id: UUID, *, limit: int = 8):
    """Load the latest `limit` messages for a thread owned by `owner_id` in chronological order."""
    with pool().connection() as connection:
        thread = connection.execute(
            "SELECT id FROM chat_threads WHERE id=%s AND owner_id=%s AND source='studio'",
            (thread_id, owner_id),
        ).fetchone()
        if not thread:
            return None
        rows = connection.execute(
            "SELECT ordinal, role, content, mode, error, source_provenance, provenance_verified "
            "FROM chat_messages WHERE thread_id=%s "
            "ORDER BY ordinal DESC LIMIT %s",
            (thread_id, max(1, min(30, limit))),
        ).fetchall()
        rows.reverse()
        return rows


def append_chat_message(
    owner_id: UUID,
    thread_id: UUID,
    *,
    role: str,
    content: str,
    mode: str = "answers",
    error: str = "",
    sources: list | None = None,
    assets: list | None = None,
    source_provenance: list | None = None,
    message_id: UUID | None = None,
    auto_title: str | None = None,
):
    message_id = message_id or uuid4()
    prov = list(source_provenance or [])
    with pool().connection() as connection:
        exists = connection.execute(
            "SELECT id, title FROM chat_threads WHERE id=%s AND owner_id=%s AND source='studio' FOR UPDATE",
            (thread_id, owner_id),
        ).fetchone()
        if not exists:
            return None
        next_ord = connection.execute(
            "SELECT COALESCE(MAX(ordinal) + 1, 0) AS next_ord FROM chat_messages WHERE thread_id=%s",
            (thread_id,),
        ).fetchone()["next_ord"]
        row = connection.execute(
            "INSERT INTO chat_messages ("
            "id, thread_id, ordinal, role, content, mode, error, sources, assets, source_provenance, provenance_verified"
            ") VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
            "RETURNING id, thread_id, ordinal, role, content, mode, error, feedback, sources, assets, "
            "source_provenance, provenance_verified, created_at",
            (
                message_id,
                thread_id,
                next_ord,
                role,
                content,
                mode,
                error,
                Jsonb(sources or []),
                Jsonb(assets or []),
                Jsonb(prov),
                bool(prov),
            ),
        ).fetchone()
        if auto_title and exists["title"] == "New chat":
            connection.execute(
                "UPDATE chat_threads SET title=%s, updated_at=now() WHERE id=%s AND owner_id=%s",
                (auto_title.strip()[:120] or "New chat", thread_id, owner_id),
            )
        else:
            connection.execute(
                "UPDATE chat_threads SET updated_at=now() WHERE id=%s AND owner_id=%s",
                (thread_id, owner_id),
            )
        return row


def update_chat_message(
    owner_id: UUID,
    thread_id: UUID,
    message_id: UUID,
    *,
    content: str | None = None,
    feedback: str | None = None,
    error: str | None = None,
    sources: list | None = None,
):
    updates = []
    params: list = []
    if content is not None:
        updates.append("content=%s")
        params.append(content)
    if feedback is not None:
        updates.append("feedback=%s")
        params.append(feedback)
    if error is not None:
        updates.append("error=%s")
        params.append(error)
    if sources is not None:
        updates.append("sources=%s")
        params.append(Jsonb(sources))
    if not updates:
        return None
    params.extend([thread_id, owner_id, message_id])
    with pool().connection() as connection:
        row = connection.execute(
            f"UPDATE chat_messages m SET {', '.join(updates)} "
            "FROM chat_threads t "
            "WHERE m.thread_id = t.id AND t.id = %s AND t.owner_id = %s AND t.source = 'studio' AND m.id = %s "
            "RETURNING m.id, m.thread_id, m.ordinal, m.role, m.content, m.mode, "
            "m.error, m.feedback, m.sources, m.created_at",
            tuple(params),
        ).fetchone()
        if row:
            connection.execute(
                "UPDATE chat_threads SET updated_at=now() WHERE id=%s AND owner_id=%s",
                (thread_id, owner_id),
            )
        return row


def rewind_chat_thread(owner_id: UUID, thread_id: UUID, *, from_ordinal: int, include_ordinal: bool = False):
    op = ">=" if include_ordinal else ">"
    with pool().connection() as connection:
        exists = connection.execute(
            "SELECT id FROM chat_threads WHERE id=%s AND owner_id=%s AND source='studio' FOR UPDATE",
            (thread_id, owner_id),
        ).fetchone()
        if not exists:
            return None
        removed = connection.execute(
            f"DELETE FROM chat_messages WHERE thread_id=%s AND ordinal {op} %s",
            (thread_id, from_ordinal),
        ).rowcount
        connection.execute(
            "UPDATE chat_threads SET updated_at=now() WHERE id=%s AND owner_id=%s",
            (thread_id, owner_id),
        )
        return {"thread_id": thread_id, "removed": removed}


# ---------------------------------------------------------------------------
# DB-Backed Idempotency Keys (migration 008 / F09 / T11)
# ---------------------------------------------------------------------------

def begin_idempotency_key(tenant_id: UUID, scope: str, idempotency_key: str, request_hash: str) -> tuple[str, dict | None]:
    """Atomically acquire an idempotency slot.

    Returns `(status, cached_body)` where `status` is `'acquired'`, `'replay'`, `'in_progress'`, or `'conflict'`.
    """
    with pool().connection() as connection:
        ensure_personal_tenant(connection, tenant_id)
        connection.execute(
            "DELETE FROM idempotency_keys WHERE expires_at <= now() "
            "AND tenant_id = %s AND scope = %s AND idempotency_key = %s",
            (tenant_id, scope, idempotency_key),
        )
        inserted = connection.execute(
            "INSERT INTO idempotency_keys (tenant_id, scope, idempotency_key, request_hash, state) "
            "VALUES (%s, %s, %s, %s, 'in_progress') "
            "ON CONFLICT (tenant_id, scope, idempotency_key) DO NOTHING "
            "RETURNING state",
            (tenant_id, scope, idempotency_key, request_hash),
        ).fetchone()
        if inserted:
            return "acquired", None
        existing = connection.execute(
            "SELECT request_hash, state, response_body FROM idempotency_keys "
            "WHERE tenant_id = %s AND scope = %s AND idempotency_key = %s",
            (tenant_id, scope, idempotency_key),
        ).fetchone()
        if not existing:
            return "acquired", None
        if existing["request_hash"] != request_hash:
            return "conflict", None
        if existing["state"] == "completed":
            return "replay", existing.get("response_body")
        return "in_progress", None


def complete_idempotency_key(tenant_id: UUID, scope: str, idempotency_key: str, status_code: int, body: dict) -> None:
    with pool().connection() as connection:
        connection.execute(
            "UPDATE idempotency_keys SET state='completed', response_status=%s, response_body=%s "
            "WHERE tenant_id=%s AND scope=%s AND idempotency_key=%s",
            (status_code, Jsonb(body), tenant_id, scope, idempotency_key),
        )


def fail_idempotency_key(tenant_id: UUID, scope: str, idempotency_key: str) -> None:
    with pool().connection() as connection:
        connection.execute(
            "DELETE FROM idempotency_keys "
            "WHERE tenant_id=%s AND scope=%s AND idempotency_key=%s AND state='in_progress'",
            (tenant_id, scope, idempotency_key),
        )


# ---------------------------------------------------------------------------
# Universal Visual Assets (migration 011)
# ---------------------------------------------------------------------------

def get_assets_by_ids(owner_id: UUID, asset_ids: list[UUID], *, public_only: bool = False):
    if not asset_ids:
        return []
    public_clause = (
        "AND d.classification = 'L0_PUBLIC' AND d.public_approved = true "
        "AND a.classification = 'L0_PUBLIC' "
        if public_only
        else ""
    )
    with pool().connection() as connection:
        return connection.execute(
            "SELECT a.id, a.document_id, d.name AS document_name, a.asset_index, a.asset_type, "
            "a.title, a.description, a.visible_text, a.search_tags, a.mime_type, a.width, a.height, "
            "a.byte_size, a.page, a.occurrences, a.section, a.storage_backend, a.storage_key, "
            "a.description_status, a.storage_status, a.is_retrievable, a.created_at "
            "FROM document_assets a "
            "JOIN documents d ON d.id = a.document_id "
            "WHERE a.id = ANY(%s) AND a.owner_id = %s AND d.owner_id = %s "
            "AND d.deleted_at IS NULL AND d.lifecycle_state = 'active' AND d.retrieval_enabled = true "
            "AND a.storage_status = 'stored' AND a.is_retrievable = true "
            f"{public_clause}"
            "ORDER BY a.asset_index ASC",
            (asset_ids, owner_id, owner_id),
        ).fetchall()


def get_assets_for_pages(
    owner_id: UUID,
    doc_page_pairs: list[tuple[UUID, int]],
    *,
    public_only: bool = False,
    limit: int = 12,
):
    if not doc_page_pairs:
        return []
    doc_ids = list({pair[0] for pair in doc_page_pairs})
    target_pages_int = sorted({int(p) for _, p in doc_page_pairs})
    target_pages_str = [str(p) for p in target_pages_int]
    target_set = {(str(d), int(p)) for d, p in doc_page_pairs}
    public_clause = (
        "AND d.classification = 'L0_PUBLIC' AND d.public_approved = true "
        "AND a.classification = 'L0_PUBLIC' "
        if public_only
        else ""
    )
    sql_limit = max(1, min(100, int(limit) * 4))
    with pool().connection() as connection:
        rows = connection.execute(
            "SELECT a.id, a.document_id, d.name AS document_name, a.asset_index, a.asset_type, "
            "a.title, a.description, a.visible_text, a.search_tags, a.mime_type, a.width, a.height, "
            "a.byte_size, a.page, a.occurrences, a.section, a.storage_backend, a.storage_key, "
            "a.description_status, a.storage_status, a.is_retrievable, a.created_at "
            "FROM document_assets a "
            "JOIN documents d ON d.id = a.document_id "
            "WHERE a.document_id = ANY(%s) AND a.owner_id = %s AND d.owner_id = %s "
            "AND d.deleted_at IS NULL AND d.lifecycle_state = 'active' AND d.retrieval_enabled = true "
            "AND a.storage_status = 'stored' AND a.is_retrievable = true "
            "AND (a.page = ANY(%s) OR EXISTS ("
            "  SELECT 1 FROM jsonb_array_elements(COALESCE(a.occurrences, '[]'::jsonb)) occ "
            "  WHERE (occ->>'page') = ANY(%s)"
            ")) "
            f"{public_clause}"
            "ORDER BY COALESCE(a.page, 0) ASC, a.asset_index ASC LIMIT %s",
            (doc_ids, owner_id, owner_id, target_pages_int, target_pages_str, sql_limit),
        ).fetchall()
    matched = []
    for r in rows:
        did = str(r["document_id"])
        pages = set()
        if r.get("page") is not None:
            pages.add(int(r["page"]))
        for occ in r.get("occurrences") or []:
            if isinstance(occ, dict) and occ.get("page") is not None:
                try:
                    pages.add(int(occ["page"]))
                except (TypeError, ValueError):
                    pass
        if any((did, p) in target_set for p in pages):
            matched.append(r)
            if len(matched) >= limit:
                break
    return matched


def list_assets_for_documents(
    owner_id: UUID,
    document_ids: list[UUID],
    *,
    public_only: bool = False,
    limit: int = 12,
):
    if not document_ids:
        return []
    public_clause = (
        "AND d.classification = 'L0_PUBLIC' AND d.public_approved = true "
        "AND a.classification = 'L0_PUBLIC' "
        if public_only
        else ""
    )
    with pool().connection() as connection:
        return connection.execute(
            "SELECT a.id, a.document_id, d.name AS document_name, a.asset_index, a.asset_type, "
            "a.title, a.description, a.visible_text, a.search_tags, a.mime_type, a.width, a.height, "
            "a.byte_size, a.page, a.occurrences, a.section, a.storage_backend, a.storage_key, "
            "a.description_status, a.storage_status, a.is_retrievable, a.created_at "
            "FROM document_assets a "
            "JOIN documents d ON d.id = a.document_id "
            "WHERE a.document_id = ANY(%s) AND a.owner_id = %s AND d.owner_id = %s "
            "AND d.deleted_at IS NULL AND d.lifecycle_state = 'active' AND d.retrieval_enabled = true "
            "AND a.storage_status = 'stored' AND a.is_retrievable = true "
            f"{public_clause}"
            "ORDER BY COALESCE(a.page, 0) ASC, a.asset_index ASC LIMIT %s",
            (document_ids, owner_id, owner_id, max(1, min(100, int(limit)))),
        ).fetchall()


def list_document_assets(owner_id: UUID, document_id: UUID):
    with pool().connection() as connection:
        return connection.execute(
            "SELECT a.id, a.document_id, d.name AS document_name, a.asset_index, a.asset_type, "
            "a.title, a.description, a.visible_text, a.search_tags, a.mime_type, a.width, a.height, "
            "a.byte_size, a.page, a.occurrences, a.section, a.storage_backend, a.storage_key, "
            "a.description_status, a.storage_status, a.is_retrievable, a.created_at "
            "FROM document_assets a "
            "JOIN documents d ON d.id = a.document_id "
            "WHERE a.document_id = %s AND a.owner_id = %s AND d.owner_id = %s "
            "AND d.deleted_at IS NULL AND d.lifecycle_state = 'active' "
            "AND a.storage_status = 'stored' "
            "ORDER BY COALESCE(a.page, 0) ASC, a.asset_index ASC",
            (document_id, owner_id, owner_id),
        ).fetchall()


def get_document_asset(owner_id: UUID, document_id: UUID, asset_id: UUID):
    with pool().connection() as connection:
        return connection.execute(
            "SELECT a.id, a.document_id, d.name AS document_name, a.asset_index, a.asset_type, "
            "a.title, a.description, a.visible_text, a.search_tags, a.mime_type, a.width, a.height, "
            "a.byte_size, a.page, a.occurrences, a.section, a.storage_backend, a.storage_key, "
            "a.description_status, a.storage_status, a.is_retrievable, a.created_at "
            "FROM document_assets a "
            "JOIN documents d ON d.id = a.document_id "
            "WHERE a.id = %s AND a.document_id = %s AND a.owner_id = %s AND d.owner_id = %s "
            "AND d.deleted_at IS NULL AND d.lifecycle_state = 'active'",
            (asset_id, document_id, owner_id, owner_id),
        ).fetchone()
