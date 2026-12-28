"""Central Reflex application state: Supabase Auth, rotating sessions, isolated Documents/Jobs/Chat/Settings."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
import re
import tempfile
import time
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import reflex as rx

from rag_studio.api_client import (
    ApiResult,
    DOCUMENT_FORMATS,
    IMAGE_FORMATS,
    RagBackendClient,
    SUPPORTED_FORMATS,
    TEXT_FORMATS,
)

YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_FRONTEND_ROOT = Path(__file__).resolve().parents[1]
_MAX_FRONTEND_UPLOAD_BYTES = 10 * 1024 * 1024  # Matches Cloudinary Free-tier cap (10 MiB); synced from /v1/documents/limits
_MAX_FRONTEND_RAW_SPLIT_BYTES = 50 * 1024 * 1024  # Hard cap for user-confirmed split / RAG-only uploads (50 MiB)
_PENDING_OVERSIZE_DIR = Path(tempfile.gettempdir()) / "rag_studio_pending_uploads"
_PENDING_OVERSIZE_UPLOADS: dict[str, dict] = {}
_PENDING_TTL_SEC = 600
_REFRESH_LOCKS: dict[str, asyncio.Lock] = {}


def _cleanup_stale_pending_uploads() -> None:
    now = time.monotonic()
    stale_keys = [k for k, v in _PENDING_OVERSIZE_UPLOADS.items() if now - v.get("created_at", 0) > _PENDING_TTL_SEC]
    for key in stale_keys:
        entry = _PENDING_OVERSIZE_UPLOADS.pop(key, None)
        if entry and entry.get("path"):
            Path(entry["path"]).unlink(missing_ok=True)


def _get_refresh_lock(token_key: str) -> asyncio.Lock:
    lock = _REFRESH_LOCKS.get(token_key)
    if lock is None:
        lock = asyncio.Lock()
        _REFRESH_LOCKS[token_key] = lock
    return lock


def _read_env_key(path: Path, key_name: str) -> str:
    if not path.is_file():
        return ""
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k = k.strip()
        if k.startswith("export "):
            k = k[7:].strip()
        if k == key_name:
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                v = v[1:-1]
            return v
    return ""


def _load_backend_url() -> str:
    env_val = os.getenv("RAG_BACKEND_URL", "").strip()
    if env_val:
        return env_val
    return _read_env_key(_FRONTEND_ROOT / ".env", "RAG_BACKEND_URL").strip() or "http://127.0.0.1:8000"


DEFAULT_BACKEND_URL = _load_backend_url()

BACKEND_ENV_TEMPLATE = """FRONTEND_BASE_URL=http://localhost:3000
OAUTH_ENABLED_PROVIDERS=google,github
STORAGE_BACKEND=cloudinary
GEMINI_MODEL=gemini-2.5-flash
MAX_UPLOAD_BYTES=104857600
DB_POOL_MIN_SIZE=1
DB_POOL_MAX_SIZE=6
RETRIEVE_CONCURRENCY=4
ANSWER_CONCURRENCY=2
TRUST_PROXY_HEADERS=false
RATE_LIMIT_ENABLED=true
RATE_LIMIT_BACKEND=redis
RATE_LIMIT_DEFAULT_CAPACITY=60
RATE_LIMIT_DEFAULT_REFILL_PER_SEC=1.0
RATE_LIMIT_EXPENSIVE_CAPACITY=15
RATE_LIMIT_EXPENSIVE_REFILL_PER_SEC=0.25
RATE_LIMIT_AUTH_CAPACITY=12
RATE_LIMIT_AUTH_REFILL_PER_SEC=0.2
RATE_LIMIT_HEALTH_CAPACITY=120
RATE_LIMIT_HEALTH_REFILL_PER_SEC=2.0"""


def _extract_youtube_id(raw: str) -> str:
    text = (raw or "").strip()
    if YOUTUBE_ID_RE.match(text):
        return text
    try:
        parsed = urlparse(text)
    except Exception:
        return ""
    host = (parsed.hostname or "").lower()
    if host in {"youtu.be", "www.youtu.be"}:
        candidate = parsed.path.strip("/").split("/")[0]
        return candidate if YOUTUBE_ID_RE.match(candidate) else ""
    if "youtube.com" in host:
        qs = parse_qs(parsed.query)
        if "v" in qs and YOUTUBE_ID_RE.match(qs["v"][0]):
            return qs["v"][0]
        parts = [p for p in parsed.path.split("/") if p]
        for idx, part in enumerate(parts):
            if part in {"embed", "shorts", "live"} and idx + 1 < len(parts):
                candidate = parts[idx + 1]
                return candidate if YOUTUBE_ID_RE.match(candidate) else ""
    return ""


def _fmt_timestamp(raw: object) -> str:
    if not raw:
        return "—"
    return str(raw).replace("T", " ").replace("Z", " UTC")[:19]


def _stage_to_step(stage: str, state: str) -> int:
    if state == "succeeded" or stage == "complete":
        return 8
    if state == "queued":
        return 0
    return {"queued": 0, "starting": 1, "storing": 2, "parsing": 3, "transcript": 3,
            "screening": 4, "chunking": 5, "embedding": 6, "publishing": 7}.get(stage, 0)


@dataclass
class PreviewPartItem:
    part: int = 1
    page_start: int = 1
    page_end: int = 1
    label: str = ""
    url: str = ""
    size_mb: str = ""


@dataclass
class DocumentItem:
    id: str = ""
    name: str = ""
    source_type: str = "file"
    state: str = "pending"
    cloud_public_id: str = ""
    storage_mode: str = "single"
    part_count: int = 0
    chunk_count: int = 0
    retrieval_enabled: bool = True
    deleted_at: str = ""
    created_at: str = ""
    process_images: bool = False
    chunk_size: int = 1000
    chunk_overlap: int = 200
    options_json: str = "{}"


@dataclass
class JobItem:
    id: str = ""
    document_id: str = ""
    document_name: str = ""
    cloud_public_id: str = ""
    state: str = "queued"
    stage: str = "queued"
    progress: int = 0
    attempts: int = 0
    error: str = ""
    heartbeat_at: str = "—"
    dispatched_at: str = "—"
    available_at: str = "—"
    created_at: str = "—"
    updated_at: str = "—"
    step_index: int = 0
    activity: str = "Waiting for dispatch"
    detail: str = ""
    work_count: str = ""
    elapsed: str = "0m 0s"
    stage_elapsed: str = "0m 0s"
    heartbeat_age: str = "Not started"


@dataclass
class SourceCitation:
    index: int = 1
    document_id: str = ""
    source_name: str = ""
    ordinal: int = 0
    content: str = ""
    distance: str = "0.000"
    page_label: str = ""
    content_type: str = ""
    metadata_json: str = "{}"


@dataclass
class SourceGroup:
    index: int = 1
    document_id: str = ""
    source_name: str = ""
    source_type: str = "file"
    excerpt_count: int = 1
    best_distance: str = "0.000"
    excerpts: list[SourceCitation] = field(default_factory=list)


@dataclass
class ChatMessage:
    id: str = ""
    ordinal: int = 0
    role: str = "user"
    content: str = ""
    created_at: str = ""
    mode: str = "answers"
    error: str = ""
    feedback: str = ""
    show_citations: bool = False
    is_typing: bool = False
    rewritten_query: str = ""
    thought_steps: list[str] = field(default_factory=list)
    show_thought: bool = False
    sources: list[SourceCitation] = field(default_factory=list)
    unique_sources: list[SourceGroup] = field(default_factory=list)


@dataclass
class ChatThread:
    id: str = ""
    title: str = "New chat"
    is_pinned: bool = False
    updated_at: str = ""
    message_count: int = 0


@dataclass
class RequestMarker:
    msg_id: str = ""
    index: int = 1
    total: int = 1
    question: str = ""
    answer_preview: str = ""
    created_at: str = ""
    is_latest: bool = False


def _doc_from_dict(row: dict) -> DocumentItem:
    options = row.get("options") or {}
    if not isinstance(options, dict):
        options = {}
    parts = row.get("storage_parts") or []
    return DocumentItem(
        id=str(row.get("id", "")),
        name=str(row.get("name", "Untitled")),
        source_type=str(row.get("source_type", "file")),
        state=str(row.get("state", "pending")),
        cloud_public_id=str(row.get("cloud_public_id") or ""),
        storage_mode=str(row.get("storage_mode") or "single"),
        part_count=len(parts) if isinstance(parts, list) else 0,
        chunk_count=int(row.get("chunk_count") or 0),
        retrieval_enabled=bool(row.get("retrieval_enabled", True)),
        deleted_at=_fmt_timestamp(row.get("deleted_at")) if row.get("deleted_at") else "",
        created_at=_fmt_timestamp(row.get("created_at")),
        process_images=bool(options.get("process_images", False)),
        chunk_size=int(options.get("chunk_size", 1000)),
        chunk_overlap=int(options.get("chunk_overlap", 200)),
        options_json=json.dumps(options, indent=2),
    )


def _job_from_dict(row: dict) -> JobItem:
    state = str(row.get("state", "queued"))
    stage = "queued" if state == "queued" else str(row.get("stage", "queued"))
    detail = row.get("progress_detail") or {}
    messages = {
        "queued": "Your upload is saved. Waiting jobs start when a worker is available; a large document may be ahead of this one.",
        "starting": "Worker assigned; loading processing libraries",
        "storing": "Validating and storing the original document",
        "parsing": "Extracting text, tables and OCR",
        "transcript": "Fetching the video transcript",
        "screening": "Checking extracted content before indexing",
        "chunking": "Splitting content into searchable chunks",
        "embedding": "Creating searchable vectors",
        "publishing": "Saving vectors and making the document searchable",
        "complete": "Document is ready to search and chat",
    }
    def duration(seconds):
        seconds = max(0, int(seconds or 0))
        return f"{seconds // 60}m {seconds % 60}s"
    total = int(detail.get("total") or 0) if state == "running" else 0
    return JobItem(
        id=str(row.get("id", "")),
        document_id=str(row.get("document_id", "")),
        document_name=str(row.get("document_name") or ""),
        cloud_public_id=str(row.get("cloud_public_id") or ""),
        state=state,
        stage=stage,
        progress=0 if state == "queued" else int(row.get("progress") or 0),
        attempts=int(row.get("attempts") or 0),
        error=str(row.get("error") or ""),
        heartbeat_at=_fmt_timestamp(row.get("heartbeat_at")),
        dispatched_at=_fmt_timestamp(row.get("dispatched_at")),
        available_at=_fmt_timestamp(row.get("available_at")),
        created_at=_fmt_timestamp(row.get("created_at")),
        updated_at=_fmt_timestamp(row.get("updated_at")),
        step_index=_stage_to_step(stage, state),
        activity=str(row.get("activity") or state.title()),
        detail=str(detail.get("message") or messages.get(stage, "Processing document")) if state == "running" else messages.get(stage, "Processing stopped"),
        work_count=f"{int(detail.get('completed') or 0):,} / {total:,} {detail.get('unit') or 'items'}" if total else "",
        elapsed=duration(row.get("elapsed_seconds")),
        stage_elapsed=duration(row.get("stage_elapsed_seconds")),
        heartbeat_age=f"{int(row.get('heartbeat_age_seconds') or 0)}s ago" if row.get("heartbeat_at") else "Not started",
    )


def _citation_from_dict(idx: int, row: dict) -> SourceCitation:
    meta = row.get("metadata") or {}
    if not isinstance(meta, dict):
        meta = {}
    doc_id = str(row.get("document_id", ""))
    source_name = str(meta.get("source") or doc_id[:8])
    parts = []
    if meta.get("page") is not None:
        parts.append(f"p.{meta['page']}")
    if meta.get("figure") is not None:
        parts.append(f"fig.{meta['figure']}")
    dist = float(row.get("distance") or 0.0)
    return SourceCitation(
        index=idx,
        document_id=doc_id,
        source_name=source_name,
        ordinal=int(row.get("ordinal") or 0),
        content=str(row.get("content", "")),
        distance=f"{dist:.3f}",
        page_label=" · ".join(parts),
        content_type=str(meta.get("content_type") or ""),
        metadata_json=json.dumps(meta, indent=2),
    )


def _group_sources(citations: list[SourceCitation]) -> list[SourceGroup]:
    """Group retrieved chunk excerpts into unique source files/documents."""
    grouped: dict[str, list[SourceCitation]] = {}
    order: list[str] = []
    for c in citations:
        key = c.document_id or c.source_name
        if not key:
            continue
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append(c)
    out: list[SourceGroup] = []
    for idx, key in enumerate(order, start=1):
        excerpts = grouped[key]
        first = excerpts[0]
        try:
            best_d = min(float(e.distance or 0.0) for e in excerpts)
        except ValueError:
            best_d = 0.0
        name_lower = (first.source_name or "").lower()
        stype = "youtube" if ("youtube" in name_lower or "watch?v=" in name_lower or first.content_type == "transcript") else "file"
        out.append(
            SourceGroup(
                index=idx,
                document_id=first.document_id,
                source_name=first.source_name,
                source_type=stype,
                excerpt_count=len(excerpts),
                best_distance=f"{best_d:.3f}",
                excerpts=excerpts,
            )
        )
    return out


def _clone_message(m: ChatMessage, **overrides) -> ChatMessage:
    return ChatMessage(
        id=overrides.get("id", m.id),
        ordinal=overrides.get("ordinal", m.ordinal),
        role=overrides.get("role", m.role),
        content=overrides.get("content", m.content),
        created_at=overrides.get("created_at", m.created_at),
        mode=overrides.get("mode", m.mode),
        error=overrides.get("error", m.error),
        feedback=overrides.get("feedback", m.feedback),
        show_citations=overrides.get("show_citations", m.show_citations),
        is_typing=overrides.get("is_typing", m.is_typing),
        rewritten_query=overrides.get("rewritten_query", m.rewritten_query),
        thought_steps=overrides.get("thought_steps", m.thought_steps),
        show_thought=overrides.get("show_thought", m.show_thought),
        sources=overrides.get("sources", m.sources),
        unique_sources=overrides.get("unique_sources", m.unique_sources),
    )


def _message_from_dict(row: dict) -> ChatMessage:
    raw_sources = row.get("sources") or []
    citations = [_citation_from_dict(i + 1, s) for i, s in enumerate(raw_sources) if isinstance(s, dict)]
    return ChatMessage(
        id=str(row.get("id", "")),
        ordinal=int(row.get("ordinal") or 0),
        role=str(row.get("role", "user")),
        content=str(row.get("content", "")),
        created_at=_fmt_timestamp(row.get("created_at")),
        mode=str(row.get("mode", "answers")),
        error=str(row.get("error") or ""),
        feedback=str(row.get("feedback") or ""),
        show_citations=False,
        is_typing=False,
        sources=citations,
        unique_sources=_group_sources(citations),
    )


def _thread_from_dict(row: dict) -> ChatThread:
    return ChatThread(
        id=str(row.get("id", "")),
        title=str(row.get("title") or "New chat"),
        is_pinned=bool(row.get("is_pinned", False)),
        updated_at=_fmt_timestamp(row.get("updated_at")),
        message_count=int(row.get("message_count") or 0),
    )


class AppState(rx.State):
    # ------------------------------------------------------------------
    # Dynamic route helpers
    # ------------------------------------------------------------------
    def _extract_route_document_id(self) -> str:
        path = (self.router.url.path or "").strip("/")
        parts = [p for p in path.split("/") if p]
        if len(parts) == 2 and parts[0] == "documents" and parts[1] not in {"upload", "youtube", "jobs"}:
            return parts[1]
        query = self.router.url.query_parameters or {}
        if "document_id" in query:
            return str(query["document_id"])
        return self.active_document.id

    def _extract_route_job_id(self) -> str:
        path = (self.router.url.path or "").strip("/")
        parts = [p for p in path.split("/") if p]
        if len(parts) >= 3 and parts[0] == "documents" and parts[1] == "jobs":
            return parts[2]
        query = self.router.url.query_parameters or {}
        if "job_id" in query:
            return str(query["job_id"])
        return self.active_job.id

    # ------------------------------------------------------------------
    # Supabase Auth & Rotating Session state
    # ------------------------------------------------------------------
    # Server-controlled backend URL (never persisted in browser LocalStorage to prevent SSRF/token exfiltration).
    backend_url: str = DEFAULT_BACKEND_URL
    access_token: str = rx.LocalStorage("", name="rag_access_token")
    refresh_token: str = rx.LocalStorage("", name="rag_refresh_token")

    user_id: str = ""
    user_email: str = ""
    user_name: str = ""
    user_avatar: str = ""
    user_provider: str = ""

    supabase_configured: bool = True
    enabled_oauth_providers: list[str] = ["google", "github"]
    pending_oauth_provider: str = rx.LocalStorage("", name="rag_oauth_provider")
    pending_code_verifier: str = rx.LocalStorage("", name="rag_oauth_verifier")

    login_email: str = ""
    login_password: str = ""
    signup_name: str = ""
    signup_email: str = ""
    signup_password: str = ""
    signup_confirm_password: str = ""
    show_auth_password: bool = False
    auth_loading: bool = False
    oauth_loading_provider: str = ""
    auth_error: str = ""
    auth_notice: str = ""

    # ------------------------------------------------------------------
    # Settings (persisted in browser localStorage)
    # ------------------------------------------------------------------
    pref_process_images: str = rx.LocalStorage("false", name="rag_pref_process_images")
    pref_answer_depth: str = rx.LocalStorage("5", name="rag_pref_answer_depth")
    pref_query_mode: str = rx.LocalStorage("answers", name="rag_pref_query_mode")
    pref_auto_select_docs: str = rx.LocalStorage("true", name="rag_pref_auto_select_docs")
    pref_typewriter: str = rx.LocalStorage("true", name="rag_pref_typewriter")

    settings_tab: str = "connection"
    default_process_images: bool = False
    default_chunk_size: int = 1000
    default_chunk_overlap: int = 200
    default_k: int = 5
    default_query_mode: str = "answers"
    auto_select_ready_docs: bool = True
    show_distances: bool = True
    poll_interval_sec: int = 2
    typewriter_enabled: bool = True

    live_status: str = "unknown"
    ready_status: str = "unknown"
    live_detail: str = "Not checked yet"
    ready_detail: str = "Not checked yet"
    checking_health: bool = False

    rl_limit: str = "—"
    rl_remaining: str = "—"
    rl_reset: str = "—"
    rl_policy: str = "—"
    rl_retry_after: str = ""

    mobile_nav_open: bool = False
    sidebar_widgets_open: bool = True
    sidebar_chats_open: bool = True

    # ------------------------------------------------------------------
    # Documents, Trash, Preview, Jobs
    # ------------------------------------------------------------------
    documents: list[DocumentItem] = []
    chat_source_options: list[DocumentItem] = []
    docs_summary_total: int = 0
    docs_summary_ready: int = 0
    docs_summary_pending: int = 0
    docs_summary_failed: int = 0
    docs_view_mode: str = "active"
    docs_loading: bool = False
    docs_error: str = ""
    docs_limit: int = 20
    docs_offset: int = 0
    docs_has_more: bool = False
    docs_search: str = ""
    docs_state_filter: str = "all"

    confirm_trash_open: bool = False
    confirm_trash_id: str = ""
    confirm_trash_name: str = ""
    confirm_purge_open: bool = False
    confirm_purge_id: str = ""
    confirm_purge_name: str = ""
    confirm_purge_chunks: int = 0

    recent_jobs: list[JobItem] = []
    active_document: DocumentItem = DocumentItem()
    doc_detail_loading: bool = False
    doc_detail_error: str = ""

    preview_url: str = ""
    preview_embed_url: str = ""
    preview_kind: str = ""
    preview_parts: list[PreviewPartItem] = []
    preview_active_part: int = 1
    preview_loading: bool = False
    preview_error: str = ""

    youtube_preview_tab: str = "video"
    transcript_text: str = ""
    transcript_chunks: list[SourceCitation] = []
    transcript_loading: bool = False
    transcript_error: str = ""

    active_job: JobItem = JobItem()
    job_loading: bool = False
    job_error: str = ""
    job_retrying: bool = False
    polling_active: bool = False
    polling_job_id: str = ""
    poll_generation: int = 0

    upload_process_images: bool = False
    upload_chunk_size: int = 1000
    upload_chunk_overlap: int = 200
    upload_advanced_open: bool = False
    uploading: bool = False
    upload_error: str = ""
    upload_max_bytes: int = _MAX_FRONTEND_UPLOAD_BYTES
    upload_max_raw_split_bytes: int = _MAX_FRONTEND_RAW_SPLIT_BYTES
    upload_storage_backend: str = "cloudinary"

    oversize_dialog_open: bool = False
    oversize_token: str = ""
    oversize_filename: str = ""
    oversize_size_mb: str = ""
    oversize_is_pdf: bool = False
    oversize_est_parts: int = 2
    oversize_process_images: bool = False
    oversize_chunk_size: int = 1000
    oversize_chunk_overlap: int = 200

    doc_tech_details_open: bool = False

    youtube_input: str = ""
    youtube_process_images: bool = False
    youtube_chunk_size: int = 1000
    youtube_chunk_overlap: int = 200
    youtube_submitting: bool = False
    youtube_error: str = ""

    # ------------------------------------------------------------------
    # DB-Persisted Chat Studio
    # ------------------------------------------------------------------
    threads: list[ChatThread] = []
    chat_search: str = ""
    chats_drawer_open: bool = False
    active_thread_id: str = ""
    active_messages: list[ChatMessage] = []
    chats_loading: bool = False

    # Shared chat-management dialogs (avoids Radix trigger nesting inside rx.foreach)
    rename_chat_open: bool = False
    rename_chat_id: str = ""
    rename_chat_title: str = ""

    delete_chat_open: bool = False
    delete_chat_id: str = ""
    delete_chat_title: str = ""

    chat_input: str = ""
    selected_doc_ids: list[str] = []
    query_k: int = 4
    query_mode: str = "answers"
    scope_panel_open: bool = False
    source_modal_open: bool = False
    source_search: str = ""

    is_sending: bool = False
    is_thinking: bool = False
    thinking_phase: str = ""
    thinking_steps: list[str] = []
    thinking_open: bool = False
    is_typing: bool = False
    skip_typing_flag: bool = False
    chat_error: str = ""

    editing_message_id: str = ""
    editing_content: str = ""
    citation_modal_open: bool = False
    inspected_citation: SourceCitation = SourceCitation()
    inspected_source_group: SourceGroup = SourceGroup()

    # ------------------------------------------------------------------
    # Client factory, session storage, and silent refresh
    # ------------------------------------------------------------------
    def _client(self) -> RagBackendClient:
        return RagBackendClient(DEFAULT_BACKEND_URL, self.access_token)

    def _record_rate_limit(self, result: ApiResult) -> None:
        rl = result.rate_limit
        if rl.limit != "—":
            self.rl_limit = rl.limit
        if rl.remaining != "—":
            self.rl_remaining = rl.remaining
        if rl.reset != "—":
            self.rl_reset = rl.reset
        if rl.policy != "—":
            self.rl_policy = rl.policy
        self.rl_retry_after = rl.retry_after

    def _apply_session(self, payload: dict) -> None:
        self.access_token = str(payload.get("access_token") or "")
        self.refresh_token = str(payload.get("refresh_token") or "")
        user = payload.get("user") or {}
        if isinstance(user, dict):
            self.user_id = str(user.get("id") or "")
            self.user_email = str(user.get("email") or "")
            self.user_name = str(user.get("display_name") or self.user_email.split("@", 1)[0] or "User")
            self.user_avatar = str(user.get("avatar_url") or "")
            self.user_provider = str(user.get("provider") or "email")

    def _clear_session_and_workspace(self) -> None:
        self.access_token = ""
        self.refresh_token = ""
        self.user_id = ""
        self.user_email = ""
        self.user_name = ""
        self.user_avatar = ""
        self.user_provider = ""
        self.pending_oauth_provider = ""
        self.pending_code_verifier = ""
        self.documents = []
        self.chat_source_options = []
        self.docs_summary_total = 0
        self.docs_summary_ready = 0
        self.docs_summary_pending = 0
        self.docs_summary_failed = 0
        self.recent_jobs = []
        self.active_document = DocumentItem()
        self.active_job = JobItem()
        self.threads = []
        self.active_thread_id = ""
        self.active_messages = []
        self.selected_doc_ids = []
        self.polling_active = False
        self.polling_job_id = ""
        self.poll_generation += 1
        self.chat_input = ""
        self.chat_search = ""
        self.source_search = ""
        self.youtube_input = ""
        self.oversize_dialog_open = False
        self.oversize_token = ""
        self.oversize_filename = ""
        self.rename_chat_open = False
        self.rename_chat_id = ""
        self.rename_chat_title = ""
        self.delete_chat_open = False
        self.delete_chat_id = ""
        self.delete_chat_title = ""
        self.thinking_steps = []
        self.thinking_phase = ""
        self.thinking_open = False
        self.citation_modal_open = False
        self.transcript_text = ""
        self.transcript_chunks = []
        self.preview_url = ""
        self.preview_embed_url = ""
        self.preview_parts = []
        self.preview_active_part = 1
        self.editing_message_id = ""
        self.editing_content = ""
        self.inspected_citation = SourceCitation()
        self.inspected_source_group = SourceGroup()
        self.rl_limit = "—"
        self.rl_remaining = "—"
        self.rl_reset = "—"
        self.rl_policy = "—"
        self.rl_retry_after = ""

    async def _try_refresh_tokens(self) -> bool:
        stale_access = self.access_token
        refresh_tok = self.refresh_token
        if not refresh_tok:
            return False
        lock = _get_refresh_lock(self.router.session.session_id or refresh_tok)
        async with lock:
            # Another concurrent call may already have rotated the token while waiting.
            if self.access_token and self.access_token != stale_access:
                return True
            if not self.refresh_token:
                return False
            res = await RagBackendClient(DEFAULT_BACKEND_URL).auth_refresh(self.refresh_token)
            self._record_rate_limit(res)
            if res.ok and isinstance(res.data, dict) and res.data.get("access_token"):
                self._apply_session(res.data)
                return True
            return False

    async def _ensure_authenticated(self) -> bool:
        """Verify current session (silently refreshing if expired); return False to redirect."""
        if not self.access_token:
            refreshed = await self._try_refresh_tokens()
            if not refreshed:
                self._clear_session_and_workspace()
                return False
        if not self.user_id:
            res = await self._client().auth_me()
            self._record_rate_limit(res)
            if res.status_code == 401 and await self._try_refresh_tokens():
                res = await self._client().auth_me()
                self._record_rate_limit(res)
            if not res.ok:
                self._clear_session_and_workspace()
                return False
            if isinstance(res.data, dict):
                self.user_id = str(res.data.get("id") or "")
                self.user_email = str(res.data.get("email") or "")
                self.user_name = str(res.data.get("display_name") or self.user_email.split("@", 1)[0] or "User")
                self.user_avatar = str(res.data.get("avatar_url") or "")
                self.user_provider = str(res.data.get("provider") or "email")
        return True

    async def _call_authed(self, fn):
        """Run an API call, automatically refreshing the token once on HTTP 401."""
        res = await fn(self._client())
        self._record_rate_limit(res)
        if res.status_code == 401 and await self._try_refresh_tokens():
            res = await fn(self._client())
            self._record_rate_limit(res)
        return res

    # ------------------------------------------------------------------
    # Computed vars
    # ------------------------------------------------------------------
    @rx.var
    def is_authenticated(self) -> bool:
        return bool(self.access_token and self.user_id)

    @rx.var
    def user_initials(self) -> str:
        name = (self.user_name or self.user_email or "U").strip()
        parts = [p[0].upper() for p in name.split() if p]
        return "".join(parts[:2]) or "U"

    @rx.var
    def route_document_id(self) -> str:
        return self._extract_route_document_id()

    @rx.var
    def route_job_id(self) -> str:
        return self._extract_route_job_id()

    @rx.var
    def filtered_documents(self) -> list[DocumentItem]:
        q = self.docs_search.strip().lower()
        out: list[DocumentItem] = []
        for doc in self.documents:
            if self.docs_view_mode == "active" and self.docs_state_filter != "all" and doc.state != self.docs_state_filter:
                continue
            if q and q not in doc.name.lower() and q not in doc.id.lower() and q not in doc.source_type.lower():
                continue
            out.append(doc)
        return out

    @rx.var
    def eligible_chat_documents(self) -> list[DocumentItem]:
        source = self.chat_source_options or self.documents
        return [d for d in source if d.state == "ready" and d.deleted_at == "" and d.retrieval_enabled]

    @rx.var
    def filtered_eligible_documents(self) -> list[DocumentItem]:
        q = self.source_search.strip().lower()
        return [
            d for d in self.eligible_chat_documents
            if not q or q in d.name.lower() or q in d.source_type.lower()
        ]

    @rx.var
    def doc_total_loaded(self) -> int:
        return len(self.documents)

    @rx.var
    def doc_ready_count(self) -> int:
        return sum(1 for d in self.documents if d.state == "ready")

    @rx.var
    def doc_pending_count(self) -> int:
        return sum(1 for d in self.documents if d.state == "pending")

    @rx.var
    def doc_failed_count(self) -> int:
        return sum(1 for d in self.documents if d.state == "failed")

    @rx.var
    def docs_page_number(self) -> int:
        return (self.docs_offset // max(1, self.docs_limit)) + 1

    @rx.var
    def selected_doc_count(self) -> int:
        return len(self.selected_doc_ids)

    @rx.var
    def active_thread_title(self) -> str:
        for t in self.threads:
            if t.id == self.active_thread_id:
                return t.title
        return "New chat"

    @rx.var
    def pinned_threads(self) -> list[ChatThread]:
        q = self.chat_search.strip().lower()
        return [t for t in self.threads if t.is_pinned and (not q or q in t.title.lower())]

    @rx.var
    def unpinned_threads(self) -> list[ChatThread]:
        q = self.chat_search.strip().lower()
        return [t for t in self.threads if (not t.is_pinned) and (not q or q in t.title.lower())]

    @rx.var
    def request_markers(self) -> list[RequestMarker]:
        msgs = self.active_messages
        user_indices = [i for i, m in enumerate(msgs) if m.role == "user"]
        total = len(user_indices)
        markers: list[RequestMarker] = []
        for pos, idx in enumerate(user_indices, start=1):
            um = msgs[idx]
            q_text = " ".join((um.content or "").split())
            if len(q_text) > 78:
                q_text = q_text[:75].rstrip() + "…"
            preview = ""
            if idx + 1 < len(msgs) and msgs[idx + 1].role == "assistant":
                raw = msgs[idx + 1].content or msgs[idx + 1].error or ""
                cleaned = re.sub(r"[#*>`_\[\]]+", "", raw)
                cleaned = " ".join(cleaned.split())
                preview = (cleaned[:120].rstrip() + "…") if len(cleaned) > 120 else cleaned
            markers.append(
                RequestMarker(
                    msg_id=um.id,
                    index=pos,
                    total=total,
                    question=q_text or "Question",
                    answer_preview=preview or "Pending response…",
                    created_at=um.created_at,
                    is_latest=(pos == total),
                )
            )
        return markers

    @rx.var
    def preview_is_pdf(self) -> bool:
        return self.active_document.name.lower().endswith(".pdf")

    @rx.var
    def preview_is_image(self) -> bool:
        return Path(self.active_document.name.lower()).suffix in IMAGE_FORMATS

    @rx.var
    def parsed_youtube_id(self) -> str:
        return _extract_youtube_id(self.youtube_input)

    @rx.var
    def youtube_id_valid(self) -> bool:
        return bool(_extract_youtube_id(self.youtube_input))

    @rx.var
    def upload_overlap_invalid(self) -> bool:
        return self.upload_chunk_overlap >= self.upload_chunk_size

    @rx.var
    def youtube_overlap_invalid(self) -> bool:
        return self.youtube_chunk_overlap >= self.youtube_chunk_size

    @rx.var
    def default_overlap_invalid(self) -> bool:
        return self.default_chunk_overlap >= self.default_chunk_size

    @rx.var
    def supported_formats_text(self) -> str:
        return ", ".join(SUPPORTED_FORMATS)

    @rx.var
    def text_formats_text(self) -> str:
        return ", ".join(TEXT_FORMATS)

    @rx.var
    def document_formats_text(self) -> str:
        return ", ".join(DOCUMENT_FORMATS)

    @rx.var
    def image_formats_text(self) -> str:
        return ", ".join(IMAGE_FORMATS)

    @rx.var
    def backend_env_snippet(self) -> str:
        return BACKEND_ENV_TEMPLATE

    # ------------------------------------------------------------------
    # Simple setters
    # ------------------------------------------------------------------
    def toggle_mobile_nav(self) -> None:
        self.mobile_nav_open = not self.mobile_nav_open

    def set_mobile_nav_open(self, open_val: bool) -> None:
        self.mobile_nav_open = bool(open_val)

    def close_mobile_nav(self) -> None:
        self.mobile_nav_open = False

    def toggle_sidebar_widgets(self) -> None:
        self.sidebar_widgets_open = not self.sidebar_widgets_open

    def toggle_sidebar_chats(self) -> None:
        self.sidebar_chats_open = not self.sidebar_chats_open

    def toggle_upload_advanced(self) -> None:
        self.upload_advanced_open = not self.upload_advanced_open

    def toggle_doc_tech_details(self) -> None:
        self.doc_tech_details_open = not self.doc_tech_details_open

    def set_settings_tab(self, tab: str) -> None:
        self.settings_tab = tab

    def set_backend_url(self, value: str) -> None:
        # Locked to server-side DEFAULT_BACKEND_URL to prevent SSRF/token exfiltration.
        self.backend_url = DEFAULT_BACKEND_URL

    def set_login_email(self, value: str) -> None:
        self.login_email = value

    def set_login_password(self, value: str) -> None:
        self.login_password = value

    def set_signup_name(self, value: str) -> None:
        self.signup_name = value

    def set_signup_email(self, value: str) -> None:
        self.signup_email = value

    def set_signup_password(self, value: str) -> None:
        self.signup_password = value

    def set_signup_confirm_password(self, value: str) -> None:
        self.signup_confirm_password = value

    def toggle_show_auth_password(self) -> None:
        self.show_auth_password = not self.show_auth_password

    def _sync_prefs_from_storage(self) -> None:
        self.default_process_images = (self.pref_process_images or "").lower() == "true"
        try:
            depth = int(self.pref_answer_depth or "5")
        except ValueError:
            depth = 5
        self.default_k = max(1, min(12, depth))
        mode = (self.pref_query_mode or "answers").strip().lower()
        self.default_query_mode = mode if mode in {"answers", "retrieve"} else "answers"
        self.auto_select_ready_docs = (self.pref_auto_select_docs or "true").lower() != "false"
        self.typewriter_enabled = (self.pref_typewriter or "true").lower() != "false"

    def set_default_process_images(self, value: bool) -> None:
        self.default_process_images = bool(value)
        self.pref_process_images = "true" if value else "false"
        self.upload_process_images = bool(value)
        self.youtube_process_images = bool(value)

    def set_default_chunk_size(self, value: list[int | float]) -> None:
        if value:
            self.default_chunk_size = int(value[0])

    def set_default_chunk_overlap(self, value: list[int | float]) -> None:
        if value:
            self.default_chunk_overlap = int(value[0])

    def set_default_k(self, value: list[int | float]) -> None:
        if value:
            depth = max(1, min(12, int(value[0])))
            self.default_k = depth
            self.query_k = depth
            self.pref_answer_depth = str(depth)

    def set_default_query_mode(self, value: str | list[str]) -> None:
        normalized = value[0] if isinstance(value, list) and value else str(value)
        if normalized not in {"answers", "retrieve"}:
            normalized = "answers"
        self.default_query_mode = normalized
        self.query_mode = normalized
        self.pref_query_mode = normalized

    def set_auto_select_ready_docs(self, value: bool) -> None:
        self.auto_select_ready_docs = bool(value)
        self.pref_auto_select_docs = "true" if value else "false"

    def set_show_distances(self, value: bool) -> None:
        self.show_distances = value

    def set_typewriter_enabled(self, value: bool) -> None:
        self.typewriter_enabled = bool(value)
        self.pref_typewriter = "true" if value else "false"

    def set_poll_interval(self, value: str) -> None:
        try:
            self.poll_interval_sec = max(1, min(10, int(value)))
        except ValueError:
            self.poll_interval_sec = 2

    def set_docs_search(self, value: str) -> None:
        self.docs_search = value

    def set_docs_state_filter(self, value: str | list[str]) -> None:
        self.docs_state_filter = value[0] if isinstance(value, list) and value else str(value)

    def set_upload_process_images(self, value: bool) -> None:
        self.upload_process_images = value

    def set_upload_chunk_size(self, value: list[int | float]) -> None:
        if value:
            self.upload_chunk_size = int(value[0])

    def set_upload_chunk_overlap(self, value: list[int | float]) -> None:
        if value:
            self.upload_chunk_overlap = int(value[0])

    def set_youtube_input(self, value: str) -> None:
        self.youtube_input = value
        self.youtube_error = ""

    def set_youtube_process_images(self, value: bool) -> None:
        self.youtube_process_images = value

    def set_youtube_chunk_size(self, value: list[int | float]) -> None:
        if value:
            self.youtube_chunk_size = int(value[0])

    def set_youtube_chunk_overlap(self, value: list[int | float]) -> None:
        if value:
            self.youtube_chunk_overlap = int(value[0])

    def set_chat_input(self, value: str) -> None:
        self.chat_input = value

    def set_chat_search(self, value: str) -> None:
        self.chat_search = value

    def toggle_chats_drawer(self) -> None:
        self.chats_drawer_open = not self.chats_drawer_open

    def close_chats_drawer(self, open_val: bool = False) -> None:
        self.chats_drawer_open = open_val

    def set_query_k(self, value: list[int | float]) -> None:
        if value:
            self.query_k = int(value[0])

    def set_query_mode(self, value: str | list[str]) -> None:
        self.query_mode = value[0] if isinstance(value, list) and value else str(value)

    def toggle_scope_panel(self) -> None:
        self.scope_panel_open = not self.scope_panel_open

    def open_source_modal(self) -> None:
        self.source_search = ""
        self.source_modal_open = True

    def close_source_modal(self, open_val: bool = False) -> None:
        self.source_modal_open = open_val

    def set_source_search(self, value: str) -> None:
        self.source_search = value

    def toggle_thinking_open(self) -> None:
        self.thinking_open = not self.thinking_open

    def toggle_message_thought(self, msg_id: str) -> None:
        self.active_messages = [
            _clone_message(m, show_thought=(not m.show_thought) if m.id == msg_id else m.show_thought)
            for m in self.active_messages
        ]

    def toggle_query_mode_pill(self) -> None:
        self.query_mode = "retrieve" if self.query_mode == "answers" else "answers"

    @rx.event
    async def open_thread_and_navigate(self, thread_id: str):
        self.close_mobile_nav()
        await self.select_thread(thread_id)
        if self.router.url.path not in {"/", "/chat"}:
            yield rx.redirect("/chat")

    @rx.event
    async def start_new_chat_and_navigate(self):
        self.close_mobile_nav()
        await self.new_chat()
        if self.router.url.path not in {"/", "/chat"}:
            yield rx.redirect("/chat")

    def skip_typewriter(self) -> None:
        self.skip_typing_flag = True

    def toggle_doc_selection(self, doc_id: str) -> None:
        if doc_id in self.selected_doc_ids:
            self.selected_doc_ids = [x for x in self.selected_doc_ids if x != doc_id]
        elif len(self.selected_doc_ids) < 50:
            self.selected_doc_ids = [*self.selected_doc_ids, doc_id]

    def select_all_ready_docs(self) -> None:
        self.selected_doc_ids = [d.id for d in self.eligible_chat_documents][:50]

    def clear_doc_selection(self) -> None:
        self.selected_doc_ids = []

    def copy_text(self, text: str, label: str = "Copied"):
        return [rx.set_clipboard(text), rx.toast.success(label, duration=1800)]

    def open_citation_modal(self, citation: SourceCitation) -> None:
        self.inspected_citation = citation
        self.inspected_source_group = SourceGroup(
            index=citation.index,
            document_id=citation.document_id,
            source_name=citation.source_name,
            excerpt_count=1,
            best_distance=citation.distance,
            excerpts=[citation],
        )
        self.citation_modal_open = True

    def open_source_group_modal(self, group: SourceGroup) -> None:
        self.inspected_source_group = group
        if group.excerpts:
            self.inspected_citation = group.excerpts[0]
        self.citation_modal_open = True

    def close_citation_modal(self, open_val: bool = False) -> None:
        self.citation_modal_open = open_val

    def toggle_message_citations(self, msg_id: str) -> None:
        self.active_messages = [
            _clone_message(m, show_citations=(not m.show_citations) if m.id == msg_id else m.show_citations)
            for m in self.active_messages
        ]

    @rx.event
    async def set_message_feedback(self, msg_id: str, value: str):
        new_feedback = value
        for m in self.active_messages:
            if m.id == msg_id:
                new_feedback = "" if m.feedback == value else value
                break
        self.active_messages = [
            _clone_message(m, feedback=new_feedback if m.id == msg_id else m.feedback)
            for m in self.active_messages
        ]
        if self.active_thread_id:
            await self._call_authed(lambda c: c.update_chat_message(self.active_thread_id, msg_id, feedback=new_feedback))
        yield rx.toast.info("Feedback saved", duration=1400)

    def reset_defaults(self):
        self.default_process_images = False
        self.pref_process_images = "false"
        self.upload_process_images = False
        self.youtube_process_images = False
        self.default_chunk_size = 1000
        self.default_chunk_overlap = 200
        self.default_k = 5
        self.query_k = 5
        self.pref_answer_depth = "5"
        self.default_query_mode = "answers"
        self.query_mode = "answers"
        self.pref_query_mode = "answers"
        self.auto_select_ready_docs = True
        self.pref_auto_select_docs = "true"
        self.show_distances = True
        self.typewriter_enabled = True
        self.pref_typewriter = "true"
        self.poll_interval_sec = 2
        return rx.toast.success("Preferences reset to default")

    # ------------------------------------------------------------------
    # Auth Event Handlers (Email/Password, Google/GitHub OAuth PKCE, Refresh, Logout)
    # ------------------------------------------------------------------
    @rx.event
    async def on_auth_page_load(self):
        self.auth_error = ""
        self.auth_notice = ""
        self.oauth_loading_provider = ""
        res = await self._client().auth_config()
        if res.ok and isinstance(res.data, dict):
            self.supabase_configured = bool(res.data.get("configured", False))
            providers = res.data.get("oauth_providers")
            if isinstance(providers, list):
                self.enabled_oauth_providers = [str(p) for p in providers]
        if await self._ensure_authenticated():
            yield rx.redirect("/chat")

    @rx.event
    async def submit_login(self):
        self.auth_error = ""
        self.auth_notice = ""
        if not self.login_email.strip() or not self.login_password:
            self.auth_error = "Enter both email and password."
            return
        self.auth_loading = True
        yield
        res = await RagBackendClient(DEFAULT_BACKEND_URL).auth_login(
            email=self.login_email.strip(), password=self.login_password
        )
        self._record_rate_limit(res)
        self.auth_loading = False
        if not res.ok or not isinstance(res.data, dict):
            self.auth_error = res.error or "Invalid email or password."
            return
        self._apply_session(res.data)
        self.login_password = ""
        yield rx.toast.success(f"Welcome back, {self.user_name}!", duration=2000)
        yield rx.redirect("/chat")

    @rx.event
    async def submit_signup(self):
        self.auth_error = ""
        self.auth_notice = ""
        if not self.signup_email.strip() or not self.signup_password:
            self.auth_error = "Fill in your email and password."
            return
        if len(self.signup_password) < 8:
            self.auth_error = "Password must be at least 8 characters."
            return
        if self.signup_password != self.signup_confirm_password:
            self.auth_error = "Passwords do not match."
            return
        self.auth_loading = True
        yield
        res = await RagBackendClient(DEFAULT_BACKEND_URL).auth_signup(
            email=self.signup_email.strip(),
            password=self.signup_password,
            display_name=self.signup_name.strip(),
        )
        self._record_rate_limit(res)
        self.auth_loading = False
        if not res.ok or not isinstance(res.data, dict):
            self.auth_error = res.error or "Could not create account."
            return
        self.signup_password = ""
        self.signup_confirm_password = ""
        if res.data.get("email_confirmation_required"):
            self.auth_notice = str(res.data.get("message") or "Check your email to confirm your account, then sign in.")
            return
        self._apply_session(res.data)
        yield rx.toast.success("Account created — welcome to RAG Studio!", duration=2200)
        yield rx.redirect("/chat")

    @rx.event
    async def start_oauth_login(self, provider: str):
        self.auth_error = ""
        self.oauth_loading_provider = provider
        yield
        res = await RagBackendClient(DEFAULT_BACKEND_URL).oauth_authorize_url(provider)
        self._record_rate_limit(res)
        self.oauth_loading_provider = ""
        if not res.ok or not isinstance(res.data, dict):
            self.auth_error = res.error or f"Could not start {provider} sign-in."
            return
        authorize_url = str(res.data.get("authorize_url") or "")
        if not authorize_url.startswith(("https://", "http://")):
            self.auth_error = "Backend returned an invalid OAuth authorization URL."
            return
        self.pending_oauth_provider = provider
        self.pending_code_verifier = str(res.data.get("code_verifier") or "")
        yield rx.redirect(authorize_url)

    @rx.event
    async def on_oauth_callback_load(self):
        self.auth_error = ""
        params = self.router.url.query_parameters or {}
        if params.get("error_description") or params.get("error"):
            self.auth_error = str(params.get("error_description") or params.get("error"))
            return
        code = str(params.get("code") or "")
        provider = self.pending_oauth_provider or "google"
        verifier = self.pending_code_verifier
        if not code or not verifier:
            self.auth_error = "Missing OAuth authorization code or PKCE verifier. Please try signing in again."
            return
        res = await RagBackendClient(DEFAULT_BACKEND_URL).oauth_exchange(
            provider, auth_code=code, code_verifier=verifier
        )
        self._record_rate_limit(res)
        self.pending_oauth_provider = ""
        self.pending_code_verifier = ""
        if not res.ok or not isinstance(res.data, dict):
            self.auth_error = res.error or "OAuth exchange failed."
            return
        self._apply_session(res.data)
        yield rx.toast.success(f"Signed in as {self.user_name}", duration=2000)
        yield rx.redirect("/chat")

    @rx.event
    async def refresh_session_now(self):
        if await self._try_refresh_tokens():
            yield rx.toast.success("Session rotated & refreshed", duration=1800)
        else:
            self._clear_session_and_workspace()
            yield rx.toast.error("Session expired — please sign in again")
            yield rx.redirect("/login")

    @rx.event
    async def sign_out(self):
        if self.access_token:
            await self._client().auth_logout()
        self._clear_session_and_workspace()
        yield rx.toast.info("Signed out", duration=1600)
        yield rx.redirect("/login")

    # ------------------------------------------------------------------
    # Health checks & Settings load
    # ------------------------------------------------------------------
    @rx.event
    async def check_health(self):
        self.checking_health = True
        yield
        client = self._client()
        live_res = await client.health_live()
        self._record_rate_limit(live_res)
        if live_res.ok:
            self.live_status = "ok"
            self.live_detail = f"HTTP {live_res.status_code} · alive"
        else:
            self.live_status = "error"
            self.live_detail = live_res.error

        if self.access_token:
            ready_res = await self._call_authed(lambda c: c.health_ready())
            if ready_res.ok:
                self.ready_status = "ok"
                scope = str(ready_res.data.get("scope", "")) if isinstance(ready_res.data, dict) else ""
                self.ready_detail = f"HTTP {ready_res.status_code} · {scope or 'ready'}"
            else:
                self.ready_status = "error"
                self.ready_detail = ready_res.error
        else:
            self.ready_status = "unknown"
            self.ready_detail = "Sign in to verify DB & Redis readiness"
        self.checking_health = False

    @rx.event
    async def on_settings_load(self):
        self.close_mobile_nav()
        self.polling_active = False
        if not await self._ensure_authenticated():
            yield rx.redirect("/login")
            return
        self._sync_prefs_from_storage()

    # ------------------------------------------------------------------
    # Documents, Trash, Restore, Purge, Retrieval Toggle
    # ------------------------------------------------------------------
    @rx.event
    async def load_documents(self):
        self.docs_loading = True
        self.docs_error = ""
        yield
        res = await self._call_authed(
            lambda c: c.list_documents(
                limit=self.docs_limit,
                offset=self.docs_offset,
                only_deleted=(self.docs_view_mode == "trash"),
            )
        )
        if res.status_code == 401:
            self._clear_session_and_workspace()
            yield rx.redirect("/login")
            return
        if not res.ok:
            self.docs_error = res.error
            self.docs_loading = False
            return
        rows = res.data if isinstance(res.data, list) else []
        self.documents = [_doc_from_dict(r) for r in rows if isinstance(r, dict)]
        self.docs_has_more = len(rows) >= self.docs_limit

        if self.docs_view_mode == "active":
            eligible_ids = {d.id for d in self.eligible_chat_documents}
            if self.selected_doc_ids:
                self.selected_doc_ids = [x for x in self.selected_doc_ids if x in eligible_ids]
            elif self.auto_select_ready_docs and eligible_ids:
                self.selected_doc_ids = [d.id for d in self.eligible_chat_documents][:10]
        self.docs_loading = False

    @rx.event
    async def load_document_summary_and_sources(self):
        """Fetch accurate full-workspace KPI counts and up to 100 active sources for Chat picker."""
        sum_res = await self._call_authed(lambda c: c.document_summary())
        if sum_res.ok and isinstance(sum_res.data, dict):
            self.docs_summary_total = int(sum_res.data.get("active_total") or 0)
            self.docs_summary_ready = int(sum_res.data.get("ready") or 0)
            self.docs_summary_pending = int(sum_res.data.get("pending") or 0)
            self.docs_summary_failed = int(sum_res.data.get("failed") or 0)
        opts_res = await self._call_authed(lambda c: c.list_documents(limit=100, offset=0, only_deleted=False))
        if opts_res.ok and isinstance(opts_res.data, list):
            self.chat_source_options = [_doc_from_dict(r) for r in opts_res.data if isinstance(r, dict)]
            eligible_ids = {d.id for d in self.eligible_chat_documents}
            if self.selected_doc_ids:
                self.selected_doc_ids = [x for x in self.selected_doc_ids if x in eligible_ids]
            elif self.auto_select_ready_docs and eligible_ids:
                self.selected_doc_ids = [d.id for d in self.eligible_chat_documents][:10]

    @rx.event
    async def set_docs_view_mode(self, mode: str | list[str]):
        self.docs_view_mode = mode[0] if isinstance(mode, list) and mode else str(mode)
        self.docs_offset = 0
        async for ev in self.load_documents():
            yield ev
        await self.load_document_summary_and_sources()

    @rx.event
    async def on_documents_load(self):
        self.close_mobile_nav()
        self.polling_active = False
        if not await self._ensure_authenticated():
            yield rx.redirect("/login")
            return
        async for ev in self.check_health():
            yield ev
        async for ev in self.load_documents():
            yield ev
        await self.load_document_summary_and_sources()

    @rx.event
    async def docs_next_page(self):
        if self.docs_has_more:
            self.docs_offset += self.docs_limit
            async for ev in self.load_documents():
                yield ev

    @rx.event
    async def docs_prev_page(self):
        if self.docs_offset >= self.docs_limit:
            self.docs_offset -= self.docs_limit
            async for ev in self.load_documents():
                yield ev

    @rx.event
    async def toggle_document_retrieval(self, doc_id: str, enabled: bool):
        res = await self._call_authed(lambda c: c.set_document_retrieval(doc_id, enabled))
        if not res.ok:
            yield rx.toast.error(res.error)
            return
        if not enabled:
            self.selected_doc_ids = [x for x in self.selected_doc_ids if x != doc_id]
        if self.active_document.id == doc_id and isinstance(res.data, dict):
            self.active_document = _doc_from_dict({**res.data, "options": json.loads(self.active_document.options_json or "{}")})
        self.documents = [
            DocumentItem(
                id=d.id, name=d.name, source_type=d.source_type, state=d.state,
                cloud_public_id=d.cloud_public_id, chunk_count=d.chunk_count,
                retrieval_enabled=enabled if d.id == doc_id else d.retrieval_enabled,
                deleted_at=d.deleted_at, created_at=d.created_at,
                process_images=d.process_images, chunk_size=d.chunk_size,
                chunk_overlap=d.chunk_overlap, options_json=d.options_json,
            )
            for d in self.documents
        ]
        yield rx.toast.success("Enabled for retrieval" if enabled else "Hidden from retrieval", duration=1800)

    def prompt_trash_document(self, doc: DocumentItem) -> None:
        self.confirm_trash_id = doc.id
        self.confirm_trash_name = doc.name
        self.confirm_trash_open = True

    def close_trash_dialog(self, open_val: bool = False) -> None:
        self.confirm_trash_open = open_val

    def prompt_purge_document(self, doc: DocumentItem) -> None:
        self.confirm_purge_id = doc.id
        self.confirm_purge_name = doc.name
        self.confirm_purge_chunks = doc.chunk_count
        self.confirm_purge_open = True

    def close_purge_dialog(self, open_val: bool = False) -> None:
        self.confirm_purge_open = open_val

    @rx.event
    async def confirm_trash_document(self):
        target_id = self.confirm_trash_id
        self.confirm_trash_open = False
        if target_id:
            async for ev in self.trash_document(target_id):
                yield ev

    @rx.event
    async def confirm_purge_document(self):
        target_id = self.confirm_purge_id
        self.confirm_purge_open = False
        if target_id:
            async for ev in self.purge_document_forever(target_id):
                yield ev

    @rx.event
    async def trash_document(self, doc_id: str):
        res = await self._call_authed(lambda c: c.soft_delete_document(doc_id))
        if not res.ok:
            yield rx.toast.error(res.error)
            return
        self.selected_doc_ids = [x for x in self.selected_doc_ids if x != doc_id]
        yield rx.toast.success("Moved to Trash — excluded from retrieval", duration=2200)
        if self.router.url.path.rstrip("/") == f"/documents/{doc_id}":
            yield rx.redirect("/documents")
        else:
            async for ev in self.load_documents():
                yield ev

    @rx.event
    async def restore_document(self, doc_id: str):
        res = await self._call_authed(lambda c: c.restore_document(doc_id))
        if not res.ok:
            yield rx.toast.error(res.error)
            return
        yield rx.toast.success("Document restored from Trash", duration=2200)
        if self.router.url.path.rstrip("/") == f"/documents/{doc_id}":
            async for ev in self.load_document_detail():
                yield ev
        else:
            async for ev in self.load_documents():
                yield ev

    @rx.event
    async def purge_document_forever(self, doc_id: str):
        res = await self._call_authed(lambda c: c.purge_document(doc_id, force=False))
        if not res.ok:
            yield rx.toast.error(res.error)
            return
        deleted_chunks = int(res.data.get("deleted_chunks") or 0) if isinstance(res.data, dict) else 0
        yield rx.toast.success(f"Permanently deleted ({deleted_chunks} embeddings removed)", duration=2600)
        if self.router.url.path.rstrip("/") == f"/documents/{doc_id}":
            yield rx.redirect("/documents")
        else:
            async for ev in self.load_documents():
                yield ev

    # ------------------------------------------------------------------
    # Upload & YouTube
    # ------------------------------------------------------------------
    @rx.var
    def upload_limit_label(self) -> str:
        mb = max(1.0, self.upload_max_bytes / (1024 * 1024))
        return f"{int(mb)} MB" if abs(mb - round(mb)) < 0.05 else f"{mb:.1f} MB"

    @rx.var
    def upload_raw_limit_label(self) -> str:
        mb = max(1.0, self.upload_max_raw_split_bytes / (1024 * 1024))
        return f"{int(mb)} MB" if abs(mb - round(mb)) < 0.05 else f"{mb:.1f} MB"

    @rx.event
    async def on_upload_page_load(self):
        self.close_mobile_nav()
        self.polling_active = False
        if not await self._ensure_authenticated():
            yield rx.redirect("/login")
            return
        self.upload_error = ""
        self.oversize_dialog_open = False
        self.oversize_token = ""
        self._sync_prefs_from_storage()
        self.upload_process_images = self.default_process_images
        self.upload_chunk_size = self.default_chunk_size
        self.upload_chunk_overlap = self.default_chunk_overlap
        lim_res = await self._call_authed(lambda c: c.document_limits())
        if lim_res.ok and isinstance(lim_res.data, dict):
            max_b = int(lim_res.data.get("max_upload_bytes") or _MAX_FRONTEND_UPLOAD_BYTES)
            if max_b > 0:
                self.upload_max_bytes = max_b
            raw_b = int(lim_res.data.get("max_raw_split_bytes") or _MAX_FRONTEND_RAW_SPLIT_BYTES)
            if raw_b >= max_b:
                self.upload_max_raw_split_bytes = raw_b
            self.upload_storage_backend = str(lim_res.data.get("storage_backend") or "cloudinary")

    @rx.event
    async def on_youtube_page_load(self):
        self.close_mobile_nav()
        self.polling_active = False
        if not await self._ensure_authenticated():
            yield rx.redirect("/login")
            return
        self.youtube_error = ""
        self._sync_prefs_from_storage()
        self.youtube_process_images = self.default_process_images
        self.youtube_chunk_size = self.default_chunk_size
        self.youtube_chunk_overlap = self.default_chunk_overlap

    @rx.event
    async def handle_document_upload(self, files: list[rx.UploadFile]):
        self.upload_error = ""
        if not files:
            self.upload_error = "Select or drop at least one supported file."
            return
        if self.upload_chunk_overlap >= self.upload_chunk_size:
            self.upload_error = "chunk_overlap must be smaller than chunk_size."
            return
        self.uploading = True
        yield
        last_job_id = ""
        try:
            for file in files:
                filename = file.filename or "upload"
                suffix = Path(filename).suffix.lower()
                if suffix not in SUPPORTED_FORMATS:
                    self.upload_error = f"Unsupported file type: {suffix or filename}"
                    return
                if suffix in IMAGE_FORMATS and not self.upload_process_images:
                    self.upload_error = "Standalone images require 'Process images & OCR' to be enabled."
                    return
                limit_bytes = max(1, int(self.upload_max_bytes or _MAX_FRONTEND_UPLOAD_BYTES))
                raw_limit_bytes = max(limit_bytes, int(self.upload_max_raw_split_bytes or _MAX_FRONTEND_RAW_SPLIT_BYTES))
                raw_limit_label = self.upload_raw_limit_label
                file_size = getattr(file, "size", None)
                if file_size is not None and int(file_size) > raw_limit_bytes:
                    actual_mb = int(file_size) / (1024 * 1024)
                    self.upload_error = (
                        f"'{filename}' is {actual_mb:.1f} MB, which exceeds the maximum allowed size ({raw_limit_label}). "
                        "Upload was stopped and no further steps were started — please compress or split the file first."
                    )
                    yield rx.clear_selected_files("doc_upload")
                    return
                data = await file.read(raw_limit_bytes + 1)
                if len(data) > raw_limit_bytes:
                    self.upload_error = (
                        f"'{filename}' exceeds the maximum allowed size ({raw_limit_label}). "
                        "Upload was stopped and no further steps were started — please compress or split the file first."
                    )
                    yield rx.clear_selected_files("doc_upload")
                    return
                ctype = file.content_type or "application/octet-stream"
                # Hybrid A+B confirmation gate: pause instead of auto-uploading oversized files.
                if len(data) > limit_bytes:
                    _cleanup_stale_pending_uploads()
                    _PENDING_OVERSIZE_DIR.mkdir(parents=True, exist_ok=True)
                    token = uuid4().hex
                    tmp_path = _PENDING_OVERSIZE_DIR / f"{token}{suffix}"
                    tmp_path.write_bytes(data)
                    _PENDING_OVERSIZE_UPLOADS[token] = {
                        "path": str(tmp_path),
                        "filename": filename,
                        "content_type": ctype,
                        "size": len(data),
                        "owner": self.user_id or self.user_email,
                        "created_at": time.monotonic(),
                    }
                    actual_mb = len(data) / (1024 * 1024)
                    self.oversize_token = token
                    self.oversize_filename = filename
                    self.oversize_size_mb = f"{actual_mb:.1f}"
                    self.oversize_is_pdf = suffix == ".pdf"
                    self.oversize_est_parts = max(2, math.ceil(len(data) / (9 * 1024 * 1024)))
                    self.oversize_process_images = bool(self.upload_process_images)
                    self.oversize_chunk_size = int(self.upload_chunk_size)
                    self.oversize_chunk_overlap = int(self.upload_chunk_overlap)
                    self.oversize_dialog_open = True
                    return
                res = await self._call_authed(
                    lambda c: c.upload_document(
                        filename=filename, content=data, content_type=ctype,
                        process_images=self.upload_process_images,
                        chunk_size=self.upload_chunk_size, chunk_overlap=self.upload_chunk_overlap,
                        oversize_mode="reject",
                    )
                )
                if not res.ok:
                    self.upload_error = res.error
                    if res.status_code == 413:
                        yield rx.clear_selected_files("doc_upload")
                    return
                payload = res.data if isinstance(res.data, dict) else {}
                last_job_id = str(payload.get("job_id", ""))
                doc_id = str(payload.get("document_id", ""))
                if last_job_id:
                    job_stub = JobItem(id=last_job_id, document_id=doc_id, state="queued", stage="queued", progress=0)
                    self.recent_jobs = [job_stub, *[j for j in self.recent_jobs if j.id != last_job_id]][:8]
        except Exception as exc:
            self.upload_error = f"Upload failed: {exc}"
            return
        finally:
            self.uploading = False
        if last_job_id:
            yield rx.clear_selected_files("doc_upload")
            yield rx.toast.success("Upload accepted — tracking ingestion job", duration=2500)
            yield rx.redirect(f"/documents/jobs/{last_job_id}")

    @rx.event
    def cancel_oversize_upload(self):
        token = self.oversize_token
        self.oversize_dialog_open = False
        self.oversize_token = ""
        if token:
            entry = _PENDING_OVERSIZE_UPLOADS.pop(token, None)
            if entry and entry.get("path"):
                Path(entry["path"]).unlink(missing_ok=True)
        self.upload_error = "Upload cancelled — no file was uploaded and no processing was started."
        return rx.clear_selected_files("doc_upload")

    @rx.event
    async def confirm_oversize_upload(self, mode: str):
        clean_mode = (mode or "").strip().lower()
        if clean_mode not in {"split", "rag_only"}:
            return
        _cleanup_stale_pending_uploads()
        token = self.oversize_token
        entry = _PENDING_OVERSIZE_UPLOADS.pop(token, None) if token else None
        self.oversize_dialog_open = False
        self.oversize_token = ""
        if not entry or entry.get("owner") != (self.user_id or self.user_email):
            self.upload_error = "Pending upload expired. Please select the file again."
            if entry and entry.get("path"):
                Path(entry["path"]).unlink(missing_ok=True)
            yield rx.clear_selected_files("doc_upload")
            return
        tmp_path = Path(entry["path"])
        if not tmp_path.is_file():
            self.upload_error = "Pending upload file is no longer available. Please select it again."
            yield rx.clear_selected_files("doc_upload")
            return
        self.upload_error = ""
        self.uploading = True
        yield
        last_job_id = ""
        try:
            data = tmp_path.read_bytes()
            res = await self._call_authed(
                lambda c: c.upload_document(
                    filename=entry["filename"],
                    content=data,
                    content_type=entry["content_type"],
                    process_images=self.oversize_process_images,
                    chunk_size=self.oversize_chunk_size,
                    chunk_overlap=self.oversize_chunk_overlap,
                    oversize_mode=clean_mode,
                )
            )
            if not res.ok:
                self.upload_error = res.error
                yield rx.clear_selected_files("doc_upload")
                return
            payload = res.data if isinstance(res.data, dict) else {}
            last_job_id = str(payload.get("job_id", ""))
            doc_id = str(payload.get("document_id", ""))
            if last_job_id:
                job_stub = JobItem(id=last_job_id, document_id=doc_id, state="queued", stage="queued", progress=0)
                self.recent_jobs = [job_stub, *[j for j in self.recent_jobs if j.id != last_job_id]][:8]
        except Exception as exc:
            self.upload_error = f"Upload failed: {exc}"
            return
        finally:
            tmp_path.unlink(missing_ok=True)
            self.uploading = False
        if last_job_id:
            msg = (
                "Accepted — splitting PDF into smaller parts & indexing"
                if clean_mode == "split"
                else "Accepted — indexing for Q&A (no cloud backup)"
            )
            yield rx.clear_selected_files("doc_upload")
            yield rx.toast.success(msg, duration=3000)
            yield rx.redirect(f"/documents/jobs/{last_job_id}")

    @rx.event
    async def submit_youtube(self):
        self.youtube_error = ""
        video_id = _extract_youtube_id(self.youtube_input)
        if not video_id:
            self.youtube_error = "Enter a valid 11-character YouTube video ID or URL."
            return
        if self.youtube_chunk_overlap >= self.youtube_chunk_size:
            self.youtube_error = "chunk_overlap must be smaller than chunk_size."
            return
        self.youtube_submitting = True
        yield
        res = await self._call_authed(
            lambda c: c.ingest_youtube(
                video_id=video_id,
                process_images=self.youtube_process_images,
                chunk_size=self.youtube_chunk_size,
                chunk_overlap=self.youtube_chunk_overlap,
            )
        )
        self.youtube_submitting = False
        if not res.ok:
            self.youtube_error = res.error
            return
        payload = res.data if isinstance(res.data, dict) else {}
        job_id = str(payload.get("job_id", ""))
        doc_id = str(payload.get("document_id", ""))
        self.youtube_input = ""
        if job_id:
            job_stub = JobItem(id=job_id, document_id=doc_id, state="queued", stage="queued", progress=0)
            self.recent_jobs = [job_stub, *[j for j in self.recent_jobs if j.id != job_id]][:8]
            yield rx.toast.success("YouTube job queued", duration=2500)
            yield rx.redirect(f"/documents/jobs/{job_id}")

    # ------------------------------------------------------------------
    # Preview, Transcript, Document Detail & Job Detail
    # ------------------------------------------------------------------
    @rx.event
    async def set_youtube_preview_tab(self, tab: str | list[str]):
        normalized = tab[0] if isinstance(tab, list) and tab else str(tab)
        self.youtube_preview_tab = normalized
        if normalized == "transcript" and not self.transcript_text and self.active_document.id:
            async for ev in self.load_document_transcript(self.active_document.id):
                yield ev

    @rx.event
    async def load_document_transcript(self, doc_id: str = ""):
        target = (doc_id or self.active_document.id or self._extract_route_document_id()).strip()
        if not target:
            return
        self.transcript_loading = True
        self.transcript_error = ""
        yield
        res = await self._call_authed(lambda c: c.get_document_transcript(target))
        self.transcript_loading = False
        if not res.ok:
            self.transcript_error = res.error
            return
        if isinstance(res.data, dict):
            self.transcript_text = str(res.data.get("transcript") or "")
            raw_chunks = res.data.get("chunks") or []
            self.transcript_chunks = [
                _citation_from_dict(i + 1, {**c, "document_id": target, "distance": 0.0})
                for i, c in enumerate(raw_chunks)
                if isinstance(c, dict)
            ]

    @rx.event
    def select_preview_part(self, part_num: int):
        for p in self.preview_parts:
            if p.part == part_num:
                self.preview_active_part = part_num
                self.preview_url = p.url
                return

    @rx.event
    async def load_document_preview(self, doc_id: str = ""):
        target = (doc_id or self.active_document.id or self._extract_route_document_id()).strip()
        if not target:
            return
        self.preview_loading = True
        self.preview_error = ""
        self.preview_url = ""
        self.preview_embed_url = ""
        self.preview_kind = ""
        self.preview_parts = []
        self.preview_active_part = 1
        yield
        res = await self._call_authed(lambda c: c.get_document_preview_url(target))
        self.preview_loading = False
        if not res.ok:
            self.preview_error = res.error
            return
        if isinstance(res.data, dict):
            url = str(res.data.get("url", ""))
            embed_url = str(res.data.get("embed_url", ""))
            kind = str(res.data.get("kind", ""))
            if kind == "local" and url.startswith("/"):
                url = f"{self.backend_url.rstrip('/')}{url}"
            if kind == "cloudinary_parts":
                raw_parts = res.data.get("parts") or []
                items: list[PreviewPartItem] = []
                for p in raw_parts:
                    if not isinstance(p, dict):
                        continue
                    p_num = int(p.get("part") or len(items) + 1)
                    ps = int(p.get("page_start") or 1)
                    pe = int(p.get("page_end") or ps)
                    size_mb = f"{int(p.get('bytes') or 0) / (1024 * 1024):.1f} MB"
                    items.append(
                        PreviewPartItem(
                            part=p_num,
                            page_start=ps,
                            page_end=pe,
                            label=f"Part {p_num} (pp. {ps}–{pe})",
                            url=str(p.get("url") or ""),
                            size_mb=size_mb,
                        )
                    )
                self.preview_parts = items
                if items:
                    self.preview_active_part = items[0].part
                    self.preview_url = items[0].url
                self.preview_kind = kind
                return
            self.preview_url = url
            self.preview_embed_url = embed_url
            self.preview_kind = kind
            if kind == "rag_only":
                async for ev in self.load_document_transcript(target):
                    yield ev

    @rx.event
    async def load_document_detail(self):
        self.close_mobile_nav()
        self.polling_active = False
        if not await self._ensure_authenticated():
            yield rx.redirect("/login")
            return
        self.preview_url = ""
        self.preview_embed_url = ""
        self.preview_kind = ""
        self.preview_error = ""
        self.youtube_preview_tab = "video"
        self.transcript_text = ""
        self.transcript_chunks = []
        self.transcript_error = ""
        self.doc_tech_details_open = False
        doc_id = self._extract_route_document_id().strip()
        if not doc_id:
            self.doc_detail_error = "Missing document ID."
            return
        self.doc_detail_loading = True
        self.doc_detail_error = ""
        yield
        res = await self._call_authed(lambda c: c.get_document(doc_id))
        self.doc_detail_loading = False
        if not res.ok:
            self.doc_detail_error = res.error
            return
        if isinstance(res.data, dict):
            doc = _doc_from_dict(res.data)
            self.active_document = doc
            async for ev in self.load_document_preview(doc.id):
                yield ev

    @rx.event
    async def load_job_detail(self):
        self.close_mobile_nav()
        if not await self._ensure_authenticated():
            yield rx.redirect("/login")
            return
        self.preview_url = ""
        self.preview_kind = ""
        self.preview_error = ""
        jid = self._extract_route_job_id().strip()
        if not jid:
            self.job_error = "Missing job ID."
            return
        self.job_loading = True
        self.job_error = ""
        yield
        res = await self._call_authed(lambda c: c.get_job(jid))
        self.job_loading = False
        if not res.ok:
            self.job_error = res.error
            if res.status_code in {0, 408, 429} or res.status_code >= 500:
                self.active_job = JobItem(id=jid, activity="Connecting to job tracker", detail="Waiting for the backend to return job status")
                self.polling_job_id = jid
                self.polling_active = True
                self.poll_generation += 1
                yield AppState.poll_job_loop(self.poll_generation)
            else:
                self.polling_active = False
            return
        if isinstance(res.data, dict):
            job = _job_from_dict(res.data)
            self.active_job = job
            self.recent_jobs = [job, *[j for j in self.recent_jobs if j.id != job.id]][:8]
            if job.cloud_public_id and job.document_id:
                async for ev in self.load_document_preview(job.document_id):
                    yield ev
            if job.state in {"queued", "running"}:
                self.polling_job_id = jid
                self.polling_active = True
                self.poll_generation += 1
                yield AppState.poll_job_loop(self.poll_generation)
            else:
                self.polling_active = False

    @rx.event(background=True)
    async def poll_job_loop(self, generation: int = 0):
        failures = 0
        retry_delay = 0
        while True:
            async with self:
                if not self.polling_active or self.poll_generation != generation:
                    return
                target_id = self.polling_job_id
                interval = max(max(1, min(10, self.poll_interval_sec)), retry_delay)
                token = self.access_token
                refresh_tok = self.refresh_token
            await asyncio.sleep(interval)
            res = await RagBackendClient(DEFAULT_BACKEND_URL, token).get_job(target_id)
            if res.status_code == 401 and refresh_tok:
                ref_res = await RagBackendClient(DEFAULT_BACKEND_URL).auth_refresh(refresh_tok)
                if ref_res.ok and isinstance(ref_res.data, dict) and ref_res.data.get("access_token"):
                    new_token = str(ref_res.data["access_token"])
                    async with self:
                        self._apply_session(ref_res.data)
                    res = await RagBackendClient(DEFAULT_BACKEND_URL, new_token).get_job(target_id)
            async with self:
                if not self.polling_active or self.polling_job_id != target_id or self.poll_generation != generation:
                    return
                self._record_rate_limit(res)
                if not res.ok:
                    self.job_error = res.error
                    if res.status_code in {0, 408, 429} or res.status_code >= 500:
                        failures += 1
                        retry_delay = min(30, 2 ** min(failures, 5))
                        if res.status_code == 429:
                            try:
                                retry_delay = max(retry_delay, min(120, int(res.rate_limit.retry_after)))
                            except (TypeError, ValueError):
                                pass
                        self.job_error = f"Progress connection interrupted; retrying in {retry_delay}s. Last received status is shown."
                        continue
                    self.polling_active = False
                    return
                failures = 0
                retry_delay = 0
                self.job_error = ""
                if isinstance(res.data, dict):
                    job = _job_from_dict(res.data)
                    self.active_job = job
                    self.recent_jobs = [job, *[j for j in self.recent_jobs if j.id != job.id]][:8]
                    if job.state in {"succeeded", "failed"}:
                        self.polling_active = False
                        return

    @rx.event
    async def retry_active_job(self):
        jid = self.active_job.id or self._extract_route_job_id()
        if not jid:
            return
        self.job_retrying = True
        self.job_error = ""
        yield
        res = await self._call_authed(lambda c: c.retry_job(jid))
        self.job_retrying = False
        if not res.ok:
            self.job_error = res.error
            return
        msg = "Job resumed from stored Cloudinary original!" if self.active_job.cloud_public_id else "Job requeued"
        yield rx.toast.success(msg, duration=2400)
        yield AppState.load_job_detail

    # ------------------------------------------------------------------
    # DB-Persisted Chat Studio (NO delete actions!)
    # ------------------------------------------------------------------
    @rx.event
    async def load_chat_threads(self, *, select_first: bool = False):
        self.chats_loading = True
        yield
        res = await self._call_authed(lambda c: c.list_chat_threads(limit=50))
        self.chats_loading = False
        if not res.ok:
            self.chat_error = res.error
            return
        rows = res.data if isinstance(res.data, list) else []
        self.threads = [_thread_from_dict(r) for r in rows if isinstance(r, dict)]
        if select_first and self.threads and not self.active_thread_id:
            non_empty = next((t for t in self.threads if t.message_count > 0), None)
            target = non_empty or self.threads[0]
            self.active_thread_id = target.id
            await self.load_active_thread_messages()
        await self._cleanup_unused_empty_threads(keep_thread_id=self.active_thread_id)

    @rx.event
    async def load_active_thread_messages(self):
        if not self.active_thread_id:
            self.active_messages = []
            return
        res = await self._call_authed(lambda c: c.get_chat_thread(self.active_thread_id))
        if not res.ok:
            self.chat_error = res.error
            return
        if isinstance(res.data, dict):
            raw_msgs = res.data.get("messages") or []
            self.active_messages = [_message_from_dict(m) for m in raw_msgs if isinstance(m, dict)]

    async def _ensure_db_thread(self) -> str:
        if self.active_thread_id:
            return self.active_thread_id
        res = await self._call_authed(lambda c: c.create_chat_thread(title="New chat"))
        if res.ok and isinstance(res.data, dict):
            thread = _thread_from_dict(res.data)
            self.threads = [thread, *self.threads]
            self.active_thread_id = thread.id
            return thread.id
        self.chat_error = res.error or "Could not create chat thread in database."
        return ""

    @rx.event
    async def on_chat_load(self):
        self.close_mobile_nav()
        self.polling_active = False
        if not await self._ensure_authenticated():
            yield rx.redirect("/login")
            return
        self.docs_view_mode = "active"
        self._sync_prefs_from_storage()
        self.query_k = self.default_k
        self.query_mode = self.default_query_mode
        async for ev in self.check_health():
            yield ev
        async for ev in self.load_documents():
            yield ev
        await self.load_document_summary_and_sources()
        async for ev in self.load_chat_threads(select_first=True):
            yield ev
        doc_param = self.router.url.query_parameters.get("doc", "")
        if doc_param:
            for d in self.eligible_chat_documents:
                if d.id == doc_param:
                    self.selected_doc_ids = [doc_param]
                    break

    async def _cleanup_unused_empty_threads(self, keep_thread_id: str = "") -> None:
        """Delete any unused 0-message threads so empty 'New chat' rows never clutter history."""
        empty_ids = [t.id for t in self.threads if t.message_count == 0 and t.id != keep_thread_id]
        if self.active_thread_id and len(self.active_messages) == 0 and self.active_thread_id != keep_thread_id:
            if self.active_thread_id not in empty_ids:
                empty_ids.append(self.active_thread_id)
        if not empty_ids:
            return
        removed: set[str] = set()
        for tid in empty_ids:
            res = await self._call_authed(lambda c, _tid=tid: c.delete_chat_thread(_tid))
            if res.ok or res.status_code == 404:
                removed.add(tid)
        if removed:
            self.threads = [t for t in self.threads if t.id not in removed]

    @rx.event
    async def new_chat(self):
        # Reset to a fresh empty canvas; DB thread is created only when the first message is sent.
        old_id = self.active_thread_id
        self.active_thread_id = ""
        self.active_messages = []
        self.chat_error = ""
        self.editing_message_id = ""
        self.chat_input = ""
        if old_id:
            await self._cleanup_unused_empty_threads(keep_thread_id="")

    @rx.event
    async def select_thread(self, thread_id: str):
        prev_id = self.active_thread_id
        self.active_thread_id = thread_id
        self.chat_error = ""
        self.editing_message_id = ""
        self.skip_typing_flag = True
        self.chats_drawer_open = False
        if prev_id and prev_id != thread_id:
            await self._cleanup_unused_empty_threads(keep_thread_id=thread_id)
        await self.load_active_thread_messages()

    @rx.event
    async def toggle_pin_thread(self, thread: ChatThread):
        new_pin = not thread.is_pinned
        res = await self._call_authed(lambda c: c.update_chat_thread(thread.id, is_pinned=new_pin))
        if not res.ok:
            yield rx.toast.error(res.error)
            return
        yield rx.toast.success("Chat pinned" if new_pin else "Chat unpinned", duration=1600)
        async for ev in self.load_chat_threads(select_first=False):
            yield ev

    def prompt_rename_thread(self, thread: ChatThread) -> None:
        self.rename_chat_id = thread.id
        self.rename_chat_title = thread.title
        self.rename_chat_open = True

    def set_rename_chat_title(self, value: str) -> None:
        self.rename_chat_title = value

    def close_rename_chat(self, open_val: bool = False) -> None:
        self.rename_chat_open = open_val

    @rx.event
    async def confirm_rename_thread(self):
        new_title = self.rename_chat_title.strip()
        tid = self.rename_chat_id
        if not tid or not new_title:
            return
        self.rename_chat_open = False
        res = await self._call_authed(lambda c: c.update_chat_thread(tid, title=new_title))
        if not res.ok:
            yield rx.toast.error(res.error)
            return
        yield rx.toast.success("Chat renamed", duration=1600)
        async for ev in self.load_chat_threads(select_first=False):
            yield ev

    def prompt_delete_thread(self, thread: ChatThread) -> None:
        self.delete_chat_id = thread.id
        self.delete_chat_title = thread.title
        self.delete_chat_open = True

    def close_delete_chat(self, open_val: bool = False) -> None:
        self.delete_chat_open = open_val

    @rx.event
    async def confirm_delete_thread(self):
        tid = self.delete_chat_id
        self.delete_chat_open = False
        if not tid:
            return
        res = await self._call_authed(lambda c: c.delete_chat_thread(tid))
        if not res.ok:
            yield rx.toast.error(res.error)
            return
        if self.active_thread_id == tid:
            self.active_thread_id = ""
            self.active_messages = []
        yield rx.toast.success("Chat deleted", duration=1800)
        async for ev in self.load_chat_threads(select_first=True):
            yield ev

    @rx.event
    async def duplicate_thread(self, thread_id: str):
        res = await self._call_authed(lambda c: c.duplicate_chat_thread(thread_id))
        if not res.ok or not isinstance(res.data, dict):
            yield rx.toast.error(res.error or "Could not duplicate chat")
            return
        new_thread = _thread_from_dict(res.data)
        self.active_thread_id = new_thread.id
        yield rx.toast.success("Chat duplicated", duration=1800)
        async for ev in self.load_chat_threads(select_first=False):
            yield ev
        await self.load_active_thread_messages()

    @rx.event
    async def copy_thread_markdown(self, thread_id: str):
        res = await self._call_authed(lambda c: c.get_chat_thread(thread_id))
        if not res.ok or not isinstance(res.data, dict):
            yield rx.toast.error(res.error or "Could not load chat to copy")
            return
        title = str(res.data.get("title") or "Chat")
        lines = [f"# {title}", ""]
        for m in res.data.get("messages") or []:
            heading = "## You" if m.get("role") == "user" else f"## Assistant ({m.get('mode', 'answers')})"
            lines.append(f"{heading} — {_fmt_timestamp(m.get('created_at'))}")
            lines.append("")
            lines.append(str(m.get("content") or m.get("error") or ""))
            sources = m.get("sources") or []
            if sources:
                lines.append("")
                lines.append("**Citations:**")
                for i, s in enumerate(sources, start=1):
                    meta = s.get("metadata") or {}
                    src = meta.get("source", s.get("document_id", ""))
                    dist = float(s.get("distance") or 0.0)
                    lines.append(f"- [{i}] {src} (chunk {s.get('ordinal', 0)}, d={dist:.3f})")
            lines.append("")
        yield rx.set_clipboard("\n".join(lines))
        yield rx.toast.success("Chat copied as Markdown", duration=1800)

    def use_starter_prompt(self, prompt: str) -> None:
        self.chat_input = prompt

    def reuse_question(self, text: str) -> None:
        self.chat_input = text

    def start_edit_message(self, msg_id: str, current_text: str) -> None:
        self.editing_message_id = msg_id
        self.editing_content = current_text

    def set_editing_content(self, value: str) -> None:
        self.editing_content = value

    def cancel_edit(self) -> None:
        self.editing_message_id = ""
        self.editing_content = ""

    async def _typewriter_reveal(self, msg: ChatMessage, full_text: str):
        if not self.typewriter_enabled or len(full_text) < 20:
            return
        self.is_typing = True
        self.skip_typing_flag = False
        idx = 0
        total = len(full_text)
        step_base = max(4, min(22, total // 110))
        while idx < total:
            if self.skip_typing_flag:
                break
            end = min(total, idx + step_base)
            if end < total:
                space = full_text.find(" ", end, min(total, end + 8))
                if space != -1:
                    end = space + 1
            idx = end
            partial = full_text[:idx]
            self.active_messages = [
                _clone_message(
                    m,
                    content=partial if m.id == msg.id else m.content,
                    show_citations=False if m.id == msg.id else m.show_citations,
                    is_typing=(m.id == msg.id),
                )
                for m in self.active_messages
            ]
            yield
            await asyncio.sleep(0.018)
        self.is_typing = False
        self.skip_typing_flag = False
        self.active_messages = [
            _clone_message(
                m,
                content=full_text if m.id == msg.id else m.content,
                show_citations=False if m.id == msg.id else m.show_citations,
                is_typing=False,
            )
            for m in self.active_messages
        ]

    async def _run_rag_turn(self, thread_id: str, question: str):
        q = question.strip()
        if not q:
            return
        self.chat_error = ""
        self.is_thinking = True
        self.thinking_open = False
        mode = self.query_mode
        if mode == "answers":
            live_steps = [
                "Reading your question and conversation context…",
                "Searching your selected sources for relevant details…",
                "Comparing the strongest matching passages…",
                "Drafting a clear answer backed by your sources…",
            ]
        else:
            live_steps = [
                "Reading your question…",
                "Searching your selected sources…",
                "Gathering the closest matching passages…",
            ]
        self.thinking_steps = [live_steps[0]]
        self.thinking_phase = live_steps[0]
        yield

        async def _do_call():
            if mode == "answers":
                return await self._call_authed(
                    lambda c: c.ask(
                        question=q,
                        document_ids=self.selected_doc_ids,
                        k=self.query_k,
                        thread_id=thread_id,
                    )
                )
            return await self._call_authed(
                lambda c: c.retrieve(
                    question=q,
                    document_ids=self.selected_doc_ids,
                    k=self.query_k,
                    thread_id=thread_id,
                )
            )

        task = asyncio.create_task(_do_call())
        step_idx = 0
        while not task.done():
            await asyncio.sleep(1.35)
            if task.done():
                break
            if step_idx + 1 < len(live_steps):
                step_idx += 1
                self.thinking_phase = live_steps[step_idx]
                self.thinking_steps = live_steps[: step_idx + 1]
                yield

        res = await task
        self.is_thinking = False
        self.thinking_phase = ""

        if not res.ok:
            self.chat_error = res.error
            self.thinking_steps = []
            saved = await self._call_authed(lambda c: c.append_chat_message(thread_id, role="assistant", content="", mode=mode, error=res.error))
            msg = _message_from_dict(saved.data) if saved.ok and isinstance(saved.data, dict) else ChatMessage(role="assistant", mode=mode, error=res.error)
            self.active_messages = [*self.active_messages, msg]
            return

        rewritten_query = ""
        source_provenance: list[dict] = []
        if mode == "answers" and isinstance(res.data, dict):
            answer_text = str(res.data.get("answer", ""))
            raw_sources = res.data.get("sources") or []
            source_provenance = res.data.get("source_provenance") or []
            rewritten_query = str(res.data.get("rewritten_query") or "")
        else:
            raw_sources = res.data if isinstance(res.data, list) else []
            if raw_sources:
                parts = [f"**Source Search:** {len(raw_sources)} relevant passage(s). "
                         "Choose **Smart Answer** for a summarized answer with links and citations."]
                for idx, item in enumerate(raw_sources, start=1):
                    if not isinstance(item, dict):
                        continue
                    meta = item.get("metadata") or {}
                    if not isinstance(meta, dict):
                        meta = {}
                    src_name = str(meta.get("source") or "Document")
                    page = f" (p. {meta['page']})" if meta.get("page") is not None else ""
                    snippet = str(item.get("content") or "").strip()
                    quoted = "\n".join(f"> {line}" if line.strip() else ">" for line in snippet.splitlines())
                    parts.append(f"\n**{idx}. {src_name}{page}**\n{quoted}")
                answer_text = "\n".join(parts)
            else:
                answer_text = "No matching passages were found in your selected sources."

        saved = await self._call_authed(
            lambda c: c.append_chat_message(
                thread_id,
                role="assistant",
                content=answer_text,
                mode=mode,
                sources=raw_sources,
                source_provenance=source_provenance,
            )
        )
        if saved.ok and isinstance(saved.data, dict):
            final_msg = _message_from_dict(saved.data)
        else:
            citations = [_citation_from_dict(i + 1, r) for i, r in enumerate(raw_sources) if isinstance(r, dict)]
            final_msg = ChatMessage(
                role="assistant", content=answer_text, mode=mode,
                sources=citations, unique_sources=_group_sources(citations),
            )

        completed_steps = [s.rstrip("…") for s in live_steps[: step_idx + 1]]
        if rewritten_query:
            completed_steps.append(f'Clarified your follow-up as: "{rewritten_query}"')
        if final_msg.unique_sources:
            src_count = len(final_msg.unique_sources)
            completed_steps.append(f"Used {src_count} source {'document' if src_count == 1 else 'documents'} to support this answer")
        self.thinking_steps = []

        start_msg = _clone_message(
            final_msg,
            content="" if (self.typewriter_enabled and len(answer_text) >= 20) else answer_text,
            show_citations=False,
            is_typing=self.typewriter_enabled and len(answer_text) >= 20,
            rewritten_query=rewritten_query,
            thought_steps=completed_steps,
            show_thought=False,
        )
        self.active_messages = [*self.active_messages, start_msg]
        yield
        async for ev in self._typewriter_reveal(final_msg, answer_text):
            yield ev
        async for ev in self.load_chat_threads(select_first=False):
            yield ev

    @rx.event
    async def send_chat_message(self):
        q = self.chat_input.strip()
        if not q or self.is_sending or self.is_thinking or self.is_typing:
            return
        if not self.selected_doc_ids:
            self.chat_error = "Select at least one ready, enabled document in Context Scope."
            return
        self.is_sending = True
        try:
            thread_id = await self._ensure_db_thread()
            if not thread_id:
                return
            auto_title = q[:48] + ("…" if len(q) > 48 else "")
            saved = await self._call_authed(
                lambda c: c.append_chat_message(thread_id, role="user", content=q, mode=self.query_mode, auto_title=auto_title)
            )
            if not saved.ok or not isinstance(saved.data, dict):
                self.chat_error = saved.error or "Failed to save message to database."
                return
            self.active_messages = [*self.active_messages, _message_from_dict(saved.data)]
            self.chat_input = ""
        finally:
            self.is_sending = False
        async for ev in self._run_rag_turn(thread_id, q):
            yield ev

    @rx.event
    async def save_edit_and_resend(self):
        q = self.editing_content.strip()
        if not q or not self.editing_message_id or self.is_sending or self.is_thinking or self.is_typing:
            return
        target = next((m for m in self.active_messages if m.id == self.editing_message_id), None)
        if not target or not self.active_thread_id:
            self.cancel_edit()
            return
        rw = await self._call_authed(lambda c: c.rewind_chat_thread(self.active_thread_id, from_ordinal=target.ordinal, include_ordinal=False))
        if not rw.ok:
            self.chat_error = rw.error or "Could not rewind conversation. Please retry."
            yield rx.toast.error(self.chat_error)
            return
        upd = await self._call_authed(lambda c: c.update_chat_message(self.active_thread_id, target.id, content=q))
        if not upd.ok or not isinstance(upd.data, dict):
            self.chat_error = upd.error or "Could not update message. Please retry."
            yield rx.toast.error(self.chat_error)
            return
        kept = [m for m in self.active_messages if m.ordinal < target.ordinal]
        kept.append(_message_from_dict(upd.data))
        self.active_messages = kept
        self.editing_message_id = ""
        self.editing_content = ""
        async for ev in self._run_rag_turn(self.active_thread_id, q):
            yield ev

    @rx.event
    async def regenerate_answer(self, assistant_msg_id: str):
        if self.is_sending or self.is_thinking or self.is_typing or not self.active_thread_id:
            return
        msgs = list(self.active_messages)
        idx = next((i for i, m in enumerate(msgs) if m.id == assistant_msg_id), -1)
        if idx <= 0:
            return
        target = msgs[idx]
        prompt = next((msgs[j].content for j in range(idx - 1, -1, -1) if msgs[j].role == "user"), "")
        if not prompt:
            return
        rw = await self._call_authed(lambda c: c.rewind_chat_thread(self.active_thread_id, from_ordinal=target.ordinal, include_ordinal=True))
        if not rw.ok:
            self.chat_error = rw.error or "Could not regenerate response. Please retry."
            yield rx.toast.error(self.chat_error)
            return
        self.active_messages = msgs[:idx]
        async for ev in self._run_rag_turn(self.active_thread_id, prompt):
            yield ev

    def export_chat_markdown(self):
        from rag_studio.export_utils import export_markdown_bytes

        _, data = export_markdown_bytes(self.active_thread_title, self.active_messages)
        return [rx.set_clipboard(data.decode("utf-8")), rx.toast.success("Conversation copied as Markdown")]

    def export_chat_markdown_file(self):
        from rag_studio.export_utils import export_markdown_bytes

        filename, data = export_markdown_bytes(self.active_thread_title, self.active_messages)
        return [
            rx.download(data=data, filename=filename, mime_type="text/markdown; charset=utf-8"),
            rx.toast.success(f"Exported {filename}", duration=2000),
        ]

    @rx.event
    async def export_chat_pdf(self):
        from rag_studio.export_utils import export_pdf_bytes

        try:
            filename, data = await asyncio.to_thread(
                export_pdf_bytes, self.active_thread_title, list(self.active_messages)
            )
        except Exception as exc:
            yield rx.toast.error(f"PDF export failed: {exc}")
            return
        yield rx.download(data=data, filename=filename, mime_type="application/pdf")
        yield rx.toast.success(f"Exported {filename}", duration=2000)

    @rx.event
    async def export_chat_docx(self):
        from rag_studio.export_utils import export_docx_bytes

        try:
            filename, data = await asyncio.to_thread(
                export_docx_bytes, self.active_thread_title, list(self.active_messages)
            )
        except Exception as exc:
            yield rx.toast.error(f"Word export failed: {exc}")
            return
        yield rx.download(
            data=data,
            filename=filename,
            mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        yield rx.toast.success(f"Exported {filename}", duration=2000)
