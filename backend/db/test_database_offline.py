"""Offline checks. No settings, database connections or network required."""

import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from db import bulk_repository, migrate, pool as db_pool, repository, widget_repository
from db import run_migrations_and_audit as audit

DB = Path(migrate.__file__).parent


class MigrationTests(TestCase):
    def test_compose_blocks_startup_until_all_logins_exist(self):
        conn = MagicMock()
        names = ["rag_api_login", "rag_worker_login"]
        conn.execute.return_value.fetchall.return_value = [(names[0],)]
        with self.assertRaisesRegex(RuntimeError, "rag_worker_login"):
            migrate._check_service_logins(conn, names)
        conn.execute.return_value.fetchall.return_value = [(name,) for name in names]
        migrate._check_service_logins(conn, names)

    def test_table_inventory_accounts_for_dropped_tables(self):
        tables = {"schema_migrations"}
        for path in sorted((DB / "migrations").glob("*.sql")):
            for op, table in re.findall(
                r"^(CREATE|DROP) TABLE (?:IF (?:NOT )?EXISTS )?(\w+)", path.read_text(encoding="utf8"), re.M
            ):
                if op == "CREATE":
                    tables.add(table)
                else:
                    tables.remove(table)
        for path in [DB / "migrations/016_security_and_integrity.sql", audit.VERIFY_SQL_PATH]:
            inventory = path.read_text(encoding="utf8").split("ARRAY[\n")[1].split("]")[0]
            self.assertEqual(set(re.findall(r"'(\w+)'", inventory)), tables)

    def test_dispatcher_can_only_sweep_expired_revocations(self):
        sql = " ".join((DB / "provision_runtime_roles.sql").read_text().split())
        grants = re.findall(r"GRANT ([^;]+) TO rag_dispatcher;", sql)
        self.assertEqual([g for g in grants if "revoked_sessions" in g],
                         ["DELETE, SELECT (digest, expires_at) ON revoked_sessions"])
        self.assertIn("ON revoked_sessions AS RESTRICTIVE FOR ALL TO rag_dispatcher "
                      "USING (expires_at <= now());", sql)

    def test_drift_precedes_new_files(self):
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = [("002.sql", "wrong")]
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "001.sql").write_text("SELECT 42")
            (directory / "002.sql").write_text("SELECT 43")
            with self.assertRaisesRegex(RuntimeError, "002.sql"):
                migrate._apply(conn, directory)
        conn.transaction.assert_not_called()

    def test_index_build_checks_validity_outside_transaction(self):
        conn = MagicMock()
        sql = (DB / "migrations/017_concurrent_indexes.sql").read_text()
        conn.execute.return_value.fetchone.return_value = (False,)
        with self.assertRaisesRegex(RuntimeError, "Invalid index"):
            migrate._apply_indexes(conn, sql)
        conn.execute.return_value.fetchone.return_value = (True,)
        migrate._apply_indexes(conn, sql)
        conn.transaction.assert_not_called()

    def test_legacy_backfill_and_per_file_transactions(self):
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = [("001.sql", None)]
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for i in range(1, 4):
                (directory / f"00{i}.sql").write_text(f"SELECT {i}")
            migrate._apply(conn, directory)
        self.assertEqual(conn.transaction.call_count, 2)
        queries = [call.args[0] for call in conn.execute.call_args_list]
        self.assertNotIn("SELECT 1", queries)
        self.assertTrue(any(q.startswith("UPDATE schema_migrations") for q in queries))


