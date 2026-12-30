"""Supabase Auth endpoints: Email/Password, rotating Refresh, Logout, and Google/GitHub OAuth PKCE."""

import base64
import hashlib
import secrets
from typing import Literal
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Query, Response
import httpx

from api.dependencies import CurrentUser, raw_bearer_token
from api.schemas import (
    AuthLoginRequest,
    AuthOAuthExchangeRequest,
    AuthRefreshRequest,
    AuthSignupRequest,
)
from core.audit import emit_audit_event
from core.auth import verify_supabase_token
from core.config import get_settings
from core.session_store import (
    CSRF_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    generate_csrf_token,
    revocation_store,
)
from services.fetch_cache import fetch_cache

router = APIRouter(prefix="/v1/auth", tags=["auth"])

# Supabase Auth provider slugs.
_PROVIDER_MAP: dict[str, tuple[str, str]] = {
    "google": ("google", "openid email profile"),
    "github": ("github", "read:user user:email"),
}


def _require_supabase() -> tuple[str, str]:
    settings = get_settings()
    if not settings.supabase_url or not settings.supabase_anon_key:
        raise HTTPException(
            503,
            "Supabase Auth is not configured (set SUPABASE_URL and SUPABASE_ANON_KEY in backend/.env)",
        )
    return settings.supabase_url, settings.supabase_anon_key


def _format_session_response(payload: dict) -> dict:
    user = payload.get("user") or {}
    user_meta = user.get("user_metadata") or {}
    app_meta = user.get("app_metadata") or {}
    return {
        "access_token": payload.get("access_token", ""),
        "refresh_token": payload.get("refresh_token", ""),
        "expires_in": payload.get("expires_in", 3600),
        "expires_at": payload.get("expires_at", 0),
        "token_type": payload.get("token_type", "bearer"),
        "user": {
            "id": user.get("id", ""),
            "email": user.get("email", ""),
            "display_name": (
                user_meta.get("full_name")
                or user_meta.get("name")
                or user_meta.get("user_name")
                or str(user.get("email", "")).split("@", 1)[0]
                or "User"
            ),
            "avatar_url": user_meta.get("avatar_url") or user_meta.get("picture") or "",
            "provider": app_meta.get("provider") or "email",
            "email_confirmed": bool(user.get("email_confirmed_at") or user.get("confirmed_at")),
        },
    }


def _supabase_error(response: httpx.Response) -> str:
    try:
        body = response.json()
        if isinstance(body, dict):
            return str(
                body.get("msg")
                or body.get("error_description")
                or body.get("message")
                or body.get("error")
                or f"Authentication request failed (HTTP {response.status_code})"
            )
    except Exception:
        pass
    return f"Authentication request failed (HTTP {response.status_code})"


def _proxy_post(path: str, json_body: dict, *, bearer: str | None = None) -> httpx.Response:
    supabase_url, anon_key = _require_supabase()
    headers = {
        "apikey": anon_key,
        "Content-Type": "application/json",
    }
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    try:
        with httpx.Client(timeout=20.0) as client:
            return client.post(f"{supabase_url}{path}", headers=headers, json=json_body)
    except httpx.TimeoutException:
        raise HTTPException(504, "Supabase Auth timed out") from None
    except httpx.ConnectError:
        raise HTTPException(503, "Cannot reach Supabase Auth service") from None


@router.get("/config")
def auth_config(response: Response):
    """Public auth configuration telling the frontend which providers are active."""
    def _load_config():
        settings = get_settings()
        enabled = [p for p in settings.oauth_enabled_providers if p in _PROVIDER_MAP]
        return {
            "configured": bool(settings.supabase_url and settings.supabase_anon_key),
            "supabase_url": settings.supabase_url,
            "oauth_providers": enabled,
            "frontend_callback_url": f"{settings.frontend_base_url}/auth/callback",
        }

    return fetch_cache.fetch(
        namespace="global",
        scope="global",
        key="auth_config",
        loader=_load_config,
        ttl_sec=300,
        response=response,
    )


@router.get("/me")
def get_me(user: CurrentUser):
    return {
        "id": str(user.user_id),
        "email": user.email,
        "display_name": user.display_name,
        "avatar_url": user.avatar_url,
        "provider": user.provider,
        "session_id": user.session_id,
        "expires_at": user.expires_at,
    }


@router.post("/signup", status_code=201)
def signup(body: AuthSignupRequest):
    settings = get_settings()
    resp = _proxy_post(
        "/auth/v1/signup",
        {
            "email": body.email,
            "password": body.password,
            "data": {"full_name": body.display_name or body.email.split("@", 1)[0]},
            "gotrue_meta_security": {},
        },
    )
    if resp.status_code >= 400:
        raise HTTPException(resp.status_code if resp.status_code < 500 else 502, _supabase_error(resp))
    data = resp.json() if resp.content else {}
    # If Supabase requires email confirmation, access_token will be empty until confirmed.
    if data.get("access_token"):
        return {"email_confirmation_required": False, **_format_session_response(data)}
    user = data.get("user") or data
    return {
        "email_confirmation_required": True,
        "message": f"Verification email sent to {body.email}. Confirm your email, then sign in.",
        "redirect_hint": f"{settings.frontend_base_url}/login",
        "user": {
            "id": user.get("id", ""),
            "email": user.get("email", body.email),
        },
    }


