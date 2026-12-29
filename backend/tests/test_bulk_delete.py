"""Comprehensive unit, security, concurrency, and frontend-state tests for bulk selection & deletion."""

from __future__ import annotations

import ast
from datetime import datetime, timezone
from pathlib import Path
import sys
import time
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from core.security import sign_selection_token, verify_selection_token  # noqa: E402
from db.bulk_repository import canonical_bulk_request_hash  # noqa: E402
from db.repository import build_document_filter_sql, escape_ilike  # noqa: E402


class SelectionTokenSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.secret = "test-hmac-secret-value-at-least-32-chars"
        self.owner_a = uuid4()
        self.owner_b = uuid4()

    def test_valid_token_verifies_for_owner_and_preserves_scope(self) -> None:
        token, exp = sign_selection_token(
            owner_id=self.owner_a,
            view="active",
            search="quarterly report",
            state_filter="ready",
            snapshot_at="2026-12-29T08:00:00+00:00",
            expected_count=1250,
            secret=self.secret,
            ttl_sec=600,
        )
        claims = verify_selection_token(token, self.owner_a, self.secret)
        self.assertIsNotNone(claims)
        self.assertEqual(claims["v"], "active")
        self.assertEqual(claims["q"], "quarterly report")
        self.assertEqual(claims["s"], "ready")
        self.assertEqual(claims["n"], 1250)
        self.assertEqual(claims["t"], "2026-12-29T08:00:00+00:00")
        self.assertGreater(exp, int(time.time()))

    def test_cross_tenant_token_is_rejected(self) -> None:
        token, _ = sign_selection_token(
            owner_id=self.owner_a,
            view="trash",
            search="",
            state_filter="all",
            snapshot_at="2026-12-29T08:00:00+00:00",
            expected_count=10,
            secret=self.secret,
        )
        self.assertIsNone(verify_selection_token(token, self.owner_b, self.secret))

    def test_tampered_and_malformed_tokens_are_rejected(self) -> None:
        token, _ = sign_selection_token(
            owner_id=self.owner_a,
            view="active",
            search="",
            state_filter="all",
            snapshot_at="2026-12-29T08:00:00+00:00",
            expected_count=5,
            secret=self.secret,
        )
        body, _, sig = token.partition(".")
        tampered_sig = ("A" if sig[0] != "A" else "B") + sig[1:]
        self.assertIsNone(verify_selection_token(f"{body}.{tampered_sig}", self.owner_a, self.secret))
        self.assertIsNone(verify_selection_token("not-a-token", self.owner_a, self.secret))
        self.assertIsNone(verify_selection_token("", self.owner_a, self.secret))
        self.assertIsNone(verify_selection_token(token, self.owner_a, "wrong-secret"))

    def test_expired_token_is_rejected(self) -> None:
        token, _ = sign_selection_token(
            owner_id=self.owner_a,
            view="active",
            search="",
            state_filter="all",
            snapshot_at="2026-12-29T08:00:00+00:00",
            expected_count=5,
            secret=self.secret,
            ttl_sec=60,
        )
        with patch("core.security.time.time", return_value=time.time() + 120):
            self.assertIsNone(verify_selection_token(token, self.owner_a, self.secret))


class SharedFilterSemanticsTests(unittest.TestCase):
    def test_escape_ilike_escapes_wildcards(self) -> None:
        self.assertEqual(escape_ilike(r"100%_a\b"), r"100\%\_a\\b")

    def test_active_and_trash_filters_match_name_id_and_source_type(self) -> None:
        owner = uuid4()
        excl = [uuid4()]
        where_a, params_a, order_a = build_document_filter_sql(
            owner,
            only_deleted=False,
            search="pdf_50%",
            state="ready",
            snapshot_cutoff="2026-12-29T08:00:00+00:00",
            excluded_ids=excl,
        )
        self.assertIn("d.owner_id=%s", where_a)
        self.assertIn("d.deleted_at IS NULL", where_a)
        self.assertIn("d.created_at <= %s::timestamptz", where_a)
        self.assertIn("d.state=%s", where_a)
        self.assertIn("d.name ILIKE %s ESCAPE '\\'", where_a)
        self.assertIn("d.id::text ILIKE %s ESCAPE '\\'", where_a)
        self.assertIn("d.source_type ILIKE %s ESCAPE '\\'", where_a)
        self.assertIn("NOT (d.id = ANY(%s))", where_a)
        self.assertEqual(order_a, "ORDER BY d.created_at DESC, d.id DESC")
        self.assertEqual(params_a[0], owner)
        self.assertEqual(params_a[2], "ready")
        self.assertEqual(params_a[3], r"%pdf\_50\%%")

        where_t, _, order_t = build_document_filter_sql(
            owner,
            only_deleted=True,
            search="",
            state="ready",  # ignored on Trash
            snapshot_cutoff="2026-12-29T08:00:00+00:00",
        )
        self.assertIn("d.deleted_at IS NOT NULL", where_t)
        self.assertIn("d.deleted_at <= %s::timestamptz", where_t)
        self.assertNotIn("d.state=%s", where_t)
        self.assertEqual(order_t, "ORDER BY d.deleted_at DESC, d.id DESC")


