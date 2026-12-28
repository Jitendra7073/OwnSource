"""Reliability primitives: bounded exponential backoff and request hashing (F07/F09/T11)."""

from __future__ import annotations

import hashlib
import random


def compute_backoff_seconds(
    attempt: int,
    *,
    base_sec: float = 30.0,
    cap_sec: float = 3600.0,
    jitter: bool = True,
    rng: random.Random | None = None,
) -> int:
    """Bounded exponential backoff with full jitter to avoid retry storms (R15)."""
    exp = max(0, int(attempt) - 1)
    raw = min(cap_sec, base_sec * (2 ** min(exp, 16)))
    if jitter:
        chooser = rng or random
        return max(1, int(round(raw * (0.5 + 0.5 * chooser.random()))))
    return max(1, int(round(raw)))


def request_payload_hash(payload: str) -> str:
    return hashlib.sha256((payload or "").encode("utf-8")).hexdigest()
