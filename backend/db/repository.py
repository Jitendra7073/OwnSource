"""Owner-isolated PostgreSQL repository for documents, jobs, vector search, and chat history."""

from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from db.pool import pool


# ---------------------------------------------------------------------------
# Documents & Jobs (strictly scoped by owner_id)
# ---------------------------------------------------------------------------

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
        connection.execute(
            "INSERT INTO documents (id,owner_id,name,source_type,source_ref,options,storage_mode,storage_parts) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
            (document_id, owner_id, name, source_type, source_ref, Jsonb(options), storage_mode, Jsonb(storage_parts or [])),
        )
        connection.execute(
            "INSERT INTO jobs (id,document_id) VALUES (%s,%s)", (job_id, document_id)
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


def list_documents(
    owner_id: UUID,
    limit: int = 20,
    offset: int = 0,
    *,
    include_deleted: bool = False,
    only_deleted: bool = False,
):
    if only_deleted:
        where = "WHERE owner_id=%s AND deleted_at IS NOT NULL"
        order = "ORDER BY deleted_at DESC"
    elif include_deleted:
        where = "WHERE owner_id=%s"
        order = "ORDER BY created_at DESC"
    else:
        where = "WHERE owner_id=%s AND deleted_at IS NULL"
        order = "ORDER BY created_at DESC"
    with pool().connection() as connection:
        return connection.execute(
            "SELECT id,name,source_type,state,cloud_public_id,storage_mode,storage_parts,chunk_count,"
            "retrieval_enabled,deleted_at,created_at "
            f"FROM documents {where} {order} LIMIT %s OFFSET %s",
            (owner_id, limit, offset),
        ).fetchall()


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
            "SELECT id,owner_id,name,source_type,source_ref,state,options,cloud_public_id,"
            "storage_mode,storage_parts,chunk_count,retrieval_enabled,deleted_at,created_at "
            "FROM documents WHERE id=%s AND owner_id=%s",
            (document_id, owner_id),
        ).fetchone()


def get_document_chunks(owner_id: UUID, document_id: UUID):
    with pool().connection() as connection:
        return connection.execute(
            "SELECT c.ordinal, c.content, c.metadata "
            "FROM chunks c JOIN documents d ON d.id = c.document_id "
            "WHERE c.document_id=%s AND d.owner_id=%s "
            "ORDER BY c.ordinal ASC",
            (document_id, owner_id),
        ).fetchall()


def set_document_retrieval(owner_id: UUID, document_id: UUID, enabled: bool):
    with pool().connection() as connection:
        return connection.execute(
            "UPDATE documents SET retrieval_enabled=%s "
            "WHERE id=%s AND owner_id=%s AND deleted_at IS NULL "
            "RETURNING id,name,source_type,state,cloud_public_id,storage_mode,storage_parts,chunk_count,"
            "retrieval_enabled,deleted_at,created_at",
            (enabled, document_id, owner_id),
        ).fetchone()


def soft_delete_document(owner_id: UUID, document_id: UUID):
    """Move a document to Trash and immediately exclude it from retrieval & dispatch."""
    with pool().connection() as connection:
        row = connection.execute(
            "UPDATE documents SET deleted_at=now(), retrieval_enabled=false "
            "WHERE id=%s AND owner_id=%s AND deleted_at IS NULL "
            "RETURNING id,name,deleted_at,retrieval_enabled",
            (document_id, owner_id),
        ).fetchone()
        if not row:
            return None
        connection.execute(
            "UPDATE jobs SET state='failed', error='Document moved to trash', updated_at=now() "
            "WHERE document_id=%s AND state='queued'",
            (document_id,),
        )
        return row


def restore_document(owner_id: UUID, document_id: UUID):
    """Restore a trashed document back to active inventory."""
    with pool().connection() as connection:
        return connection.execute(
            "UPDATE documents "
            "SET deleted_at=NULL, retrieval_enabled=(state='ready') "
            "WHERE id=%s AND owner_id=%s AND deleted_at IS NOT NULL "
            "RETURNING id,name,source_type,state,cloud_public_id,storage_mode,storage_parts,chunk_count,"
            "retrieval_enabled,deleted_at,created_at",
            (document_id, owner_id),
        ).fetchone()