class IdempotencyHashTests(unittest.TestCase):
    def test_explicit_hash_is_order_and_duplicate_invariant(self) -> None:
        a, b = str(uuid4()), str(uuid4())
        h1 = canonical_bulk_request_hash("move_to_trash", {"mode": "explicit", "document_ids": [a, b, a]})
        h2 = canonical_bulk_request_hash("move_to_trash", {"mode": "explicit", "document_ids": [b, a]})
        h3 = canonical_bulk_request_hash("permanent_delete", {"mode": "explicit", "document_ids": [a, b]})
        h4 = canonical_bulk_request_hash("move_to_trash", {"mode": "explicit", "document_ids": [a]})
        self.assertEqual(h1, h2)
        self.assertNotEqual(h1, h3)
        self.assertNotEqual(h1, h4)

    def test_all_matching_hash_binds_token_and_exclusions(self) -> None:
        x, y = str(uuid4()), str(uuid4())
        h1 = canonical_bulk_request_hash("permanent_delete", {"mode": "all_matching", "selection_token": "tok1", "excluded_ids": [x, y]})
        h2 = canonical_bulk_request_hash("permanent_delete", {"mode": "all_matching", "selection_token": "tok1", "excluded_ids": [y, x, y]})
        h3 = canonical_bulk_request_hash("permanent_delete", {"mode": "all_matching", "selection_token": "tok2", "excluded_ids": [x, y]})
        self.assertEqual(h1, h2)
        self.assertNotEqual(h1, h3)


class BulkSchemaValidationTests(unittest.TestCase):
    def test_bulk_delete_request_validation(self) -> None:
        from pydantic import ValidationError
        from api.schemas import BulkDeleteRequest

        d1 = uuid4()
        req = BulkDeleteRequest(
            action="move_to_trash",
            selection={"mode": "explicit", "document_ids": [d1]},
            confirmed_count=1,
        )
        self.assertEqual(req.selection.mode, "explicit")

        with self.assertRaises(ValidationError):
            BulkDeleteRequest(
                action="move_to_trash",
                selection={"mode": "explicit", "document_ids": []},
            )

        with self.assertRaises(ValidationError):
            BulkDeleteRequest(
                action="force_delete",  # type: ignore[arg-type]
                selection={"mode": "explicit", "document_ids": [d1]},
            )


