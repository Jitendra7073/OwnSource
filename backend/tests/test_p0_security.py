"""P0 security containment & reliability regression tests (stdlib unittest, CI-compatible).

Covers:
- F01 / T2: Public widgets default disabled; auto-selection removed; default persistence is memory.
- F02 / T3: Output/DLP gate blocks high-confidence secrets, redacts public PII, fails closed on
  scanner error, sanitizes citation snippets, and buffers SSE so ZERO answer/citation bytes leave
  before validation completes (including provider error and reauthorization denial).
- F08 / T9: `rag_only` ingestion retains staged input across transient failures and deletes it
  only after successful publication or terminal failure / trash.
- F09 / T10: RedisTokenBucket fails closed (`backend_unavailable=True`) on expensive tiers during
  Redis outages when enabled, while keeping bounded local fallback for low-cost tiers.
- F10 / T12: Chat page contains zero automatic external preview/favicon URLs.
- F14: Generation kill switch and LLM model allowlist fail safely.
"""

from __future__ import annotations

import ast
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from core.config import clear_settings_cache, get_settings
from core.output_guard import (
    SAFE_BLOCK_MESSAGE,
    SAFE_UNAVAILABLE_MESSAGE,
    scan_sensitive_secrets,
    validate_citation_snippet,
    validate_output_text,
)
from core.widget_config import default_widget_config_dict, to_public_widget_config
from services import models as models_service

try:
    from core.rate_limiter import InMemoryTokenBucket, RateLimitRule, RedisTokenBucket
    _HAS_RATE_LIMITER = True
except ModuleNotFoundError:
    _HAS_RATE_LIMITER = False

try:
    from services.rag_service import iter_rag_answer_chunks, run_rag_answer, sanitize_public_sources
    _HAS_RAG_SERVICE = True
except ModuleNotFoundError:
    _HAS_RAG_SERVICE = False

try:
    from workers import ingestion as ingestion_worker
    _HAS_INGESTION = True
except ModuleNotFoundError:
    _HAS_INGESTION = False

REPO_ROOT = Path(__file__).resolve().parents[2]


class _FakeConnCtx:
    def __init__(self, conn):
        self._conn = conn

    def __enter__(self):
        return self._conn

    def __exit__(self, *args):
        return False


class _FakeCursorCtx:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def executemany(self, _sql, _rows):
        return None


class _FakePool:
    def __init__(self, *, deleted_at=None, state="running", attempts=1, fail_on_insert=False):
        self.deleted_at = deleted_at
        self.state = state
        self.attempts = attempts
        self.fail_on_insert = fail_on_insert
        self.executed: list[tuple[str, tuple | None]] = []

    def connection(self):
        return _FakeConnCtx(self)

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        if self.fail_on_insert and "DELETE FROM chunks" in sql:
            raise RuntimeError("simulated DB failure during publication")
        parent = self

        class _Res:
            def fetchone(self_inner):
                return {
                    "state": parent.state,
                    "attempts": parent.attempts,
                    "deleted_at": parent.deleted_at,
                }

        return _Res()

    def cursor(self):
        if self.fail_on_insert:
            raise RuntimeError("simulated DB cursor failure")
        return _FakeCursorCtx()


def _load_rag_service_for_synthetic_test():
    """Import rag_service even when fastapi/psycopg are absent by injecting minimal stubs."""
    if _HAS_RAG_SERVICE:
        return sys.modules["services.rag_service"]

    fake_fastapi = SimpleNamespace(
        HTTPException=type("HTTPException", (Exception,), {
            "__init__": lambda self, status_code, detail="": (
                setattr(self, "status_code", status_code),
                setattr(self, "detail", detail),
                super(type(self), self).__init__(detail),
            )
        })
    )
    fake_db = SimpleNamespace(repository=SimpleNamespace())
    with patch.dict(sys.modules, {"fastapi": fake_fastapi, "db": fake_db, "db.repository": fake_db.repository}):
        import importlib
        mod = importlib.import_module("services.rag_service")
        return importlib.reload(mod)


