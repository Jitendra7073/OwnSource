"""Shared FastAPI dependencies: Supabase Bearer JWT guard and separate concurrency gates."""

from contextlib import contextmanager
from threading import BoundedSemaphore
from typing import Annotated

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from core.auth import AuthenticatedUser, verify_supabase_token
from core.config import get_settings

bearer_scheme = HTTPBearer(auto_error=False)

# Separate pools so slow Gemini LLM calls cannot starve fast vector retrieval
# and public widget traffic cannot starve authenticated Studio users.
_retrieve_slots: BoundedSemaphore | None = None
_answer_slots: BoundedSemaphore | None = None
_widget_answer_slots: BoundedSemaphore | None = None


def _get_retrieve_slots() -> BoundedSemaphore:
    global _retrieve_slots
    if _retrieve_slots is None:
        _retrieve_slots = BoundedSemaphore(max(1, get_settings().retrieve_concurrency))
    return _retrieve_slots


def _get_answer_slots() -> BoundedSemaphore:
    global _answer_slots
    if _answer_slots is None:
        _answer_slots = BoundedSemaphore(max(1, get_settings().answer_concurrency))
    return _answer_slots


def _get_widget_answer_slots() -> BoundedSemaphore:
    global _widget_answer_slots
    if _widget_answer_slots is None:
        _widget_answer_slots = BoundedSemaphore(max(1, get_settings().widget_answer_concurrency))
    return _widget_answer_slots


def current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> AuthenticatedUser:
    if not credentials or credentials.scheme.lower() != "bearer":
        raise HTTPException(401, "Missing Bearer access token")
    return verify_supabase_token(credentials.credentials)


def raw_bearer_token(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> str:
    if not credentials or credentials.scheme.lower() != "bearer":
        raise HTTPException(401, "Missing Bearer access token")
    return credentials.credentials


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
