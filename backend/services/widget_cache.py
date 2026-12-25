"""Thread-safe LRU TTL cache for published widget runtime snapshots (with negative caching).

Invalidated synchronously on publish, rollback, enable/disable, revoke, update,
origin modification, or deletion so changes take effect immediately.
"""

from __future__ import annotations

from collections import OrderedDict
from copy import deepcopy
from threading import Lock
import time
from typing import Any

_MISS = object()
_NEGATIVE = object()


class WidgetConfigCache:
    def __init__(self, *, max_entries: int = 512) -> None:
        self._max_entries = max(16, max_entries)
        self._lock = Lock()
        self._entries: OrderedDict[str, tuple[float, Any]] = OrderedDict()

    def lookup(self, public_id: str) -> Any:
        """Return cached dict, `None` for negative-cached missing ID, or `_MISS`."""
        now = time.monotonic()
        with self._lock:
            item = self._entries.get(public_id)
            if item is None:
                return _MISS
            expires_at, payload = item
            if expires_at <= now:
                self._entries.pop(public_id, None)
                return _MISS
            self._entries.move_to_end(public_id)
            if payload is _NEGATIVE:
                return None
            return deepcopy(payload)

    def get(self, public_id: str) -> dict[str, Any] | None:
        res = self.lookup(public_id)
        return None if (res is _MISS or res is None) else res

    def set(self, public_id: str, payload: dict[str, Any], ttl_sec: int = 30) -> None:
        if ttl_sec <= 0:
            return
        now = time.monotonic()
        with self._lock:
            if public_id not in self._entries and len(self._entries) >= self._max_entries:
                self._entries.popitem(last=False)
            self._entries[public_id] = (now + ttl_sec, deepcopy(payload))
            self._entries.move_to_end(public_id)

    def set_missing(self, public_id: str, ttl_sec: int = 10) -> None:
        if ttl_sec <= 0:
            return
        now = time.monotonic()
        with self._lock:
            if public_id not in self._entries and len(self._entries) >= self._max_entries:
                self._entries.popitem(last=False)
            self._entries[public_id] = (now + ttl_sec, _NEGATIVE)
            self._entries.move_to_end(public_id)

    def invalidate(self, public_id: str | None) -> None:
        if not public_id:
            return
        with self._lock:
            self._entries.pop(public_id, None)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


widget_cache = WidgetConfigCache()
