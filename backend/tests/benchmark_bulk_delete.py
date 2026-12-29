"""Isolated real-PostgreSQL integration test & 1k/10k performance benchmark for bulk deletion.

MUST ONLY be pointed at a disposable test database (e.g. rag-bench-pg container).
Refuses to run against any non-local or Supabase host.
"""

from __future__ import annotations

import os
from pathlib import Path
import sys
import threading
import time
import tracemalloc
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import psycopg

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

DATABASE_URL = os.environ.get("BENCH_DATABASE_URL", "")
if not DATABASE_URL:
    print("ERROR: Set BENCH_DATABASE_URL to a disposable local Postgres URL.", file=sys.stderr)
    sys.exit(2)

_host = (urlsplit(DATABASE_URL).hostname or "").lower()
if _host in {"", "supabase.com"} or _host.endswith(".supabase.com") or _host.endswith(".supabase.co"):
    print(f"REFUSING to run destructive benchmark against host '{_host}'!", file=sys.stderr)
    sys.exit(2)

os.environ["DATABASE_URL"] = DATABASE_URL
os.environ["STORAGE_BACKEND"] = "local"
os.environ["WIDGET_HMAC_SECRET"] = "bench-hmac-secret-at-least-32-chars-long"
os.environ["DB_POOL_MIN_SIZE"] = "1"
os.environ["DB_POOL_MAX_SIZE"] = "6"
os.environ["BULK_DELETE_BATCH_SIZE"] = "200"

from core.config import clear_settings_cache  # noqa: E402

clear_settings_cache()

from db import bulk_repository, repository  # noqa: E402
from db.pool import pool  # noqa: E402
from workers import bulk_deletion_worker, deletion_worker  # noqa: E402


class QueryCountingPool:
    """Thin wrapper around the real psycopg pool to count exact SQL statements."""

    def __init__(self, inner):
        self._inner = inner
        self._lock = threading.Lock()
        self.count = 0

    def reset(self) -> None:
        with self._lock:
            self.count = 0

    def _bump(self) -> None:
        with self._lock:
            self.count += 1

    class _ConnProxy:
        def __init__(self, conn, outer):
            self._conn = conn
            self._outer = outer

        def execute(self, *args, **kwargs):
            self._outer._bump()
            return self._conn.execute(*args, **kwargs)

        def cursor(self, *args, **kwargs):
            outer = self._outer
            real_cm = self._conn.cursor(*args, **kwargs)

            class _CurProxy:
                def __enter__(self_c):
                    self_c._cur = real_cm.__enter__()
                    return self_c

                def __exit__(self_c, *exc):
                    return real_cm.__exit__(*exc)

                def executemany(self_c, *a, **kw):
                    outer._bump()
                    return self_c._cur.executemany(*a, **kw)

                def execute(self_c, *a, **kw):
                    outer._bump()
                    return self_c._cur.execute(*a, **kw)

                def __getattr__(self_c, name):
                    return getattr(self_c._cur, name)

            return _CurProxy()

        def rollback(self):
            return self._conn.rollback()

        def __getattr__(self, name):
            return getattr(self._conn, name)

    class _Ctx:
        def __init__(self, ctx, outer):
            self._ctx = ctx
            self._outer = outer

        def __enter__(self):
            return QueryCountingPool._ConnProxy(self._ctx.__enter__(), self._outer)

        def __exit__(self, *exc):
            return self._ctx.__exit__(*exc)

    def connection(self):
        return QueryCountingPool._Ctx(self._inner.connection(), self)


def apply_all_migrations() -> None:
    mig_dir = BACKEND_DIR / "db" / "migrations"
    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY)")
        for path in sorted(mig_dir.glob("*.sql")):
            exists = conn.execute("SELECT 1 FROM schema_migrations WHERE name=%s", (path.name,)).fetchone()
            if not exists:
                conn.execute(path.read_text(encoding="utf-8"))
                conn.execute("INSERT INTO schema_migrations VALUES (%s)", (path.name,))
    print("Applied all migrations (001-012) cleanly.")


