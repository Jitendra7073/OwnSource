"""Worker recovery regressions; database and broker boundaries are isolated."""

import importlib.util
import ast
import logging
from pathlib import Path
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4


def load_dispatcher():
    db_pool = ModuleType("db.pool")
    db_pool.pool = MagicMock()
    celery = ModuleType("workers.celery_app")
    celery.celery_app = MagicMock()
    spec = importlib.util.spec_from_file_location(
        "dispatcher_under_test", Path(__file__).resolve().parents[1] / "workers" / "dispatcher.py"
    )
    module = importlib.util.module_from_spec(spec)
    with patch.dict("sys.modules", {"db.pool": db_pool, "workers.celery_app": celery}):
        spec.loader.exec_module(module)
    return module


class WorkerRecoveryTests(unittest.TestCase):
    def dispatch(self, *, acquired, queued=False):
        module = load_dispatcher()
        job_id = uuid4()
        connection = MagicMock()
        statements = []

        def execute(sql, params=None):
            statements.append((sql, params))
            if "pg_try_advisory_xact_lock" in sql:
                return SimpleNamespace(fetchone=lambda: {"acquired": acquired})
            if sql.startswith("SELECT") and "heartbeat_at" in sql:
                return SimpleNamespace(fetchall=lambda: [{"id": job_id}])
            if sql.startswith("SELECT j.id"):
                return SimpleNamespace(fetchall=lambda: [{"id": job_id}] if queued else [])
            return MagicMock()

        connection.execute.side_effect = execute
        module.pool.return_value.connection.return_value.__enter__.return_value = connection
        module.dispatch_once()
        return module, job_id, statements

    def test_live_worker_with_expired_heartbeat_is_not_requeued(self):
        _, _, statements = self.dispatch(acquired=False)
        expired = [sql for sql, _ in statements if "error='Worker heartbeat expired'" in sql]
        self.assertEqual(expired, [])

    def test_dead_worker_is_recovered_under_its_job_lock(self):
        _, job_id, statements = self.dispatch(acquired=True)
        locks = [(sql, params) for sql, params in statements if "pg_try_advisory_xact_lock" in sql]
        self.assertEqual(len(locks), 1)
        self.assertEqual(locks[0][1], (str(job_id),))
        updates = [(sql, params) for sql, params in statements if "error='Worker heartbeat expired'" in sql]
        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0][1], (job_id,))
        self.assertIn("state='running'", updates[0][0])
        self.assertIn("heartbeat_at <", updates[0][0])

    def test_queued_jobs_still_reach_broker(self):
        module, job_id, _ = self.dispatch(acquired=False, queued=True)
        module.celery_app.send_task.assert_called_once_with("rag.ingest", args=[str(job_id)], retry=False, expires=120)


class HeartbeatTests(unittest.TestCase):
    def heartbeat_function(self):
        # Execute the actual heartbeat without importing OCR/embedding models.
        source = Path(__file__).resolve().parents[1] / "workers" / "ingestion.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "heartbeat")
        namespace = {"logger": logging.getLogger("heartbeat_test"), "pool": MagicMock()}
        exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), "exec"), namespace)
        return namespace["heartbeat"]

    def test_heartbeat_uses_session_holding_worker_lock(self):
        heartbeat = self.heartbeat_function()
        stop = MagicMock()
        stop.wait.side_effect = [False, True]
        guard = MagicMock()
        guard.execute.return_value.rowcount = 1
        job_id = uuid4()
        heartbeat(job_id, 2, stop, guard)
        sql, params = guard.execute.call_args.args
        self.assertIn("heartbeat_at=now()", sql)
        self.assertIn("attempts=%s AND state='running'", sql)
        self.assertEqual(params, (job_id, 2))

    def test_lost_lock_connection_does_not_renew_lease_on_another_session(self):
        heartbeat = self.heartbeat_function()
        stop = MagicMock()
        stop.wait.side_effect = [False, False, True]
        guard = MagicMock()
        guard.execute.side_effect = OSError("connection lost")
        with self.assertLogs("heartbeat_test", level="ERROR"):
            heartbeat(uuid4(), 1, stop, guard)
        self.assertEqual(guard.execute.call_count, 1)

    def test_heartbeat_stops_when_attempt_no_longer_owns_job(self):
        heartbeat = self.heartbeat_function()
        stop = MagicMock()
        stop.wait.side_effect = [False, False, True]
        guard = MagicMock()
        guard.execute.return_value.rowcount = 0
        heartbeat(uuid4(), 1, stop, guard)
        self.assertEqual(guard.execute.call_count, 1)


if __name__ == "__main__":
    unittest.main()
