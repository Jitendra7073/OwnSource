"""Dependency-free regressions for Unstructured contracts, Okapi BM25, RRF (k=60), and strict top-k retrieval."""

import ast
from contextlib import nullcontext
import logging
from math import log
from pathlib import Path
import re
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from core.rrf import DEFAULT_RRF_K, reciprocal_rank_fusion

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"


def _load_defs(path: Path, names: set[str], extra_globals: dict | None = None) -> dict:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    nodes = [
        node for node in tree.body
        if (isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names)
        or (isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in names for t in node.targets))
    ]
    ns = dict(extra_globals or {})
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), ns)
    return ns


class _ReferenceBM25Okapi:
    """Minimal reference implementation of Wikipedia Okapi BM25 matching `rank_bm25.BM25Okapi`."""

    def __init__(self, corpus, k1=1.5, b=0.75, epsilon=0.25):
        self.k1 = k1
        self.b = b
        self.corpus_size = len(corpus)
        self.doc_len = [len(doc) for doc in corpus]
        self.avgdl = (sum(self.doc_len) / self.corpus_size) if self.corpus_size else 0.0
        self.doc_freqs = []
        nd = {}
        for doc in corpus:
            freqs = {}
            for word in doc:
                freqs[word] = freqs.get(word, 0) + 1
            self.doc_freqs.append(freqs)
            for word in freqs:
                nd[word] = nd.get(word, 0) + 1
        self.idf = {}
        neg_idfs = []
        for word, freq in nd.items():
            idf = log(self.corpus_size - freq + 0.5) - log(freq + 0.5)
            self.idf[word] = idf
            if idf < 0:
                neg_idfs.append(word)
        self.average_idf = (sum(self.idf.values()) / len(self.idf)) if self.idf else 0.0
        eps = epsilon * self.average_idf
        for word in neg_idfs:
            self.idf[word] = eps

    def get_scores(self, query):
        scores = []
        for i, doc_freq in enumerate(self.doc_freqs):
            score = 0.0
            dl = self.doc_len[i]
            for q in query:
                freq = doc_freq.get(q, 0)
                if freq == 0:
                    continue
                score += (
                    self.idf.get(q, 0.0)
                    * freq
                    * (self.k1 + 1)
                    / (freq + self.k1 * (1 - self.b + self.b * dl / self.avgdl))
                )
            scores.append(score)
        return scores


class ReciprocalRankFusionTests(unittest.TestCase):
    def test_textbook_rrf_formula_k60_rewards_consensus(self):
        dense = [
            {"document_id": "d1", "ordinal": 0, "distance": 0.2},  # rank 1 in dense only
            {"document_id": "d1", "ordinal": 2, "distance": 0.3},  # rank 2 in dense + rank 1 in bm25
            {"document_id": "d1", "ordinal": 5, "distance": 0.4},
        ]
        bm25 = [
            {"document_id": "d1", "ordinal": 2, "distance": 1.0, "bm25_score": 4.2, "kw_score": 4.2},
            {"document_id": "d1", "ordinal": 9, "distance": 1.0, "bm25_score": 2.1, "kw_score": 2.1},
        ]
        fused = reciprocal_rank_fusion([dense, bm25], k=DEFAULT_RRF_K, limit=3, list_names=("dense", "bm25"))
        self.assertEqual([r["ordinal"] for r in fused], [2, 0, 9])
        self.assertAlmostEqual(fused[0]["rrf_score"], (1 / 62) + (1 / 61), places=10)
        self.assertAlmostEqual(fused[0]["distance"], 0.3)
        self.assertAlmostEqual(fused[0]["bm25_score"], 4.2)
        self.assertEqual(fused[0]["dense_rank"], 2)
        self.assertEqual(fused[0]["bm25_rank"], 1)

    def test_rrf_rejects_negative_k_and_deduplicates_within_list(self):
        with self.assertRaises(ValueError):
            reciprocal_rank_fusion([[]], k=-1)
        dup = [{"document_id": "d1", "ordinal": 1}, {"document_id": "d1", "ordinal": 1}]
        fused = reciprocal_rank_fusion([dup], k=60)
        self.assertEqual(len(fused), 1)
        self.assertAlmostEqual(fused[0]["rrf_score"], 1 / 61, places=10)