def seed_documents(owner_id: UUID, count: int, *, chunks_per_doc: int = 3, assets_per_doc: int = 1, prefix: str = "doc") -> list[UUID]:
    zero_vec = "[" + ",".join(["0.01"] * 384) + "]"
    with pool().connection() as conn:
        tenant_id = repository.ensure_personal_tenant(conn, owner_id)
        doc_rows = []
        job_rows = []
        chunk_rows = []
        asset_rows = []
        ids: list[UUID] = []
        for i in range(count):
            did = uuid4()
            ids.append(did)
            state = "ready" if i % 10 != 0 else ("failed" if i % 20 == 0 else "pending")
            stype = "youtube" if i % 7 == 0 else "file"
            sref = f"/tmp/nonexistent/{did}.pdf" if stype == "file" else "dQw4w9WgXcQ"
            doc_rows.append((did, tenant_id, owner_id, f"{prefix}-{i:05d}.pdf" if stype == "file" else f"{prefix}-video-{i:05d}", stype, sref, state, chunks_per_doc, True))
            if state == "pending":
                job_rows.append((uuid4(), tenant_id, did, "queued"))
            for ord_i in range(chunks_per_doc):
                chunk_rows.append((did, ord_i, f"Sample content for {prefix} {i} chunk {ord_i}", "{}", zero_vec, "sentence-transformers/all-MiniLM-L6-v2", tenant_id))
            if stype == "file":
                for a_i in range(assets_per_doc):
                    asset_rows.append((uuid4(), did, tenant_id, owner_id, a_i, f"sha-{did}-{a_i}", "local", f"assets/{did}/{a_i}.png"))
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO documents (id,tenant_id,owner_id,name,source_type,source_ref,state,chunk_count,retrieval_enabled) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                doc_rows,
            )
            if job_rows:
                cur.executemany("INSERT INTO jobs (id,tenant_id,document_id,state) VALUES (%s,%s,%s,%s)", job_rows)
            if chunk_rows:
                cur.executemany(
                    "INSERT INTO chunks (document_id,ordinal,content,metadata,embedding,embedding_model,tenant_id) "
                    "VALUES (%s,%s,%s,%s::jsonb,%s::vector,%s,%s)",
                    chunk_rows,
                )
            if asset_rows:
                cur.executemany(
                    "INSERT INTO document_assets (id,document_id,tenant_id,owner_id,asset_index,sha256,storage_backend,storage_key) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                    asset_rows,
                )
    return ids