def _attach_session_cookies(response: Response, payload: dict) -> None:
    """Attach HttpOnly session cookie + double-submit CSRF cookie (F11)."""
    access_token = str(payload.get("access_token") or "")
    if not access_token:
        return
    settings = get_settings()
    secure = settings.frontend_base_url.lower().startswith("https://")
    max_age = max(60, int(payload.get("expires_in") or 3600))
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=access_token,
        httponly=True,
        secure=secure,
        samesite="lax",
        max_age=max_age,
        path="/",
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=generate_csrf_token(),
        httponly=False,
        secure=secure,
        samesite="lax",
        max_age=max_age,
        path="/",
    )


def _clear_session_cookies(response: Response) -> None:
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    response.delete_cookie(key=CSRF_COOKIE_NAME, path="/")


@router.post("/login")
def login(body: AuthLoginRequest, response: Response):
    resp = _proxy_post(
        "/auth/v1/token?grant_type=password",
        {"email": body.email, "password": body.password},
    )
    if resp.status_code >= 400:
        status = 401 if resp.status_code in {400, 401} else resp.status_code
        emit_audit_event("auth_login_failed", decision="deny", rule_id="INVALID_CREDENTIALS")
        raise HTTPException(status if status < 500 else 502, _supabase_error(resp))
    formatted = _format_session_response(resp.json())
    _attach_session_cookies(response, formatted)
    return formatted


@router.post("/refresh")
def refresh_session(body: AuthRefreshRequest, response: Response):
    resp = _proxy_post(
        "/auth/v1/token?grant_type=refresh_token",
        {"refresh_token": body.refresh_token},
    )
    if resp.status_code >= 400:
        raise HTTPException(401, "Session expired; please sign in again")
    formatted = _format_session_response(resp.json())
    verify_supabase_token(formatted["access_token"])
    _attach_session_cookies(response, formatted)
    return formatted


@router.post("/logout")
def logout(response: Response, user: CurrentUser, token: str = Depends(raw_bearer_token)):
    session = f"sid:{user.session_id}" if user.session_id else ""
    revocation_store.revoke(token, session, expires_at=user.expires_at or None)
    _clear_session_cookies(response)
    emit_audit_event("auth_logout_revoked", decision="allow", tenant_id=user.user_id, rule_id="SESSION_REVOKED")
    resp = _proxy_post("/auth/v1/logout?scope=local", {}, bearer=token)
    if resp.status_code >= 500:
        raise HTTPException(502, "Could not revoke session at Supabase Auth")
    return {"status": "signed_out"}


@router.get("/oauth/{provider}/url")
def oauth_authorize_url(
    provider: Literal["google", "github"],
    redirect_to: str | None = Query(default=None),
):
    """Build a PKCE S256 Supabase OAuth authorization URL for Google or GitHub."""
    supabase_url, _ = _require_supabase()
    settings = get_settings()
    if provider not in settings.oauth_enabled_providers:
        raise HTTPException(404, f"OAuth provider '{provider}' is not enabled")

    supabase_provider, scopes = _PROVIDER_MAP[provider]
    callback = redirect_to or f"{settings.frontend_base_url}/auth/callback"
    # Strictly validate origin (scheme, host, port) and callback path to prevent open redirects.
    base_parts = urlsplit(settings.frontend_base_url)
    cb_parts = urlsplit(callback)

    def _effective_port(parts) -> int | None:
        try:
            if parts.port is not None:
                return parts.port
        except ValueError:
            return None
        return 443 if parts.scheme == "https" else (80 if parts.scheme == "http" else None)

    if (
        cb_parts.scheme not in {"http", "https"}
        or cb_parts.scheme != base_parts.scheme
        or cb_parts.username
        or cb_parts.password
        or (cb_parts.hostname or "").lower() != (base_parts.hostname or "").lower()
        or _effective_port(cb_parts) != _effective_port(base_parts)
        or cb_parts.path != "/auth/callback"
        or cb_parts.query
        or cb_parts.fragment
    ):
        raise HTTPException(400, "Invalid redirect_to origin")

    state = secrets.token_urlsafe(32)
    callback = f"{callback}?state={state}"
    code_verifier = secrets.token_urlsafe(64)[:96]
    challenge_digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    code_challenge = base64.urlsafe_b64encode(challenge_digest).rstrip(b"=").decode("ascii")

    query = urlencode({
        "provider": supabase_provider,
        "redirect_to": callback,
        "scopes": scopes,
        "code_challenge": code_challenge,
        "code_challenge_method": "s256",
    })
    return {
        "provider": provider,
        "authorize_url": f"{supabase_url}/auth/v1/authorize?{query}",
        "code_verifier": code_verifier,
        "state": state,
        "redirect_to": callback,
    }


@router.post("/oauth/{provider}/exchange")
def oauth_exchange_code(
    provider: Literal["google", "github"],
    body: AuthOAuthExchangeRequest,
    response: Response,
):
    """Exchange a Supabase OAuth PKCE authorization code for a fresh rotating session."""
    settings = get_settings()
    if provider not in settings.oauth_enabled_providers:
        raise HTTPException(404, f"OAuth provider '{provider}' is not enabled")
    resp = _proxy_post(
        "/auth/v1/token?grant_type=pkce",
        {"auth_code": body.auth_code, "code_verifier": body.code_verifier},
    )
    if resp.status_code >= 400:
        raise HTTPException(401, _supabase_error(resp))
    formatted = _format_session_response(resp.json())
    _attach_session_cookies(response, formatted)
    return formatted
