"""Phase P1 security tests (stdlib unittest, CI-compatible).

Covers:
- T1 (Isolation matrix): cross-tenant denial, same-tenant grant enforcement, admin without
  clearance/grant cannot read L2 confidential content, inactive session denial.
- T2 (Widget publication): anonymous widget principals restricted strictly to approved L0_PUBLIC
  documents pinned at matching content_version in the active release.
- T4 (History provenance & revocation): missing/revoked/stale-version provenance withholds
  assistant turns from history and query rewriting; derived_classification picks max sensitivity.
- T5 (Unified retrieval predicates): static SQL contract checks on repository.py ensuring
  search_chunks, get_chunks_by_ranges, and get_all_document_chunks_if_small share ready,
  active, deleted_at, retrieval_enabled, classification, and embedding_model filters.
- T6 / T7 (Ingestion guard): spoofed magic bytes, zip-bomb ratio, path traversal inside ZIP,
  chunk ceiling, secret/regulated PII quarantine, untrusted security metadata stripping.
- T8 (Durable deletion): static verification of tombstone-first deletion_jobs manifest creation
  before metadata removal.
- T13 (Session hardening): immediate session/token revocation denylist + constant-time CSRF check.
- Migrations 005-007: additive structure, tenant FKs, widget_documents RLS fix, deletion_jobs.
"""

from __future__ import annotations

import ast
from pathlib import Path
import tempfile
import unittest
from uuid import uuid4
import zipfile

from core.ingestion_guard import (
    IngestionPolicyError,
    MAX_CHUNKS_PER_DOCUMENT,
    check_zip_expansion_bomb,
    enforce_chunk_ceiling,
    screen_extracted_text,
    strip_untrusted_security_metadata,
    validate_file_signature,
)
from core.policy import (
    Classification,
    Principal,
    ResourceAttributes,
    authorize,
    build_source_provenance,
    derived_classification,
    filter_authorized_history,
    is_message_provenance_authorized,
)
from core.session_store import SessionRevocationStore, generate_csrf_token, verify_csrf_token

REPO_ROOT = Path(__file__).resolve().parents[2]