class OkapiBM25Tests(unittest.TestCase):
    def test_bm25_idf_ranks_exact_rare_term_and_heading_above_common_noise(self):
        fake_mod = SimpleNamespace(BM25Okapi=_ReferenceBM25Okapi)
        with patch.dict("sys.modules", {"rank_bm25": fake_mod}):
            import importlib
            import services.bm25_search as bm25_mod
            importlib.reload(bm25_mod)
            candidates = [
                {"document_id": "d1", "ordinal": 0, "content": "Overview of our team and workflow.",
                 "metadata": {"section": "Overview"}, "distance": 0.4},
                {"document_id": "d1", "ordinal": 1, "content": "Invoice 25% advance and 75% balance on delivery.",
                 "metadata": {"section": "Payment Terms"}, "distance": 0.5},
                {"document_id": "d1", "ordinal": 2, "content": "Timeline spans four weeks of delivery.",
                 "metadata": {"section": "Timeline"}, "distance": 0.45},
            ]
            ranked = bm25_mod.rank_bm25_chunks("What are the payment terms please?", candidates, limit=5)
        self.assertEqual(len(ranked), 1)
        self.assertEqual(ranked[0]["ordinal"], 1)
        self.assertGreater(ranked[0]["bm25_score"], 0.0)

    def test_bm25_non_negative_idf_handles_half_corpus_terms(self):
        fake_mod = SimpleNamespace(BM25Okapi=_ReferenceBM25Okapi)
        with patch.dict("sys.modules", {"rank_bm25": fake_mod}):
            import importlib
            import services.bm25_search as bm25_mod
            importlib.reload(bm25_mod)
            candidates = [
                {"document_id": "d1", "ordinal": 0, "content": "General overview.", "distance": 0.3},
                {"document_id": "d1", "ordinal": 1, "content": "Payment terms 25% advance.", "distance": 0.4},
            ]
            ranked = bm25_mod.rank_bm25_chunks("payment terms", candidates, limit=5)
        self.assertEqual([r["ordinal"] for r in ranked], [1])
        self.assertGreater(ranked[0]["bm25_score"], 0.0)