class ConfigurationTests(TestCase):
    def test_transaction_pool_rejects_worker_and_disables_api_preparation(self):
        settings = MagicMock(database_url="postgresql://localhost:6543/db", embedding_dim=384)
        with patch.object(db_pool, "get_settings", return_value=settings), patch.object(db_pool, "ConnectionPool") as factory:
            with patch.dict(os.environ, SERVICE_ROLE="worker"), self.assertRaises(ValueError):
                db_pool.pool.__wrapped__()
            factory.assert_not_called()
            with patch.dict(os.environ, SERVICE_ROLE="api"):
                db_pool.pool.__wrapped__()
            self.assertIsNone(factory.call_args.kwargs["kwargs"]["prepare_threshold"])
            self.assertIsNone(factory.call_args.kwargs["configure"])

    def test_audit_blocks_grants_rls_mismatch_and_old_vector(self):
        with patch.object(audit.psycopg, "connect") as connect, patch("builtins.print"):
            conn = connect.return_value.__enter__.return_value
            conn.execute.return_value.fetchall.side_effect = [
                [], [dict(rls_enabled=True, rls_forced=False, client_grants=[]),
                     dict(rls_enabled=True, rls_forced=True, client_grants=["PUBLIC"])],
                [{"relation": "chunks"}], [], [],
                [dict(extname="vector", extversion="0.7.4"), dict(extname="pg_trgm", extversion="1.6")], [],
            ]
            self.assertEqual(audit.run_audit("unused"), 9)


class RepositoryTests(TestCase):
    def connection(self, module):
        pool = self.enterContext(patch.object(module, "pool"))
        return pool.return_value.connection.return_value.__enter__.return_value

    def test_quarantine_survives_bulk_tombstone(self):
        conn = self.connection(repository)
        repository.restore_document(uuid4(), uuid4())
        sql = conn.execute.call_args_list[0].args[0]
        self.assertIn("screening_status='quarantined'", sql)
        self.assertIn("screening_status <> 'quarantined'", sql)

    def test_retry_locks_parent_then_checks_job_state(self):
        conn = self.connection(repository)
        conn.execute.return_value.rowcount = 0
        self.assertFalse(repository.retry_job(uuid4(), uuid4()))
        parent, job = conn.execute.call_args_list
        self.assertIn("FOR UPDATE OF d", parent.args[0])
        self.assertIn("screening_status <> 'quarantined'", parent.args[0])
        self.assertIn("state='failed'", job.args[0])

    def test_client_provenance_is_never_verified(self):
        conn = self.connection(repository)
        owner, thread = uuid4(), uuid4()
        repository.append_chat_message(owner, thread, role="assistant", content="x", source_provenance=[{"fake": True}])
        params = conn.execute.call_args_list[2].args[1]
        self.assertEqual(params[-2].obj, [])
        self.assertIs(params[-1], False)
        for edit, invalidate in [({"feedback": "up"}, False), ({"content": "y"}, True), ({"sources": []}, True)]:
            conn.reset_mock()
            repository.update_chat_message(owner, thread, uuid4(), **edit)
            self.assertEqual("provenance_verified=false" in conn.execute.call_args_list[0].args[0], invalidate)

    def test_processing_bulk_operation_is_untouched(self):
        conn = self.connection(bulk_repository)
        op = dict(id=uuid4(), state="processing", action="move_to_trash", selection_mode="all_matching")
        conn.execute.return_value.fetchone.return_value = op
        self.assertEqual(bulk_repository.retry_failed_bulk_operation(uuid4(), op["id"])["state"], "processing")
        conn.execute.assert_called_once()

    def test_rollback_uses_release_and_rejects_changed_documents(self):
        conn = self.connection(widget_repository)
        doc, owner, widget = uuid4(), uuid4(), uuid4()
        existing = dict(tenant_id=owner, published_version=2, system_instructions="draft")
        pinned = dict(document_id=str(doc), content_version=1, policy_version=2)
        release = dict(config={}, system_instructions="published", approved_documents=[pinned])
        cursor = conn.execute.return_value
        cursor.fetchone.side_effect = [existing, release, existing, release, existing]
        cursor.fetchall.side_effect = [[], [dict(id=doc, content_version=1, policy_version=2)], [], []]
        with self.assertRaises(ValueError):
            widget_repository.rollback_widget_version(owner, widget, 1)
        conn.reset_mock()
        widget_repository.rollback_widget_version(owner, widget, 1)
        calls = conn.execute.call_args_list
        self.assertIn("FOR SHARE", calls[2].args[0])
        self.assertEqual(calls[3].args[1][6], "published")
        self.assertEqual(calls[3].args[1][7].obj, [pinned])
        self.assertEqual(calls[5].args[1], (widget, [doc]))