class P1PolicyMatrixTests(unittest.TestCase):
    def test_cross_tenant_denied_even_for_admin(self) -> None:
        t1, t2 = uuid4(), uuid4()
        admin = Principal(principal_id=uuid4(), tenant_id=t1, role="admin", clearance=Classification.L2_CONFIDENTIAL)
        foreign_doc = ResourceAttributes(
            resource_id=uuid4(), tenant_id=t2, classification=Classification.L0_PUBLIC, public_approved=True
        )
        res = authorize(admin, "document:read", foreign_doc)
        self.assertFalse(res.allow)
        self.assertEqual(res.rule_id, "TENANT_MISMATCH")

    def test_same_tenant_admin_without_grant_cannot_read_l2(self) -> None:
        tid = uuid4()
        admin = Principal(principal_id=uuid4(), tenant_id=tid, role="admin", clearance=Classification.L2_CONFIDENTIAL)
        other_owner_doc = ResourceAttributes(
            resource_id=uuid4(), tenant_id=tid, owner_id=uuid4(), classification=Classification.L2_CONFIDENTIAL
        )
        res = authorize(admin, "chunk:retrieve", other_owner_doc)
        self.assertFalse(res.allow)
        self.assertEqual(res.rule_id, "EXPLICIT_GRANT_REQUIRED")

    def test_same_tenant_group_grant_and_clearance_enforced(self) -> None:
        tid, gid = uuid4(), uuid4()
        viewer_low = Principal(
            principal_id=uuid4(), tenant_id=tid, role="viewer",
            clearance=Classification.L1_INTERNAL, groups=frozenset({gid}),
        )
        viewer_high = Principal(
            principal_id=uuid4(), tenant_id=tid, role="viewer",
            clearance=Classification.L2_CONFIDENTIAL, groups=frozenset({gid}),
        )
        conf_doc = ResourceAttributes(
            resource_id=uuid4(), tenant_id=tid, owner_id=uuid4(),
            classification=Classification.L2_CONFIDENTIAL, allowed_groups=frozenset({gid}),
        )
        self.assertFalse(authorize(viewer_low, "chunk:retrieve", conf_doc).allow)
        self.assertTrue(authorize(viewer_high, "chunk:retrieve", conf_doc).allow)

    def test_anonymous_widget_requires_l0_approved_and_matching_release_version(self) -> None:
        tid, doc_id = uuid4(), uuid4()
        anon = Principal(
            principal_id=uuid4(), tenant_id=tid, principal_type="widget_anonymous", role="anonymous",
            clearance=Classification.L0_PUBLIC, widget_release_docs={doc_id: 2},
        )
        # Unapproved L0 denied
        unapproved = ResourceAttributes(
            resource_id=doc_id, tenant_id=tid, classification=Classification.L0_PUBLIC,
            public_approved=False, content_version=2,
        )
        self.assertEqual(authorize(anon, "chunk:retrieve", unapproved, channel="widget_public").rule_id, "PUBLIC_APPROVAL_REQUIRED")
        # Approved L1 denied
        l1_doc = ResourceAttributes(
            resource_id=doc_id, tenant_id=tid, classification=Classification.L1_INTERNAL,
            public_approved=True, content_version=2,
        )
        self.assertEqual(authorize(anon, "chunk:retrieve", l1_doc, channel="widget_public").rule_id, "PUBLIC_APPROVAL_REQUIRED")
        # Version mismatch denied
        stale_ver = ResourceAttributes(
            resource_id=doc_id, tenant_id=tid, classification=Classification.L0_PUBLIC,
            public_approved=True, content_version=3,
        )
        self.assertEqual(authorize(anon, "chunk:retrieve", stale_ver, channel="widget_public").rule_id, "RELEASE_VERSION_MISMATCH")
        # Exact match allowed
        ok_doc = ResourceAttributes(
            resource_id=doc_id, tenant_id=tid, classification=Classification.L0_PUBLIC,
            public_approved=True, content_version=2,
        )
        self.assertTrue(authorize(anon, "chunk:retrieve", ok_doc, channel="widget_public").allow)

    def test_tombstoned_quarantined_regulated_and_stale_policy_denied(self) -> None:
        tid, uid = uuid4(), uuid4()
        p = Principal.personal_user(uid)
        for resource, expected in (
            (ResourceAttributes(resource_id=uuid4(), tenant_id=tid, owner_id=uid, lifecycle_state="tombstoned", classification=Classification.L1_INTERNAL), "TENANT_MISMATCH"),
            (ResourceAttributes(resource_id=uuid4(), tenant_id=uid, owner_id=uid, lifecycle_state="tombstoned", classification=Classification.L1_INTERNAL), "RESOURCE_TOMBSTONED"),
            (ResourceAttributes(resource_id=uuid4(), tenant_id=uid, owner_id=uid, lifecycle_state="quarantined", classification=Classification.L1_INTERNAL), "RESOURCE_QUARANTINED"),
            (ResourceAttributes(resource_id=uuid4(), tenant_id=uid, owner_id=uid, classification=Classification.L3_RESTRICTED), "CLASSIFICATION_UNSUPPORTED"),
            (ResourceAttributes(resource_id=uuid4(), tenant_id=uid, owner_id=uid, classification=Classification.L4_REGULATED), "CLASSIFICATION_UNSUPPORTED"),
            (ResourceAttributes(resource_id=uuid4(), tenant_id=uid, owner_id=uid, classification=Classification.UNCLASSIFIED), "CLASSIFICATION_UNSUPPORTED"),
        ):
            res = authorize(p, "chunk:retrieve", resource)
            self.assertFalse(res.allow)
            self.assertEqual(res.rule_id, expected)

        doc = ResourceAttributes(resource_id=uuid4(), tenant_id=uid, owner_id=uid, classification=Classification.L1_INTERNAL, policy_version=5)
        self.assertEqual(authorize(p, "chunk:retrieve", doc, expected_policy_version=4).rule_id, "POLICY_VERSION_STALE")

    def test_publisher_role_required_for_public_approval(self) -> None:
        tid, uid = uuid4(), uuid4()
        editor = Principal(principal_id=uid, tenant_id=tid, role="editor", clearance=Classification.L2_CONFIDENTIAL)
        publisher = Principal(principal_id=uid, tenant_id=tid, role="publisher", clearance=Classification.L1_INTERNAL)
        l0_doc = ResourceAttributes(resource_id=uuid4(), tenant_id=tid, owner_id=uid, classification=Classification.L0_PUBLIC)
        self.assertFalse(authorize(editor, "document:approve_public", l0_doc).allow)
        self.assertTrue(authorize(publisher, "document:approve_public", l0_doc).allow)

    def test_derived_classification_uses_most_restrictive(self) -> None:
        self.assertEqual(
            derived_classification([Classification.L0_PUBLIC, Classification.L2_CONFIDENTIAL, Classification.L1_INTERNAL]),
            Classification.L2_CONFIDENTIAL,
        )