class GeneralRetrievalServiceTests(unittest.TestCase):
    def setUp(self):
        self.ns = _load_defs(
            BACKEND_DIR / "services" / "rag_service.py",
            {
                "_EXHAUSTIVE_QUERY_RE",
                "is_exhaustive_query",
                "format_sources_context",
                "_passes_retrieval_cutoff",
                "_log_retrieval_telemetry",
                "build_neighbor_expansion_ranges",
                "_is_heading_only_text",
                "retrieve_chunks",
            },
            {
                "re": re,
                "UUID": str,
                "logger": logging.getLogger("test.rag_service"),
                "HTTPException": RuntimeError,
                "get_settings": lambda: SimpleNamespace(max_retrieval_distance=0.85),
            },
        )

    def test_exhaustive_regex_is_domain_agnostic(self):
        is_ex = self.ns["is_exhaustive_query"]
        self.assertTrue(is_ex("List all requirements in this manual"))
        self.assertTrue(is_ex("Summarize the entire report"))
        self.assertFalse(is_ex("What is the user experience guideline for forms?"))
        self.assertFalse(is_ex("Explain ongoing projects budget approval"))

    def test_cutoff_keeps_dense_or_positive_bm25_hits(self):
        keep = self.ns["_passes_retrieval_cutoff"]
        self.assertTrue(keep({"distance": 0.55, "bm25_score": 0.0}, 0.85))
        self.assertTrue(keep({"distance": 0.99, "bm25_score": 1.4}, 0.85))
        self.assertFalse(keep({"distance": 0.99, "bm25_score": 0.0}, 0.85))

    def test_smart_answer_keeps_strict_top_k_and_logs_metadata_only(self):
        repository = MagicMock()
        rows = [
            {"document_id": "doc1", "ordinal": 8, "content": "## Payment Terms\n25% advance.",
             "distance": 0.25, "bm25_score": 3.5, "rrf_score": 0.032, "dense_rank": 1, "bm25_rank": 1},
            {"document_id": "doc1", "ordinal": 4, "content": "Short table note.",
             "distance": 0.45, "bm25_score": 0.0, "rrf_score": 0.016, "dense_rank": 2, "bm25_rank": None},
        ]
        repository.search_chunks.return_value = rows
        self.ns["repository"] = repository
        model_module = SimpleNamespace(embedding_lock=nullcontext(), embeddings=MagicMock())
        with patch.dict("sys.modules", {"services.models": model_module}), \
             self.assertLogs("test.rag_service", level="INFO") as logs:
            result = self.ns["retrieve_chunks"](
                "owner", "SENSITIVE_QUERY", ["doc1"], 2,
                apply_cutoff=False, expand_context=True,
            )
        repository.get_chunks_by_ranges.assert_not_called()
        self.assertEqual([r["ordinal"] for r in result], [8, 4])
        joined = "\n".join(logs.output)
        self.assertIn("bm25_hits=1", joined)
        self.assertNotIn("SENSITIVE_QUERY", joined)
        self.assertNotIn("25% advance.", joined)

    def test_only_orphan_heading_expands_forward_by_one(self):
        build_ranges = self.ns["build_neighbor_expansion_ranges"]
        rows = [
            {"document_id": "doc1", "ordinal": 2, "content": "## Section Title"},
            {"document_id": "doc1", "ordinal": 7, "content": "Closing note.\n\n## Contact"},
            {"document_id": "doc1", "ordinal": 10, "content": "D. Embedding"},
            {"document_id": "doc1", "ordinal": 12, "content": "Intro text.\nHowever, it has drawbacks:"},
            {"document_id": "doc1", "ordinal": 14, "content": "## Payment Terms\n25% advance."},
        ]
        self.assertEqual(
            build_ranges(rows),
            [("doc1", 2, 3), ("doc1", 7, 8), ("doc1", 10, 11), ("doc1", 12, 13)],
        )

    def test_format_sources_context_renders_deduped_table_html_without_chunk_noise(self):
        fmt = self.ns["format_sources_context"]
        html = "<table><tr><th>Item</th><th>Value</th></tr><tr><td>A</td><td>1</td></tr></table>"
        rendered = fmt([
            {"document_id": "d1", "ordinal": 1, "content": "Item Value A 1", "metadata": {"source": "a.pdf", "page": 3, "text_as_html": html}},
            {"document_id": "d1", "ordinal": 2, "content": "Continuation", "metadata": {"source": "a.pdf", "page": 3, "text_as_html": html}},
        ])
        self.assertNotIn("chunk:", rendered)
        self.assertEqual(rendered.count("<table"), 1)
        self.assertIn("format: html_table", rendered)

    def test_cutoff_requires_meaningful_bm25_to_bypass_distance(self):
        keep = self.ns["_passes_retrieval_cutoff"]
        self.assertFalse(keep({"distance": 0.90, "bm25_score": 0.2}, 0.85))
        self.assertTrue(keep({"distance": 0.90, "bm25_score": 1.4}, 0.85))

    def test_bm25_unicode_hinglish_and_stemming_parity(self):
        fake_mod = SimpleNamespace(BM25Okapi=_ReferenceBM25Okapi)
        with patch.dict("sys.modules", {"rank_bm25": fake_mod}):
            import importlib
            import services.bm25_search as bm25_mod
            importlib.reload(bm25_mod)
            self.assertEqual(bm25_mod.tokenize_bm25("policy"), bm25_mod.tokenize_bm25("policies"))
            self.assertIn("3", bm25_mod.tokenize_bm25("Figure 3 overview"))
            self.assertIn("चित्र", bm25_mod.tokenize_bm25("चित्र संख्या 3 मॉडल"))
            self.assertNotIn("kya", bm25_mod.tokenize_bm25("kya retrieval policy hai"))

    def test_reranker_reorders_and_falls_back_gracefully(self):
        from services import reranker

        reranker.reset_reranker_cache()
        fake_model = MagicMock()
        fake_model.predict.return_value = [-1.5, 3.2, 0.4]
        candidates = [
            {"document_id": "d", "ordinal": 0, "content": "noise", "rrf_score": 0.03, "distance": 0.3},
            {"document_id": "d", "ordinal": 1, "content": "best", "rrf_score": 0.01, "distance": 0.5},
            {"document_id": "d", "ordinal": 2, "content": "ok", "rrf_score": 0.02, "distance": 0.4},
        ]
        with patch.object(reranker, "_load_cross_encoder", return_value=fake_model):
            ranked = reranker.rerank_chunks("q", candidates, limit=2)
        self.assertEqual([r["ordinal"] for r in ranked], [1, 2])
        self.assertAlmostEqual(ranked[0]["rerank_score"], 3.2)

        with patch.object(reranker, "_load_cross_encoder", return_value=None):
            fallback = reranker.rerank_chunks("q", candidates, limit=2)
        self.assertEqual([r["ordinal"] for r in fallback], [0, 1])

        keep = self.ns["_passes_retrieval_cutoff"]
        self.assertTrue(keep({"distance": 0.95, "bm25_score": 0.0, "rerank_score": 1.2}, 0.85))
        self.assertFalse(keep({"distance": 0.95, "bm25_score": 0.0, "rerank_score": -1.0}, 0.85))


