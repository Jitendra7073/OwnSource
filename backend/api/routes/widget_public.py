"""Public embeddable widget assets, dynamic-CSP iframe shells, and visitor RAG runtime APIs.

Security invariants:
- Never exposes `owner_id`, `document_ids`, `system_instructions`, API keys, or DB secrets.
- Uses CSP `frame-ancestors` on iframe HTML responses for authoritative browser enforcement.
- Validates `parent_origin` strictly against normalized `widget_origins` (deny-by-default).
- Re-checks widget status, enabled flag, revocation, session expiry, AND origin allowlist
  (plus `allow_localhost_dev`) live on every session call.
- Applies multi-tier rate limits: IP, session, widget (`rate_limit_rpm`), and owner tenant.
- Never holds a DB connection or semaphore leak across SSE streaming.
"""

from __future__ import annotations

import hashlib
import secrets
from uuid import UUID
from functools import lru_cache
import html
import json
import logging
from pathlib import Path
from typing import Iterator

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field, model_validator

from api.dependencies import acquire_slot, try_acquire_widget_slot
from core.config import get_settings
from core.output_guard import validate_output_text
from core.policy import filter_authorized_history
from core.rate_limiter import RateLimitRule, get_shared_limiter
from core.reliability import request_payload_hash
from core.security import client_identifier
from core.widget_config import to_public_widget_config
from core.widget_security import (
    build_frame_ancestors_csp,
    build_widget_iframe_csp,
    hash_client_ip,
    is_origin_allowed,
    is_valid_public_widget_id,
    normalize_exact_origin,
)
from db import widget_repository
from services.rag_service import iter_rag_answer_chunks, run_rag_answer, sanitize_public_sources
from services.widget_cache import _MISS, widget_cache

logger = logging.getLogger(__name__)

STATIC_WIDGET_DIR = Path(__file__).resolve().parents[2] / "static" / "widget"

router = APIRouter(tags=["widget-public"])


# ---------------------------------------------------------------------------
# Request schemas
# ---------------------------------------------------------------------------

class VisitorSessionCreateRequest(BaseModel):
    parent_origin: str = Field(min_length=4, max_length=255)


class VisitorMessageRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    stream: bool = False

    @model_validator(mode="after")
    def strip_message(self):
        self.message = self.message.strip()
        if not self.message:
            raise ValueError("Message cannot be blank")
        return self


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

@lru_cache(maxsize=8)
def _load_static_file(filename: str) -> tuple[bytes, str]:
    path = STATIC_WIDGET_DIR / filename
    if not path.is_file():
        raise HTTPException(404, "Widget asset not found")
    content = path.read_bytes()
    etag = f'"{hashlib.sha256(content).hexdigest()[:16]}"'
    return content, etag


@lru_cache(maxsize=4)
def _load_font_file(filename: str) -> tuple[bytes, str]:
    if filename not in _ALLOWED_WIDGET_FONTS:
        raise HTTPException(404, "Font asset not found")
    path = STATIC_WIDGET_DIR / "fonts" / filename
    if not path.is_file():
        raise HTTPException(404, "Font asset not found")
    content = path.read_bytes()
    etag = f'"{hashlib.sha256(content).hexdigest()[:16]}"'
    return content, etag


def _get_cached_public_widget(public_id: str) -> dict | None:
    if not is_valid_public_widget_id(public_id):
        return None
    cached = widget_cache.lookup(public_id)
    if cached is not _MISS:
        return cached
    row = widget_repository.get_public_widget_record(public_id)
    if row is not None:
        settings = get_settings()
        widget_cache.set(public_id, row, ttl_sec=settings.widget_config_cache_ttl_sec)
    else:
        widget_cache.set_missing(public_id, ttl_sec=10)
    return row


@lru_cache(maxsize=1)
def _asset_tokens():
    from redis import Redis
    return Redis.from_url(get_settings().redis_cache_url, socket_connect_timeout=1, socket_timeout=1)


