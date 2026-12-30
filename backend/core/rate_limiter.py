"""Thread-safe Token Bucket rate limiter (in-memory + optional Redis Lua).

Protects every HTTP request against burst abuse, accidental client loops, and bot
floods while capping bucket memory so spoofed-IP attacks cannot exhaust RAM.
"""

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
import math
from threading import Lock
import time
from typing import Callable, Protocol

from uuid import uuid4
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

from core.config import Settings, get_settings
from core.security import client_identifier

_REDIS_TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill_rate = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local cost = tonumber(ARGV[4])
local ttl = tonumber(ARGV[5])

local data = redis.call('HMGET', key, 'tokens', 'last_refill')
local tokens = tonumber(data[1])
local last_refill = tonumber(data[2])

if tokens == nil or last_refill == nil then
    tokens = capacity
    last_refill = now
else
    local elapsed = math.max(0, now - last_refill)
    tokens = math.min(capacity, tokens + elapsed * refill_rate)
    last_refill = now
end

local allowed = 0
local retry_after = 0
if tokens >= cost then
    tokens = tokens - cost
    allowed = 1
else
    local needed = cost - tokens
    retry_after = math.ceil(needed / refill_rate)
end

redis.call('HSET', key, 'tokens', tokens, 'last_refill', last_refill)
redis.call('EXPIRE', key, ttl)