class P0SecurityDefaultsTests(unittest.TestCase):
    def tearDown(self) -> None:
        clear_settings_cache()

    def test_public_widgets_disabled_and_fail_closed_defaults(self) -> None:
        with patch.dict(
            os.environ,
            {
                "PUBLIC_WIDGETS_ENABLED": "",
                "GENERATION_KILL_SWITCH": "",
                "RATE_LIMIT_FAIL_CLOSED_EXPENSIVE": "",
                "WIDGET_SESSION_TTL_SEC": "",
            },
            clear=False,
        ):
            # Remove keys so defaults are tested cleanly
            for k in (
                "PUBLIC_WIDGETS_ENABLED",
                "GENERATION_KILL_SWITCH",
                "RATE_LIMIT_FAIL_CLOSED_EXPENSIVE",
                "WIDGET_SESSION_TTL_SEC",
            ):
                os.environ.pop(k, None)
            clear_settings_cache()
            s = get_settings()
            self.assertFalse(s.public_widgets_enabled)
            self.assertFalse(s.generation_kill_switch)
            self.assertTrue(s.rate_limit_fail_closed_expensive)
            self.assertEqual(s.widget_session_ttl_sec, 3600)

    def test_widget_default_persistence_is_memory(self) -> None:
        pub = to_public_widget_config(default_widget_config_dict())
        self.assertEqual(pub["behavior"]["persistence"], "memory")

    def test_frontend_widget_new_load_has_no_auto_selection(self) -> None:
        src = (REPO_ROOT / "frontend" / "rag_studio" / "widget_state.py").read_text(encoding="utf-8")
        self.assertNotIn('if d.get("state") == "ready"][:10]', src)
        tree = ast.parse(src)
        self.assertIsNotNone(tree)

    def test_frontend_chat_has_zero_external_link_previews(self) -> None:
        src = (REPO_ROOT / "frontend" / "rag_studio" / "pages" / "chat.py").read_text(encoding="utf-8")
        self.assertNotIn("api.microlink.io", src)
        self.assertNotIn("google.com/s2/favicons", src)
        # Ensure chat.py still parses cleanly
        self.assertIsNotNone(ast.parse(src))


class P0OutputGuardTests(unittest.TestCase):
    def test_blocks_high_confidence_secrets(self) -> None:
        # Construct synthetic secrets dynamically so static scanners never confuse them with real creds.
        synthetic_cases = [
            ("google_api_key", "AIza" + "SyA1b2C3d4E5f6G7h8I9j0K1l2M3n4O"),
            ("openai_or_anthropic_key", "sk-" + "proj-" + "AbCdEfGhIjKlMnOpQrStUvWx123456"),
            ("aws_access_key", "AKIA" + "IOSFODNN7EXAMPLE"),
            ("github_token", "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6"),
            ("private_key_block", "-----BEGIN RSA " + "PRIVATE KEY-----\nMIIE..."),
            ("url_with_credentials", "postgres://svc_user:" + "Sup3rS3cretPw@db.internal:5432/app"),
            ("jwt_token", "eyJhbGciOiJIUzI1NiJ9." + "eyJzdWIiOiIxMjM0NTY3ODkwIn0." + "SflKxwRJSMeKKF2QT4fwpMeJf36POk6y"),
        ]
        for expected_rule, secret_val in synthetic_cases:
            with self.subTest(rule=expected_rule):
                hits = scan_sensitive_secrets(f"Found value: {secret_val} in text.")
                self.assertIn(expected_rule, hits)
                res = validate_output_text(f"Found value: {secret_val} in text.", public_channel=True)
                self.assertFalse(res.allowed)
                self.assertTrue(res.blocked)
                self.assertEqual(res.text, SAFE_BLOCK_MESSAGE)
                self.assertNotIn(secret_val, res.text)

    def test_redacts_public_pii_and_keeps_benign_text(self) -> None:
        sample = "Contact alice@example.com or 123-45-6789; PAN ABCDE1234F; safe answer: 42 items."
        res = validate_output_text(sample, public_channel=True)
        self.assertTrue(res.allowed)
        self.assertFalse(res.blocked)
        self.assertNotIn("alice@example.com", res.text)
        self.assertNotIn("123-45-6789", res.text)
        self.assertNotIn("ABCDE1234F", res.text)
        self.assertIn("[REDACTED_EMAIL]", res.text)
        self.assertIn("[REDACTED_SSN]", res.text)
        self.assertIn("[REDACTED_PAN]", res.text)
        self.assertIn("safe answer: 42 items.", res.text)

    def test_dlp_exception_fails_closed(self) -> None:
        with patch("core.output_guard.scan_sensitive_secrets", side_effect=RuntimeError("scanner crashed")):
            res = validate_output_text("Sensitive internal memo", public_channel=True)
        self.assertFalse(res.allowed)
        self.assertTrue(res.blocked)
        self.assertEqual(res.text, SAFE_UNAVAILABLE_MESSAGE)
        self.assertIn("dlp_scanner_error", res.rule_ids)

    def test_citation_snippet_drops_secret_content(self) -> None:
        synthetic_key = "ghp_" + "z9Y8x7W6v5U4t3S2r1Q0p9O8n7M6l5K4"
        keep, snippet = validate_citation_snippet(f"leaked={synthetic_key}", public_channel=True)
        self.assertFalse(keep)
        self.assertEqual(snippet, "")


