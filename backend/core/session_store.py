"""Session revocation denylist and CSRF helpers for Studio session hardening (F11 / T13).

Supports Redis-backed revocation across replicas with a bounded in-memory fallback.
Cookie-authenticated state-changing requests require a matching double-submit CSRF token.
"""

from __future__ import annotations

from collections import OrderedDict
import hashlib
import hmac
import logging
import secrets
from threading import Lock
import time

logger = logging.getLogger(__name__)

SESSION_COOKIE_NAME = "rag_session"
CSRF_COOKIE_NAME = "rag_csrf"
CSRF_HEADER_NAME = "X-CSRF-Token"


def _hash_session_key(session_id_or_token: str) -> str:
    return hashlib.sha256(session_id_or_token.encode("utf-8")).hexdigest()


def generate_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def verify_csrf_token(cookie_token: str | None, header_token: str | None) -> bool:
    """Constant-time double-submit CSRF token verification."""
    c = (cookie_token or "").strip()
    h = (header_token or "").strip()
    if not c or not h or len(c) < 16:
        return False
    return hmac.compare_digest(c, h)


class SessionRevocationStore:
    """Tracks revoked Supabase session IDs / access tokens until their natural exp."""

    def __init__(self, *, max_entries: int = 50_000) -> None:
        self._max_entries = max_entries
        self._lock = Lock()
        self._revoked: OrderedDict[str, float] = OrderedDict()
        self._redis = None
        self._redis_retry_after: float = 0.0
        self._circuit_breaker_sec: float = 30.0

    def configure_redis(self, redis_url: str) -> None:
        if not redis_url:
            return
        try:
            from redis import Redis
            self._redis = Redis.from_url(
                redis_url,
                socket_connect_timeout=0.5,
                socket_timeout=0.5,
                decode_responses=True,
            )
            self._redis_retry_after = 0.0
        except Exception:
            logger.warning("Could not initialize Redis session revocation store; using local store")
            self._redis = None

    def _redis_available(self) -> bool:
        return self._redis is not None and time.monotonic() >= self._redis_retry_after

    def _trip_redis(self, message: str) -> None:
        now = time.monotonic()
        if now >= self._redis_retry_after:
            logger.warning(message)
        self._redis_retry_after = now + self._circuit_breaker_sec

    def _evict_expired(self, now: float) -> None:
        while self._revoked:
            oldest_key, exp_ts = next(iter(self._revoked.items()))
            if exp_ts <= now or len(self._revoked) > self._max_entries:
                self._revoked.popitem(last=False)
            else:
                break

    def revoke(self, identifier: str, *, expires_at: int | None = None, ttl_sec: int = 3600) -> None:
        raw = (identifier or "").strip()
        if not raw:
            return
        digest = _hash_session_key(raw)
        now = time.time()
        exp = float(expires_at) if expires_at and expires_at > now else now + max(60, ttl_sec)
        ttl = max(60, int(exp - now))

        with self._lock:
            self._revoked[digest] = exp
            self._revoked.move_to_end(digest)
            self._evict_expired(now)

        if self._redis_available():
            try:
                self._redis.setex(f"rag:revoked:{digest}", ttl, "1")
            except Exception:
                self._trip_redis("Failed to persist session revocation in Redis; retained locally for 30s")

    def is_revoked(self, identifier: str) -> bool:
        return self.are_any_revoked([identifier])

    def are_any_revoked(self, identifiers: list[str]) -> bool:
        """Check multiple session/token identifiers using a single batched Redis MGET."""
        digests: list[str] = []
        now = time.time()
        for identifier in identifiers:
            raw = (identifier or "").strip()
            if not raw:
                continue
            digest = _hash_session_key(raw)
            digests.append(digest)
            with self._lock:
                exp = self._revoked.get(digest)
                if exp is not None:
                    if exp > now:
                        return True
                    self._revoked.pop(digest, None)

        if not digests or not self._redis_available():
            return False
        try:
            keys = [f"rag:revoked:{d}" for d in digests]
            if len(keys) == 1:
                return bool(self._redis.exists(keys[0]))
            values = self._redis.mget(keys)
            return any(v is not None for v in values)
        except Exception:
            self._trip_redis("Redis revocation lookup unavailable; falling back to local cache for 30s")
            return False

    def clear(self) -> None:
        with self._lock:
            self._revoked.clear()

    def close(self) -> None:
        if self._redis is not None:
            try:
                self._redis.close()
            except Exception:
                pass
            self._redis = None


revocation_store = SessionRevocationStore()