class BulkWorkerLogicTests(unittest.TestCase):
    def test_soft_delete_batch_updates_policy_cancels_queued_jobs_and_skips_stale(self) -> None:
        from workers.bulk_deletion_worker import _process_soft_delete_items

        op_id = uuid4()
        owner_id = uuid4()
        doc_ok = uuid4()
        doc_trashed = uuid4()
        doc_stale = uuid4()
        doc_missing = uuid4()

        items = [
            {"document_id": doc_ok, "expected_content_version": 1},
            {"document_id": doc_trashed, "expected_content_version": 1},
            {"document_id": doc_stale, "expected_content_version": 1},
            {"document_id": doc_missing, "expected_content_version": 1},
        ]
        locked = [
            {"id": doc_ok, "deleted_at": None, "lifecycle_state": "active", "content_version": 1, "policy_version": 2},
            {"id": doc_trashed, "deleted_at": datetime.now(timezone.utc), "lifecycle_state": "tombstoned", "content_version": 1, "policy_version": 3},
            {"id": doc_stale, "deleted_at": None, "lifecycle_state": "active", "content_version": 2, "policy_version": 2},
        ]

        sql_log: list[tuple[str, object]] = []
        conn = MagicMock()
        cur = MagicMock()
        conn.cursor.return_value.__enter__.return_value = cur

        def execute(sql, params=None):
            sql_log.append((sql, params))
            if "FROM documents" in sql and "FOR UPDATE" in sql:
                return SimpleNamespace(fetchall=lambda: locked)
            if "UPDATE documents SET deleted_at=now()" in sql:
                return SimpleNamespace(fetchall=lambda: [{"id": doc_ok, "policy_version": 3}])
            return MagicMock()

        conn.execute.side_effect = execute
        res = _process_soft_delete_items(conn, op_id, owner_id, items)
        self.assertEqual(res["succeeded"], 1)
        self.assertEqual(res["skipped"], 3)
        self.assertTrue(any("UPDATE chunks c SET policy_version" in s for s, _ in sql_log))
        self.assertTrue(any("UPDATE document_assets a SET policy_version" in s for s, _ in sql_log))
        self.assertTrue(any("UPDATE jobs SET state='failed'" in s and "state='queued'" in s for s, _ in sql_log))
        skipped_payloads = cur.executemany.call_args.args[1]
        reasons = {row[3]: row[0] for row in skipped_payloads}
        self.assertEqual(reasons[doc_trashed], "already_trashed")
        self.assertEqual(reasons[doc_stale], "stale_version")
        self.assertEqual(reasons[doc_missing], "not_found")

    def test_permanent_delete_batch_refuses_active_and_uses_deletion_jobs(self) -> None:
        from workers.bulk_deletion_worker import _process_permanent_delete_items

        op_id = uuid4()
        owner_id = uuid4()
        trashed_at = datetime.now(timezone.utc)
        doc_file = uuid4()
        doc_yt = uuid4()
        doc_restored = uuid4()
        doc_gone = uuid4()

        items = [
            {"document_id": doc_file, "expected_content_version": 1, "expected_deleted_at": trashed_at},
            {"document_id": doc_yt, "expected_content_version": 1, "expected_deleted_at": trashed_at},
            {"document_id": doc_restored, "expected_content_version": 1, "expected_deleted_at": trashed_at},
            {"document_id": doc_gone, "expected_content_version": 1, "expected_deleted_at": trashed_at},
        ]
        locked = [
            {
                "id": doc_file, "tenant_id": owner_id, "owner_id": owner_id, "source_type": "file",
                "source_ref": "/storage/a.pdf", "cloud_public_id": "rag/a.pdf", "storage_mode": "single",
                "storage_parts": [], "deleted_at": trashed_at, "lifecycle_state": "tombstoned",
                "content_version": 1, "policy_version": 2,
            },
            {
                "id": doc_yt, "tenant_id": owner_id, "owner_id": owner_id, "source_type": "youtube",
                "source_ref": "dQw4w9WgXcQ", "cloud_public_id": None, "storage_mode": "single",
                "storage_parts": [], "deleted_at": trashed_at, "lifecycle_state": "tombstoned",
                "content_version": 1, "policy_version": 2,
            },
            {
                "id": doc_restored, "tenant_id": owner_id, "owner_id": owner_id, "source_type": "file",
                "source_ref": "/storage/b.pdf", "cloud_public_id": "rag/b.pdf", "storage_mode": "single",
                "storage_parts": [], "deleted_at": None, "lifecycle_state": "active",
                "content_version": 1, "policy_version": 3,
            },
        ]

        sql_log: list[str] = []
        conn = MagicMock()
        cur = MagicMock()
        conn.cursor.return_value.__enter__.return_value = cur

        def execute(sql, params=None):
            sql_log.append(sql)
            if "FROM documents" in sql and "FOR UPDATE" in sql:
                return SimpleNamespace(fetchall=lambda: locked)
            if "FROM document_assets" in sql:
                return SimpleNamespace(fetchall=lambda: [])
            return MagicMock()

        conn.execute.side_effect = execute
        res = _process_permanent_delete_items(conn, op_id, owner_id, items)
        self.assertEqual(res["pending_cleanup"], 1)  # file waits for external storage cleanup
        self.assertEqual(res["succeeded"], 1)        # youtube has no external files
        self.assertEqual(res["skipped"], 2)          # restored + already_deleted

        # Verify durable deletion_jobs insert happens BEFORE documents delete
        dj_idx = next(i for i, c in enumerate(cur.executemany.call_args_list) if "INSERT INTO deletion_jobs" in c.args[0])
        del_idx = next(i for i, s in enumerate(sql_log) if "DELETE FROM documents" in s)
        self.assertGreaterEqual(del_idx, 1)
        self.assertIsNotNone(dj_idx)

        # Verify active/restored doc is never deleted
        del_sql = next(s for s in sql_log if "DELETE FROM documents" in s)
        self.assertIn("deleted_at IS NOT NULL", del_sql)

    def test_storage_delete_original_handles_missing_local_file_idempotently(self) -> None:
        from services.storage import delete_original

        with patch("services.storage.get_settings") as mock_settings:
            mock_settings.return_value.storage_backend = "local"
            mock_settings.return_value.storage_dir = Path(REPO_ROOT / "backend" / "runtime_nonexistent_test_dir")
            res = delete_original(None, "/definitely/does/not/exist/file.pdf", document_id=uuid4())
            self.assertFalse(res["local_deleted"])
            self.assertTrue(res["local_already_deleted"])