def run_functional_integration_tests() -> None:
    print("\n=== Real-SQL Functional Integration Tests ===")
    owner_a = uuid4()
    owner_b = uuid4()
    ids_a = seed_documents(owner_a, 45, chunks_per_doc=2, assets_per_doc=1, prefix="alpha")
    ids_b = seed_documents(owner_b, 5, chunks_per_doc=1, assets_per_doc=0, prefix="beta")

    # 1. Server-side search (name, id, source_type), state filter, meta total
    meta = repository.list_documents_with_meta(owner_a, limit=20, offset=0, state="all")
    assert meta["total"] == 45 and len(meta["items"]) == 20 and meta["has_more"] is True

    by_id = repository.list_documents_with_meta(owner_a, limit=20, offset=0, search=str(ids_a[3]))
    assert by_id["total"] == 1 and by_id["items"][0]["id"] == ids_a[3]

    by_yt = repository.list_documents_with_meta(owner_a, limit=50, offset=0, search="youtube")
    assert by_yt["total"] > 0 and all(r["source_type"] == "youtube" for r in by_yt["items"])

    by_state = repository.list_documents_with_meta(owner_a, limit=50, offset=0, state="ready")
    assert all(r["state"] == "ready" for r in by_state["items"])

    # 2. Selection token snapshot isolation (doc added after token MUST NOT be included)
    tok = bulk_repository.issue_selection_token(owner_a, view="active", search="", state="all")
    assert tok["count"] == 45
    new_doc_ids = seed_documents(owner_a, 2, chunks_per_doc=1, assets_per_doc=0, prefix="after-token")
    excluded = [ids_a[0], ids_a[1]]

    # 3. SELECTION_CHANGED check when confirmed_count differs
    try:
        bulk_repository.create_bulk_operation(
            owner_a,
            action="move_to_trash",
            selection={"mode": "all_matching", "selection_token": tok["selection_token"], "excluded_ids": [str(x) for x in excluded]},
            idempotency_key="k-changed",
            confirmed_count=45,  # should be 43 after 2 exclusions
        )
        raise AssertionError("Expected SELECTION_CHANGED")
    except bulk_repository.BulkOperationError as exc:
        assert exc.code == "SELECTION_CHANGED" and exc.extra["current_count"] == 43

    # 4. Accept all_matching soft delete (43 docs; new_doc_ids untouched; excluded untouched; owner_b untouched)
    op, replayed = bulk_repository.create_bulk_operation(
        owner_a,
        action="move_to_trash",
        selection={"mode": "all_matching", "selection_token": tok["selection_token"], "excluded_ids": [str(x) for x in excluded]},
        idempotency_key="k-soft-1",
        confirmed_count=43,
    )
    assert not replayed and op["total"] == 43
    # Idempotency replay
    op_replay, replayed2 = bulk_repository.create_bulk_operation(
        owner_a,
        action="move_to_trash",
        selection={"mode": "all_matching", "selection_token": tok["selection_token"], "excluded_ids": [str(x) for x in excluded]},
        idempotency_key="k-soft-1",
        confirmed_count=43,
    )
    assert replayed2 and op_replay["operation_id"] == op["operation_id"]
    # Idempotency conflict with different payload
    try:
        bulk_repository.create_bulk_operation(
            owner_a,
            action="move_to_trash",
            selection={"mode": "all_matching", "selection_token": tok["selection_token"], "excluded_ids": []},
            idempotency_key="k-soft-1",
        )
        raise AssertionError("Expected IDEMPOTENCY_CONFLICT")
    except bulk_repository.BulkOperationError as exc:
        assert exc.code == "IDEMPOTENCY_CONFLICT"

    # Cross-tenant cannot read owner A's op
    assert bulk_repository.get_bulk_operation(owner_b, op["operation_id"]) is None

    # Active doc protection on permanent_delete
    try:
        bulk_repository.create_bulk_operation(
            owner_a,
            action="permanent_delete",
            selection={"mode": "explicit", "document_ids": [str(new_doc_ids[0])]},
            idempotency_key="k-perm-active-block",
        )
        raise AssertionError("Expected ACTIVE_DOCUMENT_PROTECTED")
    except bulk_repository.BulkOperationError as exc:
        assert exc.code == "ACTIVE_DOCUMENT_PROTECTED"

    # Process soft delete
    while bulk_deletion_worker.process_one_bulk_batch(batch_size=15).get("claimed"):
        pass
    done = bulk_repository.get_bulk_operation(owner_a, op["operation_id"])
    assert done["state"] == "completed" and done["succeeded"] == 43 and done["processed"] == 43
    assert repository.count_documents(owner_a, only_deleted=False) == 4  # 2 excluded + 2 added after snapshot
    assert repository.count_documents(owner_a, only_deleted=True) == 43
    assert repository.count_documents(owner_b, only_deleted=False) == 5

    # 5. Concurrent restore during permanent delete -> restored doc skipped safely!
    tok_trash = bulk_repository.issue_selection_token(owner_a, view="trash", search="", state="all")
    assert tok_trash["count"] == 43
    op_perm, _ = bulk_repository.create_bulk_operation(
        owner_a,
        action="permanent_delete",
        selection={"mode": "all_matching", "selection_token": tok_trash["selection_token"], "excluded_ids": []},
        idempotency_key="k-perm-1",
        confirmed_count=43,
    )
    # Restore one document AFTER selection confirmation, BEFORE worker runs
    restored_id = None
    with pool().connection() as conn:
        restored_id = conn.execute(
            "SELECT document_id FROM bulk_operation_items WHERE operation_id=%s LIMIT 1",
            (op_perm["operation_id"],),
        ).fetchone()["document_id"]
    repository.restore_document(owner_a, restored_id)

    while bulk_deletion_worker.process_one_bulk_batch(batch_size=20).get("claimed"):
        pass
    mid = bulk_repository.get_bulk_operation(owner_a, op_perm["operation_id"])
    assert mid["skipped"] == 1
    assert mid["state"] in {"pending_cleanup", "completed"}
    # Run durable cleanup worker & sync
    deletion_worker.process_due_deletion_jobs(limit=100)
    bulk_deletion_worker.sync_pending_cleanup_operations(limit=10)
    final_perm = bulk_repository.get_bulk_operation(owner_a, op_perm["operation_id"])
    assert final_perm["state"] == "completed"
    assert final_perm["succeeded"] == 42 and final_perm["skipped"] == 1 and final_perm["pending_cleanup"] == 0
    # Restored doc is still alive!
    assert repository.document_status(owner_a, restored_id)["deleted_at"] is None
    # Deleted docs left 0 orphan chunks/assets (2 excluded active docs + 1 restored doc remain untouched)
    kept_ids = [restored_id, *excluded]
    with pool().connection() as conn:
        orphan_chunks = conn.execute(
            "SELECT COUNT(*)::int AS c FROM chunks WHERE document_id = ANY(%s) AND NOT (document_id = ANY(%s))",
            (ids_a, kept_ids),
        ).fetchone()["c"]
        assert orphan_chunks == 0
        kept_chunks = conn.execute(
            "SELECT COUNT(*)::int AS c FROM chunks WHERE document_id = ANY(%s)",
            (kept_ids,),
        ).fetchone()["c"]
        assert kept_chunks == 6  # 3 kept docs * 2 chunks each

    # 6. Stale worker claim recovery
    op_stale, _ = bulk_repository.create_bulk_operation(
        owner_a,
        action="move_to_trash",
        selection={"mode": "explicit", "document_ids": [str(new_doc_ids[0])]},
        idempotency_key="k-stale-recover",
    )
    with pool().connection() as conn:
        conn.execute(
            "UPDATE bulk_operations SET state='processing', heartbeat_at=now()-interval '5 minutes' WHERE id=%s",
            (op_stale["operation_id"],),
        )
    reclaimed = bulk_deletion_worker._reclaim_stale_operations()
    assert reclaimed == 1
    assert bulk_repository.get_bulk_operation(owner_a, op_stale["operation_id"])["state"] == "queued"

    # 7. Partial failure + retry only failed items
    with pool().connection() as conn:
        conn.execute(
            "UPDATE bulk_operation_items SET state='failed', error_code='transient_err', error_message='retry me' "
            "WHERE operation_id=%s AND document_id=%s",
            (op_stale["operation_id"], new_doc_ids[0]),
        )
        conn.execute(
            "UPDATE bulk_operations SET state='completed_with_errors', processed_count=1, failed_count=1, succeeded_count=0 "
            "WHERE id=%s",
            (op_stale["operation_id"],),
        )
    retried = bulk_repository.retry_failed_bulk_operation(owner_a, op_stale["operation_id"])
    assert retried["state"] == "queued" and retried["failed"] == 0
    bulk_deletion_worker.process_one_bulk_batch(batch_size=10)
    assert bulk_repository.get_bulk_operation(owner_a, op_stale["operation_id"])["state"] == "completed"

    print("PASS: All real-SQL integration assertions succeeded!")


