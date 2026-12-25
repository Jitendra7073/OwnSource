"""Safe client identity helpers and short-lived HMAC preview URL signing."""

import hashlib
import hmac
import time
from typing import Mapping
from uuid import UUID


def client_identifier(
    client_host: str | None,
    headers: Mapping[str, str],
    *,
    trust_proxy_headers: bool = False,
    trusted_proxy_hops: int = 1,
) -> str:
    """Derive a rate-limit bucket key strictly from client IP.

    Never trust unverified Authorization headers for bucket keying: rotating
    arbitrary Bearer strings would otherwise bypass rate limits and grow the
    bucket store/Redis keyspace without bound.
    """
    ip = client_host or "unknown"
    if trust_proxy_headers:
        forwarded = headers.get("x-forwarded-for", "")
        if forwarded:
            parts = [part.strip() for part in forwarded.split(",") if part.strip()]
            if parts:
                # Use right-to-left hop indexing so client-prepended values cannot spoof IP.
                idx = max(0, len(parts) - max(1, trusted_proxy_hops))
                ip = parts[idx] or ip
    return f"ip:{ip}"


def sign_preview_token(document_id: UUID, owner_id: UUID, secret: str, *, ttl_sec: int = 300) -> tuple[str, int]:
    """Sign a short-lived HMAC-SHA256 token scoped to `(document_id, owner_id, exp)`."""
    if not secret:
        raise ValueError("Signing secret must be non-empty")
    exp = int(time.time()) + max(60, min(3600, ttl_sec))
    payload = f"preview:{document_id}:{owner_id}:{exp}".encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return sig, exp


def verify_preview_token(document_id: UUID, owner_id: UUID, exp: int, sig: str, secret: str) -> bool:
    """Constant-time verification of a signed local preview URL token."""
    if not secret or not sig or exp < int(time.time()):
        return False
    payload = f"preview:{document_id}:{owner_id}:{exp}".encode("utf-8")
    expected = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)
