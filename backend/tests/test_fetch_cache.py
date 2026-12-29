"""Unit tests for central FetchCache, single-flight coalescing, Redis circuit breaker, batch assets, and revocation MGET."""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import threading
import time
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from core.config import clear_settings_cache
from core.session_store import SessionRevocationStore
from services.fetch_cache import FetchCache, build_cache_key


class _FakeResponse:
    def __init__(self) -> None:
        self.headers: dict[str, str] = {}


class _FakePipe:
    def __init__(self, store: dict[str, bytes]) -> None:
        self._store = store
        self._ops: list[tuple[str, str, int | None]] = []

    def incr(self, key: str):
        self._ops.append(("incr", key, None))
        return self

    def expire(self, key: str, ttl: int):
        self._ops.append(("expire", key, ttl))
        return self

    def execute(self):
        out = []
        for op, key, _ttl in self._ops:
            if op == "incr":
                cur = int(self._store.get(key, b"0")) + 1
                self._store[key] = str(cur).encode("ascii")
                out.append(cur)
            else:
                out.append(True)
        return out


class _FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, bytes] = {}
        self.ttls: dict[str, int] = {}
        self.gets = 0
        self.setexs = 0

    def get(self, key: str):
        self.gets += 1
        return self.store.get(key)

    def setex(self, key: str, ttl: int, value: bytes):
        self.setexs += 1
        self.store[key] = value
        self.ttls[key] = ttl

    def pipeline(self):
        return _FakePipe(self.store)

    def close(self):
        pass


class FetchCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self._env = patch.dict(
            os.environ,
            {
                "FETCH_CACHE_ENABLED": "true",
                "FETCH_CACHE_BACKEND": "memory",
                "FETCH_CACHE_DEFAULT_TTL_SEC": "30",
                "FETCH_CACHE_MAX_ENTRIES": "64",
                "FETCH_CACHE_MAX_VALUE_BYTES": "1024",
            },
            clear=False,
        )
        self._env.start()
        clear_settings_cache()

    def tearDown(self) -> None:
        self._env.stop()
        clear_settings_cache()

    def test_hit_miss_header_and_owner_isolation(self) -> None:
        cache = FetchCache()
        owner_a, owner_b = uuid4(), uuid4()
        calls = {"n": 0}

        def make_loader(label: str):
            def _load():
                calls["n"] += 1
                return {"label": label, "at": datetime.now(timezone.utc), "id": uuid4()}
            return _load

        r1 = _FakeResponse()
        first = cache.fetch(namespace="documents", scope=owner_a, key="list|20|0", loader=make_loader("A"), response=r1)
        r2 = _FakeResponse()
        second = cache.fetch(namespace="documents", scope=owner_a, key="list|20|0", loader=make_loader("A"), response=r2)
        r3 = _FakeResponse()
        other = cache.fetch(namespace="documents", scope=owner_b, key="list|20|0", loader=make_loader("B"), response=r3)

        self.assertEqual(r1.headers["X-Cache"], "MISS")
        self.assertEqual(r2.headers["X-Cache"], "HIT")
        self.assertEqual(r3.headers["X-Cache"], "MISS")
        self.assertEqual(calls["n"], 2)
        self.assertEqual(first["label"], "A")
        self.assertEqual(second["label"], "A")
        self.assertEqual(other["label"], "B")

    def test_namespace_invalidation_is_o1_and_scoped(self) -> None:
        cache = FetchCache()
        owner_a, owner_b = uuid4(), uuid4()
        counter = {"a": 0, "b": 0}

        def load_a():
            counter["a"] += 1
            return {"v": counter["a"]}

        def load_b():
            counter["b"] += 1
            return {"v": counter["b"]}

        cache.fetch(namespace="documents", scope=owner_a, key="list|20|0", loader=load_a)
        cache.fetch(namespace="documents", scope=owner_a, key="list|100|0", loader=load_a)
        cache.fetch(namespace="documents", scope=owner_b, key="list|20|0", loader=load_b)

        cache.invalidate_namespace("documents", owner_a)

        res_a1 = cache.fetch(namespace="documents", scope=owner_a, key="list|20|0", loader=load_a)
        res_a2 = cache.fetch(namespace="documents", scope=owner_a, key="list|100|0", loader=load_a)
        res_b = cache.fetch(namespace="documents", scope=owner_b, key="list|20|0", loader=load_b)

        self.assertEqual(res_a1["v"], 3)
        self.assertEqual(res_a2["v"], 4)
        self.assertEqual(res_b["v"], 1)  # unaffected!

    def test_single_flight_coalesces_concurrent_misses(self) -> None:
        cache = FetchCache()
        owner = uuid4()
        calls = 0
        calls_lock = threading.Lock()

        def slow_loader():
            nonlocal calls
            time.sleep(0.05)
            with calls_lock:
                calls += 1
            return {"ok": True, "calls": calls}

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(
                pool.map(
                    lambda _: cache.fetch(namespace="chats", scope=owner, key="list|50", loader=slow_loader),
                    range(6),
                )
            )

        self.assertEqual(calls, 1)
        self.assertTrue(all(r["ok"] for r in results))

    def test_oversized_payload_bypasses_cache(self) -> None:
        cache = FetchCache()
        resp = _FakeResponse()
        data = cache.fetch(
            namespace="documents",
            scope=uuid4(),
            key="big",
            loader=lambda: {"blob": "x" * 2048},
            response=resp,
        )
        self.assertEqual(len(data["blob"]), 2048)
        self.assertEqual(resp.headers["X-Cache"], "BYPASS")
        self.assertEqual(cache.stats().mem_entries, 0)

    def test_redis_l2_and_circuit_breaker(self) -> None:
        with patch.dict(os.environ, {"FETCH_CACHE_BACKEND": "redis"}, clear=False):
            clear_settings_cache()
            cache = FetchCache(circuit_breaker_sec=60.0)
            fake_redis = _FakeRedis()
            cache._redis = fake_redis

            owner = uuid4()
            v1 = cache.fetch(namespace="widgets", scope=owner, key=build_cache_key("list", False), loader=lambda: [{"id": "w1"}])
            v2 = cache.fetch(namespace="widgets", scope=owner, key=build_cache_key("list", False), loader=lambda: [{"id": "w2"}])
            self.assertEqual(v1, [{"id": "w1"}])
            self.assertEqual(v2, [{"id": "w1"}])
            self.assertEqual(fake_redis.setexs, 1)

            cache.invalidate_namespace("widgets", owner)
            v3 = cache.fetch(namespace="widgets", scope=owner, key=build_cache_key("list", False), loader=lambda: [{"id": "w3"}])
            self.assertEqual(v3, [{"id": "w3"}])

            # Trip circuit breaker on Redis failure and confirm fallback still works without repeated errors.
            broken = MagicMock()
            broken.get.side_effect = ConnectionError("redis down")
            cache._redis = broken
            res1 = cache.fetch(namespace="widgets", scope=owner, key="k2", loader=lambda: {"ok": 1})
            res2 = cache.fetch(namespace="widgets", scope=owner, key="k2", loader=lambda: {"ok": 2})
            self.assertEqual(res1, {"ok": 1})
            self.assertEqual(res2, {"ok": 1})
            self.assertTrue(cache.stats().circuit_open)
            self.assertEqual(broken.get.call_count, 1)


class SessionRevocationBatchTests(unittest.TestCase):
    def test_are_any_revoked_uses_single_mget(self) -> None:
        store = SessionRevocationStore()
        fake = MagicMock()
        fake.mget.return_value = [None, "1"]
        store._redis = fake

        self.assertTrue(store.are_any_revoked(["tok-abc", "sid:123"]))
        fake.mget.assert_called_once()
        self.assertEqual(fake.exists.call_count, 0)

    def test_redis_error_opens_circuit_breaker(self) -> None:
        store = SessionRevocationStore()
        fake = MagicMock()
        fake.mget.side_effect = ConnectionError("redis down")
        store._redis = fake

        self.assertFalse(store.are_any_revoked(["tok-1", "sid:1"]))
        self.assertFalse(store.are_any_revoked(["tok-2", "sid:2"]))
        self.assertEqual(fake.mget.call_count, 1)


if __name__ == "__main__":
    unittest.main()