def permanently_delete_document(owner_id: UUID, document_id: UUID, *, require_trashed: bool = True):
    """Hard-delete a document plus ALL chunks (embeddings) and jobs atomically."""
    with pool().connection() as connection:
        doc = connection.execute(
            "SELECT id, source_type, source_ref, cloud_public_id, storage_mode, storage_parts, deleted_at "
            "FROM documents WHERE id=%s AND owner_id=%s FOR UPDATE",
            (document_id, owner_id),
        ).fetchone()
        if not doc:
            return None, "not_found"
        if require_trashed and doc["deleted_at"] is None:
            return doc, "not_trashed"
        deleted_chunks = connection.execute(
            "DELETE FROM chunks WHERE document_id=%s", (document_id,)
        ).rowcount
        connection.execute("DELETE FROM jobs WHERE document_id=%s", (document_id,))
        connection.execute("DELETE FROM documents WHERE id=%s AND owner_id=%s", (document_id, owner_id))
        return {**doc, "deleted_chunks": deleted_chunks}, "deleted"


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


def _verify_ready_documents(connection, owner_id: UUID, document_ids) -> None:
    ready = connection.execute(
        "SELECT id FROM documents "
        "WHERE id=ANY(%s) AND owner_id=%s AND state='ready' "
        "AND deleted_at IS NULL AND retrieval_enabled=true",
        (document_ids, owner_id),
    ).fetchall()
    if {row["id"] for row in ready} != set(document_ids):
        raise ValueError(
            "All requested documents must belong to you, be finished, not in trash, and enabled for retrieval"
        )


def search_chunks(
    owner_id: UUID,
    vector,
    document_ids,
    k,
    *,
    query_text: str | None = None,
    embedding_model: str | None = None,
):
    """Owner-isolated vector (or hybrid pgvector + Postgres FTS RRF) chunk retrieval."""
    if embedding_model is None:
        from rag_pipeline.Indexing import EMBEDDING_MODEL_NAME
        embedding_model = EMBEDDING_MODEL_NAME
    with pool().connection() as connection:
        _verify_ready_documents(connection, owner_id, document_ids)
        clean_q = (query_text or "").strip()
        if clean_q:
            pool_k = max(k * 3, 12)
            return connection.execute(
                "WITH dense AS ("
                "  SELECT document_id, ordinal, embedding <=> %s::vector AS distance, "
                "         ROW_NUMBER() OVER (ORDER BY embedding <=> %s::vector ASC) AS rnk "
                "  FROM chunks WHERE document_id=ANY(%s) AND embedding_model=%s "
                "  ORDER BY distance ASC LIMIT %s"
                "), lexical AS ("
                "  SELECT document_id, ordinal, "
                "         ts_rank_cd(to_tsvector('english', content), websearch_to_tsquery('english', %s)) AS kw_score, "
                "         ROW_NUMBER() OVER ("
                "           ORDER BY ts_rank_cd(to_tsvector('english', content), websearch_to_tsquery('english', %s)) DESC"
                "         ) AS rnk "
                "  FROM chunks WHERE document_id=ANY(%s) AND embedding_model=%s "
                "    AND to_tsvector('english', content) @@ websearch_to_tsquery('english', %s) "
                "  LIMIT %s"
                "), fused AS ("
                "  SELECT COALESCE(d.document_id, l.document_id) AS document_id, "
                "         COALESCE(d.ordinal, l.ordinal) AS ordinal, "
                "         COALESCE(d.distance, 1.0) AS distance, "
                "         COALESCE(l.kw_score, 0.0) AS kw_score, "
                "         COALESCE(1.0 / (60.0 + d.rnk), 0.0) + COALESCE(1.0 / (60.0 + l.rnk), 0.0) AS rrf_score "
                "  FROM dense d FULL OUTER JOIN lexical l "
                "    ON d.document_id = l.document_id AND d.ordinal = l.ordinal "
                "  ORDER BY rrf_score DESC, distance ASC LIMIT %s"
                ") "
                "SELECT c.document_id, c.ordinal, c.content, c.metadata, "
                "       (c.embedding <=> %s::vector) AS distance, f.kw_score, f.rrf_score "
                "FROM fused f "
                "JOIN chunks c ON c.document_id = f.document_id AND c.ordinal = f.ordinal "
                "ORDER BY f.rrf_score DESC, distance ASC",
                (
                    str(vector), str(vector), document_ids, embedding_model, pool_k,
                    clean_q, clean_q, document_ids, embedding_model, clean_q, pool_k,
                    k,
                    str(vector),
                ),
            ).fetchall()
        return connection.execute(
            "WITH topk AS ("
            "  SELECT document_id, ordinal, embedding <=> %s::vector AS distance "
            "  FROM chunks WHERE document_id=ANY(%s) AND embedding_model=%s "
            "  ORDER BY distance LIMIT %s"
            ") "
            "SELECT c.document_id, c.ordinal, c.content, c.metadata, t.distance "
            "FROM topk t "
            "JOIN chunks c ON c.document_id = t.document_id AND c.ordinal = t.ordinal "
            "ORDER BY t.distance ASC",
            (str(vector), document_ids, embedding_model, k),
        ).fetchall()


