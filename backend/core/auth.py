"""Supabase Auth JWT verification (JWKS ES256/RS256 + optional legacy HS256)."""

from dataclasses import dataclass
from functools import lru_cache
from uuid import UUID

from fastapi import HTTPException
import jwt
from jwt import PyJWKClient

from core.config import get_settings
from core.session_store import revocation_store


@dataclass(frozen=True)
class AuthenticatedUser:
    user_id: UUID
    email: str
    display_name: str
    avatar_url: str
    provider: str
    session_id: str
    role: str
    expires_at: int


@lru_cache(maxsize=4)
def _jwk_client(jwks_url: str) -> PyJWKClient:
    return PyJWKClient(jwks_url, cache_keys=True, lifespan=3600)


def clear_jwks_cache() -> None:
    _jwk_client.cache_clear()


def verify_supabase_token(token: str) -> AuthenticatedUser:
    """Verify a Supabase Auth Bearer JWT and return the authenticated user identity."""
    settings = get_settings()
    if not settings.supabase_url:
        raise HTTPException(503, "SUPABASE_URL is not configured")
    if not token:
        raise HTTPException(401, "Missing Bearer access token")

    issuer = f"{settings.supabase_url}/auth/v1"
    try:
        header = jwt.get_unverified_header(token)
        alg = str(header.get("alg", "")).upper()

        if alg in {"RS256", "ES256"}:
            client = _jwk_client(f"{issuer}/.well-known/jwks.json")
            signing_key = client.get_signing_key_from_jwt(token)
            claims = jwt.decode(
                token,
                signing_key.key,
                algorithms=[alg],
                audience="authenticated",
                issuer=issuer,
                options={"require": ["exp", "sub"]},
            )
        elif alg == "HS256":
            if not settings.supabase_jwt_secret:
                raise HTTPException(503, "SUPABASE_JWT_SECRET is required for HS256 tokens")
            claims = jwt.decode(
                token,
                settings.supabase_jwt_secret,
                algorithms=["HS256"],
                audience="authenticated",
                issuer=issuer,
                options={"require": ["exp", "sub"]},
            )
        else:
            raise HTTPException(401, f"Unsupported token signing algorithm: {alg or 'unknown'}")
    except HTTPException:
        raise
    except jwt.ExpiredSignatureError:
        raise HTTPException(401, "Access token expired; refresh your session") from None
    except jwt.InvalidTokenError:
        raise HTTPException(401, "Invalid access token") from None
    except Exception:
        raise HTTPException(503, "Could not verify access token against Supabase JWKS") from None

    sub = claims.get("sub")
    try:
        user_id = UUID(str(sub))
    except Exception:
        raise HTTPException(401, "Token missing valid user ID (sub)") from None

    user_meta = claims.get("user_metadata") or {}
    app_meta = claims.get("app_metadata") or {}
    display_name = str(
        user_meta.get("full_name")
        or user_meta.get("name")
        or user_meta.get("user_name")
        or str(claims.get("email", "")).split("@", 1)[0]
        or "User"
    )
    avatar_url = str(user_meta.get("avatar_url") or user_meta.get("picture") or "")
    provider = str(app_meta.get("provider") or "email")
    session_id = str(claims.get("session_id") or "")
    # F11: Reject immediately if this session ID or raw access token was revoked on logout (single batched Redis MGET).
    check_ids = [token]
    if session_id:
        check_ids.append(f"sid:{session_id}")
    if revocation_store.are_any_revoked(check_ids):
        raise HTTPException(401, "Session has been revoked; please sign in again")
    return AuthenticatedUser(
        user_id=user_id,
        email=str(claims.get("email") or ""),
        display_name=display_name,
        avatar_url=avatar_url,
        provider=provider,
        session_id=session_id,
        role=str(claims.get("role") or "authenticated"),
        expires_at=int(claims.get("exp") or 0),
    )