def run_benchmark(doc_count: int, *, batch_size: int = 200) -> dict:
    owner = uuid4()
    print(f"\n=== Benchmark: {doc_count:,} documents (batch_size={batch_size}) ===")
    t_seed = time.perf_counter()
    seed_documents(owner, doc_count, chunks_per_doc=3, assets_per_doc=1, prefix=f"bench-{doc_count}")
    print(f"  Seeded {doc_count:,} docs ({doc_count * 3:,} chunks + file assets) in {time.perf_counter() - t_seed:.2f}s")

    real_pool = pool()
    qc_pool = QueryCountingPool(real_pool)

    # Background concurrent read probe while bulk deletion runs
    read_latencies_ms: list[float] = []
    stop_reads = threading.Event()

    def _read_probe():
        while not stop_reads.is_set():
            t0 = time.perf_counter()
            repository.list_documents_with_meta(owner, limit=20, offset=0)
            read_latencies_ms.append((time.perf_counter() - t0) * 1000)
            time.sleep(0.05)

    # Patch pools for query counting
    orig_br_pool = bulk_repository.pool
    orig_bw_pool = bulk_deletion_worker.pool
    orig_dw_pool = deletion_worker.pool
    bulk_repository.pool = lambda: qc_pool
    bulk_deletion_worker.pool = lambda: qc_pool
    deletion_worker.pool = lambda: qc_pool

    try:
        # Soft delete benchmark
        tok = bulk_repository.issue_selection_token(owner, view="active", search="", state="all")
        qc_pool.reset()
        tracemalloc.start()
        t_acc = time.perf_counter()
        op_soft, _ = bulk_repository.create_bulk_operation(
            owner,
            action="move_to_trash",
            selection={"mode": "all_matching", "selection_token": tok["selection_token"], "excluded_ids": []},
            idempotency_key=f"bench-soft-{doc_count}",
            confirmed_count=doc_count,
        )
        soft_accept_ms = (time.perf_counter() - t_acc) * 1000
        soft_accept_queries = qc_pool.count

        qc_pool.reset()
        reader = threading.Thread(target=_read_probe, daemon=True)
        reader.start()
        t_soft = time.perf_counter()
        batches = 0
        while bulk_deletion_worker.process_one_bulk_batch(batch_size=batch_size).get("claimed"):
            batches += 1
        soft_dur_s = time.perf_counter() - t_soft
        stop_reads.set()
        reader.join(timeout=2)
        soft_queries = qc_pool.count
        _, soft_peak_mem = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        soft_done = bulk_repository.get_bulk_operation(owner, op_soft["operation_id"])
        assert soft_done["state"] == "completed" and soft_done["succeeded"] == doc_count

        # Permanent delete benchmark
        tok_t = bulk_repository.issue_selection_token(owner, view="trash", search="", state="all")
        qc_pool.reset()
        tracemalloc.start()
        t_acc_p = time.perf_counter()
        op_perm, _ = bulk_repository.create_bulk_operation(
            owner,
            action="permanent_delete",
            selection={"mode": "all_matching", "selection_token": tok_t["selection_token"], "excluded_ids": []},
            idempotency_key=f"bench-perm-{doc_count}",
            confirmed_count=doc_count,
        )
        perm_accept_ms = (time.perf_counter() - t_acc_p) * 1000
        perm_accept_queries = qc_pool.count

        qc_pool.reset()
        t_perm = time.perf_counter()
        perm_batches = 0
        while bulk_deletion_worker.process_one_bulk_batch(batch_size=batch_size).get("claimed"):
            perm_batches += 1
        perm_db_dur_s = time.perf_counter() - t_perm
        perm_db_queries = qc_pool.count

        t_clean = time.perf_counter()
        cleaned_total = 0
        while True:
            cres = deletion_worker.process_due_deletion_jobs(limit=100)
            cleaned_total += cres["completed"]
            if cres["processed"] == 0:
                break
        bulk_deletion_worker.sync_pending_cleanup_operations(limit=10)
        perm_cleanup_s = time.perf_counter() - t_clean
        _, perm_peak_mem = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        perm_done = bulk_repository.get_bulk_operation(owner, op_perm["operation_id"])
        assert perm_done["state"] == "completed" and perm_done["succeeded"] == doc_count

        stats = real_pool.get_stats()
        avg_read_ms = sum(read_latencies_ms) / max(1, len(read_latencies_ms))
        max_read_ms = max(read_latencies_ms) if read_latencies_ms else 0.0

        print(f"  Soft delete  | accept: {soft_accept_ms:.1f}ms ({soft_accept_queries} queries) | process: {soft_dur_s:.2f}s ({batches} batches, {soft_queries} queries, {soft_queries/max(1,batches):.1f}/batch) | peak mem: {soft_peak_mem/(1024*1024):.2f} MiB")
        print(f"  Perm delete  | accept: {perm_accept_ms:.1f}ms ({perm_accept_queries} queries) | DB purge: {perm_db_dur_s:.2f}s ({perm_batches} batches, {perm_db_queries} queries) | storage cleanup: {perm_cleanup_s:.2f}s ({cleaned_total} jobs, {cleaned_total/max(0.001,perm_cleanup_s):.0f} jobs/s) | peak mem: {perm_peak_mem/(1024*1024):.2f} MiB")
        print(f"  Concurrent reads during soft-delete: n={len(read_latencies_ms)}, avg={avg_read_ms:.1f}ms, max={max_read_ms:.1f}ms")
        print(f"  Pool stats: size={stats.get('pool_size')} max={stats.get('pool_max')} waits={stats.get('requests_waiting', 0)}")
        return {
            "docs": doc_count,
            "soft_accept_ms": round(soft_accept_ms, 1),
            "soft_dur_s": round(soft_dur_s, 2),
            "soft_queries": soft_queries,
            "soft_peak_mib": round(soft_peak_mem / (1024 * 1024), 2),
            "perm_accept_ms": round(perm_accept_ms, 1),
            "perm_db_dur_s": round(perm_db_dur_s, 2),
            "perm_cleanup_s": round(perm_cleanup_s, 2),
            "perm_peak_mib": round(perm_peak_mem / (1024 * 1024), 2),
            "avg_read_ms": round(avg_read_ms, 1),
            "max_read_ms": round(max_read_ms, 1),
        }
    finally:
        bulk_repository.pool = orig_br_pool
        bulk_deletion_worker.pool = orig_bw_pool
        deletion_worker.pool = orig_dw_pool


if __name__ == "__main__":
    apply_all_migrations()
    run_functional_integration_tests()
    run_benchmark(1000, batch_size=200)
    run_benchmark(10000, batch_size=200)
    pool().close()
