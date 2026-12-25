"""Security primitives for public embeddable widgets.

Includes:
- Public widget ID and opaque CSPRNG session token generation (hashed at rest).
- Keyed HMAC-SHA256 IP hashing (never stores raw IP addresses or unsalted IP hashes).
- Strict URL-parsed origin normalization and matching (exact & wildcard subdomain).
- Header-injection-proof CSP `frame-ancestors` directive generation.
- Safe origin checks for localhost development opt-in.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from urllib.parse import urlsplit

PUBLIC_WIDGET_ID_RE = re.compile(r"^wgt_[A-Za-z0-9]{12,40}$")
_HOSTNAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$")

# Block overly broad shared hosting / public suffixes as wildcard subdomain targets.
_BLOCKED_WILDCARD_BASES = frozenset({
    "com", "net", "org", "io", "dev", "app", "co", "ai", "edu", "gov",
    "github.io", "gitlab.io", "netlify.app", "vercel.app", "pages.dev",
    "onrender.com", "herokuapp.com", "cloudfront.net", "s3.amazonaws.com",
    "blogspot.com", "wordpress.com", "webflow.io", "wixsite.com", "shopify.com",
    "co.uk", "org.uk", "com.au", "co.in", "co.jp", "localhost",
})

_DEV_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]", "::1"})


def generate_public_widget_id() -> str:
    """Generate a stable, URL-safe, non-secret public widget identifier."""
    alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    token = "".join(secrets.choice(alphabet) for _ in range(22))
    return f"wgt_{token}"


def is_valid_public_widget_id(public_id: str) -> bool:
    return bool(PUBLIC_WIDGET_ID_RE.match((public_id or "").strip()))


def generate_session_token() -> tuple[str, str]:
    """Return `(raw_token, sha256_hex_hash)`. Store ONLY the hash in PostgreSQL."""
    raw = f"wgs_{secrets.token_urlsafe(32)}"
    return raw, hash_session_token(raw)


def hash_session_token(token: str) -> str:
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def hash_client_ip(ip: str | None, secret: str) -> str:
    """Keyed HMAC-SHA256 truncated hash so low-entropy IPv4 addresses cannot be rainbow-tabled."""
    value = (ip or "unknown").strip()
    if not secret:
        raise ValueError("WIDGET_HMAC_SECRET must be non-empty")
    return hmac.new(secret.encode("utf-8"), value.encode("utf-8"), hashlib.sha256).hexdigest()[:24]


def _default_port(scheme: str) -> int:
    return 443 if scheme == "https" else 80


def is_localhost_origin(origin: str) -> bool:
    """True only for exact http/https localhost, 127.0.0.1, or [::1] origins."""
    try:
        parts = urlsplit(origin)
        host = (parts.hostname or "").lower()
        return parts.scheme in {"http", "https"} and host in _DEV_HOSTS
    except Exception:
        return False


def normalize_exact_origin(raw: str) -> str:
    """Strictly parse and normalize an exact origin (`scheme://host[:port]`)."""
    text = (raw or "").strip()
    if not text or text.lower() == "null":
        raise ValueError("Origin cannot be empty or opaque 'null'")
    if any(ch in text for ch in (" ", "\t", "\r", "\n", ";", ",", "'", '"', "<", ">", "*")):
        raise ValueError("Origin contains invalid characters or wildcard")
    parts = urlsplit(text)
    scheme = (parts.scheme or "").lower()
    if scheme not in {"http", "https"}:
        raise ValueError("Origin must use http:// or https://")
    if parts.username or parts.password:
        raise ValueError("Origin must not include credentials")
    if parts.path not in {"", "/"} or parts.query or parts.fragment:
        raise ValueError("Origin must not include a path, query string, or fragment")
    hostname = (parts.hostname or "").lower()
    if not hostname:
        raise ValueError("Origin is missing a hostname")
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError("Origin has an invalid port") from exc

    is_ipv6 = ":" in hostname
    if is_ipv6:
        if hostname != "::1":
            raise ValueError("Only [::1] is supported for IPv6 origins")
        host_fmt = "[::1]"
    else:
        if not _HOSTNAME_RE.match(hostname):
            raise ValueError("Origin hostname is malformed")
        host_fmt = hostname

    if port is not None and (port < 1 or port > 65535):
        raise ValueError("Origin port must be between 1 and 65535")

    if port is None or port == _default_port(scheme):
        return f"{scheme}://{host_fmt}"
    return f"{scheme}://{host_fmt}:{port}"


def normalize_origin_rule(raw: str) -> tuple[str, str, bool]:
    """Validate an allowlist rule -> `(normalized_pattern, match_type, is_dev)`.

    Supports:
    - Exact origins: `https://example.com`, `https://app.example.com:8443`, `http://localhost:3000`
    - Wildcard subdomain origins: `https://*.example.com` (HTTPS only, non-public-suffix,
      matches single/multi-level subdomains of example.com, NOT bare apex `example.com`).
    """
    text = (raw or "").strip().lower()
    if not text or text == "null":
        raise ValueError("Origin cannot be empty")
    if any(ch in text for ch in (" ", "\t", "\r", "\n", ";", ",", "'", '"', "<", ">")):
        raise ValueError("Origin contains disallowed characters")

    if "*" in text:
        parts = urlsplit(text)
        scheme = (parts.scheme or "").lower()
        if scheme != "https":
            raise ValueError("Wildcard subdomain origins must use https://")
        if parts.username or parts.password or parts.path not in {"", "/"} or parts.query or parts.fragment:
            raise ValueError("Wildcard origin must be in the form https://*.example.com")
        if parts.port is not None and parts.port != 443:
            raise ValueError("Wildcard subdomain origins cannot specify a non-443 port")
        netloc = (parts.netloc or "").lower()
        if not netloc.startswith("*.") or netloc.count("*") != 1:
            raise ValueError("Wildcard must only appear as the leading subdomain label (https://*.example.com)")
        base = netloc[2:].rstrip(".")
        if base in _BLOCKED_WILDCARD_BASES or "." not in base:
            raise ValueError("Wildcard origin base domain is too broad or invalid")
        if not _HOSTNAME_RE.match(base):
            raise ValueError("Wildcard base domain is malformed")
        return f"https://*.{base}", "wildcard_subdomain", False

    normalized = normalize_exact_origin(text)
    is_dev = is_localhost_origin(normalized)
    if not is_dev and normalized.startswith("http://"):
        # Allow http only for explicit dev/local hostnames or exact non-wildcard opt-in.
        # Keep exact check strict; production guidance strongly recommends https://.
        pass
    return normalized, "exact", is_dev


def origin_matches_rule(candidate_origin: str, pattern: str, match_type: str) -> bool:
    """Safely check whether a normalized candidate origin matches a stored allowlist rule."""
    try:
        cand = normalize_exact_origin(candidate_origin)
    except ValueError:
        return False

    if match_type == "exact":
        return hmac.compare_digest(cand, pattern)

    if match_type == "wildcard_subdomain":
        if not pattern.startswith("https://*."):
            return False
        base = pattern[len("https://*."):]
        parts = urlsplit(cand)
        if parts.scheme != "https":
            return False
        try:
            port = parts.port
        except ValueError:
            return False
        if port is not None and port != 443:
            return False
        host = (parts.hostname or "").lower()
        # Strict dot-boundary check (prevents `evil-example.com` matching `*.example.com`).
        # Does NOT match bare apex `example.com` (explicitly distinct from exact origin policy).
        return host.endswith(f".{base}") and len(host) > len(base) + 1

    return False


def is_origin_allowed(
    candidate_origin: str | None,
    origin_rules: list[dict],
    *,
    allow_localhost_dev: bool = False,
) -> bool:
    """Deny-by-default origin authorization check against active DB rules."""
    if not candidate_origin:
        return False
    try:
        normalized = normalize_exact_origin(candidate_origin)
    except ValueError:
        return False

    # Localhost origins are ONLY permitted when explicit development toggle is ON.
    if is_localhost_origin(normalized):
        if not allow_localhost_dev:
            return False
        # Still check explicit dev rules if present; otherwise allow_localhost_dev permits localhost:*
        for rule in origin_rules:
            if not rule.get("is_enabled", True):
                continue
            if origin_matches_rule(normalized, str(rule.get("origin_pattern", "")), str(rule.get("match_type", "exact"))):
                return True
        return True

    for rule in origin_rules:
        if not rule.get("is_enabled", True):
            continue
        if rule.get("is_dev") and not allow_localhost_dev:
            continue
        if origin_matches_rule(normalized, str(rule.get("origin_pattern", "")), str(rule.get("match_type", "exact"))):
            return True

    return False


def build_frame_ancestors_csp(
    origin_rules: list[dict],
    *,
    allow_localhost_dev: bool = False,
    extra_exact_origins: list[str] | None = None,
) -> str:
    """Construct a header-injection-safe CSP `frame-ancestors` value."""
    ancestors: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        if val and val not in seen:
            if any(ch in val for ch in (";", "\r", "\n", " ", "'", '"')):
                return
            seen.add(val)
            ancestors.append(val)

    for extra in extra_exact_origins or []:
        try:
            _add(normalize_exact_origin(extra))
        except ValueError:
            continue

    for rule in origin_rules:
        if not rule.get("is_enabled", True):
            continue
        is_dev = bool(rule.get("is_dev"))
        if is_dev and not allow_localhost_dev:
            continue
        pattern = str(rule.get("origin_pattern", "")).strip()
        match_type = str(rule.get("match_type", "exact"))
        try:
            norm, mt, _ = normalize_origin_rule(pattern)
        except ValueError:
            continue
        if mt == match_type:
            _add(norm)

    if allow_localhost_dev:
        _add("http://localhost:*")
        _add("http://127.0.0.1:*")

    if not ancestors:
        return "'none'"
    return " ".join(ancestors)


def build_widget_iframe_csp(
    *,
    frame_ancestors: str,
    connect_origin: str = "",
) -> str:
    """Full CSP header for the isolated widget iframe HTML document."""
    connect_sources = ["'self'"]
    if connect_origin:
        try:
            norm = normalize_exact_origin(connect_origin)
            if norm not in connect_sources:
                connect_sources.append(norm)
        except ValueError:
            pass
    return (
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src 'self' https://fonts.gstatic.com; "
        "img-src 'self' https: data:; "
        f"connect-src {' '.join(connect_sources)}; "
        "base-uri 'none'; "
        "form-action 'self'; "
        f"frame-ancestors {frame_ancestors}"
    )
