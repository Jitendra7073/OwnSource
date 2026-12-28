"""Dependency-free tests for ingestion throughput and public progress."""

from datetime import datetime, timedelta, timezone
import ast
import asyncio
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from core.job_progress import job_telemetry
from services.embedding_batches import embed_batches


class IngestionProgressTests(unittest.TestCase):
    def test_duplicate_text_reuses_vectors_but_preserves_chunk_order(self):
        calls = []

        def encode(texts):
            calls.append(texts)
            return [[float(len(text))] for text in texts]

        chunks = [SimpleNamespace(page_content=t, metadata={}) for t in ["one", "two", "one", "four", "two"]]
        batches = list(embed_batches(chunks, SimpleNamespace(embed_documents=encode), batch_size=2))
        self.assertEqual([v for _, _, vectors in batches for v in vectors], [[3.0], [3.0], [3.0], [4.0], [3.0]])
        self.assertEqual(sum(map(len, calls)), 3)
        self.assertEqual([offset for offset, _, _ in batches], [0, 2, 4])

    def test_context_is_part_of_embedding_cache_key(self):
        calls = []
        def encode(texts):
            calls.extend(texts)
            return [[1.0] for _ in texts]
        chunks = [SimpleNamespace(page_content="same", metadata={"source": s}) for s in ["a", "b"]]
        list(embed_batches(chunks, SimpleNamespace(embed_documents=encode)))
        self.assertEqual(calls, ["[a]\nsame", "[b]\nsame"])

    def test_model_count_mismatch_is_rejected(self):
        chunks = [SimpleNamespace(page_content="text", metadata={})]
        with self.assertRaises(ValueError):
            list(embed_batches(chunks, SimpleNamespace(embed_documents=lambda texts: [])))

    def test_embedding_cache_is_not_shared_between_documents(self):
        model = SimpleNamespace(embed_documents=lambda texts: [[1.0] for _ in texts])
        chunks = [SimpleNamespace(page_content="text", metadata={})]
        self.assertEqual(list(embed_batches(chunks, model))[0][2], [[1.0]])
        model.embed_documents = lambda texts: [[2.0] for _ in texts]
        self.assertEqual(list(embed_batches(chunks, model))[0][2], [[2.0]])

    def test_large_document_groups_progress_without_losing_chunks(self):
        chunks = [SimpleNamespace(page_content=f"chunk {i}", metadata={}) for i in range(1024)]
        model = SimpleNamespace(embed_documents=lambda texts: [[1.0] for _ in texts])
        batches = list(embed_batches(chunks, model))
        self.assertEqual(len(batches), 8)
        self.assertEqual(sum(len(batch) for _, batch, _ in batches), 1024)

    def test_queued_job_does_not_claim_to_be_processing(self):
        now = datetime.now(timezone.utc)
        result = job_telemetry({"state": "queued", "created_at": now - timedelta(seconds=90), "dispatched_at": now}, now=now)
        self.assertEqual(result["activity"], "Waiting for a worker")
        self.assertEqual(result["elapsed_seconds"], 90)

    def test_heartbeat_liveness_is_distinct_from_progress(self):
        now = datetime.now(timezone.utc)
        result = job_telemetry({"state": "running", "stage": "parsing", "heartbeat_at": now,
                                "stage_started_at": now - timedelta(seconds=120)}, now=now)
        self.assertEqual(result["activity"], "Worker active")
        self.assertEqual(result["stage_elapsed_seconds"], 120)
        result = job_telemetry({"state": "running", "heartbeat_at": now - timedelta(seconds=95)}, now=now)
        self.assertEqual(result["activity"], "Worker heartbeat delayed")

    def test_finished_elapsed_time_stops_at_completion(self):
        now = datetime.now(timezone.utc)
        result = job_telemetry({"state": "succeeded", "created_at": now - timedelta(seconds=200),
                                "updated_at": now - timedelta(seconds=100)}, now=now)
        self.assertEqual(result["elapsed_seconds"], 100)


class TrackerTests(unittest.TestCase):
    def state_tree(self):
        path = Path(__file__).resolve().parents[2] / "frontend" / "rag_studio" / "state.py"
        return ast.parse(path.read_text(encoding="utf-8"))

    def test_queued_retry_hides_previous_attempt_progress(self):
        names = {"JobItem", "_fmt_timestamp", "_stage_to_step", "_job_from_dict"}
        nodes = [node for node in self.state_tree().body if getattr(node, "name", None) in names]
        namespace = {"dataclass": dataclass}
        exec(compile(ast.Module(body=nodes, type_ignores=[]), "tracker", "exec"), namespace)
        job = namespace["_job_from_dict"]({"state": "queued", "stage": "embedding", "progress": 80,
                                          "progress_detail": {"message": "Old attempt", "total": 100}})
        self.assertEqual(job.stage, "queued")
        self.assertEqual(job.progress, 0)
        self.assertEqual(job.work_count, "")
        self.assertNotEqual(job.detail, "Old attempt")

    def test_polling_recovers_from_server_error_then_observes_completion(self):
        state_class = next(node for node in self.state_tree().body if isinstance(node, ast.ClassDef) and node.name == "AppState")
        node = next(node for node in state_class.body if getattr(node, "name", "") == "poll_job_loop")
        node.decorator_list = []
        responses = [SimpleNamespace(ok=False, status_code=503, error="Temporary outage"),
                     SimpleNamespace(ok=True, status_code=200, data={"id": "job", "state": "succeeded"})]
        get_job = AsyncMock(side_effect=responses)
        namespace = {
            "asyncio": SimpleNamespace(sleep=AsyncMock()),
            "RagBackendClient": lambda *args: SimpleNamespace(get_job=get_job),
            "DEFAULT_BACKEND_URL": "http://test",
            "_job_from_dict": lambda row: SimpleNamespace(**row),
        }
        exec(compile(ast.Module(body=[node], type_ignores=[]), "tracker", "exec"), namespace)

        class State:
            polling_active = True
            poll_generation = 1
            polling_job_id = "job"
            poll_interval_sec = 2
            access_token = "test"
            refresh_token = ""
            recent_jobs = []
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
            def _record_rate_limit(self, result):
                pass

        state = State()
        asyncio.run(namespace["poll_job_loop"](state, 1))
        self.assertEqual(state.active_job.state, "succeeded")
        self.assertFalse(state.polling_active)
        self.assertEqual(state.job_error, "")
        self.assertEqual(get_job.await_count, 2)


if __name__ == "__main__":
    unittest.main()