def _public_assets(bundle, assets):
    from redis.exceptions import RedisError

    result = []
    for asset in assets or []:
        token = "wta_" + secrets.token_urlsafe(32)
        claims = [bundle["public_id"], str(bundle["active_release_id"]), bundle["security_epoch"], asset["asset_id"]]
        try:
            _asset_tokens().setex("rag:wasset:" + token, 300, json.dumps(claims))
        except RedisError:
            break
        result.append({
            "title": asset["title"], "page": asset.get("page"),
            "url": f"{get_settings().public_api_base_url}/v1/widget/assets/{token}",
        })
    return result


@router.get("/v1/widget/assets/{token}")
def public_asset(token: str):
    from db import repository
    from services.asset_enrichment import _download_asset_bytes

    _require_public_widgets_enabled()
    missing = HTTPException(404, "Visual unavailable")
    if len(token) != 47 or not token.startswith("wta_"):
        raise missing
    raw = _asset_tokens().get("rag:wasset:" + token)
    if not raw:
        raise missing
    public_id, release, epoch, asset_id = json.loads(raw)
    widget = widget_repository.get_public_widget_record(public_id)
    if not _is_widget_live(widget) or str(widget["active_release_id"]) != release or widget["security_epoch"] != epoch:
        raise missing
    owner = widget["owner_id"]
    rows = repository.get_assets_by_ids(owner, [UUID(asset_id)], public_only=True)
    if not rows or rows[0]["document_id"] not in widget_repository.get_active_widget_document_ids(widget["id"], owner):
        raise missing
    mime = rows[0]["mime_type"]
    if mime not in {"image/png", "image/jpeg", "image/webp"}:
        raise missing
    data = _download_asset_bytes(owner, rows[0])
    if not data:
        raise missing
    return Response(data, media_type=mime, headers={
        "Content-Security-Policy": "sandbox", "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
    })


def _is_widget_live(record: dict | None) -> bool:
    return bool(
        record
        and record.get("status") == "published"
        and record.get("is_enabled")
        and record.get("revoked_at") is None
        and record.get("published_config") is not None
    )


def _enforce_widget_rate_limits(
    request: Request,
    *,
    widget_id: str,
    owner_id: str,
    session_id: str = "",
    widget_rpm: int = 30,
    expensive: bool = True,
) -> None:
    settings = get_settings()
    if not settings.rate_limit_enabled:
        return
    limiter = get_shared_limiter(settings)
    ip_key = client_identifier(
        request.client.host if request.client else None,
        request.headers,
        trust_proxy_headers=settings.trust_proxy_headers,
    )
    rpm = max(1, min(300, int(widget_rpm or 30)))
    checks: list[tuple[str, RateLimitRule]] = []
    if expensive:
        checks.append((
            f"wgt:msg:w:{widget_id}",
            RateLimitRule("widget_rpm", capacity=max(5, rpm), refill_per_sec=rpm / 60.0),
        ))
        checks.append((
            f"wgt:msg:o:{owner_id}",
            RateLimitRule("owner_rpm", capacity=max(20, rpm * 3), refill_per_sec=max(1.0, (rpm * 3) / 60.0)),
        ))
        if session_id:
            checks.append((
                f"wgt:msg:s:{session_id}",
                RateLimitRule("session_msg", capacity=8, refill_per_sec=12.0 / 60.0),
            ))
        checks.append((
            f"wgt:msg:ip:{ip_key}",
            RateLimitRule("ip_msg", capacity=12, refill_per_sec=20.0 / 60.0),
        ))
    else:
        checks.append((
            f"wgt:sess:w:{widget_id}",
            RateLimitRule("widget_sess", capacity=max(20, rpm * 2), refill_per_sec=max(0.5, rpm / 30.0)),
        ))

    for key, rule in checks:
        res = limiter.consume(key, rule)
        if getattr(res, "backend_unavailable", False):
            raise HTTPException(
                503,
                "Rate-limit service is temporarily unavailable; please try again shortly.",
                headers={"Retry-After": str(max(1, res.retry_after))},
            )
        if not res.allowed:
            raise HTTPException(
                429,
                "Too many messages; please wait a moment before trying again.",
                headers={"Retry-After": str(max(1, res.retry_after))},
            )


