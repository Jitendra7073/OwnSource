"""Async HTTP client wrapping every endpoint exposed by the Supabase-secured RAG backend.

Uses Bearer JWT authentication (no shared API key) and captures `X-RateLimit-*` /
`Retry-After` headers on every response.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
import ssl
from typing import Any
from weakref import WeakKeyDictionary

import httpx

TEXT_FORMATS = [".txt", ".log", ".json", ".jsonl", ".yaml", ".yml", ".xml"]
IMAGE_FORMATS = [".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"]
DOCUMENT_FORMATS = [
    ".pdf", ".docx", ".pptx", ".xlsx", ".html", ".htm", ".xhtml",
    ".md", ".markdown", ".csv", ".adoc", ".asciidoc", ".epub",
    ".odt", ".ods", ".odp", ".eml", ".msg", ".vtt",
]
SUPPORTED_FORMATS = sorted(set(TEXT_FORMATS + IMAGE_FORMATS + DOCUMENT_FORMATS))


@dataclass
class RateLimitSnapshot:
    limit: str = "—"
    remaining: str = "—"
    reset: str = "—"
    policy: str = "—"
    retry_after: str = ""


@dataclass
class ApiResult:
    ok: bool
    status_code: int
    data: Any = None
    error: str = ""
    error_code: str = ""
    error_detail: dict[str, Any] = field(default_factory=dict)
    rate_limit: RateLimitSnapshot = field(default_factory=RateLimitSnapshot)


def _extract_rate_limit(headers: httpx.Headers) -> RateLimitSnapshot:
    return RateLimitSnapshot(
        limit=headers.get("x-ratelimit-limit", "—"),
        remaining=headers.get("x-ratelimit-remaining", "—"),
        reset=headers.get("x-ratelimit-reset", "—"),
        policy=headers.get("x-ratelimit-policy", "—"),
        retry_after=headers.get("retry-after", ""),
    )


def _friendly_error(response: httpx.Response) -> str:
    detail = ""
    try:
        body = response.json()
        if isinstance(body, dict):
            raw = body.get("detail", "")
            if isinstance(raw, list):
                detail = "; ".join(str(item.get("msg", "")) if isinstance(item, dict) else str(item) for item in raw)
            elif isinstance(raw, dict):
                detail = str(raw.get("message") or raw.get("code") or "")
            else:
                detail = str(raw)
    except Exception:
        detail = ""

    code = response.status_code
    if code >= 500:
        detail = ""
    if code == 401:
        return detail or "Session expired or invalid. Please sign in again."
    if code == 404:
        return detail or "Requested record was not found."
    if code == 409:
        return detail or "Action blocked by current document or job state."
    if code == 413:
        return detail or "Uploaded file exceeds backend MAX_UPLOAD_BYTES."
    if code == 415:
        return detail or "Unsupported file extension."
    if code == 422:
        return detail or "Invalid request parameters."
    if code == 429:
        retry = response.headers.get("retry-after", "")
        suffix = f" Retry after {retry}s." if retry else ""
        return f"{detail or 'Rate limit or query capacity exceeded.'}{suffix}"
    if code == 502:
        return detail or "Model provider failed; retry or inspect backend quota."
    if code == 503:
        return detail or "Backend database, queue, or Supabase Auth unavailable."
    return detail or f"Request failed with HTTP {code}."


_SSL_CONTEXT: ssl.SSLContext | None = None
_LOOP_CLIENTS: WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient] = WeakKeyDictionary()


def _create_ssl_context() -> ssl.SSLContext:
    import certifi

    return ssl.create_default_context(cafile=certifi.where())


async def _get_shared_client() -> httpx.AsyncClient:
    """Reuse one pooled AsyncClient per event loop with SSL certs loaded off-loop."""
    global _SSL_CONTEXT
    loop = asyncio.get_running_loop()
    client = _LOOP_CLIENTS.get(loop)
    if client is not None and not client.is_closed:
        return client
    if _SSL_CONTEXT is None:
        _SSL_CONTEXT = await asyncio.to_thread(_create_ssl_context)
    client = httpx.AsyncClient(
        verify=_SSL_CONTEXT,
        limits=httpx.Limits(max_keepalive_connections=20, max_connections=50),
    )
    _LOOP_CLIENTS[loop] = client
    return client


class RagBackendClient:
    def __init__(
        self,
        base_url: str,
        access_token: str = "",
        *,
        csrf_token: str = "",
        timeout: float = 120.0,
    ) -> None:
        self.base_url = (base_url or "http://127.0.0.1:8000").rstrip("/")
        self.access_token = (access_token or "").strip()
        self.csrf_token = (csrf_token or "").strip()
        self.timeout = timeout

    def _headers(self, *, auth: bool = True, method: str = "GET") -> dict[str, str]:
        hdrs: dict[str, str] = {}
        if auth and self.access_token:
            hdrs["Authorization"] = f"Bearer {self.access_token}"
        if self.csrf_token and method.upper() in {"POST", "PUT", "PATCH", "DELETE"}:
            hdrs["X-CSRF-Token"] = self.csrf_token
        return hdrs

    async def _request(
        self,
        method: str,
        path: str,
        *,
        auth: bool = True,
        timeout: float | None = None,
        **kwargs: Any,
    ) -> ApiResult:
        url = f"{self.base_url}{path}"
        headers = {**self._headers(auth=auth, method=method), **kwargs.pop("headers", {})}
        try:
            client = await _get_shared_client()
            response = await client.request(
                method,
                url,
                headers=headers,
                timeout=timeout or self.timeout,
                **kwargs,
            )
        except httpx.ConnectError:
            return ApiResult(
                ok=False,
                status_code=0,
                error="Cannot reach the service. Please retry.",
            )
        except httpx.TimeoutException:
            return ApiResult(ok=False, status_code=0, error="Request timed out waiting for the backend.")
        except Exception:
            return ApiResult(ok=False, status_code=0, error="Network error. Please retry.")

        rate = _extract_rate_limit(response.headers)
        if 200 <= response.status_code < 300:
            try:
                payload = response.json()
            except Exception:
                payload = response.text
            return ApiResult(ok=True, status_code=response.status_code, data=payload, rate_limit=rate)
        error_code = ""
        error_detail: dict[str, Any] = {}
        try:
            body = response.json()
            if isinstance(body, dict):
                raw_detail = body.get("detail")
                if isinstance(raw_detail, dict):
                    error_code = str(raw_detail.get("code") or "")
                    error_detail = raw_detail
        except Exception:
            pass
        return ApiResult(
            ok=False,
            status_code=response.status_code,
            error=_friendly_error(response),
            error_code=error_code,
            error_detail=error_detail,
            rate_limit=rate,
        )

    # ------------------------------------------------------------------
    # Health
    # ------------------------------------------------------------------
    async def health_live(self) -> ApiResult:
        return await self._request("GET", "/health/live", auth=False, timeout=10.0)

    async def health_ready(self) -> ApiResult:
        return await self._request("GET", "/health/ready", auth=True, timeout=12.0)

    # ------------------------------------------------------------------
    # Supabase Auth & OAuth PKCE
    # ------------------------------------------------------------------
    async def auth_config(self) -> ApiResult:
        return await self._request("GET", "/v1/auth/config", auth=False, timeout=10.0)

    async def auth_me(self) -> ApiResult:
        return await self._request("GET", "/v1/auth/me", auth=True, timeout=12.0)

    async def auth_signup(self, *, email: str, password: str, display_name: str) -> ApiResult:
        return await self._request(
            "POST",
            "/v1/auth/signup",
            auth=False,
            json={"email": email, "password": password, "display_name": display_name},
            timeout=25.0,
        )

    async def auth_login(self, *, email: str, password: str) -> ApiResult:
        return await self._request(
            "POST",
            "/v1/auth/login",
            auth=False,
            json={"email": email, "password": password},
            timeout=25.0,
        )

    async def auth_refresh(self, refresh_token: str) -> ApiResult:
        return await self._request(
            "POST",
            "/v1/auth/refresh",
            auth=False,
            json={"refresh_token": refresh_token},
            timeout=20.0,
        )

    async def auth_logout(self) -> ApiResult:
        return await self._request("POST", "/v1/auth/logout", auth=True, timeout=15.0)

    async def oauth_authorize_url(self, provider: str) -> ApiResult:
        return await self._request("GET", f"/v1/auth/oauth/{provider}/url", auth=False, timeout=15.0)

    async def oauth_exchange(self, provider: str, *, auth_code: str, code_verifier: str) -> ApiResult:
        return await self._request(
            "POST",
            f"/v1/auth/oauth/{provider}/exchange",
            auth=False,
            json={"auth_code": auth_code, "code_verifier": code_verifier},
            timeout=25.0,
        )

    # ------------------------------------------------------------------
    # Documents, Preview, Transcript, Trash, Retrieval Toggle
    # ------------------------------------------------------------------
    async def list_documents(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        include_deleted: bool = False,
        only_deleted: bool = False,
        search: str = "",
        state: str = "all",
        include_meta: bool = False,
    ) -> ApiResult:
        params: dict[str, Any] = {
            "limit": limit,
            "offset": offset,
            "include_deleted": str(include_deleted).lower(),
            "only_deleted": str(only_deleted).lower(),
            "include_meta": str(include_meta).lower(),
        }
        clean_state = (state or "all").strip().lower()
        if clean_state in {"all", "ready", "pending", "failed"}:
            params["state"] = clean_state
        clean_search = (search or "").strip()
        if clean_search:
            params["search"] = clean_search
        return await self._request(
            "GET",
            "/v1/documents",
            params=params,
            timeout=20.0,
        )

    async def create_selection_token(
        self,
        *,
        view: str,
        search: str = "",
        state: str = "all",
    ) -> ApiResult:
        return await self._request(
            "POST",
            "/v1/documents/selection-token",
            json={"view": view, "search": (search or "").strip(), "state": state or "all"},
            timeout=15.0,
        )

    async def bulk_delete_documents(
        self,
        *,
        action: str,
        selection: dict[str, Any],
        idempotency_key: str,
        confirmed_count: int | None = None,
    ) -> ApiResult:
        payload: dict[str, Any] = {"action": action, "selection": selection}
        if confirmed_count is not None and confirmed_count >= 1:
            payload["confirmed_count"] = int(confirmed_count)
        return await self._request(
            "POST",
            "/v1/documents/bulk-delete",
            json=payload,
            headers={"Idempotency-Key": idempotency_key},
            timeout=30.0,
        )

    async def list_bulk_operations(self, *, limit: int = 10) -> ApiResult:
        return await self._request(
            "GET",
            "/v1/documents/bulk-operations",
            params={"limit": limit},
            timeout=15.0,
        )

    async def get_bulk_operation(self, operation_id: str) -> ApiResult:
        return await self._request(
            "GET",
            f"/v1/documents/bulk-operations/{operation_id}",
            timeout=15.0,
        )

    async def list_bulk_operation_items(
        self,
        operation_id: str,
        *,
        state: str = "failed",
        limit: int = 50,
        after_document_id: str | None = None,
    ) -> ApiResult:
        params: dict[str, Any] = {"state": state, "limit": limit}
        if after_document_id:
            params["after_document_id"] = after_document_id
        return await self._request(
            "GET",
            f"/v1/documents/bulk-operations/{operation_id}/items",
            params=params,
            timeout=15.0,
        )

    async def retry_bulk_operation(self, operation_id: str) -> ApiResult:
        return await self._request(
            "POST",
            f"/v1/documents/bulk-operations/{operation_id}/retry",
            timeout=20.0,
        )

    async def update_document_classification(
        self,
        document_id: str,
        *,
        classification: str,
        public_approved: bool = False,
    ) -> ApiResult:
        return await self._request(
            "PATCH",
            f"/v1/documents/{document_id}/classification",
            json={"classification": classification, "public_approved": public_approved},
            timeout=15.0,
        )

    async def document_summary(self) -> ApiResult:
        return await self._request("GET", "/v1/documents/summary", timeout=15.0)

    async def document_limits(self) -> ApiResult:
        return await self._request("GET", "/v1/documents/limits", timeout=10.0)

    async def get_document(self, document_id: str) -> ApiResult:
        return await self._request("GET", f"/v1/documents/{document_id}", timeout=15.0)

    async def get_document_preview_url(self, document_id: str) -> ApiResult:
        return await self._request("GET", f"/v1/documents/{document_id}/preview-url", timeout=15.0)

    async def get_document_transcript(self, document_id: str) -> ApiResult:
        return await self._request("GET", f"/v1/documents/{document_id}/transcript", timeout=20.0)

    async def get_document_assets(self, document_id: str) -> ApiResult:
        return await self._request("GET", f"/v1/documents/{document_id}/assets", timeout=20.0)

    async def set_document_retrieval(self, document_id: str, enabled: bool) -> ApiResult:
        return await self._request(
            "PATCH",
            f"/v1/documents/{document_id}/retrieval",
            json={"retrieval_enabled": enabled},
            timeout=15.0,
        )

    async def soft_delete_document(self, document_id: str) -> ApiResult:
        return await self._request("DELETE", f"/v1/documents/{document_id}", timeout=15.0)

    async def restore_document(self, document_id: str) -> ApiResult:
        return await self._request("POST", f"/v1/documents/{document_id}/restore", timeout=15.0)

    async def purge_document(self, document_id: str, *, force: bool = False) -> ApiResult:
        return await self._request(
            "DELETE",
            f"/v1/documents/{document_id}/permanent",
            params={"force": str(force).lower()},
            timeout=30.0,
        )

    async def upload_document(
        self,
        *,
        filename: str,
        content: Path,
        content_type: str,
        process_images: bool,
        chunk_size: int,
        chunk_overlap: int,
        oversize_mode: str = "reject",
    ) -> ApiResult:
        with content.open("rb") as stream:
            return await self._request(
                "POST",
                "/v1/documents",
                files={"file": (filename, stream, content_type or "application/octet-stream")},
                data={
                    "process_images": str(process_images).lower(),
                    "chunk_size": str(chunk_size),
                    "chunk_overlap": str(chunk_overlap),
                    "oversize_mode": oversize_mode,
                },
                timeout=180.0,
            )

    async def ingest_youtube(
        self,
        *,
        video_id: str,
        process_images: bool,
        chunk_size: int,
        chunk_overlap: int,
    ) -> ApiResult:
        return await self._request(
            "POST",
            "/v1/documents/youtube",
            json={
                "video_id": video_id,
                "process_images": process_images,
                "chunk_size": chunk_size,
                "chunk_overlap": chunk_overlap,
            },
            timeout=30.0,
        )

    async def get_job(self, job_id: str) -> ApiResult:
        return await self._request("GET", f"/v1/jobs/{job_id}", timeout=15.0)

    async def retry_job(self, job_id: str) -> ApiResult:
        return await self._request("POST", f"/v1/jobs/{job_id}/retry", timeout=20.0)

    async def retrieve(
        self, *, question: str, document_ids: list[str], k: int, thread_id: str | None = None
    ) -> ApiResult:
        payload: dict[str, Any] = {"question": question, "document_ids": document_ids, "k": k}
        if thread_id:
            payload["thread_id"] = thread_id
        return await self._request("POST", "/v1/retrieve", json=payload, timeout=60.0)

    async def ask(
        self, *, question: str, document_ids: list[str], k: int, thread_id: str | None = None
    ) -> ApiResult:
        payload: dict[str, Any] = {"question": question, "document_ids": document_ids, "k": k}
        if thread_id:
            payload["thread_id"] = thread_id
        return await self._request("POST", "/v1/answers", json=payload, timeout=130.0)

    # ------------------------------------------------------------------
    # DB-persisted Chat History (list, create, update/pin, duplicate, delete)
    # ------------------------------------------------------------------
    async def list_chat_threads(self, *, limit: int = 100) -> ApiResult:
        return await self._request("GET", "/v1/chats", params={"limit": limit}, timeout=15.0)

    async def create_chat_thread(self, title: str = "New chat") -> ApiResult:
        return await self._request("POST", "/v1/chats", json={"title": title}, timeout=15.0)

    async def get_chat_thread(self, thread_id: str) -> ApiResult:
        return await self._request("GET", f"/v1/chats/{thread_id}", timeout=20.0)

    async def update_chat_thread(
        self, thread_id: str, *, title: str | None = None, is_pinned: bool | None = None
    ) -> ApiResult:
        payload: dict[str, Any] = {}
        if title is not None:
            payload["title"] = title
        if is_pinned is not None:
            payload["is_pinned"] = is_pinned
        return await self._request("PATCH", f"/v1/chats/{thread_id}", json=payload, timeout=15.0)

    async def duplicate_chat_thread(self, thread_id: str) -> ApiResult:
        return await self._request("POST", f"/v1/chats/{thread_id}/duplicate", timeout=20.0)

    async def delete_chat_thread(self, thread_id: str) -> ApiResult:
        return await self._request("DELETE", f"/v1/chats/{thread_id}", timeout=15.0)

    async def append_chat_message(
        self,
        thread_id: str,
        *,
        role: str,
        content: str,
        mode: str = "answers",
        error: str = "",
        sources: list[dict] | None = None,
        assets: list[dict] | None = None,
        source_provenance: list[dict] | None = None,
        auto_title: str | None = None,
    ) -> ApiResult:
        payload: dict[str, Any] = {
            "role": role,
            "content": content,
            "mode": mode,
            "error": error,
            "sources": sources or [],
            "assets": assets or [],
        }
        if source_provenance:
            payload["source_provenance"] = source_provenance
        if auto_title:
            payload["auto_title"] = auto_title
        return await self._request("POST", f"/v1/chats/{thread_id}/messages", json=payload, timeout=20.0)

    async def update_chat_message(
        self,
        thread_id: str,
        message_id: str,
        *,
        content: str | None = None,
        feedback: str | None = None,
        error: str | None = None,
        sources: list[dict] | None = None,
    ) -> ApiResult:
        payload: dict[str, Any] = {}
        if content is not None:
            payload["content"] = content
        if feedback is not None:
            payload["feedback"] = feedback
        if error is not None:
            payload["error"] = error
        if sources is not None:
            payload["sources"] = sources
        return await self._request(
            "PATCH",
            f"/v1/chats/{thread_id}/messages/{message_id}",
            json=payload,
            timeout=15.0,
        )

    async def rewind_chat_thread(
        self,
        thread_id: str,
        *,
        from_ordinal: int,
        include_ordinal: bool = False,
    ) -> ApiResult:
        return await self._request(
            "POST",
            f"/v1/chats/{thread_id}/rewind",
            json={"from_ordinal": from_ordinal, "include_ordinal": include_ordinal},
            timeout=15.0,
        )

    # ------------------------------------------------------------------
    # Centrally Managed Embeddable Widgets
    # ------------------------------------------------------------------
    async def list_widgets(self, *, include_archived: bool = False) -> ApiResult:
        return await self._request(
            "GET",
            "/v1/widgets",
            params={"include_archived": str(include_archived).lower()},
            timeout=15.0,
        )

    async def create_widget(self, payload: dict[str, Any]) -> ApiResult:
        return await self._request("POST", "/v1/widgets", json=payload, timeout=20.0)

    async def get_widget(self, widget_id: str) -> ApiResult:
        return await self._request("GET", f"/v1/widgets/{widget_id}", timeout=15.0)

    async def update_widget(self, widget_id: str, payload: dict[str, Any]) -> ApiResult:
        return await self._request("PATCH", f"/v1/widgets/{widget_id}", json=payload, timeout=20.0)

    async def publish_widget(self, widget_id: str) -> ApiResult:
        return await self._request("POST", f"/v1/widgets/{widget_id}/publish", timeout=20.0)

    async def list_widget_versions(self, widget_id: str) -> ApiResult:
        return await self._request("GET", f"/v1/widgets/{widget_id}/versions", timeout=15.0)

    async def rollback_widget(self, widget_id: str, version: int, *, also_update_draft: bool = True) -> ApiResult:
        return await self._request(
            "POST",
            f"/v1/widgets/{widget_id}/rollback",
            json={"version": version, "also_update_draft": also_update_draft},
            timeout=20.0,
        )

    async def enable_widget(self, widget_id: str) -> ApiResult:
        return await self._request("POST", f"/v1/widgets/{widget_id}/enable", timeout=15.0)

    async def disable_widget(self, widget_id: str) -> ApiResult:
        return await self._request("POST", f"/v1/widgets/{widget_id}/disable", timeout=15.0)

    async def revoke_widget(self, widget_id: str) -> ApiResult:
        return await self._request("POST", f"/v1/widgets/{widget_id}/revoke", timeout=15.0)

    async def delete_widget(self, widget_id: str, *, permanent: bool = False) -> ApiResult:
        return await self._request(
            "DELETE",
            f"/v1/widgets/{widget_id}",
            params={"permanent": str(permanent).lower()},
            timeout=20.0,
        )

    async def get_widget_analytics(self, widget_id: str) -> ApiResult:
        return await self._request("GET", f"/v1/widgets/{widget_id}/analytics", timeout=15.0)

    async def add_widget_origin(self, widget_id: str, *, origin: str, label: str = "") -> ApiResult:
        return await self._request(
            "POST",
            f"/v1/widgets/{widget_id}/origins",
            json={"origin": origin, "label": label},
            timeout=15.0,
        )

    async def update_widget_origin(
        self, widget_id: str, origin_id: str, *, is_enabled: bool | None = None, label: str | None = None
    ) -> ApiResult:
        payload: dict[str, Any] = {}
        if is_enabled is not None:
            payload["is_enabled"] = is_enabled
        if label is not None:
            payload["label"] = label
        return await self._request(
            "PATCH", f"/v1/widgets/{widget_id}/origins/{origin_id}", json=payload, timeout=15.0
        )

    async def delete_widget_origin(self, widget_id: str, origin_id: str) -> ApiResult:
        return await self._request("DELETE", f"/v1/widgets/{widget_id}/origins/{origin_id}", timeout=15.0)
