"""Comprehensive unit and HTTP contract tests for the embeddable widget system."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from api.app import app
from api.dependencies import current_user
from core.auth import AuthenticatedUser
from core.config import clear_settings_cache
from core.rate_limiter import select_rule
from core.widget_config import default_widget_config_dict, to_public_widget_config, validate_widget_config
from core.widget_security import (
    build_frame_ancestors_csp,
    generate_public_widget_id,
    generate_session_token,
    hash_client_ip,
    is_origin_allowed,
    is_valid_public_widget_id,
    normalize_exact_origin,
    normalize_origin_rule,
    origin_matches_rule,
)
from services.rag_service import sanitize_public_sources
from services.widget_cache import WidgetConfigCache


@pytest.fixture
def fake_owner():
    return AuthenticatedUser(
        user_id=uuid4(),
        email="owner@example.com",
        display_name="Owner",
        avatar_url="",
        provider="email",
        session_id="sess-owner",
        role="authenticated",
        expires_at=9999999999,
    )


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_ANON_KEY", "anon-test")
    monkeypatch.setenv("FRONTEND_BASE_URL", "http://localhost:3000")
    monkeypatch.setenv("PUBLIC_API_BASE_URL", "http://127.0.0.1:8000")
    monkeypatch.setenv("PUBLIC_WIDGET_BASE_URL", "http://127.0.0.1:8000")
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("RATE_LIMIT_BACKEND", "memory")
    clear_settings_cache()
    with TestClient(app) as tc:
        yield tc
    app.dependency_overrides.clear()
    clear_settings_cache()


# ---------------------------------------------------------------------------
# Config Validation Tests
# ---------------------------------------------------------------------------

def test_default_widget_config_is_valid():
    raw = default_widget_config_dict()
    pub = to_public_widget_config(raw)
    assert pub["appearance"]["display_name"] == "Assistant"
    assert pub["appearance"]["font_stack"]
    assert pub["layout"]["position"] == "bottom-right"
    assert pub["behavior"]["persistence"] == "memory"


def test_widget_config_rejects_unsafe_colors_and_urls():
    with pytest.raises(ValueError):
        validate_widget_config({"appearance": {"primary_color": "red; background:url(x)"}})
    with pytest.raises(ValueError):
        validate_widget_config({"appearance": {"avatar_url": "javascript:alert(1)"}})
    with pytest.raises(ValueError):
        validate_widget_config({"appearance": {"avatar_url": "http://insecure.example.com/a.png"}})
    with pytest.raises(ValueError):
        validate_widget_config({"appearance": {"font_family": "Comic Sans; evil"}})
    with pytest.raises(ValueError):
        validate_widget_config({"layout": {"window_width": 9999}})


def test_widget_config_deduplicates_and_caps_starters():
    cfg = validate_widget_config({
        "appearance": {
            "suggested_starters": ["  Hello  ", "Hello", "B", "C", "D", "E", "F", "G"],
        }
    })
    assert len(cfg.appearance.suggested_starters) == 6
    assert cfg.appearance.suggested_starters[0] == "Hello"


# ---------------------------------------------------------------------------
# Security & Origin Tests
# ---------------------------------------------------------------------------

def test_public_id_and_session_token_generation():
    pid = generate_public_widget_id()
    assert is_valid_public_widget_id(pid)
    assert not is_valid_public_widget_id("../evil")
    assert not is_valid_public_widget_id("wgt_short")

    raw, digest = generate_session_token()
    assert raw.startswith("wgs_")
    assert digest != raw
    assert len(digest) == 64

    ip_h1 = hash_client_ip("1.2.3.4", "secret-a")
    ip_h2 = hash_client_ip("1.2.3.4", "secret-b")
    assert ip_h1 != ip_h2 and "1.2.3.4" not in ip_h1


def test_origin_normalization_and_matching():
    assert normalize_exact_origin("HTTPS://Example.COM:443") == "https://example.com"
    assert normalize_exact_origin("http://localhost:5173/") == "http://localhost:5173"

    for bad in ("", "null", "https://example.com/path", "https://example.com?a=1", "ftp://example.com", "https://a.com; evil"):
        with pytest.raises(ValueError):
            normalize_exact_origin(bad)

    pattern, mtype, is_dev = normalize_origin_rule("https://*.Example.com")
    assert (pattern, mtype, is_dev) == ("https://*.example.com", "wildcard_subdomain", False)
    assert origin_matches_rule("https://docs.example.com", pattern, mtype)
    assert origin_matches_rule("https://sub.docs.example.com", pattern, mtype)
    # Wildcard subdomain must NOT match bare apex or suffix-spoofed domain!
    assert not origin_matches_rule("https://example.com", pattern, mtype)
    assert not origin_matches_rule("https://evil-example.com", pattern, mtype)
    assert not origin_matches_rule("http://docs.example.com", pattern, mtype)

    # Reject public suffixes and http wildcards
    for bad_rule in ("https://*.com", "https://*.github.io", "http://*.example.com", "https://a.*.example.com"):
        with pytest.raises(ValueError):
            normalize_origin_rule(bad_rule)


def test_origin_allow_policy_and_csp():
    rules = [
        {"origin_pattern": "https://app.example.com", "match_type": "exact", "is_dev": False, "is_enabled": True},
        {"origin_pattern": "https://*.docs.example.com", "match_type": "wildcard_subdomain", "is_dev": False, "is_enabled": True},
    ]
    assert is_origin_allowed("https://app.example.com", rules)
    assert is_origin_allowed("https://v2.docs.example.com", rules)
    assert not is_origin_allowed("https://evil.com", rules)
    assert not is_origin_allowed("http://localhost:3000", rules, allow_localhost_dev=False)
    assert is_origin_allowed("http://localhost:3000", rules, allow_localhost_dev=True)
    assert not is_origin_allowed("null", rules, allow_localhost_dev=True)

    csp_prod = build_frame_ancestors_csp(rules, allow_localhost_dev=False)
    assert "https://app.example.com" in csp_prod
    assert "https://*.docs.example.com" in csp_prod
    assert "localhost" not in csp_prod

    csp_dev = build_frame_ancestors_csp(rules, allow_localhost_dev=True)
    assert "http://localhost:*" in csp_dev
    assert "http://127.0.0.1:*" in csp_dev

    assert build_frame_ancestors_csp([], allow_localhost_dev=False) == "'none'"


def test_cache_invalidation_and_source_sanitization():
    c = WidgetConfigCache(max_entries=10)
    c.set("wgt_abc1234567890", {"v": 1}, ttl_sec=60)
    assert c.get("wgt_abc1234567890")["v"] == 1
    c.invalidate("wgt_abc1234567890")
    assert c.get("wgt_abc1234567890") is None

    safe = sanitize_public_sources([
        {"document_id": uuid4(), "owner_id": uuid4(), "ordinal": 3, "content": "Hello", "metadata": {"source": "/secret/path/guide.pdf", "page": 4}}
    ])
    assert safe == [{"source": "guide.pdf", "ordinal": 3, "snippet": "Hello", "page": "4"}]
    assert "owner_id" not in safe[0] and "document_id" not in safe[0]


# ---------------------------------------------------------------------------
# HTTP Contract Tests (Management + Public + Security Headers + CORS)
# ---------------------------------------------------------------------------

def test_management_routes_require_bearer_auth(client):
    assert client.get("/v1/widgets").status_code == 401
    assert client.post("/v1/widgets", json={"name": "Test"}).status_code == 401


def test_public_assets_served_with_security_headers(client):
    for path, ctype in (
        ("/widget/v1/loader.js", "application/javascript"),
        ("/widget/v1/widget.js", "application/javascript"),
        ("/widget/v1/widget.css", "text/css"),
    ):
        resp = client.get(path)
        assert resp.status_code == 200
        assert ctype in resp.headers["content-type"]
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert "etag" in resp.headers
        assert client.get(path, headers={"If-None-Match": resp.headers["etag"]}).status_code == 304


def test_preview_iframe_csp_locked_to_dashboard(client):
    resp = client.get("/widget/v1/preview")
    assert resp.status_code == 200
    csp = resp.headers["content-security-policy"]
    assert "frame-ancestors http://localhost:3000" in csp
    assert "frame-ancestors *" not in csp


def test_widget_lifecycle_and_public_bootstrap(client, fake_owner, monkeypatch):
    monkeypatch.setenv("PUBLIC_WIDGETS_ENABLED", "true")
    clear_settings_cache()
    app.dependency_overrides[current_user] = lambda: fake_owner
    wid = uuid4()
    pid = generate_public_widget_id()
    now = datetime.now(timezone.utc)

    record = {
        "id": wid,
        "owner_id": fake_owner.user_id,
        "public_id": pid,
        "name": "Support Bot",
        "description": "",
        "system_instructions": "Be concise",
        "status": "published",
        "is_enabled": True,
        "revoked_at": None,
        "draft_config": default_widget_config_dict(),
        "published_config": default_widget_config_dict(),
        "published_version": 1,
        "published_at": now,
        "retrieval_k": 4,
        "allow_localhost_dev": False,
        "rate_limit_rpm": 30,
        "document_ids": [],
        "origins": [
            {
                "id": uuid4(),
                "origin_pattern": "https://customer.example.com",
                "match_type": "exact",
                "is_dev": False,
                "is_enabled": True,
                "label": "Prod",
                "created_at": now,
            }
        ],
        "created_at": now,
        "updated_at": now,
    }

    monkeypatch.setattr("db.widget_repository.get_public_widget_record", lambda pub: record if pub == pid else None)
    monkeypatch.setattr("db.widget_repository.get_widget", lambda owner, w: record if owner == fake_owner.user_id and w == wid else None)

    # Management integration snippet
    integ = client.get(f"/v1/widgets/{wid}/integration")
    assert integ.status_code == 200
    assert pid in integ.json()["script_snippet"]

    # Public bootstrap strips internal fields!
    boot = client.get(f"/v1/widget/public/{pid}/bootstrap")
    assert boot.status_code == 200
    data = boot.json()
    assert data["public_id"] == pid
    assert "owner_id" not in data and "system_instructions" not in data and "document_ids" not in data

    # Live iframe sets strict frame-ancestors
    frame = client.get(f"/widget/v1/frame/{pid}")
    assert frame.status_code == 200
    assert "frame-ancestors https://customer.example.com" in frame.headers["content-security-policy"]

    # Reject unauthorized origin on session creation
    bad_sess = client.post(f"/v1/widget/public/{pid}/sessions", json={"parent_origin": "https://attacker.example.com"})
    assert bad_sess.status_code == 403

    # Reject localhost when allow_localhost_dev is False
    local_sess = client.post(f"/v1/widget/public/{pid}/sessions", json={"parent_origin": "http://localhost:5500"})
    assert local_sess.status_code == 403

    # Allow exact authorized origin
    monkeypatch.setattr(
        "db.widget_repository.create_visitor_session",
        lambda **kwargs: (
            {
                "id": uuid4(),
                "widget_id": wid,
                "thread_id": uuid4(),
                "parent_origin": kwargs["parent_origin"],
                "config_version": 1,
                "expires_at": now + timedelta(hours=24),
            },
            "wgs_" + "x" * 43,
        ),
    )
    ok_sess = client.post(f"/v1/widget/public/{pid}/sessions", json={"parent_origin": "https://customer.example.com"})
    assert ok_sess.status_code == 201
    assert ok_sess.json()["session_token"].startswith("wgs_")

    # Disabled widget rejects session & bootstrap
    record["is_enabled"] = False
    from services.widget_cache import widget_cache
    widget_cache.invalidate(pid)
    assert client.get(f"/v1/widget/public/{pid}/bootstrap").status_code == 403
    assert client.post(f"/v1/widget/public/{pid}/sessions", json={"parent_origin": "https://customer.example.com"}).status_code == 403


def test_widget_message_uses_shared_rag_and_rate_limit_rules(client, monkeypatch):
    from core.config import get_settings

    monkeypatch.setenv("PUBLIC_WIDGETS_ENABLED", "true")
    clear_settings_cache()
    s = get_settings()
    assert select_rule("POST", "/v1/widget/sessions/current/messages", s).name == "widget_message"
    assert select_rule("POST", "/v1/widget/public/wgt_123/sessions", s).name == "widget_session"
    assert select_rule("GET", "/widget/v1/loader.js", s).name == "widget_static"

    tid = uuid4()
    wid = uuid4()
    oid = uuid4()
    session_bundle = {
        "session_id": uuid4(),
        "widget_id": wid,
        "owner_id": oid,
        "thread_id": tid,
        "parent_origin": "https://customer.example.com",
        "published_version": 1,
        "published_config": default_widget_config_dict(),
        "expires_at": datetime.now(timezone.utc) + timedelta(hours=1),
        "rate_limit_rpm": 30,
        "retrieval_k": 4,
        "system_instructions": "",
    }
    monkeypatch.setattr("db.widget_repository.resolve_valid_session", lambda tok: (session_bundle, "") if tok == "wgs_valid" else (None, "invalid_session"))
    monkeypatch.setattr("db.widget_repository.get_active_widget_document_ids", lambda w, o: [])
    monkeypatch.setattr("db.widget_repository.get_recent_session_messages", lambda t, limit=10: [])
    monkeypatch.setattr(
        "db.widget_repository.append_session_message",
        lambda t, role, content, error="", sources=None: {"id": uuid4(), "role": role, "content": content, "sources": sources or []},
    )
    monkeypatch.setattr(
        "api.routes.widget_public.run_rag_answer",
        lambda *args, **kwargs: {
            "answer": "Grounded answer from KB",
            "sources": [{"ordinal": 0, "content": "doc text", "metadata": {"source": "faq.pdf", "page": 1}}],
            "intent": "needs_rag",
        },
    )

    resp = client.post(
        "/v1/widget/sessions/current/messages",
        headers={"X-Widget-Session": "wgs_valid"},
        json={"message": "How do I reset my password?", "stream": False},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["answer"] == "Grounded answer from KB"
    assert body["sources"][0]["source"] == "faq.pdf"

    # Invalid session returns 401
    bad = client.post(
        "/v1/widget/sessions/current/messages",
        headers={"X-Widget-Session": "wgs_bad"},
        json={"message": "Hi"},
    )
    assert bad.status_code == 401


def test_cors_preflight_exempt_from_rate_limit(client):
    resp = client.options(
        "/v1/widgets",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "Authorization",
        },
    )
    assert resp.status_code == 200
    assert resp.headers.get("access-control-allow-origin") == "http://localhost:3000"
    assert "x-ratelimit-limit" not in {k.lower() for k in resp.headers.keys()}