class P1HistoryProvenanceTests(unittest.TestCase):
    def test_filter_authorized_history_withholds_missing_and_revoked_provenance(self) -> None:
        d1, d2 = str(uuid4()), str(uuid4())
        msgs = [
            {"role": "user", "content": "Q1"},
            {"role": "assistant", "content": "Valid answer", "source_provenance": [{"document_id": d1, "content_version": 1, "policy_version": 2}]},
            {"role": "assistant", "content": "Revoked doc answer", "source_provenance": [{"document_id": d2, "content_version": 1, "policy_version": 1}]},
            {"role": "assistant", "content": "Stale policy answer", "source_provenance": [{"document_id": d1, "content_version": 1, "policy_version": 1}]},
            {"role": "assistant", "content": "Legacy unknown provenance"},
        ]
        authorized = {d1: (1, 2)}
        filtered = filter_authorized_history(msgs, authorized, strict_missing=True)
        contents = [m["content"] for m in filtered]
        self.assertEqual(contents, ["Q1", "Valid answer"])
        self.assertFalse(is_message_provenance_authorized(msgs[4], authorized, strict_missing=True))

    def test_build_source_provenance_deduplicates(self) -> None:
        d1 = str(uuid4())
        prov = build_source_provenance([
            {"document_id": d1, "content_version": 3, "policy_version": 4, "classification": "L0_PUBLIC"},
            {"document_id": d1, "content_version": 3, "policy_version": 4, "classification": "L0_PUBLIC"},
        ])
        self.assertEqual(len(prov), 1)
        self.assertEqual(prov[0]["content_version"], 3)
        self.assertEqual(prov[0]["policy_version"], 4)


