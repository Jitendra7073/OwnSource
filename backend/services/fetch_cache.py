"""Central read-through fetching & caching layer for backend GET endpoints.

Features:
- Two-tier strategy: Redis L2 (when configured & healthy) with automatic bounded
  in-memory LRU fallback + 30s circuit breaker on Redis outages so endpoints
  never stall on connection timeouts.
- O(1) namespace invalidation via version counters (`rag:fc:v:{ns}:{scope}`),
  eliminating expensive `SCAN` + `DEL` loops across paginated/search query keys.
- Single-flight coalescing per `(namespace, scope, key)` within a process so
  concurrent identical fetches share one DB query instead of stampeding.
- Strict tenant/owner scoping: callers pass `owner_id` (or `"global"` strictly
  for non-user configuration endpoints).
- Value-size cap (`max_value_bytes`) to protect Redis instances configured with
  `--maxmemory-policy noeviction` (shared with Celery).
- Sets `X-Cache: HIT|MISS|BYPASS` when a FastAPI/Starlette `Response` is passed.
"""

from __future__ import annotations

from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, datetime, time as dt_time
from decimal import Decimal
from enum import Enum
import hashlib
import json
import logging
from pathlib import Path
from threading import Lock
import time
from typing import Any, Callable, Iterable
from uuid import UUID

from core.config import get_settings

logger = logging.getLogger(__name__)

_DEFAULT_CIRCUIT_BREAKER_SEC = 30.0
_MIN_VERSION_TTL_SEC = 86_400


@dataclass(frozen=True)
class FetchCacheStats:
    hits: int
    misses: int
    bypasses: int
    errors: int
    invalidations: int
    redis_configured: bool
    circuit_open: bool
    mem_entries: int


class _SingleFlightEntry:
    __slots__ = ("lock", "waiters")

    def __init__(self) -> None:
        self.lock = Lock()
        self.waiters = 0


def _json_default(obj: Any) -> Any:
    if isinstance(obj, UUID):
        return str(obj)
    if isinstance(obj, (datetime, date, dt_time)):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, (set, frozenset)):
        return list(obj)
    if hasattr(obj, "model_dump") and callable(obj.model_dump):
        return obj.model_dump(mode="json")
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def _serialize(value: Any) -> bytes:
    return json.dumps(value, default=_json_default, separators=(",", ":")).encode("utf-8")


def _deserialize(raw: bytes | str) -> Any:
    if isinstance(raw, (bytes, bytearray)):
        return json.loads(raw.decode("utf-8"))
    return json.loads(raw)


def _hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]


def _scope_str(scope: UUID | str) -> str:
    return str(scope).strip() or "global"


def _set_header(response: Any, status: str) -> None:
    if response is not None and hasattr(response, "headers"):
        try:
            response.headers["X-Cache"] = status
        except Exception:
            pass


def build_cache_key(*parts: Any) -> str:
    """Build a deterministic sub-key from endpoint path/query parameters."""
    encoded: list[str] = []
    for p in parts:
        if isinstance(p, UUID):
            encoded.append(str(p))
        elif isinstance(p, bool):
            encoded.append("1" if p else "0")
        elif p is None:
            encoded.append("_")
        elif isinstance(p, (list, tuple, set, frozenset)):
            encoded.append(",".join(sorted(str(x) for x in p)))
        else:
            encoded.append(str(p).strip())
    return "|".join(encoded)