class RepositoryAndUnstructuredContractTests(unittest.TestCase):
    def test_search_chunks_wires_pgvector_bm25_and_rrf_with_f05_predicates(self):
        self.assertFalse((BACKEND_DIR / "core" / "section_retrieval.py").exists())
        reqs = (BACKEND_DIR / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn("unstructured[all-docs]", reqs)
        self.assertIn("rank-bm25", reqs)
        dockerfile = (BACKEND_DIR / "Dockerfile").read_text(encoding="utf-8")
        for pkg in ("libmagic1", "poppler-utils", "tesseract-ocr"):
            self.assertIn(pkg, dockerfile)

        repo_src = (BACKEND_DIR / "db" / "repository.py").read_text(encoding="utf-8")
        tree = ast.parse(repo_src)
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "search_chunks")

        class _FakeConn:
            def __init__(self):
                self.calls = []
            def execute(self, sql, params=()):
                self.calls.append((sql, params))
                if "search_tsv" in sql:
                    return SimpleNamespace(fetchall=lambda: [
                        {"document_id": "d1", "ordinal": 2, "content": "Payment terms 25% advance.",
                         "metadata": {"section": "Payment"}, "distance": 0.4},
                    ])
                return SimpleNamespace(fetchall=lambda: [
                    {"document_id": "d1", "ordinal": 0, "content": "General overview.",
                     "metadata": {"section": "Overview"}, "distance": 0.3},
                    {"document_id": "d1", "ordinal": 2, "content": "Payment terms 25% advance.",
                     "metadata": {"section": "Payment"}, "distance": 0.4},
                ])

        fake_conn = _FakeConn()

        class _FakePool:
            def connection(self):
                return self
            def __enter__(self):
                return fake_conn
            def __exit__(self, *args):
                pass

        ns = {
            "UUID": str,
            "pool": lambda: _FakePool(),
            "_verify_ready_documents": lambda *args, **kwargs: None,
            "_LAUNCH_CLASSIFICATIONS": ("L0_PUBLIC", "L1_INTERNAL", "L2_CONFIDENTIAL"),
        }
        exec(compile(ast.Module(body=[fn], type_ignores=[]), "repository.py", "exec"), ns)

        fake_bm25_mod = SimpleNamespace(BM25Okapi=_ReferenceBM25Okapi)
        with patch.dict("sys.modules", {"rank_bm25": fake_bm25_mod}):
            for pub in (False, True):
                fake_conn.calls.clear()
                results = ns["search_chunks"](
                    "owner", [0.1, 0.2], ["d1"], 2,
                    query_text="payment terms", embedding_model="m", public_only=pub,
                )
                self.assertEqual(len(fake_conn.calls), 2)
                for sql, params in fake_conn.calls:
                    self.assertEqual(sql.count("%s"), len(params), f"Mismatch for public_only={pub}")
                    self.assertIn("AND d.lifecycle_state='active' AND d.retrieval_enabled=true", sql)
                # Chunk 2 ranks #1 in BM25 and #2 in dense -> wins RRF fusion over chunk 0.
                self.assertEqual(results[0]["ordinal"], 2)
                self.assertGreater(results[0]["bm25_score"], 0.0)
                self.assertGreater(results[0]["rrf_score"], results[1]["rrf_score"])


if __name__ == "__main__":
    unittest.main()
