import os
from contextlib import ExitStack
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from fastapi import HTTPException

from api.routes import auth
from core.rate_limiter import InMemoryTokenBucket, RateLimitRule, RedisTokenBucket
from core.session_store import SessionRevocationStore, generate_csrf_token, verify_csrf_token


def test_csrf_requires_matching_nonempty_tokens():
    token = generate_csrf_token()
    assert verify_csrf_token(token, token)
    assert not verify_csrf_token(token, generate_csrf_token())
    assert not verify_csrf_token("", "")
    assert not verify_csrf_token(token, None)


def test_oauth_binds_fresh_state_to_callback(monkeypatch):
    settings = SimpleNamespace(
        supabase_url="https://example.supabase.co", supabase_anon_key="test",
        frontend_base_url="https://studio.example", oauth_enabled_providers=["google"],
    )
    monkeypatch.setattr(auth, "get_settings", lambda: settings)
    result = auth.oauth_authorize_url("google", None)
    callback = parse_qs(urlsplit(result["authorize_url"]).query)["redirect_to"][0]
    assert callback == f"https://studio.example/auth/callback?state={result['state']}"
    assert result["state"] != auth.oauth_authorize_url("google", None)["state"]
    with pytest.raises(HTTPException) as error:
        auth.oauth_authorize_url("google", callback)
    assert error.value.status_code == 400


@pytest.mark.skipif(os.getenv("RUN_REDIS_TESTS") != "1", reason="requires disposable Redis")
def test_independent_clients_share_rate_limits():
    url = os.environ["REDIS_URL"]
    key = uuid4().hex
    rule = RateLimitRule("login", capacity=1, refill_per_sec=0.1)
    with ExitStack() as stack:
        first = RedisTokenBucket(url, fallback=InMemoryTokenBucket())
        stack.callback(first.close)
        second = RedisTokenBucket(url, fallback=InMemoryTokenBucket())
        stack.callback(second.close)
        assert first.consume(key, rule).allowed
        result = second.consume(key, rule)
        assert not result.allowed and not result.backend_unavailable


def test_revocation_unavailable_fails_closed(monkeypatch):
    def unavailable():
        raise ConnectionError

    monkeypatch.setattr("core.session_store.pool", unavailable)
    store = SessionRevocationStore()
    for operation in (store.revoke, store.is_revoked):
        with pytest.raises(HTTPException) as error:
            operation("session")
        assert error.value.status_code == 503
        assert error.value.headers["Retry-After"] == "5"