local reset_after = math.ceil((capacity - tokens) / refill_rate)
return {allowed, math.floor(tokens), retry_after, reset_after}
"""


@dataclass(frozen=True)
class RateLimitRule:
    name: str
    capacity: int
    refill_per_sec: float
    cost: float = 1.0


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    limit: int
    remaining: int
    retry_after: int
    reset_after: int
    backend_unavailable: bool = False


_FAIL_CLOSED_TIERS = frozenset({
    "auth",
    "expensive",
    "widget_message",
    "widget_session",
    "widget_rpm",
    "owner_rpm",
    "session_msg",
    "ip_msg",
    "widget_sess",
})


class RateLimiterBackend(Protocol):
    def consume(self, key: str, rule: RateLimitRule) -> RateLimitResult:
        ...


class InMemoryTokenBucket:
    """Bounded LRU Token Bucket store safe across FastAPI sync worker threads."""

    def __init__(
        self,
        *,
        max_buckets: int = 10_000,
        bucket_ttl_sec: int = 600,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_buckets < 1:
            raise ValueError("max_buckets must be >= 1")
        if bucket_ttl_sec < 1:
            raise ValueError("bucket_ttl_sec must be >= 1")
        self._max_buckets = max_buckets
        self._bucket_ttl_sec = bucket_ttl_sec
        self._clock = clock
        self._lock = Lock()
        self._buckets: OrderedDict[str, tuple[float, float]] = OrderedDict()

    def _evict_if_needed(self, now: float) -> None:
        cutoff = now - self._bucket_ttl_sec
        while self._buckets:
            oldest_key, (_, oldest_ts) = next(iter(self._buckets.items()))
            if oldest_ts <= cutoff or len(self._buckets) > self._max_buckets:
                self._buckets.popitem(last=False)
            else:
                break

    def consume(self, key: str, rule: RateLimitRule) -> RateLimitResult:
        if rule.capacity <= 0 or rule.refill_per_sec <= 0:
            raise ValueError("Token bucket capacity and refill_per_sec must be positive")
        now = self._clock()
        with self._lock:
            entry = self._buckets.get(key)
            if entry is None:
                tokens = float(rule.capacity)
            else:
                tokens, last_refill = entry
                elapsed = max(0.0, now - last_refill)
                tokens = min(float(rule.capacity), tokens + elapsed * rule.refill_per_sec)

            if tokens >= rule.cost:
                tokens -= rule.cost
                allowed = True
                retry_after = 0
            else:
                allowed = False
                retry_after = max(1, math.ceil((rule.cost - tokens) / rule.refill_per_sec))

            self._buckets[key] = (tokens, now)
            self._buckets.move_to_end(key)
            self._evict_if_needed(now)

            reset_after = math.ceil((rule.capacity - tokens) / rule.refill_per_sec)
            return RateLimitResult(
                allowed=allowed,
                limit=rule.capacity,
                remaining=max(0, int(tokens)),
                retry_after=retry_after,
                reset_after=max(0, reset_after),
            )

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()

    @property
    def size(self) -> int:
        with self._lock:
            return len(self._buckets)


class RedisTokenBucket:
    """Atomic distributed Token Bucket using Redis Lua.

    Fails closed (returns `backend_unavailable=True`) on expensive/anonymous generation
    tiers when Redis is unavailable so multi-replica deployments never silently multiply
    their spend or abuse budgets (F09 / T10).
    """

    def __init__(
        self,
        redis_url: str,
        *,
        fallback: InMemoryTokenBucket,
        key_prefix: str = "rag:rl",
        fail_closed_tiers: frozenset[str] = _FAIL_CLOSED_TIERS,
        fail_closed_on_error: bool = True,
    ) -> None:
        from redis import Redis

        self._client = Redis.from_url(
            redis_url,
            socket_connect_timeout=0.5,
            socket_timeout=0.5,
            decode_responses=True,
        )
        self._script = self._client.register_script(_REDIS_TOKEN_BUCKET_LUA)
        self._fallback = fallback
        self._key_prefix = key_prefix
        self._fail_closed_tiers = fail_closed_tiers
        self._fail_closed_on_error = fail_closed_on_error
        self._circuit_breaker_sec = 30.0
        self._redis_retry_after = 0.0

    def consume(self, key: str, rule: RateLimitRule) -> RateLimitResult:
        if rule.capacity <= 0 or rule.refill_per_sec <= 0:
            raise ValueError("Token bucket capacity and refill_per_sec must be positive")
        retry_after_ts = getattr(self, "_redis_retry_after", 0.0)
        if time.monotonic() < retry_after_ts:
            if self._fail_closed_on_error and rule.name in self._fail_closed_tiers:
                return RateLimitResult(
                    allowed=False,
                    limit=rule.capacity,
                    remaining=0,
                    retry_after=5,
                    reset_after=5,
                    backend_unavailable=True,
                )
            return self._fallback.consume(key, rule)
        ttl = max(60, math.ceil(rule.capacity / rule.refill_per_sec) * 2)
        try:
            allowed, remaining, retry_after, reset_after = self._script(
                keys=[f"{self._key_prefix}:{key}"],
                args=[rule.capacity, rule.refill_per_sec, time.time(), rule.cost, ttl],
            )
            return RateLimitResult(
                allowed=bool(int(allowed)),
                limit=rule.capacity,
                remaining=max(0, int(remaining)),
                retry_after=max(0, int(retry_after)),
                reset_after=max(0, int(reset_after)),
            )
        except Exception:
            breaker_sec = getattr(self, "_circuit_breaker_sec", 0.0)
            if breaker_sec > 0:
                self._redis_retry_after = time.monotonic() + breaker_sec
            if self._fail_closed_on_error and rule.name in self._fail_closed_tiers:
                return RateLimitResult(
                    allowed=False,
                    limit=rule.capacity,
                    remaining=0,
                    retry_after=5,
                    reset_after=5,
                    backend_unavailable=True,
                )
            # Low-cost authenticated/health endpoints keep bounded local limiting during brief blips.
            return self._fallback.consume(key, rule)

    def close(self) -> None:
        try:
            self._client.close()
        except Exception:
            pass


_EXPENSIVE_PATHS = frozenset({
    "/v1/documents",
    "/v1/documents/youtube",
    "/v1/documents/bulk-delete",
    "/v1/retrieve",
    "/v1/answers",
})


def select_rule(method: str, path: str, settings: Settings) -> RateLimitRule:
    """Assign a token bucket tier based on endpoint cost and abuse risk."""
    if path.startswith("/health/"):
        return RateLimitRule(
            name="health",
            capacity=settings.rate_limit_health_capacity,
            refill_per_sec=settings.rate_limit_health_refill_per_sec,
        )
    if path.startswith("/widget/v1/"):
        # Static loader/CSS/JS/frame shell requests (still bounded against floods).
        return RateLimitRule(
            name="widget_static",
            capacity=max(120, settings.rate_limit_default_capacity * 2),
            refill_per_sec=max(3.0, settings.rate_limit_default_refill_per_sec * 3.0),
        )
    if path.startswith("/v1/widget/"):
        if method == "POST" and path.endswith("/messages"):
            return RateLimitRule(
                name="widget_message",
                capacity=max(10, settings.rate_limit_expensive_capacity),
                refill_per_sec=max(0.2, settings.rate_limit_expensive_refill_per_sec),
            )
        if method == "POST" and path.endswith("/sessions"):
            return RateLimitRule(
                name="widget_session",
                capacity=20,
                refill_per_sec=0.5,
            )
        return RateLimitRule(
            name="widget_public",
            capacity=60,
            refill_per_sec=1.5,
        )
    if path.startswith("/v1/auth/") and path != "/v1/auth/config" and path != "/v1/auth/me":
        # Strict brute-force / credential-stuffing protection on login, signup, refresh, OAuth.
        return RateLimitRule(
            name="auth",
            capacity=settings.rate_limit_auth_capacity,
            refill_per_sec=settings.rate_limit_auth_refill_per_sec,
        )
    if method == "POST" and (path in _EXPENSIVE_PATHS or path.endswith("/retry")):
        return RateLimitRule(
            name="expensive",
            capacity=settings.rate_limit_expensive_capacity,
            refill_per_sec=settings.rate_limit_expensive_refill_per_sec,
        )
    return RateLimitRule(
        name="default",
        capacity=settings.rate_limit_default_capacity,
        refill_per_sec=settings.rate_limit_default_refill_per_sec,
    )


_shared_limiter: RateLimiterBackend | None = None
_shared_limiter_lock = Lock()


def get_shared_limiter(settings: Settings | None = None) -> RateLimiterBackend:
    """Process-shared limiter reused by route-level widget/session/tenant buckets."""
    global _shared_limiter
    with _shared_limiter_lock:
        if _shared_limiter is None:
            _shared_limiter = build_limiter(settings or get_settings())
        return _shared_limiter


def close_shared_limiter() -> None:
    global _shared_limiter
    with _shared_limiter_lock:
        if _shared_limiter is not None and hasattr(_shared_limiter, "close"):
            try:
                _shared_limiter.close()
            except Exception:
                pass
        _shared_limiter = None


def build_limiter(settings: Settings) -> RateLimiterBackend:
    local = InMemoryTokenBucket(
        max_buckets=settings.rate_limit_max_buckets,
        bucket_ttl_sec=settings.rate_limit_bucket_ttl_sec,
    )
    if settings.rate_limit_backend == "redis":
        return RedisTokenBucket(
            settings.redis_cache_url,
            fallback=local,
            fail_closed_on_error=settings.rate_limit_fail_closed_expensive,
        )
    return local


class TokenBucketRateLimitMiddleware:
    """Enforce a token bucket on EVERY incoming request before route execution."""

    def __init__(self, app, limiter: RateLimiterBackend | None = None) -> None:
        self.app = app
        self._limiter = limiter

    def _get_limiter(self, settings: Settings) -> RateLimiterBackend:
        if self._limiter is None:
            self._limiter = get_shared_limiter(settings)
        return self._limiter

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        settings = get_settings()
        request.state.request_id = uuid4().hex
        limit = settings.max_raw_split_bytes + 65536 if request.url.path.rstrip("/") == "/v1/documents" else 2 * 1024 * 1024
        remaining = limit
        headers = {}

        async def bounded_receive():
            nonlocal remaining
            message = await receive()
            remaining -= len(message.get("body", b""))
            if remaining < 0:
                raise HTTPException(413, "Request body too large")
            return message

        async def send_headers(message):
            if message["type"] == "http.response.start":
                target = MutableHeaders(scope=message)
                target.update(headers)
                target["X-Request-ID"] = request.state.request_id
                target["X-Content-Type-Options"] = "nosniff"
                target.setdefault("Referrer-Policy", "no-referrer")
            await send(message)

        if settings.rate_limit_enabled and request.method != "OPTIONS":
            headers, denial = await self._check(request, settings)
            if denial is not None:
                return await denial(scope, receive, send_headers)
        length = request.headers.get("content-length", "0")
        if not length.isascii() or not length.isdigit() or len(length) > 20 or int(length) > limit:
            return await JSONResponse({"detail": "Invalid or excessive request size"}, status_code=413)(scope, receive, send_headers)
        await self.app(scope, bounded_receive, send_headers)

    async def _check(self, request, settings):
        rule = select_rule(request.method, request.url.path, settings)
        client_host = request.client.host if request.client else None
        identity = client_identifier(
            client_host,
            request.headers,
            trust_proxy_headers=settings.trust_proxy_headers,
        )
        bucket_key = f"{rule.name}:{identity}"
        result = await asyncio.to_thread(self._get_limiter(settings).consume, bucket_key, rule)

        rate_headers = {
            "X-RateLimit-Limit": str(result.limit),
            "X-RateLimit-Remaining": str(result.remaining),
            "X-RateLimit-Reset": str(result.reset_after),
            "X-RateLimit-Policy": f"{rule.capacity};w={max(1, round(rule.capacity / rule.refill_per_sec))}",
        }
        if not result.allowed:
            rate_headers["Retry-After"] = str(result.retry_after)
            if result.backend_unavailable:
                return rate_headers, JSONResponse(
                    status_code=503,
                    content={"detail": "Rate-limit service unavailable; retry shortly"},
                    headers=rate_headers,
                )
            return rate_headers, JSONResponse(
                status_code=429,
                content={"detail": "Rate limit exceeded; retry shortly"},
                headers=rate_headers,
            )

        return rate_headers, None