class P0BufferedStreamingAndReauthTests(unittest.TestCase):
    def setUp(self) -> None:
        self.rag_service = _load_rag_service_for_synthetic_test()

    def tearDown(self) -> None:
        clear_settings_cache()

    def test_buffered_stream_emits_zero_bytes_on_provider_error(self) -> None:
        synthetic_secret = "AIza" + "SyFakeMarker1234567890ABCDEFGHIJ"

        class _Chunk:
            def __init__(self, content: str) -> None:
                self.content = content

        class _FailingLlm:
            def stream(self, _prompt):
                yield _Chunk(f"Partial secret {synthetic_secret}")
                raise RuntimeError("provider dropped")

        with patch("services.models.llm", return_value=_FailingLlm()), patch.object(
            self.rag_service.repository, "get_document_versions_map", return_value={}, create=True
        ), patch.object(
            self.rag_service, "load_and_prepare_context",
            return_value=("needs_rag", "q", "No prior conversation.", None),
        ), patch.object(
            self.rag_service, "retrieve_chunks",
            return_value=[{
                "document_id": uuid4(), "ordinal": 0,
                "content": f"Source with {synthetic_secret}",
                "metadata": {"source": "doc.pdf"}, "distance": 0.1,
            }],
        ):
            events = list(self.rag_service.iter_rag_answer_chunks(uuid4(), "q", [uuid4()], 4))

        names = [n for n, _ in events]
        self.assertNotIn("meta", names)
        self.assertNotIn("token", names)
        self.assertNotIn("done", names)
        self.assertIn("error", names)
        serialized = str(events)
        self.assertNotIn(synthetic_secret, serialized)

    def test_buffered_stream_blocks_split_token_secret(self) -> None:
        part1 = "sk-proj-" + "AbCdEfGh"
        part2 = "IjKlMnOpQrStUvWx123456"

        class _Chunk:
            def __init__(self, content: str) -> None:
                self.content = content

        class _SplitSecretLlm:
            def stream(self, _prompt):
                yield _Chunk("Here is ")
                yield _Chunk(part1)
                yield _Chunk(part2)

        with patch("services.models.llm", return_value=_SplitSecretLlm()), patch.object(
            self.rag_service.repository, "get_document_versions_map", return_value={}, create=True
        ), patch.object(
            self.rag_service, "load_and_prepare_context",
            return_value=("needs_rag", "q", "No prior conversation.", None),
        ), patch.object(
            self.rag_service, "retrieve_chunks",
            return_value=[{
                "document_id": uuid4(), "ordinal": 0,
                "content": "Safe source text",
                "metadata": {"source": "faq.md"}, "distance": 0.1,
            }],
        ):
            events = list(self.rag_service.iter_rag_answer_chunks(uuid4(), "q", [uuid4()], 4))

        names = [n for n, _ in events]
        self.assertNotIn("meta", names)
        self.assertNotIn("token", names)
        self.assertNotIn("done", names)
        self.assertIn("error", names)
        self.assertNotIn(part1 + part2, str(events))

    def test_buffered_stream_suppresses_output_if_revoked_before_delivery(self) -> None:
        class _Chunk:
            def __init__(self, content: str) -> None:
                self.content = content

        class _OkLlm:
            def stream(self, _prompt):
                yield _Chunk("Confidential answer revoked mid-flight")

        stages: list[str] = []

        def _reauth(stage: str) -> bool:
            stages.append(stage)
            return stage != "before_delivery"

        with patch("services.models.llm", return_value=_OkLlm()), patch.object(
            self.rag_service.repository, "get_document_versions_map", return_value={}, create=True
        ), patch.object(
            self.rag_service, "load_and_prepare_context",
            return_value=("needs_rag", "q", "No prior conversation.", None),
        ), patch.object(
            self.rag_service, "retrieve_chunks",
            return_value=[{
                "document_id": uuid4(), "ordinal": 0,
                "content": "Doc content",
                "metadata": {"source": "policy.md"}, "distance": 0.1,
            }],
        ):
            events = list(self.rag_service.iter_rag_answer_chunks(
                uuid4(), "q", [uuid4()], 4, reauthorize_fn=_reauth
            ))

        self.assertEqual(stages, ["before_prepare", "before_dispatch", "before_delivery"])
        names = [n for n, _ in events]
        self.assertNotIn("meta", names)
        self.assertNotIn("token", names)
        self.assertNotIn("done", names)
        self.assertIn("error", names)
        self.assertNotIn("Confidential answer", str(events))

    def test_sanitize_public_sources_redacts_pii_and_drops_secrets(self) -> None:
        secret = "AKIA" + "IOSFODNN7EXAMPLE"
        safe = self.rag_service.sanitize_public_sources([
            {"ordinal": 0, "content": f"Contains {secret}", "metadata": {"source": "/tmp/a.pdf"}},
            {"ordinal": 1, "content": "Email bob@example.com for info.", "metadata": {"source": "b.pdf"}},
        ])
        self.assertEqual(safe[0]["source"], "a.pdf")
        self.assertEqual(safe[0]["snippet"], "")
        self.assertNotIn("bob@example.com", safe[1]["snippet"])
        self.assertIn("[REDACTED_EMAIL]", safe[1]["snippet"])


