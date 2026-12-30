import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

from core.session_store import SessionRevocationStore


@pytest.mark.skipif(os.getenv("RUN_DB_TESTS") != "1", reason="requires disposable migrated DB")
def test_migrations_and_tenant_tables():
    migrations = Path(__file__).parents[1] / "db" / "migrations"
    with psycopg.connect(os.environ["DATABASE_URL"]) as db:
        applied = db.execute("SELECT name FROM schema_migrations").fetchall()
        assert {row[0] for row in applied} == {path.name for path in migrations.glob("*.sql")}
        assert db.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'").fetchone()
        tables = {"documents", "jobs", "chunks", "chat_threads", "chat_messages", "widgets"}
        protected = db.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND rowsecurity"
        ).fetchall()
        assert tables <= {row[0] for row in protected}


@pytest.mark.skipif(os.getenv("RUN_DB_TESTS") != "1", reason="requires disposable migrated DB")
def test_revocation_survives_restart_and_redis_miss():
    token, session = uuid4().hex, f"sid:{uuid4()}"
    writer, reader = SessionRevocationStore(), SessionRevocationStore()
    if os.getenv("RUN_REDIS_TESTS") == "1":
        reader.configure_redis(os.environ["REDIS_URL"])
    try:
        assert not reader.is_revoked(session)
        writer.revoke(token, session, ttl_sec=60)
        assert reader.is_revoked(token)
        assert reader.are_any_revoked(["refreshed", session])
    finally:
        reader.close()


@pytest.mark.skipif(os.getenv("RUN_ROLE_TESTS") != "1", reason="requires provisioned test roles")
def test_dispatcher_can_only_remove_expired_revocations():
    active, expired = uuid4().hex, uuid4().hex
    with psycopg.connect(os.environ["DATABASE_URL"]) as db:
        db.execute("SET LOCAL ROLE rag_api")
        db.execute(
            "INSERT INTO revoked_sessions (digest, expires_at) VALUES "
            "(%s, now() + interval '1 hour'), (%s, now() - interval '1 hour')",
            (active, expired),
        )
        db.execute("SET LOCAL ROLE rag_dispatcher")
        deleted = db.execute(
            "DELETE FROM revoked_sessions WHERE digest IN (%s, %s) RETURNING digest",
            (active, expired),
        ).fetchall()
        assert deleted == [(expired,)]
        db.rollback()
