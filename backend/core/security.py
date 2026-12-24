"""Safe client identity helpers for per-user and per-IP rate limiting."""

import hashlib
from typing import Mapping


def client_identifier(
    client_host: str | None,
    headers: Mapping[str, str],
    *,
    trust_proxy_headers: bool = False,
) -> str:
    """Derive a rate-limit bucket key without storing raw Bearer tokens in memory/Redis."""
    ip = client_host or "unknown"
    if trust_proxy_headers:
        forwarded = headers.get("x-forwarded-for", "")
        if forwarded:
            ip = forwarded.split(",", 1)[0].strip() or ip

    auth_header = headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            digest = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
            return f"tok:{digest}:ip:{ip}"
    return f"ip:{ip}"