def get_chunks_by_ranges(owner_id: UUID, doc_ordinal_ranges: list[tuple[UUID, int, int]]) -> list[dict]:
    """Fetch contiguous chunk windows for heading-run and adjacent-context expansion."""
    if not doc_ordinal_ranges:
        return []
    clauses = []
    params: list = [owner_id]
    for doc_id, lo, hi in doc_ordinal_ranges:
        clauses.append("(c.document_id=%s AND c.ordinal BETWEEN %s AND %s)")
        params.extend([doc_id, max(0, int(lo)), int(hi)])
    with pool().connection() as connection:
        return connection.execute(
            "SELECT c.document_id, c.ordinal, c.content, c.metadata, 0.0::float AS distance "
            "FROM chunks c JOIN documents d ON d.id = c.document_id "
            f"WHERE d.owner_id=%s AND d.deleted_at IS NULL AND d.retrieval_enabled=true "
            f"AND ({' OR '.join(clauses)}) "
            "ORDER BY c.document_id, c.ordinal ASC",
            tuple(params),
        ).fetchall()


def get_all_document_chunks_if_small(
    owner_id: UUID,
    document_ids,
    *,
    max_total_chars: int = 16000,
) -> list[dict] | None:
    """Return every chunk in ordinal order when selected docs fit comfortably in context."""
    with pool().connection() as connection:
        _verify_ready_documents(connection, owner_id, document_ids)
        total = connection.execute(
            "SELECT COALESCE(SUM(length(content)), 0)::int AS total_chars "
            "FROM chunks WHERE document_id=ANY(%s)",
            (document_ids,),
        ).fetchone()["total_chars"]
        if total == 0 or total > max_total_chars:
            return None
        return connection.execute(
            "SELECT c.document_id, c.ordinal, c.content, c.metadata, 0.0::float AS distance "
            "FROM chunks c WHERE c.document_id=ANY(%s) "
            "ORDER BY c.document_id, c.ordinal ASC",
            (document_ids,),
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
        return connection.execute(
            "INSERT INTO chat_threads (id, owner_id, title, is_pinned, source) VALUES (%s, %s, %s, false, 'studio') "
            "RETURNING id, title, is_pinned, created_at, updated_at, 0::int AS message_count",
            (thread_id, owner_id, clean_title),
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
        created = connection.execute(
            "INSERT INTO chat_threads (id, owner_id, title, is_pinned, source) VALUES (%s, %s, %s, false, 'studio') "
            "RETURNING id, title, is_pinned, created_at, updated_at",
            (new_thread_id, owner_id, new_title),
        ).fetchone()
        messages = connection.execute(
            "SELECT ordinal, role, content, mode, error, feedback, sources "
            "FROM chat_messages WHERE thread_id=%s ORDER BY ordinal ASC",
            (thread_id,),
        ).fetchall()
        for msg in messages:
            connection.execute(
                "INSERT INTO chat_messages (id, thread_id, ordinal, role, content, mode, error, feedback, sources) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    uuid4(), new_thread_id, msg["ordinal"], msg["role"], msg["content"],
                    msg["mode"], msg["error"], msg["feedback"], Jsonb(msg["sources"] or []),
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
            "SELECT id, thread_id, ordinal, role, content, mode, error, feedback, sources, created_at "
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
            "SELECT ordinal, role, content, mode, error "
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
    message_id: UUID | None = None,
    auto_title: str | None = None,
):
    message_id = message_id or uuid4()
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
            "INSERT INTO chat_messages (id, thread_id, ordinal, role, content, mode, error, sources) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s) "
            "RETURNING id, thread_id, ordinal, role, content, mode, error, feedback, sources, created_at",
            (message_id, thread_id, next_ord, role, content, mode, error, Jsonb(sources or [])),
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