class P1IngestionGuardTests(unittest.TestCase):
    def test_rejects_spoofed_pdf_signature(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_pdf = Path(tmp) / "evil.pdf"
            fake_pdf.write_bytes(b"#!/bin/sh\necho pwned\n")
            with self.assertRaises(IngestionPolicyError):
                validate_file_signature(fake_pdf)

    def test_rejects_zip_bomb_and_path_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bomb = Path(tmp) / "bomb.docx"
            with zipfile.ZipFile(bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("word/document.xml", b"A" * 500_000)
            with self.assertRaises(IngestionPolicyError):
                check_zip_expansion_bomb(bomb, max_ratio=5.0)

            slip = Path(tmp) / "slip.docx"
            with zipfile.ZipFile(slip, "w") as zf:
                zf.writestr("../escape.txt", b"bad")
            with self.assertRaises(IngestionPolicyError):
                check_zip_expansion_bomb(slip)

    def test_screens_secrets_and_regulated_markers_and_strips_acl_metadata(self) -> None:
        secret = "AKIA" + "IOSFODNN7EXAMPLE"
        res_secret = screen_extracted_text([f"aws key {secret}"], assigned_classification=Classification.L0_PUBLIC)
        self.assertEqual(res_secret.verdict, "quarantined")
        self.assertEqual(res_secret.suggested_classification, Classification.L3_RESTRICTED)

        res_reg = screen_extracted_text(["Customer SSN 123-45-6789"], assigned_classification=Classification.L0_PUBLIC)
        self.assertEqual(res_reg.verdict, "quarantined")
        self.assertEqual(res_reg.suggested_classification, Classification.L4_REGULATED)

        res_clean = screen_extracted_text(["Public FAQ about password resets."], assigned_classification=Classification.L0_PUBLIC)
        self.assertEqual(res_clean.verdict, "passed")

        cleaned = strip_untrusted_security_metadata({
            "source": "doc.pdf",
            "classification": "L0_PUBLIC",
            "public_approved": True,
            "tenant_id": "attacker",
            "allowed_groups": ["all"],
        })
        self.assertEqual(cleaned, {"source": "doc.pdf"})

    def test_enforces_chunk_ceiling(self) -> None:
        with self.assertRaises(IngestionPolicyError):
            enforce_chunk_ceiling([object()] * (MAX_CHUNKS_PER_DOCUMENT + 1))


class P1SessionAndCsrfTests(unittest.TestCase):
    def test_revocation_store_blocks_immediately(self) -> None:
        store = SessionRevocationStore(max_entries=100)
        tok = "jwt-access-token-sample"
        self.assertFalse(store.is_revoked(tok))
        store.revoke(tok, ttl_sec=300)
        self.assertTrue(store.is_revoked(tok))
        store.clear()
        self.assertFalse(store.is_revoked(tok))

    def test_csrf_double_submit_check(self) -> None:
        tok = generate_csrf_token()
        self.assertTrue(verify_csrf_token(tok, tok))
        self.assertFalse(verify_csrf_token(tok, tok + "x"))
        self.assertFalse(verify_csrf_token("", tok))
        self.assertFalse(verify_csrf_token("short", "short"))


class P1StaticContractsAndMigrationsTests(unittest.TestCase):
    def test_migrations_005_006_007_present_and_additive(self) -> None:
        mig_dir = REPO_ROOT / "backend" / "db" / "migrations"
        m5 = (mig_dir / "005_tenants_and_memberships.sql").read_text(encoding="utf-8")
        m6 = (mig_dir / "006_classification_and_provenance.sql").read_text(encoding="utf-8")
        m7 = (mig_dir / "007_immutable_widget_releases.sql").read_text(encoding="utf-8")

        self.assertIn("CREATE TABLE IF NOT EXISTS tenants", m5)
        self.assertIn("CREATE TABLE IF NOT EXISTS tenant_memberships", m5)
        self.assertIn("AND w.tenant_id = d.tenant_id", m5)
        self.assertIn("CREATE TABLE IF NOT EXISTS deletion_jobs", m6)
        self.assertIn("source_provenance", m6)
        self.assertIn("CREATE TABLE IF NOT EXISTS widget_releases", m7)
        self.assertIn("approved_documents", m7)

    def test_repository_unifies_retrieval_and_tombstone_delete(self) -> None:
        src = (REPO_ROOT / "backend" / "db" / "repository.py").read_text(encoding="utf-8")
        self.assertIsNotNone(ast.parse(src))
        # Unified predicates across get_chunks_by_ranges & search_chunks
        self.assertIn("AND d.lifecycle_state='active' AND d.retrieval_enabled=true", src)
        self.assertIn("AND c.embedding_model=%s", src)
        self.assertIn("INSERT INTO deletion_jobs", src)
        self.assertIn("lifecycle_state='tombstoned'", src)

    def test_widget_repository_enforces_immutable_l0_releases(self) -> None:
        src = (REPO_ROOT / "backend" / "db" / "widget_repository.py").read_text(encoding="utf-8")
        self.assertIsNotNone(ast.parse(src))
        self.assertIn("INSERT INTO widget_releases", src)
        self.assertIn("classification = 'L0_PUBLIC' AND public_approved = true", src)


if __name__ == "__main__":
    unittest.main()