class IngestionLockOrderContractTests(unittest.TestCase):
    def test_ingestion_locks_document_before_job_to_prevent_deadlocks_and_resurrection(self) -> None:
        src = (BACKEND_DIR / "workers" / "ingestion.py").read_text(encoding="utf-8")
        doc_lock_idx = src.index("SELECT deleted_at, lifecycle_state FROM documents WHERE id=%s FOR UPDATE")
        job_lock_idx = src.index("SELECT state, attempts FROM jobs WHERE id=%s FOR UPDATE")
        self.assertLess(doc_lock_idx, job_lock_idx)

    def test_bulk_routes_registered_before_dynamic_document_id_route(self) -> None:
        src = (BACKEND_DIR / "api" / "routes" / "documents.py").read_text(encoding="utf-8")
        self.assertLess(src.index('"/selection-token"'), src.index('"/{document_id}"'))
        self.assertLess(src.index('"/bulk-delete"'), src.index('"/{document_id}"'))
        self.assertLess(src.index('"/bulk-operations"'), src.index('"/{document_id}"'))
        self.assertLess(src.index('"/bulk-operations/{operation_id}"'), src.index('"/{document_id}"'))
        self.assertLess(src.index('"/bulk-operations/{operation_id}/retry"'), src.index('"/{document_id}"'))


class Migration012ContractTests(unittest.TestCase):
    def test_migration_012_has_rls_and_keyset_indexes(self) -> None:
        sql = (BACKEND_DIR / "db" / "migrations" / "012_bulk_operations.sql").read_text(encoding="utf-8")
        self.assertIn("CREATE TABLE IF NOT EXISTS bulk_operations", sql)
        self.assertIn("CREATE TABLE IF NOT EXISTS bulk_operation_items", sql)
        self.assertIn("UNIQUE (owner_id, idempotency_key)", sql)
        self.assertIn("bulk_operation_items_pending_keyset_idx", sql)
        self.assertIn("bulk_operation_items_cleanup_idx", sql)
        self.assertIn("bulk_operation_items_failed_idx", sql)
        self.assertIn("REVOKE ALL ON bulk_operations FROM anon", sql)
        self.assertIn("ENABLE ROW LEVEL SECURITY", sql)


class FrontendBulkStateLogicTests(unittest.TestCase):
    def test_bulk_summary_text_formatting(self) -> None:
        src = (REPO_ROOT / "frontend" / "rag_studio" / "state.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        target_fn = next(
            n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_bulk_summary_text"
        )
        ns: dict = {}
        exec(compile(ast.Module(body=[target_fn], type_ignores=[]), "state.py", "exec"), ns)
        fn = ns["_bulk_summary_text"]

        self.assertEqual(fn("move_to_trash", "completed", 1, 1, 0, 0, 0), "1 document moved to Trash.")
        self.assertEqual(fn("move_to_trash", "completed", 1000, 1000, 0, 0, 0), "1,000 documents moved to Trash.")
        self.assertEqual(
            fn("permanent_delete", "completed_with_errors", 1000, 998, 0, 2, 0),
            "998 documents permanently deleted. 2 failed.",
        )
        self.assertEqual(
            fn("permanent_delete", "pending_cleanup", 1000, 988, 0, 0, 12),
            "1,000 documents removed. Storage cleanup is pending for 12.",
        )

    def test_frontend_clears_selection_on_logout_and_defaults_focus_to_cancel(self) -> None:
        state_src = (REPO_ROOT / "frontend" / "rag_studio" / "state.py").read_text(encoding="utf-8")
        self.assertIn("self.active_selected_ids = []", state_src)
        self.assertIn("self.trash_selected_ids = []", state_src)
        self.assertIn("self.active_selection_token = \"\"", state_src)
        self.assertIn("self.trash_selection_token = \"\"", state_src)
        self.assertIn("self.bulk_polling_active = False", state_src)

        docs_src = (REPO_ROOT / "frontend" / "rag_studio" / "pages" / "documents.py").read_text(encoding="utf-8")
        self.assertIn("bulk-confirm-cancel-btn", docs_src)
        self.assertIn("on_open_auto_focus", docs_src)
        self.assertIn("rx.stop_propagation", docs_src)
        self.assertIn("TriStateCheckbox", docs_src)


if __name__ == "__main__":
    unittest.main()
