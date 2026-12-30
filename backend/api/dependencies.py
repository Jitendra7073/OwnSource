"""Shared FastAPI dependencies: Supabase Bearer JWT guard and separate concurrency gates."""

from contextlib import contextmanager
from threading import BoundedSemaphore, Lock
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from core.auth import AuthenticatedUser, verify_supabase_token
from core.config import get_settings
from core.session_store import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    verify_csrf_token,
)

bearer_scheme = HTTPBearer(auto_error=False)

# Separate pools so slow Gemini LLM calls cannot starve fast vector retrieval
# and public widget traffic cannot starve authenticated Studio users.
_slot_lock = Lock()
_slots = {}


def _slot(name):
    settings = get_settings()
    with _slot_lock:
        current = _slots.get(name)
        if current is None or current[0] is not settings:
            _slots[name] = (settings, BoundedSemaphore(max(1, getattr(settings, name))))
        return _slots[name][1]


def _get_retrieve_slots() -> BoundedSemaphore:
    return _slot("retrieve_concurrency")


def _get_answer_slots() -> BoundedSemaphore:
    return _slot("answer_concurrency")


def _get_widget_answer_slots() -> BoundedSemaphore:
    return _slot("widget_answer_concurrency")


_STATE_CHANGING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _extract_token_and_check_csrf(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None,
) -> str:
    if credentials and credentials.scheme.lower() == "bearer":
        return credentials.credentials
    cookie_token = (request.cookies.get(SESSION_COOKIE_NAME) or "").strip()
    if cookie_token:
        # F11: Enforce double-submit CSRF token on state-changing cookie-authenticated requests.
        if request.method.upper() in _STATE_CHANGING_METHODS:
            csrf_cookie = request.cookies.get(CSRF_COOKIE_NAME)
            csrf_header = request.headers.get(CSRF_HEADER_NAME)
            if not verify_csrf_token(csrf_cookie, csrf_header):
                raise HTTPException(403, "Missing or invalid CSRF token")
        return cookie_token
    raise HTTPException(401, "Missing Bearer access token")


def current_user(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> AuthenticatedUser:
    token = _extract_token_and_check_csrf(request, credentials)
    return verify_supabase_token(token)


def raw_bearer_token(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> str:
    return _extract_token_and_check_csrf(request, credentials)


CurrentUser = Annotated[AuthenticatedUser, Depends(current_user)]
protected = [Depends(current_user)]


@contextmanager
def acquire_slot(kind: str):
    if kind == "retrieve":
        semaphore = _get_retrieve_slots()
    elif kind == "widget_answer":
        semaphore = _get_widget_answer_slots()
    else:
        semaphore = _get_answer_slots()
    if not semaphore.acquire(blocking=False):
        raise HTTPException(
            429,
            "Query capacity busy; retry shortly",
            headers={"Retry-After": "2"},
        )
    try:
        yield
    finally:
        semaphore.release()


def try_acquire_widget_slot() -> BoundedSemaphore | None:
    """Acquire a widget LLM slot without raising inside a streaming generator."""
    sem = _get_widget_answer_slots()
    return sem if sem.acquire(blocking=False) else None