def _load_rate_limiter_for_unit_test():
    if _HAS_RATE_LIMITER:
        return sys.modules["core.rate_limiter"]
    fake_base = SimpleNamespace(BaseHTTPMiddleware=type("BaseHTTPMiddleware", (), {}))
    fake_req = SimpleNamespace(Request=object)
    fake_resp = SimpleNamespace(JSONResponse=object, Response=object)
    with patch.dict(
        sys.modules,
        {
            "starlette": SimpleNamespace(),
            "starlette.middleware": SimpleNamespace(),
            "starlette.middleware.base": fake_base,
            "starlette.requests": fake_req,
            "starlette.responses": fake_resp,
        },
    ):
        import importlib
        mod = importlib.import_module("core.rate_limiter")
        return importlib.reload(mod)


class P0RateLimiterAndModelGuardTests(unittest.TestCase):
    def tearDown(self) -> None:
        clear_settings_cache()
        models_service.llm.cache_clear()

    def test_redis_outage_fails_closed_for_expensive_tiers(self) -> None:
        rl = _load_rate_limiter_for_unit_test()
        fallback = rl.InMemoryTokenBucket(max_buckets=10, bucket_ttl_sec=60)
        limiter = rl.RedisTokenBucket.__new__(rl.RedisTokenBucket)
        limiter._client = MagicMock()
        limiter._script = MagicMock(side_effect=ConnectionError("redis down"))
        limiter._fallback = fallback
        limiter._key_prefix = "rag:rl"
        limiter._fail_closed_tiers = frozenset({"expensive", "widget_message"})
        limiter._fail_closed_on_error = True

        exp_res = limiter.consume("widget_message:ip:1.2.3.4", rl.RateLimitRule("widget_message", 10, 0.2))
        self.assertFalse(exp_res.allowed)
        self.assertTrue(exp_res.backend_unavailable)

        low_res = limiter.consume("health:ip:1.2.3.4", rl.RateLimitRule("health", 10, 1.0))
        self.assertTrue(low_res.allowed)
        self.assertFalse(low_res.backend_unavailable)

    def test_generation_kill_switch_and_model_allowlist(self) -> None:
        models_service.llm.cache_clear()
        with patch.dict(os.environ, {"GENERATION_KILL_SWITCH": "true", "GEMINI_MODEL": "gemini-2.5-flash"}, clear=False):
            clear_settings_cache()
            with self.assertRaises(RuntimeError):
                models_service.llm()

        models_service.llm.cache_clear()
        with patch.dict(
            os.environ,
            {
                "GENERATION_KILL_SWITCH": "false",
                "GEMINI_MODEL": "gemini-unapproved",
                "ALLOWED_LLM_MODELS": "gemini-2.5-flash,gemini-3.1-flash-lite",
            },
            clear=False,
        ):
            clear_settings_cache()
            with self.assertRaises(ValueError):
                models_service.llm()