def _format_public_history(rows: list[dict]) -> list[dict]:
    items: list[dict] = []
    for r in rows or []:
        sources = r.get("sources") or []
        if not isinstance(sources, list):
            sources = []
        items.append({
            "id": str(r["id"]),
            "ordinal": int(r["ordinal"]),
            "role": r["role"],
            "content": r.get("content") or "",
            "error": r.get("error") or "",
            "sources": sources,
            "created_at": r["created_at"].isoformat() if hasattr(r.get("created_at"), "isoformat") else r.get("created_at"),
        })
    return items


def _require_public_widgets_enabled() -> None:
    if not get_settings().public_widgets_enabled:
        raise HTTPException(
            503,
            "Public widgets are disabled pending publication security approval.",
        )


def _require_valid_session(token: str | None) -> dict:
    _require_public_widgets_enabled()
    bundle, reason = widget_repository.resolve_valid_session(token or "")
    if bundle is not None:
        return bundle
    if reason in {"missing_token", "invalid_session", "session_expired", "session_revoked"}:
        raise HTTPException(401, f"Visitor session invalid ({reason}). Please refresh the chat.")
    if reason == "origin_revoked":
        raise HTTPException(403, "This website is no longer authorized to use this widget.")
    raise HTTPException(403, "This widget is currently unavailable.")


def _safe_json_attr(payload: dict) -> str:
    """Escape JSON safely for embedding inside an HTML data attribute."""
    return html.escape(json.dumps(payload, separators=(",", ":")), quote=True)


_ALLOWED_WIDGET_FONTS = {
    "SpaceGrotesk-VariableFont_wght.ttf": "font/ttf",
    "OFL.txt": "text/plain; charset=utf-8",
}


def _render_frame_html(*, mode: str, bootstrap_payload: dict, widget_base: str) -> str:
    appearance = (bootstrap_payload.get("config") or {}).get("appearance", {})
    title = html.escape(str(appearance.get("display_name", "Chat Assistant")))
    font_family = str(appearance.get("font_family") or "space_grotesk")
    data_attr = _safe_json_attr(bootstrap_payload)
    _, css_etag = _load_static_file("widget.css")
    _, js_etag = _load_static_file("widget.js")
    css_ver = css_etag.strip('"')
    js_ver = js_etag.strip('"')
    # Only preload Space Grotesk when the widget is configured to use it.
    # URL matches widget.css relative `url("fonts/SpaceGrotesk-VariableFont_wght.ttf")` to prevent duplicate downloads.
    preload_tag = (
        f'  <link rel="preload" href="{widget_base}/widget/v1/fonts/SpaceGrotesk-VariableFont_wght.ttf" '
        'as="font" type="font/ttf" crossorigin="anonymous" />\n'
        if font_family == "space_grotesk"
        else ""
    )
    # Zero inline scripts & zero external font CDNs — strict CSP `script-src 'self'; font-src 'self'`.
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover" />
  <meta name="color-scheme" content="light dark" />
  <title>{title}</title>
{preload_tag}  <link rel="stylesheet" href="{widget_base}/widget/v1/widget.css?v={css_ver}" />
</head>
<body data-rag-mode="{html.escape(mode, quote=True)}" data-rag-bootstrap="{data_attr}">
  <div id="rag-widget-root"></div>
  <script src="{widget_base}/widget/v1/widget.js?v={js_ver}" defer></script>