class FetchCache:
    """Centralized, owner-isolated read-through cache with Redis + bounded LRU fallback."""

    def __init__(
        self,
        *,
        key_prefix: str = "rag:fc",
        circuit_breaker_sec: float = _DEFAULT_CIRCUIT_BREAKER_SEC,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._key_prefix = key_prefix.rstrip(":")
        self._circuit_breaker_sec = max(1.0, float(circuit_breaker_sec))
        self._clock = clock

        self._lock = Lock()
        self._mem_entries: OrderedDict[str, tuple[float, bytes]] = OrderedDict()
        self._mem_versions: dict[tuple[str, str], int] = {}

        self._flight_guard = Lock()
        self._flight_locks: dict[tuple[str, str, str], _SingleFlightEntry] = {}

        self._redis = None
        self._redis_url: str = ""
        self._redis_retry_after: float = 0.0

        self._stats_lock = Lock()
        self._hits = 0
        self._misses = 0
        self._bypasses = 0
        self._errors = 0
        self._invalidations = 0

    def configure_redis(self, redis_url: str, *, connect_timeout: float = 0.5, socket_timeout: float = 0.5) -> None:
        """Configure or replace the Redis client used for distributed L2 caching."""
        clean_url = (redis_url or "").strip()
        if not clean_url:
            self.close()
            return
        if self._redis is not None and self._redis_url == clean_url:
            return
        self.close()
        try:
            from redis import Redis

            self._redis = Redis.from_url(
                clean_url,
                socket_connect_timeout=connect_timeout,
                socket_timeout=socket_timeout,
                decode_responses=False,
            )
            self._redis_url = clean_url
            self._redis_retry_after = 0.0
        except Exception:
            logger.warning("Could not initialize Redis fetch cache; using bounded in-memory LRU fallback")
            self._redis = None
            self._redis_url = ""

    def _effective_settings(self) -> tuple[bool, str, int, int]:
        s = get_settings()
        enabled = bool(getattr(s, "fetch_cache_enabled", True))
        backend = str(getattr(s, "fetch_cache_backend", "auto") or "auto").strip().lower()
        max_entries = max(32, int(getattr(s, "fetch_cache_max_entries", 1024)))
        max_value_bytes = max(1024, int(getattr(s, "fetch_cache_max_value_bytes", 524_288)))
        if not enabled or backend in {"off", "disabled", "none"}:
            return False, "disabled", max_entries, max_value_bytes
        if backend == "auto":
            resolved = "redis" if (getattr(s, "rate_limit_backend", "memory") == "redis" and self._redis is not None) else "memory"
            return True, resolved, max_entries, max_value_bytes
        if backend == "redis" and self._redis is None:
            return True, "memory", max_entries, max_value_bytes
        return True, backend, max_entries, max_value_bytes

    def _can_use_redis(self, resolved_backend: str) -> bool:
        if resolved_backend != "redis" or self._redis is None:
            return False
        return self._clock() >= self._redis_retry_after

    def _trip_circuit(self, exc: Exception) -> None:
        now = self._clock()
        should_log = now >= self._redis_retry_after
        self._redis_retry_after = now + self._circuit_breaker_sec
        self._inc_stat("errors")
        if should_log:
            logger.warning(
                "Redis fetch cache unavailable (%s); falling back to memory for %.0fs",
                type(exc).__name__,
                self._circuit_breaker_sec,
            )

    def _inc_stat(self, name: str) -> None:
        with self._stats_lock:
            setattr(self, f"_{name}", getattr(self, f"_{name}") + 1)

    def _ver_key(self, namespace: str, scope: str) -> str:
        return f"{self._key_prefix}:v:{namespace}:{scope}"

    def _data_key(self, namespace: str, scope: str, version: int, key_hash: str) -> str:
        return f"{self._key_prefix}:d:{namespace}:{scope}:v{version}:{key_hash}"

    def _mem_get(self, full_key: str) -> Any | None:
        now = self._clock()
        with self._lock:
            entry = self._mem_entries.get(full_key)
            if entry is None:
                return None
            expires_at, raw = entry
            if expires_at <= now:
                self._mem_entries.pop(full_key, None)
                return None
            self._mem_entries.move_to_end(full_key)
        return _deserialize(raw)

    def _mem_set(self, full_key: str, raw: bytes, ttl_sec: int, max_entries: int) -> None:
        if ttl_sec <= 0:
            return
        expires_at = self._clock() + ttl_sec
        with self._lock:
            self._mem_entries[full_key] = (expires_at, raw)
            self._mem_entries.move_to_end(full_key)
            while len(self._mem_entries) > max_entries:
                self._mem_entries.popitem(last=False)

    def _mem_version(self, namespace: str, scope: str) -> int:
        with self._lock:
            return self._mem_versions.get((namespace, scope), 0)

    def _try_get(self, namespace: str, scope: str, key_hash: str, resolved_backend: str) -> tuple[bool, Any, int]:
        if self._can_use_redis(resolved_backend):
            try:
                ver_raw = self._redis.get(self._ver_key(namespace, scope))
                ver = int(ver_raw) if ver_raw is not None else 0
                raw = self._redis.get(self._data_key(namespace, scope, ver, key_hash))
                if raw is not None:
                    return True, _deserialize(raw), ver
                return False, None, ver
            except Exception as exc:
                self._trip_circuit(exc)
        ver = self._mem_version(namespace, scope)
        full_key = self._data_key(namespace, scope, ver, key_hash)
        cached = self._mem_get(full_key)
        if cached is not None:
            return True, cached, ver
        return False, None, ver

    def _try_set(
        self,
        namespace: str,
        scope: str,
        key_hash: str,
        version: int,
        raw: bytes,
        ttl_sec: int,
        resolved_backend: str,
        max_entries: int,
    ) -> None:
        if ttl_sec <= 0:
            return
        full_key = self._data_key(namespace, scope, version, key_hash)
        if self._can_use_redis(resolved_backend):
            try:
                self._redis.setex(full_key, int(ttl_sec), raw)
                return
            except Exception as exc:
                self._trip_circuit(exc)
        self._mem_set(full_key, raw, int(ttl_sec), max_entries)

    def _acquire_flight(self, flight_key: tuple[str, str, str]) -> _SingleFlightEntry:
        with self._flight_guard:
            entry = self._flight_locks.get(flight_key)
            if entry is None:
                entry = _SingleFlightEntry()
                self._flight_locks[flight_key] = entry
            entry.waiters += 1
            return entry

    def _release_flight(self, flight_key: tuple[str, str, str], entry: _SingleFlightEntry) -> None:
        with self._flight_guard:
            entry.waiters -= 1
            if entry.waiters <= 0 and self._flight_locks.get(flight_key) is entry:
                self._flight_locks.pop(flight_key, None)

    def fetch(
        self,
        *,
        namespace: str,
        scope: UUID | str,
        key: str,
        loader: Callable[[], Any],
        ttl_sec: int | None = None,
        cache_none: bool = False,
        should_cache: Callable[[Any], bool] | None = None,
        ttl_fn: Callable[[Any], int] | None = None,
        response: Any = None,
    ) -> Any:
        """Read-through fetch with O(1) namespace versioning and single-flight coalescing."""
        enabled, resolved_backend, max_entries, max_value_bytes = self._effective_settings()
        base_ttl = int(get_settings().fetch_cache_default_ttl_sec if ttl_sec is None else ttl_sec)
        if not enabled or base_ttl <= 0:
            self._inc_stat("bypasses")
            _set_header(response, "BYPASS")
            return loader()

        scope_key = _scope_str(scope)
        key_hash = _hash_key(key)

        hit, cached_val, ver = self._try_get(namespace, scope_key, key_hash, resolved_backend)
        if hit:
            self._inc_stat("hits")
            _set_header(response, "HIT")
            return cached_val

        flight_key = (namespace, scope_key, key_hash)
        entry = self._acquire_flight(flight_key)
        try:
            with entry.lock:
                # Double-check after acquiring the single-flight lock so coalesced callers reuse the load.
                hit, cached_val, ver = self._try_get(namespace, scope_key, key_hash, resolved_backend)
                if hit:
                    self._inc_stat("hits")
                    _set_header(response, "HIT")
                    return cached_val

                value = loader()
                self._inc_stat("misses")

                if value is None and not cache_none:
                    _set_header(response, "MISS")
                    return value
                if should_cache is not None and not should_cache(value):
                    _set_header(response, "BYPASS")
                    return value

                effective_ttl = int(ttl_fn(value)) if ttl_fn is not None else base_ttl
                if effective_ttl <= 0:
                    _set_header(response, "BYPASS")
                    return value

                try:
                    raw = _serialize(value)
                except Exception:
                    self._inc_stat("errors")
                    _set_header(response, "BYPASS")
                    return value

                if len(raw) <= max_value_bytes:
                    self._try_set(
                        namespace,
                        scope_key,
                        key_hash,
                        ver,
                        raw,
                        effective_ttl,
                        resolved_backend,
                        max_entries,
                    )
                    _set_header(response, "MISS")
                    # Return deep-safe decoded representation matching subsequent cache hits
                    # when non-JSON-native types are harmless, or original value if preferred.
                    return value
                _set_header(response, "BYPASS")
                return value
        finally:
            self._release_flight(flight_key, entry)

    def invalidate_namespace(self, namespace: str, scope: UUID | str) -> None:
        """Atomically invalidate every cached entry for `(namespace, scope)` in O(1)."""
        scope_key = _scope_str(scope)
        self._inc_stat("invalidations")
        with self._lock:
            self._mem_versions[(namespace, scope_key)] = self._mem_versions.get((namespace, scope_key), 0) + 1

        if self._redis is not None and self._clock() >= self._redis_retry_after:
            ver_key = self._ver_key(namespace, scope_key)
            try:
                pipe = self._redis.pipeline()
                pipe.incr(ver_key)
                pipe.expire(ver_key, _MIN_VERSION_TTL_SEC)
                pipe.execute()
            except Exception as exc:
                self._trip_circuit(exc)

    def invalidate_many(self, pairs: Iterable[tuple[str, UUID | str]]) -> None:
        seen: set[tuple[str, str]] = set()
        for ns, scope in pairs:
            key = (ns, _scope_str(scope))
            if key in seen:
                continue
            seen.add(key)
            self.invalidate_namespace(ns, key[1])

    def clear(self) -> None:
        """Clear in-memory cache and reset local version counters (primarily for tests)."""
        with self._lock:
            self._mem_entries.clear()
            self._mem_versions.clear()
        with self._stats_lock:
            self._hits = 0
            self._misses = 0
            self._bypasses = 0
            self._errors = 0
            self._invalidations = 0
        self._redis_retry_after = 0.0

    def stats(self) -> FetchCacheStats:
        with self._stats_lock:
            hits = self._hits
            misses = self._misses
            bypasses = self._bypasses
            errors = self._errors
            invalidations = self._invalidations
        with self._lock:
            mem_entries = len(self._mem_entries)
        return FetchCacheStats(
            hits=hits,
            misses=misses,
            bypasses=bypasses,
            errors=errors,
            invalidations=invalidations,
            redis_configured=self._redis is not None,
            circuit_open=self._redis is not None and self._clock() < self._redis_retry_after,
            mem_entries=mem_entries,
        )

    def close(self) -> None:
        if self._redis is not None:
            try:
                self._redis.close()
            except Exception:
                pass
            self._redis = None
            self._redis_url = ""


# Process-wide singleton used by API routes.
fetch_cache = FetchCache()