@unittest.skipUnless(_HAS_INGESTION, "Requires psycopg/celery installed in backend environment")
class P0RagOnlyRetryDurabilityTests(unittest.TestCase):
    def test_rag_only_keeps_file_on_transient_failure_and_deletes_on_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            staged = Path(tmp) / "sample.txt"
            staged.write_text("hello retry durability", encoding="utf-8")

            doc_id = uuid4()
            job = {"id": uuid4(), "document_id": doc_id, "attempts": 1}
            document = {
                "id": doc_id,
                "owner_id": uuid4(),
                "name": "sample.txt",
                "source_type": "file",
                "source_ref": str(staged),
                "storage_mode": "rag_only",
                "storage_parts": [],
                "options": {"process_images": False, "chunk_size": 500, "chunk_overlap": 50},
                "deleted_at": None,
            }
            fake_doc = SimpleNamespace(page_content="hello retry durability", metadata={})
            fake_embedder = SimpleNamespace(embed_documents=lambda _inputs: [[0.1] * 384])

            # Attempt 1: DB publication fails -> file MUST still exist for retry!
            fail_pool = _FakePool(fail_on_insert=True)
            with patch.object(ingestion_worker, "pool", return_value=fail_pool), patch.object(
                ingestion_worker, "progress", lambda *a, **kw: None
            ), patch.object(
                ingestion_worker, "embeddings", return_value=fake_embedder
            ), patch(
                "rag_pipeline.DataLoading.load_local_file", return_value=[fake_doc]
            ), patch(
                "rag_pipeline.Indexing.chunk_documents", return_value=[fake_doc]
            ):
                with self.assertRaises(RuntimeError):
                    ingestion_worker.run_ingestion(job, document)
            self.assertTrue(staged.is_file(), "rag_only staged file must survive transient failure")

            # Attempt 2: publication succeeds -> file MUST now be deleted!
            ok_pool = _FakePool(fail_on_insert=False)
            with patch.object(ingestion_worker, "pool", return_value=ok_pool), patch.object(
                ingestion_worker, "progress", lambda *a, **kw: None
            ), patch.object(
                ingestion_worker, "embeddings", return_value=fake_embedder
            ), patch(
                "rag_pipeline.DataLoading.load_local_file", return_value=[fake_doc]
            ), patch(
                "rag_pipeline.Indexing.chunk_documents", return_value=[fake_doc]
            ):
                ingestion_worker.run_ingestion(job, document)
            self.assertFalse(staged.exists(), "rag_only staged file must be removed after publication")


class P0RagOnlySourceStaticCheck(unittest.TestCase):
    """Verifies F08 fix even in environments without psycopg/celery installed."""

    def test_ingestion_does_not_unlink_rag_only_inside_parse_finally(self) -> None:
        src = (REPO_ROOT / "backend" / "workers" / "ingestion.py").read_text(encoding="utf-8")
        self.assertIn("rag_only_cleanup_after_publish = path", src)
        self.assertIn("if rag_only_cleanup_after_publish is not None:", src)
        self.assertIn("if is_terminal and document", src)
        self.assertIsNotNone(ast.parse(src))


if __name__ == "__main__":
    unittest.main()