</body>
</html>
"""


def _render_unavailable_html(message: str) -> str:
    safe_msg = html.escape(message)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta name="color-scheme" content="light dark" />
  <title>Widget Unavailable</title>
  <style>
    :root {{ color-scheme: light dark; }}
    body {{ margin: 0; font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Arial, sans-serif; display: flex; align-items: center; justify-content: center; height: 100vh; background: transparent; color: #243E36; }}
    .msg {{ background: #FFFFFF; border: 1px solid #78897E; border-radius: 12px; padding: 14px 18px; font-size: 14px; line-height: 1.5; text-align: center; max-width: 280px; }}
    @media (prefers-color-scheme: dark) {{
      body {{ color: #F4F3E8; }}
      .msg {{ background: #1D332A; border-color: #78A18B; }}
    }}
  </style>
</head>
<body>
  <div class="msg" role="status">{safe_msg}</div>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# Public Static Assets (`/widget/v1/*`)
# ---------------------------------------------------------------------------

def _static_cache_control(request: Request) -> str:
    return "public, max-age=31536000, immutable" if request.query_params.get("v") else "public, max-age=300"


@router.get("/widget/v1/loader.js")
def serve_loader_js(request: Request):
    content, etag = _load_static_file("loader.js")
    cache_control = _static_cache_control(request)
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag, "Cache-Control": cache_control})
    return Response(
        content=content,
        media_type="application/javascript; charset=utf-8",
        headers={
            "Cache-Control": cache_control,
            "ETag": etag,
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/widget/v1/widget.js")
def serve_widget_js(request: Request):
    content, etag = _load_static_file("widget.js")
    cache_control = _static_cache_control(request)
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag, "Cache-Control": cache_control})
    return Response(
        content=content,
        media_type="application/javascript; charset=utf-8",
        headers={
            "Cache-Control": cache_control,
            "ETag": etag,
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/widget/v1/widget.css")
def serve_widget_css(request: Request):
    content, etag = _load_static_file("widget.css")
    cache_control = _static_cache_control(request)
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag, "Cache-Control": cache_control})
    return Response(
        content=content,
        media_type="text/css; charset=utf-8",
        headers={
            "Cache-Control": cache_control,
            "ETag": etag,
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/widget/v1/fonts/{filename}")
def serve_widget_font(filename: str, request: Request):
    media_type = _ALLOWED_WIDGET_FONTS.get(filename)
    if not media_type:
        raise HTTPException(404, "Font asset not found")
    content, etag = _load_font_file(filename)
    cache_control = "public, max-age=31536000, immutable"
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag, "Cache-Control": cache_control})
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Cache-Control": cache_control,
            "ETag": etag,
            "X-Content-Type-Options": "nosniff",
        },
    )


# ---------------------------------------------------------------------------
# Iframe Shells (`/widget/v1/preview`, `/widget/v1/frame/{public_id}`)
# ---------------------------------------------------------------------------

@router.get("/widget/v1/preview", response_class=HTMLResponse)
def serve_preview_iframe():
    settings = get_settings()
    allowed_dashboard_origins = [settings.frontend_base_url]
    # Support standard local Reflex dev origins cleanly.
    for dev_origin in ("http://localhost:3000", "http://127.0.0.1:3000"):
        if dev_origin not in allowed_dashboard_origins and ("localhost" in settings.frontend_base_url or "127.0.0.1" in settings.frontend_base_url):
            allowed_dashboard_origins.append(dev_origin)

    frame_ancestors = build_frame_ancestors_csp([], extra_exact_origins=allowed_dashboard_origins)
    csp = build_widget_iframe_csp(
        frame_ancestors=frame_ancestors,
        connect_origin=settings.public_api_base_url,
    )
    payload = {
        "mode": "preview",
        "dashboard_origins": allowed_dashboard_origins,
        "api_base_url": settings.public_api_base_url,
        "config": to_public_widget_config(None),
    }
    return HTMLResponse(
        content=_render_frame_html(
            mode="preview",
            bootstrap_payload=payload,
            widget_base=settings.public_widget_base_url,
        ),
        headers={
            "Content-Security-Policy": csp,
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "strict-origin-when-cross-origin",
        },
    )


@router.get("/widget/v1/frame/{public_id}", response_class=HTMLResponse)
def serve_widget_iframe(public_id: str):
    settings = get_settings()
    if not settings.public_widgets_enabled:
        return HTMLResponse(
            content=_render_unavailable_html("This chat widget is currently unavailable."),
            status_code=503,
            headers={
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'",
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )
    record = _get_cached_public_widget(public_id)
    if not _is_widget_live(record):
        return HTMLResponse(
            content=_render_unavailable_html("This chat widget is currently unavailable."),
            status_code=200,
            headers={
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'",
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    origins = record.get("origins") or []
    allow_dev = bool(record.get("allow_localhost_dev"))
    frame_ancestors = build_frame_ancestors_csp(origins, allow_localhost_dev=allow_dev)
    csp = build_widget_iframe_csp(
        frame_ancestors=frame_ancestors,
        connect_origin=settings.public_api_base_url,
    )

    public_config = to_public_widget_config(record.get("published_config"))
    payload = {
        "mode": "live",
        "public_id": str(record["public_id"]),
        "api_base_url": settings.public_api_base_url,
        "config_version": int(record.get("published_version") or 0),
        "config": public_config,
        "allowed_origins": [
            {"pattern": o["origin_pattern"], "match_type": o["match_type"], "is_dev": bool(o["is_dev"])}
            for o in origins
        ],
        "allow_localhost_dev": allow_dev,
    }
    return HTMLResponse(
        content=_render_frame_html(
            mode="live",
            bootstrap_payload=payload,
            widget_base=settings.public_widget_base_url,
        ),
        headers={
            "Content-Security-Policy": csp,
            "Cache-Control": "no-cache, must-revalidate",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "strict-origin-when-cross-origin",
        },
    )


# ---------------------------------------------------------------------------
# Public Runtime APIs (`/v1/widget/*`)
# ---------------------------------------------------------------------------

@router.get("/v1/widget/public/{public_id}/bootstrap")
def bootstrap_widget(public_id: str):
    """Return ONLY published, non-sensitive widget config & version."""
    _require_public_widgets_enabled()
    record = _get_cached_public_widget(public_id)
    if not record:
        raise HTTPException(404, "Widget not found")
    if record.get("status") == "archived" or record.get("revoked_at") is not None:
        raise HTTPException(403, "Widget has been revoked")
    if not record.get("is_enabled"):
        raise HTTPException(403, "Widget is currently disabled")
    if record.get("status") != "published" or not record.get("published_config"):
        raise HTTPException(403, "Widget is not published yet")

    version = int(record.get("published_version") or 0)
    etag = f'"wgt-{record["public_id"]}-v{version}"'
    return JSONResponse(
        content={
            "public_id": str(record["public_id"]),
            "config_version": version,
            "config": to_public_widget_config(record["published_config"]),
        },
        headers={
            "Cache-Control": "public, max-age=15, must-revalidate",
            "ETag": etag,
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/v1/widget/public/{public_id}/sessions", status_code=201)
def create_visitor_session(
    public_id: str,
    body: VisitorSessionCreateRequest,
    request: Request,
):
    """Issue a short-lived opaque visitor session scoped to `(widget, parent_origin)`."""
    _require_public_widgets_enabled()
    record = _get_cached_public_widget(public_id)
    if not record:
        raise HTTPException(404, "Widget not found")
    if not _is_widget_live(record):
        raise HTTPException(403, "Widget is not published or has been disabled")

    try:
        parent_origin = normalize_exact_origin(body.parent_origin)
        # The iframe sends its own origin. Its parent is independently constrained by frame-ancestors.
        caller = normalize_exact_origin(request.headers.get("origin", ""))
        if caller not in {parent_origin, normalize_exact_origin(get_settings().public_widget_base_url)}:
            raise HTTPException(403, "Invalid widget request origin")
    except ValueError as exc:
        raise HTTPException(403, f"Invalid embedding origin: {exc}") from None

    if not is_origin_allowed(
        parent_origin,
        record.get("origins") or [],
        allow_localhost_dev=bool(record.get("allow_localhost_dev")),
    ):
        logger.info(
            "Blocked unauthorized widget session request public_id=%s parent_origin=%s",
            public_id,
            parent_origin,
        )
        raise HTTPException(403, "Origin is not authorized for this widget")

    _enforce_widget_rate_limits(
        request,
        widget_id=str(record["id"]),
        owner_id=str(record["owner_id"]),
        widget_rpm=int(record.get("rate_limit_rpm") or 30),
        expensive=False,
    )

    settings = get_settings()
    ip_raw = request.client.host if request.client else "unknown"
    if settings.trust_proxy_headers:
        fwd_parts = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
        if fwd_parts:
            ip_raw = fwd_parts[-1] or ip_raw
    ip_hash = hash_client_ip(ip_raw, settings.widget_hmac_secret)

    version = int(record.get("published_version") or 0)
    session_row, raw_token = widget_repository.create_visitor_session(
        widget_id=record["id"],
        owner_id=record["owner_id"],
        parent_origin=parent_origin,
        ip_hash=ip_hash,
        config_version=version,
        ttl_sec=settings.widget_session_ttl_sec,
        release_id=record.get("active_release_id"),
        security_epoch=int(record.get("security_epoch") or 1),
    )
    return {
        "session_id": str(session_row["id"]),
        "session_token": raw_token,
        "expires_at": session_row["expires_at"].isoformat(),
        "config_version": version,
        "config": to_public_widget_config(record["published_config"]),
    }


@router.get("/v1/widget/sessions/current")
def get_current_session(
    x_widget_session: str | None = Header(default=None, alias="X-Widget-Session"),
):
    bundle = _require_valid_session(x_widget_session)
    history = widget_repository.get_session_messages(bundle["thread_id"], limit=80)
    # F04: Reauthorize history against currently approved active document versions.
    active_doc_ids = widget_repository.get_active_widget_document_ids(
        bundle["widget_id"], bundle["owner_id"]
    )
    from db import repository
    authorized_versions = (
        repository.get_document_versions_map(bundle["owner_id"], active_doc_ids)
        if active_doc_ids
        else {}
    )
    safe_history = filter_authorized_history(history, authorized_versions, strict_missing=True)
    return {
        "session_id": str(bundle["session_id"]),
        "config_version": int(bundle.get("published_version") or 0),
        "config": to_public_widget_config(bundle["published_config"]),
        "expires_at": bundle["expires_at"].isoformat(),
        "messages": _format_public_history(safe_history),
    }


def _sse_event(event: str, data: dict | str) -> str:
    payload = json.dumps(data if isinstance(data, dict) else {"text": data}, separators=(",", ":"))
    return f"event: {event}\ndata: {payload}\n\n"


@router.post("/v1/widget/sessions/current/messages")
def send_visitor_message(
    body: VisitorMessageRequest,
    request: Request,
    x_widget_session: str | None = Header(default=None, alias="X-Widget-Session"),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    bundle = _require_valid_session(x_widget_session)
    if get_settings().generation_kill_switch:
        raise HTTPException(503, "The assistant is temporarily paused. Please try again later.")
    _enforce_widget_rate_limits(
        request,
        widget_id=str(bundle["widget_id"]),
        owner_id=str(bundle["owner_id"]),
        session_id=str(bundle["session_id"]),
        widget_rpm=int(bundle.get("rate_limit_rpm") or 30),
        expensive=True,
    )

    owner_id = bundle["owner_id"]
    tenant_id = bundle.get("tenant_id") or owner_id
    widget_id = bundle["widget_id"]
    thread_id = bundle["thread_id"]
    k = int(bundle.get("retrieval_k") or 4)
    system_instructions = bundle.get("system_instructions") or ""
    pub_cfg = to_public_widget_config(bundle.get("published_config"))
    pub_appearance = pub_cfg.get("appearance") if isinstance(pub_cfg, dict) else {}
    show_images = bool(pub_appearance.get("show_images", True)) if isinstance(pub_appearance, dict) else True
    clean_idem = (idempotency_key or "").strip()[:128]
    idem_scope = f"widget_msg_v2:{bundle['session_id']}"
    idem_hash = request_payload_hash(body.message)
    accepts_sse = body.stream or "text/event-stream" in (request.headers.get("accept") or "").lower()
    if clean_idem and accepts_sse:
        raise HTTPException(400, "Idempotency-Key is supported only on non-streaming JSON requests (stream=false)")

    initial_release_id = bundle.get("active_release_id")
    initial_epoch = int(bundle.get("security_epoch") or 1)
    initial_doc_ids = widget_repository.get_active_widget_document_ids(widget_id, owner_id)
    initial_doc_set = set(initial_doc_ids)

    def _reauthorize_live(_stage: str) -> bool:
        if not get_settings().public_widgets_enabled or get_settings().generation_kill_switch:
            return False
        live_bundle, _ = widget_repository.resolve_valid_session(x_widget_session or "")
        if live_bundle is None:
            return False
        if live_bundle["widget_id"] != widget_id or live_bundle["owner_id"] != owner_id:
            return False
        if live_bundle.get("active_release_id") != initial_release_id:
            return False
        if int(live_bundle.get("security_epoch") or 1) != initial_epoch:
            return False
        current_docs = set(widget_repository.get_active_widget_document_ids(widget_id, owner_id))
        return initial_doc_set.issubset(current_docs)

    if accepts_sse:
        def _stream() -> Iterator[str]:
            sem = try_acquire_widget_slot()
            if sem is None:
                yield _sse_event("error", {"detail": "The assistant is busy right now. Please try again in a moment."})
                return
            try:
                # Snapshot history and persist user turn ONLY after capacity is acquired (F09).
                recent_msgs = widget_repository.get_recent_session_messages(thread_id, limit=10)
                widget_repository.append_session_message(thread_id, role="user", content=body.message)
                for event_name, payload in iter_rag_answer_chunks(
                    owner_id,
                    body.message,
                    initial_doc_ids,
                    k,
                    thread_id=thread_id,
                    recent_messages=recent_msgs,
                    system_instructions=system_instructions,
                    public_channel=True,
                    reauthorize_fn=_reauthorize_live,
                ):
                    if event_name == "done" and isinstance(payload, dict):
                        safe_sources = payload.get("sources") or []
                        safe_assets = _public_assets(bundle, payload.get("assets")) if show_images else []
                        answer_text = payload.get("answer") or ""
                        saved = widget_repository.append_session_message(
                            thread_id,
                            role="assistant",
                            content=answer_text,
                            sources=safe_sources,
                            source_provenance=payload.get("source_provenance") or [],
                        )
                        yield _sse_event(
                            "done",
                            {
                                "id": str(saved["id"]),
                                "answer": answer_text,
                                "sources": safe_sources,
                                "assets": safe_assets,
                                "intent": payload.get("intent", "needs_rag"),
                            },
                        )
                    elif event_name == "meta" and isinstance(payload, dict):
                        meta_payload = dict(payload)
                        meta_payload["assets"] = _public_assets(bundle, payload.get("assets")) if show_images else []
                        yield _sse_event(event_name, meta_payload)
                    elif event_name == "error" and isinstance(payload, dict):
                        err_msg = payload.get("detail") or "Something went wrong. Please retry."
                        widget_repository.append_session_message(
                            thread_id, role="assistant", content="", error=err_msg
                        )
                        yield _sse_event("error", {"detail": err_msg})
                    else:
                        yield _sse_event(event_name, payload)
            except GeneratorExit:
                logger.info("Visitor disconnected mid-stream for widget_id=%s", widget_id)
                raise
            finally:
                sem.release()

        return StreamingResponse(
            _stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "X-Accel-Buffering": "no",
                "Connection": "keep-alive",
            },
        )

    # Non-streaming JSON path using separate widget semaphore; idempotency acquired INSIDE slot.
    with acquire_slot("widget_answer"):
        idem_acquired = False
        if clean_idem:
            from db import repository
            st, cached = repository.begin_idempotency_key(tenant_id, idem_scope, clean_idem, idem_hash)
            if st == "replay" and isinstance(cached, dict):
                cached_payload = cached.get("payload")
                cached_prov = cached.get("provenance") or []
                if isinstance(cached_payload, dict):
                    auth_versions = (
                        repository.get_document_versions_map(owner_id, initial_doc_ids)
                        if initial_doc_ids
                        else {}
                    )
                    if filter_authorized_history(
                        [{"role": "assistant", "content": cached_payload.get("answer", ""), "source_provenance": cached_prov}],
                        auth_versions,
                        strict_missing=True,
                    ):
                        return cached_payload
                    raise HTTPException(409, "Cached response is no longer authorized; send a new request without this Idempotency-Key")
            if st == "conflict":
                raise HTTPException(409, "Idempotency-Key was already used with a different message")
            if st == "in_progress":
                raise HTTPException(409, "A request with this Idempotency-Key is already in progress")
            idem_acquired = True

        try:
            recent_msgs = widget_repository.get_recent_session_messages(thread_id, limit=10)
            widget_repository.append_session_message(thread_id, role="user", content=body.message)
            result = run_rag_answer(
                owner_id,
                body.message,
                initial_doc_ids,
                k,
                thread_id=thread_id,
                recent_messages=recent_msgs,
                system_instructions=system_instructions,
                empty_message="I couldn't find relevant information in the knowledge base for that question.",
                public_channel=True,
                reauthorize_fn=_reauthorize_live,
            )

            if result.get("blocked"):
                safe_sources: list[dict] = []
                safe_assets: list[dict] = []
                answer_text = str(result.get("answer") or "")
                saved_prov: list[dict] = []
            else:
                validation = validate_output_text(str(result.get("answer") or ""), public_channel=True)
                if not validation.allowed:
                    safe_sources = []
                    safe_assets = []
                    answer_text = validation.text
                    saved_prov = []
                else:
                    answer_text = validation.text
                    safe_sources = sanitize_public_sources(result.get("sources") or [])
                    safe_assets = _public_assets(bundle, result.get("assets")) if show_images else []
                    saved_prov = list(result.get("source_provenance") or [])

            saved = widget_repository.append_session_message(
                thread_id,
                role="assistant",
                content=answer_text,
                sources=safe_sources,
                source_provenance=saved_prov,
            )
            response_payload = {
                "id": str(saved["id"]),
                "answer": answer_text,
                "sources": safe_sources,
                "assets": safe_assets,
                "intent": result.get("intent", "needs_rag"),
            }
            if idem_acquired:
                from db import repository
                repository.complete_idempotency_key(
                    tenant_id,
                    idem_scope,
                    clean_idem,
                    200,
                    {"payload": response_payload, "provenance": saved_prov},
                )
            return response_payload
        except HTTPException as exc:
            if idem_acquired:
                from db import repository
                repository.fail_idempotency_key(tenant_id, idem_scope, clean_idem)
            detail = (
                "The assistant's knowledge base was just updated. Please try again."
                if exc.status_code == 409
                else str(exc.detail)
            )
            widget_repository.append_session_message(
                thread_id, role="assistant", content="", error=detail
            )
            if exc.status_code == 409:
                raise HTTPException(503, detail) from None
            raise
        except Exception:
            if idem_acquired:
                from db import repository
                repository.fail_idempotency_key(tenant_id, idem_scope, clean_idem)
            raise


@router.post("/v1/widget/sessions/current/reset")
def reset_current_session(
    x_widget_session: str | None = Header(default=None, alias="X-Widget-Session"),
):
    bundle = _require_valid_session(x_widget_session)
    new_thread_id = widget_repository.reset_visitor_conversation(
        bundle["session_id"],
        bundle["widget_id"],
        bundle["owner_id"],
        bundle["parent_origin"],
    )
    return {"status": "reset", "conversation_id": str(new_thread_id)}


@router.delete("/v1/widget/sessions/current")
def delete_current_session(
    x_widget_session: str | None = Header(default=None, alias="X-Widget-Session"),
):
    bundle = _require_valid_session(x_widget_session)
    widget_repository.revoke_visitor_session(bundle["session_id"])
    return {"status": "terminated"}
