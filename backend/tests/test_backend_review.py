"""Offline regressions for backend review fixes."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4
from zipfile import ZipFile

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routes import widget_public
from core import rate_limiter
from core.ingestion_guard import IngestionPolicyError, check_zip_expansion_bomb
from core.output_guard import scan_sensitive_secrets
from core.security import sign_preview_token, verify_preview_token
from core.widget_security import build_frame_ancestors_csp, is_origin_allowed, normalize_origin_rule
from services import models, rag_service, storage


def test_preview_cannot_cross_resources():
    doc, owner, asset = uuid4(), uuid4(), uuid4()
    sig, exp = sign_preview_token(doc, owner, "secret", asset_id=asset)
    for target in (asset, None, uuid4()):
        assert verify_preview_token(doc, owner, exp, sig, "secret", asset_id=target) == (target == asset)
    assert not verify_preview_token(doc, owner, exp, "é", "secret")


def test_archive_guard(tmp_path):
    path = tmp_path / "book.epub"
    for name in ("../escape", "C:/path", "unrelated"):
        with ZipFile(path, "w") as z:
            z.writestr(name, "x")
        with pytest.raises(IngestionPolicyError):
            check_zip_expansion_bomb(path)
    with ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", "<container/>")
    check_zip_expansion_bomb(path)
    with pytest.raises(IngestionPolicyError):
        check_zip_expansion_bomb(path, max_expanded_bytes=5)


def test_explicit_local_rule_restricts_port():
    rules = [{"origin_pattern": "http://localhost:3000", "is_dev": True}]
    assert is_origin_allowed("http://localhost:3000", rules, allow_localhost_dev=True)
    assert not is_origin_allowed("http://localhost:3001", rules, allow_localhost_dev=True)
    assert "localhost:*" not in build_frame_ancestors_csp(rules, allow_localhost_dev=True)
    with pytest.raises(ValueError):
        normalize_origin_rule("http://example.com")


def test_opaque_widget_assets(monkeypatch):
    cache = Mock()
    monkeypatch.setattr(widget_public, "_asset_tokens", lambda: cache)
    monkeypatch.setattr(widget_public, "get_settings", lambda: SimpleNamespace(public_api_base_url="https://api.example"))
    bundle = dict(public_id="widget", active_release_id="release", security_epoch=1)
    assets = widget_public._public_assets(bundle, [dict(title="Chart", asset_id="private-id", url="studio-url")])
    assert set(assets[0]) == {"title", "page", "url"}
    assert assets[0]["url"].startswith("https://api.example/v1/widget/assets/wta_")
    assert len(assets[0]["url"].split("/")[-1]) == 47
    cache.setex.assert_called_once()


def test_non_streaming_generation_and_visual_provenance():
    model = Mock()
    model.invoke.return_value.content = "answer"
    assert rag_service._call_llm_once(model, "question", stream=False) == "answer"
    prov = rag_service._answer_provenance([], [{"document_id": "doc"}], {"doc": (3, 4)})
    assert (prov[0]["content_version"], prov[0]["policy_version"]) == (3, 4)


def test_model_policy_checked_before_cache(monkeypatch):
    settings = SimpleNamespace(generation_kill_switch=False, allowed_llm_models=["approved"])
    monkeypatch.setattr("core.config.get_settings", lambda: settings)
    monkeypatch.setattr(models, "_cached_llm", Mock())
    models.llm_by_name("approved")
    with pytest.raises(ValueError):
        models.llm_by_name("other")
    settings.generation_kill_switch = True
    with pytest.raises(RuntimeError):
        models.llm_by_name("approved")


@pytest.mark.parametrize("prefix", ["hf_", "sb_secret_", "SG." + "a"*22 + "."])
def test_secret_detection(prefix):
    assert scan_sensitive_secrets(prefix + "b"*32)


def test_storage_hosts():
    for url in ("https://api.cloudinary.com.example.org/", "http://api.cloudinary.com/", "https://127.0.0.1"):
        with pytest.raises(ValueError):
            storage.cloudinary_download(url)


def test_request_guard(monkeypatch):
    monkeypatch.setattr(rate_limiter, "get_settings", lambda: SimpleNamespace(rate_limit_enabled=False, max_raw_split_bytes=4_000_000))
    app = FastAPI()
    app.add_middleware(rate_limiter.TokenBucketRateLimitMiddleware)
    client = TestClient(app)
    response = client.post("/v1/answers", headers={"content-length": "3000000"})
    assert response.status_code == 413
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-request-id"]
    assert client.post("/v1/documents", headers={"content-length": "3000000"}).status_code == 404


def test_compose_isolation():
    services = yaml.safe_load((Path(__file__).parents[1] / "compose.yaml").read_text())["services"]
    for name in ("worker", "dispatcher", "enricher"):
        service = services[name]
        assert "env_file" not in service
        assert "models:/models:ro" in service["volumes"]
        env = service["environment"]
        assert not {"WIDGET_HMAC_SECRET", "SUPABASE_JWT_SECRET", "HF_TOKEN"} & env.keys()
        assert "redis-cache" in env["REDIS_CACHE_URL"] and "redis-broker" in env["REDIS_URL"]
    assert "GOOGLE_API_KEY" not in services["worker"]["environment"]
