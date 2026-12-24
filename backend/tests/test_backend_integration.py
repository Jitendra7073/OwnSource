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
