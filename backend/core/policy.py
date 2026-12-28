"""Centralized deterministic authorization, classification, and provenance policy engine (F01/F03/F04/F05).

Security invariants:
- The LLM NEVER makes authorization decisions.
- Deny by default: missing, invalid, stale, or inconsistent attributes deny access.
- Same-tenant users do NOT gain blanket access: tenant role, clearance, explicit grants,
  lifecycle state, classification, and channel are all evaluated together.
- Anonymous widget principals can access ONLY explicitly approved L0_PUBLIC document versions
  bound to an immutable widget release.
- Derived artifacts (chunks, answers, history) inherit the highest classification AND the
  intersection of source permissions; revoked or missing provenance withholds derived messages.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
import hashlib
from typing import Literal
from uuid import UUID


class Classification(IntEnum):
    L0_PUBLIC = 0
    L1_INTERNAL = 1
    L2_CONFIDENTIAL = 2
    L3_RESTRICTED = 3
    L4_REGULATED = 4
    UNCLASSIFIED = 99

    @classmethod
    def parse(cls, raw: str | None) -> "Classification":
        mapping = {
            "L0_PUBLIC": cls.L0_PUBLIC,
            "L0": cls.L0_PUBLIC,
            "PUBLIC": cls.L0_PUBLIC,
            "L1_INTERNAL": cls.L1_INTERNAL,
            "L1": cls.L1_INTERNAL,
            "INTERNAL": cls.L1_INTERNAL,
            "L2_CONFIDENTIAL": cls.L2_CONFIDENTIAL,
            "L2": cls.L2_CONFIDENTIAL,
            "CONFIDENTIAL": cls.L2_CONFIDENTIAL,
            "L3_RESTRICTED": cls.L3_RESTRICTED,
            "L3": cls.L3_RESTRICTED,
            "RESTRICTED": cls.L3_RESTRICTED,
            "L4_REGULATED": cls.L4_REGULATED,
            "L4": cls.L4_REGULATED,
            "REGULATED": cls.L4_REGULATED,
            "UNCLASSIFIED": cls.UNCLASSIFIED,
        }
        return mapping.get((raw or "").strip().upper(), cls.UNCLASSIFIED)

    def db_value(self) -> str:
        return {
            self.L0_PUBLIC: "L0_PUBLIC",
            self.L1_INTERNAL: "L1_INTERNAL",
            self.L2_CONFIDENTIAL: "L2_CONFIDENTIAL",
            self.L3_RESTRICTED: "L3_RESTRICTED",
            self.L4_REGULATED: "L4_REGULATED",
            self.UNCLASSIFIED: "UNCLASSIFIED",
        }[self]


# Supported launch classifications (L3/L4/UNCLASSIFIED blocked from ordinary RAG processing).
SUPPORTED_LAUNCH_CLASSIFICATIONS = frozenset({
    Classification.L0_PUBLIC,
    Classification.L1_INTERNAL,
    Classification.L2_CONFIDENTIAL,
})

PrincipalType = Literal["user", "widget_anonymous", "service_ingestion"]
ChannelType = Literal["studio", "widget_public", "api", "export", "ingestion"]
ActionType = Literal[
    "document:read",
    "document:edit",
    "document:delete",
    "document:approve_public",
    "document:classify",
    "widget:publish",
    "chunk:retrieve",
    "history:read",
]
RoleType = Literal["admin", "publisher", "editor", "viewer", "anonymous"]


@dataclass(frozen=True)
class Principal:
    principal_id: UUID
    tenant_id: UUID
    principal_type: PrincipalType = "user"
    role: RoleType = "viewer"
    clearance: Classification = Classification.L1_INTERNAL
    groups: frozenset[UUID] = field(default_factory=frozenset)
    session_id: str = ""
    session_active: bool = True
    # For anonymous widgets: immutable approved release manifest mapping document_id -> content_version
    widget_release_docs: dict[UUID, int] = field(default_factory=dict)
    widget_release_id: UUID | None = None
    security_epoch: int = 1

    def fingerprint(self) -> str:
        """Non-secret stable hash used for audit logs (never logs raw credentials)."""
        raw = f"{self.principal_type}:{self.tenant_id}:{self.principal_id}:{self.role}:{self.clearance.value}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]

    @classmethod
    def personal_user(cls, user_id: UUID, *, session_id: str = "", session_active: bool = True) -> "Principal":
        """Backward-compatible personal workspace principal where tenant_id == owner_id."""
        return cls(
            principal_id=user_id,
            tenant_id=user_id,
            principal_type="user",
            role="admin",
            clearance=Classification.L2_CONFIDENTIAL,
            session_id=session_id,
            session_active=session_active,
        )


@dataclass(frozen=True)
class ResourceAttributes:
    resource_id: UUID
    tenant_id: UUID
    owner_id: UUID | None = None
    classification: Classification = Classification.UNCLASSIFIED
    lifecycle_state: str = "active"  # active | quarantined | tombstoned
    state: str = "ready"  # pending | ready | failed
    retrieval_enabled: bool = True
    deleted_at: object | None = None
    content_version: int = 1
    policy_version: int = 1
    public_approved: bool = False
    allowed_users: frozenset[UUID] = field(default_factory=frozenset)
    allowed_groups: frozenset[UUID] = field(default_factory=frozenset)
    # Explicit grant flags resolved from resource_grants table for the active principal
    has_explicit_read: bool = False
    has_explicit_edit: bool = False
    has_explicit_publish: bool = False


@dataclass(frozen=True)
class PolicyDecision:
    allow: bool
    rule_id: str
    reason: str


def _deny(rule_id: str, reason: str) -> PolicyDecision:
    return PolicyDecision(allow=False, rule_id=rule_id, reason=reason)


def _allow(rule_id: str) -> PolicyDecision:
    return PolicyDecision(allow=True, rule_id=rule_id, reason="allowed")


def authorize(
    principal: Principal,
    action: ActionType,
    resource: ResourceAttributes,
    *,
    channel: ChannelType = "studio",
    expected_policy_version: int | None = None,
) -> PolicyDecision:
    """Single deterministic policy evaluation across Studio, API, widgets, and retrieval."""
    if not principal or not resource:
        return _deny("MISSING_CONTEXT", "Principal or resource context is missing")

    if not principal.session_active:
        return _deny("SESSION_INACTIVE", "Session is inactive or revoked")

    # Strict tenant boundary — zero cross-tenant access under any role.
    if principal.tenant_id != resource.tenant_id:
        return _deny("TENANT_MISMATCH", "Cross-tenant access denied")

    # Policy version freshness check (rejects stale dispatch/delivery permits).
    if expected_policy_version is not None and resource.policy_version != expected_policy_version:
        return _deny("POLICY_VERSION_STALE", "Resource policy version changed")

    # Tombstoned or soft-deleted documents are immediately inaccessible for reads/retrieval/publish.
    if resource.deleted_at is not None or resource.lifecycle_state == "tombstoned":
        return _deny("RESOURCE_TOMBSTONED", "Resource is deleted or tombstoned")

    # Quarantined resources cannot be retrieved or published until reviewed.
    if resource.lifecycle_state == "quarantined" and action in {
        "chunk:retrieve", "document:approve_public", "widget:publish",
    }:
        return _deny("RESOURCE_QUARANTINED", "Resource is quarantined pending review")

    # Unsupported restricted/regulated/unclassified data blocked from ordinary RAG serving.
    if action in {"chunk:retrieve", "document:approve_public", "widget:publish"}:
        if resource.classification not in SUPPORTED_LAUNCH_CLASSIFICATIONS:
            return _deny("CLASSIFICATION_UNSUPPORTED", f"Classification {resource.classification.db_value()} is blocked")

    # Anonymous widget principal: strictly L0_PUBLIC + explicitly approved + pinned in release.
    if principal.principal_type == "widget_anonymous" or channel == "widget_public":
        if action not in {"chunk:retrieve", "document:read", "history:read"}:
            return _deny("ANON_ACTION_DENIED", "Anonymous principals cannot mutate resources")
        if resource.classification != Classification.L0_PUBLIC or not resource.public_approved:
            return _deny("PUBLIC_APPROVAL_REQUIRED", "Only approved L0_PUBLIC documents are accessible on public widgets")
        if resource.state != "ready" or not resource.retrieval_enabled:
            return _deny("RESOURCE_NOT_READY", "Document is not ready or retrieval is disabled")
        pinned_version = principal.widget_release_docs.get(resource.resource_id)
        if pinned_version is None:
            return _deny("NOT_IN_WIDGET_RELEASE", "Document is not part of the active widget release")
        if int(pinned_version) != int(resource.content_version):
            return _deny("RELEASE_VERSION_MISMATCH", "Document version does not match approved widget release")
        return _allow("ANON_L0_RELEASE_ALLOW")

    # Public approval & widget publishing require publisher or admin role.
    if action in {"document:approve_public", "widget:publish"}:
        if principal.role not in {"publisher", "admin"} and not resource.has_explicit_publish:
            return _deny("PUBLISHER_ROLE_REQUIRED", "Publisher or admin role required to publish publicly")
        if action == "document:approve_public" and resource.classification != Classification.L0_PUBLIC:
            return _deny("ONLY_L0_PUBLIC_APPROVABLE", "Only L0_PUBLIC documents may be approved for public exposure")
        return _allow("PUBLISH_ALLOW")

    if action == "document:classify":
        if principal.role not in {"publisher", "admin"} and not resource.has_explicit_publish:
            return _deny("CLASSIFY_ROLE_REQUIRED", "Publisher or admin role required to change classification")
        return _allow("CLASSIFY_ALLOW")

    # Read/retrieve clearance check: admin role alone does NOT bypass clearance for L2+ confidential content!
    if resource.classification > principal.clearance:
        return _deny("CLEARANCE_INSUFFICIENT", "Principal clearance is lower than document classification")

    # Retrieval-specific lifecycle predicates (consistent across dense, lexical, exhaustive, neighbor paths).
    if action == "chunk:retrieve":
        if resource.state != "ready" or not resource.retrieval_enabled:
            return _deny("RESOURCE_NOT_READY", "Document must be ready and enabled for retrieval")

    # Check resource ownership or explicit user/group grant inside the same tenant.
    is_owner = resource.owner_id is not None and resource.owner_id == principal.principal_id
    in_allowed_users = principal.principal_id in resource.allowed_users
    in_allowed_groups = bool(principal.groups and resource.allowed_groups and (principal.groups & resource.allowed_groups))

    if action in {"document:edit", "document:delete"}:
        if is_owner or resource.has_explicit_edit or principal.role == "admin":
            return _allow("WRITE_ALLOW")
        return _deny("WRITE_GRANT_REQUIRED", "Edit/delete permission required")

    if is_owner or resource.has_explicit_read or in_allowed_users or in_allowed_groups:
        return _allow("READ_GRANT_ALLOW")

    # For L1/L2 inside multi-user organizations, require an explicit grant or owner match —
    # admin capability alone does NOT automatically grant confidential-content read access!
    if resource.classification == Classification.L0_PUBLIC:
        return _allow("TENANT_L0_READ_ALLOW")

    return _deny("EXPLICIT_GRANT_REQUIRED", "Explicit owner or resource grant required for non-public content")


def derived_classification(source_classes: list[Classification]) -> Classification:
    """Derived artifacts inherit the highest (most restrictive) source classification."""
    if not source_classes:
        return Classification.L1_INTERNAL
    return max(source_classes, key=lambda c: c.value)


def build_source_provenance(sources: list[dict]) -> list[dict]:
    """Build compact, non-null source-version provenance records persisted on assistant messages (F04)."""
    seen: set[tuple[str, int, int]] = set()
    provenance: list[dict] = []
    for row in sources or []:
        if not isinstance(row, dict):
            continue
        raw_id = row.get("document_id")
        if raw_id is None:
            continue
        doc_id = str(raw_id).strip()
        if not doc_id or doc_id.lower() in {"null", "none", "undefined"}:
            continue
        try:
            content_ver = max(1, int(row.get("content_version") or 1))
            policy_ver = max(1, int(row.get("policy_version") or 1))
        except (TypeError, ValueError):
            continue
        key = (doc_id, content_ver, policy_ver)
        if key in seen:
            continue
        seen.add(key)
        provenance.append({
            "document_id": doc_id,
            "content_version": content_ver,
            "policy_version": policy_ver,
            "classification": Classification.parse(row.get("classification") or "L1_INTERNAL").db_value(),
        })
    return provenance


def is_message_provenance_authorized(
    message: dict,
    authorized_doc_versions: dict[str, tuple[int, int]] | None,
    *,
    strict_missing: bool = True,
) -> bool:
    """Check whether an assistant message's source provenance is still authorized (F04).

    `authorized_doc_versions` maps `str(document_id) -> (current_content_version, current_policy_version)`
    for documents the active principal may currently read/retrieve.
    """
    role = str(message.get("role") or "")
    if role != "assistant":
        return True
    if not (message.get("content") or "").strip():
        return False

    provenance = message.get("source_provenance")
    if not provenance:
        # Fail closed when provenance is missing on historical assistant messages!
        return not strict_missing

    # Explicit non-document turn marker (chitchat / empty retrieval hit) survives reload safely.
    if (
        len(provenance) == 1
        and isinstance(provenance[0], dict)
        and provenance[0].get("kind") == "no_source"
    ):
        return True

    if authorized_doc_versions is None:
        return False

    for ref in provenance:
        if not isinstance(ref, dict):
            return False
        doc_id = str(ref.get("document_id") or "").strip()
        if not doc_id or doc_id not in authorized_doc_versions:
            return False
        cur_cv, cur_pv = authorized_doc_versions[doc_id]
        if int(ref.get("content_version") or 0) != int(cur_cv):
            return False
        if int(ref.get("policy_version") or 0) != int(cur_pv):
            return False
    return True


def filter_authorized_history(
    messages: list[dict],
    authorized_doc_versions: dict[str, tuple[int, int]] | None,
    *,
    strict_missing: bool = True,
) -> list[dict]:
    """Strip any assistant message whose source provenance is missing or revoked (F04)."""
    return [
        m for m in (messages or [])
        if is_message_provenance_authorized(
            m,
            authorized_doc_versions,
            strict_missing=strict_missing,
        )
    ]
