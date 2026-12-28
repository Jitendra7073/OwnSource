"""Structured, redacted security audit logging (F13 / R1).

Invariants:
- NEVER logs raw prompts, document bodies, retrieved passages, snippets, passwords, tokens,
  API keys, cookies, or Authorization headers.
- Emits deterministic single-line JSON events suitable for SIEM/log aggregation.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
from typing import Any
from uuid import UUID

from core.output_guard import scan_sensitive_secrets

audit_logger = logging.getLogger("rag.security.audit")

_BANNED_KEYS = frozenset({
    "prompt",
    "query",
    "question",
    "answer",
    "content",
    "text",
    "snippet",
    "passages",
    "document_body",
    "password",
    "secret",
    "token",
    "access_token",
    "refresh_token",
    "session_token",
    "authorization",
    "cookie",
    "set-cookie",
    "api_key",
    "apikey",
    "raw_sources",
})


def redact_audit_metadata(metadata: dict[str, Any] | None) -> dict[str, Any]:
    """Strip banned sensitive keys and redact any string matching high-confidence secret patterns."""
    if not isinstance(metadata, dict):
        return {}
    clean: dict[str, Any] = {}
    for raw_k, raw_v in metadata.items():
        key = str(raw_k).strip()
        if key.lower() in _BANNED_KEYS:
            clean[key] = "[REDACTED_KEY]"
            continue
        if isinstance(raw_v, dict):
            clean[key] = redact_audit_metadata(raw_v)
        elif isinstance(raw_v, list):
            clean[key] = [
                redact_audit_metadata(item) if isinstance(item, dict) else _sanitize_scalar(item)
                for item in raw_v[:50]
            ]
        else:
            clean[key] = _sanitize_scalar(raw_v)
    return clean


def _sanitize_scalar(value: Any) -> Any:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    text = str(value)[:300]
    if scan_sensitive_secrets(text):
        return "[REDACTED_SECRET]"
    return text


def emit_audit_event(
    event_type: str,
    *,
    decision: str,
    principal_hash: str = "anonymous",
    tenant_id: UUID | str | None = None,
    resource_type: str = "",
    resource_id: UUID | str | None = None,
    rule_id: str = "",
    policy_version: int | None = None,
    request_id: str = "",
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Emit a structured, redacted JSON security audit event (never throws into request paths)."""
    record: dict[str, Any] = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "event_type": str(event_type)[:80],
        "decision": str(decision)[:32],
        "principal_hash": str(principal_hash)[:64],
    }
    if tenant_id:
        record["tenant_id"] = str(tenant_id)
    if resource_type:
        record["resource_type"] = str(resource_type)[:40]
    if resource_id:
        record["resource_id"] = str(resource_id)
    if rule_id:
        record["rule_id"] = str(rule_id)[:64]
    if policy_version is not None:
        record["policy_version"] = int(policy_version)
    if request_id:
        record["request_id"] = str(request_id)[:64]
    clean_meta = redact_audit_metadata(metadata)
    if clean_meta:
        record["metadata"] = clean_meta
    try:
        audit_logger.info(json.dumps(record, separators=(",", ":"), sort_keys=True))
    except Exception:
        pass
    return record
