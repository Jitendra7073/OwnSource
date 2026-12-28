"""Opt-in real PostgreSQL multi-tenant isolation tests. Use a dedicated disposable test database."""

import os
from uuid import uuid4

import pytest

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_TESTS") != "1",
    reason="Requires a migrated disposable PostgreSQL/pgvector database",
)


def test_document_job_transaction_retry_and_owner_isolation():
    from db.pool import pool
    from db.repository import job_status, register_document, retry_job

    alice, bob = uuid4(), uuid4()
    accepted = register_document(alice, "test.txt", "file", "test.txt", {})
    document_id, job_id = accepted["document_id"], accepted["job_id"]
    try:
        assert job_status(alice, job_id)["state"] == "queued"
        assert job_status(bob, job_id) is None
        assert retry_job(alice, job_id) is False
        with pool().connection() as connection:
            connection.execute("UPDATE jobs SET state='failed' WHERE id=%s", (job_id,))
        assert retry_job(bob, job_id) is False
        assert retry_job(alice, job_id) is True
        assert job_status(alice, job_id)["state"] == "queued"
    finally:
        with pool().connection() as connection:
            connection.execute("DELETE FROM documents WHERE id=%s", (document_id,))


def test_filtered_vector_search_enforces_owner():
    from psycopg.types.json import Jsonb
    from db.pool import pool
    from db.repository import search_chunks

    alice, bob, document_id = uuid4(), uuid4(), uuid4()
    vector = [1.0] + [0.0] * 383
    try:
        with pool().connection() as connection:
            connection.execute(
                "INSERT INTO documents(id,owner_id,name,source_type,source_ref,state,retrieval_enabled) "
                "VALUES (%s,%s,'test','file','test','ready',true)",
                (document_id, alice),
            )
            connection.execute(
                "INSERT INTO chunks(document_id,ordinal,content,metadata,embedding) "
                "VALUES (%s,0,'token bucket',%s,%s::vector)",
                (document_id, Jsonb({"source": "test"}), str(vector)),
            )
        rows = search_chunks(alice, vector, [document_id], 4)
        assert len(rows) == 1
        assert rows[0]["distance"] == pytest.approx(0)
        with pytest.raises(ValueError):
            search_chunks(bob, vector, [document_id], 4)
    finally:
        with pool().connection() as connection:
            connection.execute("DELETE FROM documents WHERE id=%s", (document_id,))


@pytest.mark.parametrize("attempts, recovered_state", [(1, "queued"), (3, "failed")])
def test_stale_heartbeat_waits_for_worker_session_to_end(monkeypatch, attempts, recovered_state):
    import psycopg

    from core.config import get_settings
    from db.pool import CONNECTION_KWARGS, pool
    from db.repository import job_status, register_document
    from workers.dispatcher import celery_app, dispatch_once

    # This suite runs only against an explicitly enabled disposable database.
    monkeypatch.setattr(celery_app, "send_task", lambda *args, **kwargs: None)
    owner = uuid4()
    accepted = register_document(owner, "slow.txt", "file", "slow.txt", {})
    document_id, job_id = accepted["document_id"], accepted["job_id"]
    try:
        with pool().connection() as connection:
            connection.execute(
                "UPDATE jobs SET state='running', attempts=%s, "
                "heartbeat_at=now()-interval '10 minutes' WHERE id=%s",
                (attempts, job_id),
            )
        with psycopg.connect(get_settings().database_url, autocommit=True, **CONNECTION_KWARGS) as guard:
            assert guard.execute(
                "SELECT pg_try_advisory_lock(hashtextextended(%s,0)) AS acquired", (str(job_id),)
            ).fetchone()["acquired"]
            dispatch_once()
            assert job_status(owner, job_id)["state"] == "running"

        # Closing the worker session models a crash, releasing its lock.
        dispatch_once()
        assert job_status(owner, job_id)["state"] == recovered_state
        with pool().connection() as connection:
            assert connection.execute(
                "SELECT state FROM documents WHERE id=%s", (document_id,)
            ).fetchone()["state"] == ("failed" if attempts == 3 else "pending")
        # Dispatcher transaction locks must not leak into its pool.
        with psycopg.connect(get_settings().database_url, autocommit=True, **CONNECTION_KWARGS) as guard:
            assert guard.execute(
                "SELECT pg_try_advisory_lock(hashtextextended(%s,0)) AS acquired", (str(job_id),)
            ).fetchone()["acquired"]
    finally:
        with pool().connection() as connection:
            connection.execute("DELETE FROM documents WHERE id=%s", (document_id,))
