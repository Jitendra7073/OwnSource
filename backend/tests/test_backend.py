"""HTTP contract tests for Supabase Auth JWTs, rate limiting, schemas, and bounded upload staging."""

from io import BytesIO
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from api.app import app
from api.dependencies import current_user
from api.schemas import IngestionOptions
from core.auth import AuthenticatedUser
from core.config import clear_settings_cache, get_settings
from core.rate_limiter import InMemoryTokenBucket, RateLimitRule, TokenBucketRateLimitMiddleware, select_rule
from services.storage import UploadTooLarge, stage_upload


@pytest.fixture
def fake_user():
    return AuthenticatedUser(
        user_id=uuid4(),
        email="alice@example.com",
        display_name="Alice",
        avatar_url="",
        provider="email",
        session_id="sess-1",
        role="authenticated",
        expires_at=9999999999,
    )


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon-test")
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("RATE_LIMIT_BACKEND", "memory")
    clear_settings_cache()
    with TestClient(app) as tc:
        yield tc
    app.dependency_overrides.clear()
    clear_settings_cache()


def test_bearer_auth_required(client):
    assert client.get("/health/live").status_code == 200
    assert client.get("/v1/auth/config").status_code == 200
    assert client.get("/v1/documents").status_code == 401
    assert client.get("/v1/chats").status_code == 401


def test_unknown_job_scoped_to_owner(client, fake_user, monkeypatch):
    app.dependency_overrides[current_user] = lambda: fake_user
    seen = []

    def fake_job_status(owner_id, job_id):
        seen.append((owner_id, job_id))
        return None

    monkeypatch.setattr("db.repository.job_status", fake_job_status)
    jid = uuid4()
    response = client.get(f"/v1/jobs/{jid}")
    assert response.status_code == 404
    assert seen == [(fake_user.user_id, jid)]


def test_youtube_returns_durable_job_contract(client, fake_user, monkeypatch):
    app.dependency_overrides[current_user] = lambda: fake_user
    document_id, job_id = uuid4(), uuid4()
    calls = []

    def register(owner_id, *args):
        calls.append((owner_id, *args))
        return {"document_id": document_id, "job_id": job_id, "status_url": f"/v1/jobs/{job_id}"}

    monkeypatch.setattr("db.repository.register_document", register)
    monkeypatch.setattr("api.routes.documents._fetch_youtube_title", lambda vid: f"Title {vid}")
    response = client.post("/v1/documents/youtube", json={"video_id": "Gfr50f6ZBvo"})
    assert response.status_code == 202
    assert response.json()["job_id"] == str(job_id)
    assert calls[0][0] == fake_user.user_id
    assert calls[0][1] == "Title Gfr50f6ZBvo"


def test_chat_management_routes_exposed():
    paths = app.openapi()["paths"]
    assert "patch" in paths["/v1/chats/{thread_id}"]
    assert "delete" in paths["/v1/chats/{thread_id}"]
    assert "post" in paths["/v1/chats/{thread_id}/duplicate"]


def test_bad_request_rejected(client, fake_user):
    app.dependency_overrides[current_user] = lambda: fake_user
    response = client.post("/v1/retrieve", json={
        "question": "   ", "document_ids": [str(uuid4())], "k": 100,
    })
    assert response.status_code == 422


def test_overlap_validation():
    with pytest.raises(ValueError):
        IngestionOptions(chunk_size=200, chunk_overlap=200)


def test_upload_limit_cleans_partial_file(tmp_path, monkeypatch):
    monkeypatch.setenv("RAG_STORAGE_DIR", str(tmp_path))
    monkeypatch.setenv("MAX_UPLOAD_BYTES", "5")
    clear_settings_cache()
    with pytest.raises(UploadTooLarge):
        stage_upload(BytesIO(b"123456"), "notes.txt", uuid4())
    assert list(tmp_path.iterdir()) == []
    clear_settings_cache()


def test_upload_uses_server_generated_path(tmp_path, monkeypatch):
    monkeypatch.setenv("RAG_STORAGE_DIR", str(tmp_path))
    clear_settings_cache()
    document_id = uuid4()
    path = stage_upload(BytesIO(b"hello"), "../../other.txt", document_id)
    assert path.parent == tmp_path
    assert path.name == f"{document_id}.txt"
    assert path.read_bytes() == b"hello"
    clear_settings_cache()


def test_auth_rate_limit_tier(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_AUTH_CAPACITY", "5")
    clear_settings_cache()
    s = get_settings()
    assert select_rule("POST", "/v1/auth/login", s).name == "auth"
    assert select_rule("POST", "/v1/auth/signup", s).name == "auth"
    assert select_rule("GET", "/v1/auth/config", s).name == "default"
    clear_settings_cache()


def test_token_bucket_burst_refill_and_isolation():
    now = [0.0]
    bucket = InMemoryTokenBucket(max_buckets=2, bucket_ttl_sec=60, clock=lambda: now[0])
    rule = RateLimitRule(name="test", capacity=2, refill_per_sec=1.0)

    r1 = bucket.consume("ip:1", rule)
    r2 = bucket.consume("ip:1", rule)
    r3 = bucket.consume("ip:1", rule)
    assert r1.allowed and r1.remaining == 1
    assert r2.allowed and r2.remaining == 0
    assert not r3.allowed and r3.retry_after >= 1

    assert bucket.consume("ip:2", rule).allowed

    now[0] += 1.0
    assert bucket.consume("ip:1", rule).allowed
    assert not bucket.consume("ip:1", rule).allowed

    bucket.consume("ip:3", rule)
    assert bucket.size == 2


def test_rate_limit_middleware_blocks_every_route(monkeypatch):
    from fastapi import FastAPI

    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("RATE_LIMIT_HEALTH_CAPACITY", "2")
    monkeypatch.setenv("RATE_LIMIT_HEALTH_REFILL_PER_SEC", "0.01")
    clear_settings_cache()

    mini = FastAPI()
    mini.add_middleware(TokenBucketRateLimitMiddleware, limiter=InMemoryTokenBucket())

    @mini.get("/health/live")
    def live():
        return {"status": "alive"}

    with TestClient(mini) as tc:
        first = tc.get("/health/live")
        second = tc.get("/health/live")
        third = tc.get("/health/live")
    assert first.status_code == 200
    assert first.headers["X-RateLimit-Limit"] == "2"
    assert first.headers["X-RateLimit-Remaining"] == "1"
    assert second.status_code == 200
    assert second.headers["X-RateLimit-Remaining"] == "0"
    assert third.status_code == 429
    assert int(third.headers["Retry-After"]) >= 1
    clear_settings_cache()
