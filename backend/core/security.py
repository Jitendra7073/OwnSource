"""Safe client identity helpers and short-lived HMAC preview URL signing."""

import base64
import hashlib
import hmac
import json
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


def sign_preview_token(document_id: UUID, owner_id: UUID, secret: str, *, asset_id: UUID | None = None, ttl_sec: int = 300) -> tuple[str, int]:
    """Sign a short-lived HMAC-SHA256 token for one Studio file or asset."""
    if not secret:
        raise ValueError("Signing secret must be non-empty")
    exp = int(time.time()) + max(60, min(3600, ttl_sec))
    payload = f"preview:v2:studio:{document_id}:{owner_id}:{asset_id or 'file'}:{exp}".encode("utf-8")
    sig = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return sig, exp


def verify_preview_token(document_id: UUID, owner_id: UUID, exp: int, sig: str, secret: str, *, asset_id: UUID | None = None) -> bool:
    """Constant-time verification of a signed local preview URL token."""
    if not secret or not sig or not sig.isascii() or exp <= int(time.time()):
        return False
    payload = f"preview:v2:studio:{document_id}:{owner_id}:{asset_id or 'file'}:{exp}".encode("utf-8")
    expected = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def sign_selection_token(
    *,
    owner_id: UUID,
    view: str,
    search: str,
    state_filter: str,
    snapshot_at: str,
    expected_count: int,
    secret: str,
    ttl_sec: int = 900,
) -> tuple[str, int]:
    """Sign a short-lived HMAC-SHA256 bulk selection scope token bound to owner & snapshot cutoff."""
    if not secret:
        raise ValueError("Signing secret must be non-empty")
    exp = int(time.time()) + max(60, min(3600, int(ttl_sec)))
    claims = {
        "o": str(owner_id),
        "v": view,
        "q": search,
        "s": state_filter,
        "t": snapshot_at,
        "n": int(expected_count),
        "exp": exp,
        "k": "bulk_sel_v1",
    }
    body = _b64url_encode(json.dumps(claims, separators=(",", ":"), sort_keys=True).encode("utf-8"))
    sig = hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{_b64url_encode(sig)}", exp


def verify_selection_token(token: str, owner_id: UUID, secret: str) -> dict | None:
    """Constant-time verification of a bulk selection scope token; returns claims or None."""
    if not secret or not token or not token.isascii() or "." not in token or len(token) > 4096:
        return None
    body, _, sig_b64 = token.partition(".")
    if not body or not sig_b64 or "." in sig_b64:
        return None
    expected_sig = _b64url_encode(hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(expected_sig, sig_b64):
        return None
    try:
        claims = json.loads(_b64url_decode(body).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(claims, dict):
        return None
    if claims.get("k") != "bulk_sel_v1":
        return None
    if str(claims.get("o") or "") != str(owner_id):
        return None
    try:
        if int(claims.get("exp") or 0) < int(time.time()):
            return None
    except (TypeError, ValueError):
        return None
    if claims.get("v") not in {"active", "trash"}:
        return None
    if claims.get("s") not in {"all", "ready", "pending", "failed"}:
        return None
    if not claims.get("t"):
        return None
    return claims
