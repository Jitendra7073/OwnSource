"""Central Reflex application state: Supabase Auth, rotating sessions, isolated Documents/Jobs/Chat/Settings."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
import random
import re
import tempfile
import time
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

import reflex as rx

from rag_studio.meta import chat_meta, document_meta, job_meta, sync_browser_meta, sync_browser_url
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
_SUPPORTED_AUTH_METHODS = frozenset({"email", "google", "github"})
_LAST_AUTH_COOKIE_MAX_AGE_SEC = 30 * 24 * 60 * 60  # 30 days
_PENDING_OVERSIZE_DIR = Path(tempfile.gettempdir()) / "rag_studio_pending_uploads"
_PENDING_OVERSIZE_UPLOADS: dict[str, dict] = {}
_STAGED_UPLOAD_PATHS: dict[str, dict] = {}
_PENDING_TTL_SEC = 600
_UPLOAD_VISIBLE_TILE_LIMIT = 5
_REFRESH_LOCKS: dict[str, asyncio.Lock] = {}


def _cleanup_stale_pending_uploads() -> None:
    now = time.monotonic()
    stale_keys = [k for k, v in _PENDING_OVERSIZE_UPLOADS.items() if now - v.get("created_at", 0) > _PENDING_TTL_SEC]
    for key in stale_keys:
        entry = _PENDING_OVERSIZE_UPLOADS.pop(key, None)
        if entry and entry.get("path"):
            Path(entry["path"]).unlink(missing_ok=True)


def _format_file_size(num_bytes: int) -> str:
    size = max(0, int(num_bytes or 0))
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def _classify_upload_kind(suffix: str) -> str:
    ext = (suffix or "").lower()
    if ext in IMAGE_FORMATS:
        return "image"
    if ext == ".pdf":
        return "pdf"
    if ext in TEXT_FORMATS or ext in {".md", ".markdown", ".csv", ".html", ".htm", ".adoc", ".asciidoc", ".vtt"}:
        return "text"
    if ext in {".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx"}:
        return "office"
    return "file"


def _extract_docx_preview(path: Path, max_chars: int = 10_000) -> str:
    """Bounded plain-text preview for .docx files using the already-installed python-docx."""
    try:
        from docx import Document
    except ImportError:
        return ""
    doc = Document(str(path))
    parts: list[str] = []
    total = 0
    for para in doc.paragraphs:
        text = (para.text or "").strip()
        if not text:
            continue
        parts.append(text)
        total += len(text) + 2
        if total >= max_chars:
            break
    if total < max_chars:
        for table in doc.tables[:5]:
            for row in table.rows[:30]:
                line = " | ".join((cell.text or "").strip().replace("\n", " ") for cell in row.cells)
                if line.strip(" |"):
                    parts.append(line)
                    total += len(line) + 2
                if total >= max_chars:
                    break
            if total >= max_chars:
                break
    preview = "\n\n".join(parts)
    if len(preview) > max_chars:
        preview = preview[:max_chars].rstrip() + "\n\n… (preview truncated)"
    return preview


def _validate_staged_file(path: Path, filename: str) -> str | None:
    """Fast client-side pre-check mirroring backend ingestion_guard before staging."""
    import zipfile

    suffix = path.suffix.lower()
    try:
        size = path.stat().st_size
    except OSError:
        return f"'{filename}' could not be read."
    if size == 0:
        return f"'{filename}' is empty. Please select a valid document."
    if suffix == ".pdf":
        with path.open("rb") as fh:
            head = fh.read(8)
        if not head.startswith(b"%PDF-"):
            return f"'{filename}' does not match the PDF format. Please verify the original file."
    elif suffix in {".docx", ".pptx", ".xlsx"}:
        required = {
            ".docx": ("[Content_Types].xml", "word/document.xml"),
            ".pptx": ("[Content_Types].xml", "ppt/presentation.xml"),
            ".xlsx": ("[Content_Types].xml", "xl/workbook.xml"),
        }[suffix]
        try:
            with zipfile.ZipFile(path, "r") as zf:
                infos = zf.infolist()
                if len(infos) > 10_000:
                    return f"'{filename}' contains too many archive entries."
                total = 0
                names_lower: set[str] = set()
                for info in infos:
                    norm = info.filename.replace("\\", "/")
                    if info.filename.startswith(("/", "\\")) or ".." in Path(norm).parts:
                        return f"'{filename}' contains an unsafe archive path."
                    lname = norm.lower()
                    if lname.endswith(("vbaproject.bin", "vbadata.xml")):
                        return f"'{filename}' contains macros and cannot be uploaded."
                    names_lower.add(lname)
                    total += max(0, info.file_size)
                    if total > 200 * 1024 * 1024:
                        return f"'{filename}' exceeds safe uncompressed size limits."
                if total / max(1, size) > 100.0:
                    return f"'{filename}' exceeds safe compression ratio limits."
                if any(req.lower() not in names_lower for req in required):
                    return f"'{filename}' does not appear to be a valid {suffix.upper().lstrip('.')} document."
        except (zipfile.BadZipFile, EOFError, OSError, RuntimeError):
            return f"'{filename}' appears to be damaged or incomplete. Please re-save and try again."
    elif suffix in IMAGE_FORMATS:
        try:
            from PIL import Image

            with Image.open(path) as img:
                w, h = img.size
                if w * h > 25_000_000:
                    return f"'{filename}' exceeds the maximum image resolution ceiling."
                img.verify()
        except Exception:
            return f"'{filename}' appears to be a damaged or unsupported image."
    elif suffix in TEXT_FORMATS or suffix in {".md", ".markdown", ".csv", ".html", ".htm", ".adoc", ".asciidoc", ".vtt"}:
        with path.open("rb") as fh:
            sample = fh.read(8192)
        if not sample.startswith((b"\xff\xfe", b"\xfe\xff")) and b"\x00" in sample:
            return f"'{filename}' contains binary data and does not match a text document."
    return None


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


def _load_last_auth_cookie_secure() -> bool:
    for key in ("FRONTEND_BASE_URL", "REFLEX_FRONTEND_URL"):
        val = (os.getenv(key, "") or _read_env_key(_FRONTEND_ROOT / ".env", key)).strip().lower()
        if val.startswith("https://"):
            return True
    return False


DEFAULT_BACKEND_URL = _load_backend_url()
_LAST_AUTH_COOKIE_SECURE = _load_last_auth_cookie_secure()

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


def _format_day_divider(raw_ts: str) -> tuple[str, str]:
    """Return `(YYYY-MM-DD, 'Today 1:48 PM')` in local time for chat day-group dividers."""
    raw = (raw_ts or "").strip()
    if not raw or raw == "—":
        return "", ""
    from datetime import datetime, timedelta, timezone

    dt: datetime | None = None
    norm = raw.replace(" UTC", "+00:00")
    try:
        parsed = datetime.fromisoformat(norm.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            dt = parsed.astimezone()
        else:
            # Backend timestamps rendered by `_fmt_timestamp` are UTC strings without tz suffix.
            dt = parsed.replace(tzinfo=timezone.utc).astimezone()
    except ValueError:
        try:
            parsed = datetime.strptime(raw[:19], "%Y-%m-%d %H:%M:%S")
            dt = parsed.replace(tzinfo=timezone.utc).astimezone()
        except ValueError:
            return "", ""

    today = datetime.now().astimezone().date()
    msg_date = dt.date()
    if msg_date == today:
        day_label = "Today"
    elif msg_date == today - timedelta(days=1):
        day_label = "Yesterday"
    elif msg_date == today + timedelta(days=1):
        day_label = "Tomorrow"
    elif msg_date.year == today.year:
        day_label = f"{dt.strftime('%a, %b')} {dt.day}"
    else:
        day_label = f"{dt.strftime('%b')} {dt.day}, {dt.year}"

    hour_12 = dt.hour % 12 or 12
    ampm = "AM" if dt.hour < 12 else "PM"
    time_label = f"{hour_12}:{dt.minute:02d} {ampm}"
    return msg_date.isoformat(), f"{day_label} {time_label}"


def _stage_to_step(stage: str, state: str) -> int:
    if state == "succeeded" or stage == "complete":
        return 8
    if state == "queued":
        return 0
    return {"queued": 0, "starting": 1, "storing": 2, "parsing": 3, "transcript": 3,
            "screening": 4, "chunking": 5, "embedding": 6, "publishing": 7}.get(stage, 0)


@dataclass
class StagedUploadFile:
    id: str = ""
    name: str = ""
    suffix: str = ""
    kind: str = "file"
    size_label: str = ""
    size_bytes: int = 0
    content_type: str = "application/octet-stream"
    preview_url: str = ""
    text_preview: str = ""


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
    job_id: str = ""
    job_state: str = ""
    job_stage: str = ""
    job_stage_label: str = ""
    job_progress: int = 0
    job_work_count: str = ""
    job_error: str = ""
    has_determinate_progress: bool = False
    bulk_busy: bool = False
    is_selected: bool = False


@dataclass
class BulkOperationItem:
    operation_id: str = ""
    action: str = "move_to_trash"
    state: str = "queued"
    total: int = 0
    processed: int = 0
    succeeded: int = 0
    skipped: int = 0
    failed: int = 0
    pending_cleanup: int = 0
    progress_percent: int = 0
    title: str = ""
    summary: str = ""
    is_active: bool = True
    is_terminal: bool = False
    last_error: str = ""
    created_at: str = ""
    updated_at: str = ""
    completed_at: str = ""


@dataclass
class BulkFailedItem:
    document_id: str = ""
    document_name: str = ""
    state: str = "failed"
    error_code: str = ""
    error_message: str = ""
    attempts: int = 0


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
class AssetItem:
    asset_id: str = ""
    document_id: str = ""
    document_name: str = "Document"
    asset_type: str = "unknown"
    title: str = "Document visual"
    caption: str = ""
    page_label: str = ""
    width: int = 0
    height: int = 0
    mime_type: str = "image/png"
    url: str = ""
    download_url: str = ""
    unavailable: bool = False


@dataclass
class ChatMessage:
    id: str = ""
    ordinal: int = 0
    role: str = "user"
    content: str = ""
    created_at: str = ""
    display_time: str = ""
    date_divider: str = ""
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
    assets: list[AssetItem] = field(default_factory=list)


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


_STAGE_LABELS: dict[str, str] = {
    "queued": "Queued",
    "starting": "Starting",
    "storing": "Storing file",
    "parsing": "Extracting content",
    "describing_assets": "Analyzing images",
    "transcript": "Fetching transcript",
    "screening": "Screening content",
    "chunking": "Chunking",
    "embedding": "Generating embeddings",
    "publishing": "Saving to index",
    "complete": "Complete",
}


def _doc_from_dict(row: dict) -> DocumentItem:
    options = row.get("options") or {}
    if not isinstance(options, dict):
        options = {}
    parts = row.get("storage_parts") or []
    doc_state = str(row.get("state", "pending"))
    job_state = str(row.get("job_state") or "")
    job_stage = "queued" if job_state == "queued" else str(row.get("job_stage") or ("queued" if doc_state == "pending" else ""))
    detail = row.get("job_progress_detail") or {}
    if not isinstance(detail, dict):
        detail = {}
    raw_progress = int(row.get("job_progress") or 0) if job_state == "running" else (100 if doc_state == "ready" else 0)
    # Never report 100% until document indexing is confirmed ready in the DB.
    if doc_state != "ready":
        raw_progress = max(0, min(99, raw_progress))
    total = int(detail.get("total") or 0) if job_state == "running" else 0
    completed = int(detail.get("completed") or 0) if total else 0
    unit = str(detail.get("unit") or "items") if total else ""
    work_count = f"{completed:,} / {total:,} {unit}" if total else ""
    return DocumentItem(
        id=str(row.get("id", "")),
        name=str(row.get("name", "Untitled")),
        source_type=str(row.get("source_type", "file")),
        state=doc_state,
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
        job_id=str(row.get("job_id") or ""),
        job_state=job_state,
        job_stage=job_stage,
        job_stage_label=_STAGE_LABELS.get(job_stage, job_stage.replace("_", " ").title() if job_stage else "Queued"),
        job_progress=raw_progress,
        job_work_count=work_count,
        job_error=str(row.get("job_error") or ""),
        has_determinate_progress=(job_state == "running" and raw_progress > 0),
        bulk_busy=bool(row.get("bulk_busy", False)),
    )


_BULK_ACTIVE_STATES = frozenset({"queued", "processing", "pending_cleanup"})


def _bulk_summary_text(action: str, state: str, total: int, succeeded: int, skipped: int, failed: int, pending_cleanup: int) -> str:
    verb = "moved to Trash" if action == "move_to_trash" else "permanently deleted"
    removed_verb = "removed" if action == "permanent_delete" else verb
    if state == "queued":
        return f"Queued · {total:,} {'document' if total == 1 else 'documents'}"
    if state == "processing":
        return f"{succeeded + skipped + failed + pending_cleanup:,} of {total:,} processed"
    if state == "pending_cleanup":
        base = f"{succeeded + pending_cleanup:,} {'document' if (succeeded + pending_cleanup) == 1 else 'documents'} {removed_verb}."
        return f"{base} Storage cleanup is pending for {pending_cleanup:,}."
    parts: list[str] = []
    if succeeded:
        parts.append(f"{succeeded:,} {'document' if succeeded == 1 else 'documents'} {verb}.")
    if skipped:
        parts.append(f"{skipped:,} skipped.")
    if failed:
        parts.append(f"{failed:,} failed.")
    if not parts:
        return f"Operation finished ({state.replace('_', ' ')})."
    return " ".join(parts)


def _bulk_op_from_dict(row: dict) -> BulkOperationItem:
    action = str(row.get("action") or "move_to_trash")
    state = str(row.get("state") or row.get("status") or "queued")
    total = max(0, int(row.get("total") or 0))
    processed = max(0, int(row.get("processed") or 0))
    succeeded = max(0, int(row.get("succeeded") or 0))
    skipped = max(0, int(row.get("skipped") or 0))
    failed = max(0, int(row.get("failed") or 0))
    pending_cleanup = max(0, int(row.get("pending_cleanup") or 0))
    if state in {"completed", "completed_with_errors"} and total > 0:
        pct = 100
    elif total > 0:
        pct = max(0, min(99 if state in _BULK_ACTIVE_STATES else 100, int((processed / total) * 100)))
    else:
        pct = 0
    if action == "move_to_trash":
        title = "Moving documents to Trash" if state in _BULK_ACTIVE_STATES else "Move to Trash"
    else:
        if state == "pending_cleanup":
            title = "Removing documents · cleanup pending"
        elif state in _BULK_ACTIVE_STATES:
            title = "Permanently deleting documents"
        else:
            title = "Permanent deletion"
    is_active = state in _BULK_ACTIVE_STATES
    return BulkOperationItem(
        operation_id=str(row.get("operation_id") or row.get("id") or ""),
        action=action,
        state=state,
        total=total,
        processed=processed,
        succeeded=succeeded,
        skipped=skipped,
        failed=failed,
        pending_cleanup=pending_cleanup,
        progress_percent=pct,
        title=title,
        summary=_bulk_summary_text(action, state, total, succeeded, skipped, failed, pending_cleanup),
        is_active=is_active,
        is_terminal=not is_active,
        last_error=str(row.get("last_error") or ""),
        created_at=_fmt_timestamp(row.get("created_at")),
        updated_at=_fmt_timestamp(row.get("updated_at")),
        completed_at=_fmt_timestamp(row.get("completed_at")) if row.get("completed_at") else "",
    )


def _job_from_dict(row: dict) -> JobItem:
    state = str(row.get("state", "queued"))
    stage = "queued" if state == "queued" else str(row.get("stage", "queued"))
    detail = row.get("progress_detail") or {}
    messages = {
        "queued": "Your upload is saved. Waiting jobs start when a worker is available; a large document may be ahead of this one.",
        "starting": "Worker assigned; loading processing libraries",
        "storing": "Validating and storing the original document",
        "parsing": "Extracting text, tables and visual assets",
        "describing_assets": "Analyzing extracted images, diagrams, charts and logos",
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


def _asset_from_dict(row: dict) -> AssetItem:
    pages = row.get("pages") or []
    page_val = row.get("page")
    if isinstance(pages, list) and len(pages) > 1:
        page_label = f"Pages {', '.join(str(p) for p in pages[:4])}" + ("…" if len(pages) > 4 else "")
    elif page_val is not None:
        page_label = f"Page {page_val}"
    else:
        page_label = ""
    url = str(row.get("url") or "")
    return AssetItem(
        asset_id=str(row.get("asset_id") or row.get("id") or ""),
        document_id=str(row.get("document_id") or ""),
        document_name=str(row.get("document_name") or "Document"),
        asset_type=str(row.get("asset_type") or "unknown").replace("_", " ").title(),
        title=str(row.get("title") or "Document visual"),
        caption=str(row.get("caption") or row.get("description") or ""),
        page_label=page_label,
        width=int(row.get("width") or 0),
        height=int(row.get("height") or 0),
        mime_type=str(row.get("mime_type") or "image/png"),
        url=url,
        download_url=str(row.get("download_url") or url),
        unavailable=bool(row.get("unavailable", False)) or not url,
    )


def _clone_message(m: ChatMessage, **overrides) -> ChatMessage:
    return ChatMessage(
        id=overrides.get("id", m.id),
        ordinal=overrides.get("ordinal", m.ordinal),
        role=overrides.get("role", m.role),
        content=overrides.get("content", m.content),
        created_at=overrides.get("created_at", m.created_at),
        display_time=overrides.get("display_time", m.display_time),
        date_divider=overrides.get("date_divider", m.date_divider),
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
        assets=overrides.get("assets", m.assets),
    )


def _message_from_dict(row: dict) -> ChatMessage:
    raw_sources = row.get("sources") or []
    citations = [_citation_from_dict(i + 1, s) for i, s in enumerate(raw_sources) if isinstance(s, dict)]
    raw_assets = row.get("assets") or []
    assets = [_asset_from_dict(a) for a in raw_assets if isinstance(a, dict)]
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
        assets=assets,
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
    def _extract_route_thread_id(self) -> str:
        path = (self.router.url.path or "").strip("/")
        parts = [p for p in path.split("/") if p]
        if len(parts) == 2 and parts[0] == "chat":
            return parts[1].strip()
        query = self.router.url.query_parameters or {}
        if "thread_id" in query:
            return str(query["thread_id"]).strip()
        return ""

    def _is_on_chat_route(self) -> bool:
        path = self.router.url.path or "/"
        return path == "/" or path == "/chat" or path.startswith("/chat/")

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
    # Browser-scoped UX preference only (never used for auth/authz); preserved across logout.
    last_auth_method: str = rx.Cookie(
        "",
        name="rag_last_auth_method",
        path="/",
        max_age=_LAST_AUTH_COOKIE_MAX_AGE_SEC,
        same_site="lax",
        secure=True if _LAST_AUTH_COOKIE_SECURE else None,
    )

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
    pref_process_images: str = rx.LocalStorage("true", name="rag_pref_process_images")
    pref_answer_depth: str = rx.LocalStorage("5", name="rag_pref_answer_depth")
    pref_query_mode: str = rx.LocalStorage("answers", name="rag_pref_query_mode")
    pref_auto_select_docs: str = rx.LocalStorage("true", name="rag_pref_auto_select_docs")
    pref_typewriter: str = rx.LocalStorage("true", name="rag_pref_typewriter")

    settings_tab: str = "connection"
    default_process_images: bool = True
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
    docs_total_matching: int = 0
    docs_has_more: bool = False
    docs_search: str = ""
    docs_search_generation: int = 0
    docs_state_filter: str = "all"

    # Isolated Active & Trash bulk selection state (never loads thousands of rows into frontend)
    active_selected_ids: list[str] = []
    active_all_matching: bool = False
    active_selection_token: str = ""
    active_selection_total: int = 0
    active_excluded_ids: list[str] = []

    trash_selected_ids: list[str] = []
    trash_all_matching: bool = False
    trash_selection_token: str = ""
    trash_selection_total: int = 0
    trash_excluded_ids: list[str] = []

    bulk_confirm_open: bool = False
    bulk_confirm_action: str = ""
    bulk_confirm_count: int = 0
    bulk_confirm_idempotency_key: str = ""
    bulk_submitting: bool = False
    bulk_selecting_all: bool = False
    bulk_error: str = ""

    bulk_operations: list[BulkOperationItem] = []
    bulk_dismissed_op_ids: list[str] = []
    bulk_polling_active: bool = False
    bulk_poll_generation: int = 0
    bulk_reported_terminal_ids: list[str] = []
    bulk_refreshed_cleanup_ids: list[str] = []
    bulk_failures_open: bool = False
    bulk_failures_op_id: str = ""
    bulk_failures_loading: bool = False
    bulk_failures_items: list[BulkFailedItem] = []
    bulk_retrying_op_id: str = ""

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

    upload_process_images: bool = True
    upload_chunk_size: int = 1000
    upload_chunk_overlap: int = 200
    upload_advanced_open: bool = False
    uploading: bool = False
    upload_error: str = ""
    upload_max_bytes: int = _MAX_FRONTEND_UPLOAD_BYTES
    upload_max_raw_split_bytes: int = _MAX_FRONTEND_RAW_SPLIT_BYTES
    upload_storage_backend: str = "cloudinary"

    staged_uploads: list[StagedUploadFile] = []
    staging_files: bool = False
    upload_preview_open: bool = False
    upload_preview_mode: str = "grid"
    upload_preview_file: StagedUploadFile = StagedUploadFile()

    doc_assets: list[AssetItem] = []
    doc_assets_loading: bool = False
    asset_lightbox_open: bool = False
    active_asset: AssetItem = AssetItem()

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
    chats_loaded: bool = False
    sidebar_bootstrap_inflight: bool = False
    thread_messages_loading: bool = False
    auth_checking: bool = False
    signing_out: bool = False

    # Per-item action spinner flags (documents & conversations)
    busy_doc_id: str = ""
    trashing_doc: bool = False
    purging_doc: bool = False
    restoring_doc: bool = False
    busy_thread_id: str = ""
    opening_thread_id: str = ""
    renaming_chat: bool = False
    deleting_chat: bool = False
    rewinding_message_id: str = ""
    copied_message_id: str = ""

    # Shared chat-management dialogs (avoids Radix trigger nesting inside rx.foreach)
    rename_chat_open: bool = False
    rename_chat_id: str = ""
    rename_chat_title: str = ""

    delete_chat_open: bool = False
    delete_chat_id: str = ""
    delete_chat_title: str = ""

    chat_input: str = ""
    selected_doc_ids: list[str] = []
    query_k: int = 5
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

    def _record_last_auth_method(self, method: str) -> None:
        normalized = (method or "").strip().lower()
        if normalized in _SUPPORTED_AUTH_METHODS:
            self.last_auth_method = normalized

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
        self.auth_checking = False
        self.pending_oauth_provider = ""
        self.pending_code_verifier = ""
        self.documents = []
        self.chat_source_options = []
        self.docs_summary_total = 0
        self.docs_summary_ready = 0
        self.docs_summary_pending = 0
        self.docs_summary_failed = 0
        self.docs_total_matching = 0
        self.docs_search = ""
        self.docs_state_filter = "all"
        self.active_selected_ids = []
        self.active_all_matching = False
        self.active_selection_token = ""
        self.active_selection_total = 0
        self.active_excluded_ids = []
        self.trash_selected_ids = []
        self.trash_all_matching = False
        self.trash_selection_token = ""
        self.trash_selection_total = 0
        self.trash_excluded_ids = []
        self.bulk_confirm_open = False
        self.bulk_confirm_action = ""
        self.bulk_confirm_count = 0
        self.bulk_confirm_idempotency_key = ""
        self.bulk_submitting = False
        self.bulk_selecting_all = False
        self.bulk_error = ""
        self.bulk_operations = []
        self.bulk_dismissed_op_ids = []
        self.bulk_polling_active = False
        self.bulk_poll_generation += 1
        self.bulk_reported_terminal_ids = []
        self.bulk_refreshed_cleanup_ids = []
        self.bulk_failures_open = False
        self.bulk_failures_op_id = ""
        self.bulk_failures_items = []
        self.recent_jobs = []
        self.active_document = DocumentItem()
        self.active_job = JobItem()
        self.threads = []
        self.chats_loading = False
        self.chats_loaded = False
        self.thread_messages_loading = False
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
        needs_check = (not self.access_token) or (not self.user_id)
        if needs_check:
            self.auth_checking = True
        try:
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
        finally:
            self.auth_checking = False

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
    def valid_last_auth_method(self) -> str:
        """Return remembered auth method only if it is currently supported and enabled."""
        value = (self.last_auth_method or "").strip().lower()
        if value == "email":
            return "email"
        if value in {"google", "github"} and value in self.enabled_oauth_providers:
            return value
        return ""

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
        """Current server-filtered page annotated with live selection state."""
        all_match = self.trash_all_matching if self.docs_view_mode == "trash" else self.active_all_matching
        excluded = set(self.trash_excluded_ids if self.docs_view_mode == "trash" else self.active_excluded_ids)
        selected = set(self.trash_selected_ids if self.docs_view_mode == "trash" else self.active_selected_ids)
        out: list[DocumentItem] = []
        for d in self.documents:
            is_sel = (d.id not in excluded) if all_match else (d.id in selected)
            out.append(
                DocumentItem(
                    id=d.id,
                    name=d.name,
                    source_type=d.source_type,
                    state=d.state,
                    cloud_public_id=d.cloud_public_id,
                    storage_mode=d.storage_mode,
                    part_count=d.part_count,
                    chunk_count=d.chunk_count,
                    retrieval_enabled=d.retrieval_enabled,
                    deleted_at=d.deleted_at,
                    created_at=d.created_at,
                    process_images=d.process_images,
                    chunk_size=d.chunk_size,
                    chunk_overlap=d.chunk_overlap,
                    options_json=d.options_json,
                    job_id=d.job_id,
                    job_state=d.job_state,
                    job_stage=d.job_stage,
                    job_stage_label=d.job_stage_label,
                    job_progress=d.job_progress,
                    job_work_count=d.job_work_count,
                    job_error=d.job_error,
                    has_determinate_progress=d.has_determinate_progress,
                    bulk_busy=d.bulk_busy,
                    is_selected=is_sel and not d.bulk_busy,
                )
            )
        return out

    @rx.var
    def bulk_is_all_matching(self) -> bool:
        return self.trash_all_matching if self.docs_view_mode == "trash" else self.active_all_matching

    @rx.var
    def bulk_selected_count(self) -> int:
        if self.docs_view_mode == "trash":
            if self.trash_all_matching:
                return max(0, self.trash_selection_total - len(self.trash_excluded_ids))
            return len(self.trash_selected_ids)
        if self.active_all_matching:
            return max(0, self.active_selection_total - len(self.active_excluded_ids))
        return len(self.active_selected_ids)

    @rx.var
    def bulk_page_eligible_count(self) -> int:
        return sum(1 for d in self.documents if not d.bulk_busy)

    @rx.var
    def bulk_page_selected_count(self) -> int:
        all_match = self.trash_all_matching if self.docs_view_mode == "trash" else self.active_all_matching
        excluded = set(self.trash_excluded_ids if self.docs_view_mode == "trash" else self.active_excluded_ids)
        selected = set(self.trash_selected_ids if self.docs_view_mode == "trash" else self.active_selected_ids)
        count = 0
        for d in self.documents:
            if d.bulk_busy:
                continue
            if (d.id not in excluded) if all_match else (d.id in selected):
                count += 1
        return count

    @rx.var
    def bulk_header_checked(self) -> bool | str:
        eligible = self.bulk_page_eligible_count
        selected = self.bulk_page_selected_count
        if eligible == 0 or selected == 0:
            return False
        if selected >= eligible:
            return True
        return "indeterminate"

    @rx.var
    def bulk_show_select_all_banner(self) -> bool:
        if self.bulk_is_all_matching:
            return self.bulk_selected_count > 0
        eligible = self.bulk_page_eligible_count
        return (
            eligible > 0
            and self.bulk_page_selected_count >= eligible
            and self.docs_total_matching > eligible
        )

    @rx.var
    def bulk_select_all_total_display(self) -> int:
        if self.docs_view_mode == "trash" and self.trash_all_matching:
            return self.trash_selection_total
        if self.docs_view_mode != "trash" and self.active_all_matching:
            return self.active_selection_total
        return self.docs_total_matching

    @rx.var
    def bulk_page_noun(self) -> str:
        return "document" if self.bulk_page_selected_count == 1 else "documents"

    @rx.var
    def bulk_selected_noun(self) -> str:
        return "document" if self.bulk_selected_count == 1 else "documents"

    @rx.var
    def bulk_excluded_count(self) -> int:
        if self.docs_view_mode == "trash":
            return len(self.trash_excluded_ids)
        return len(self.active_excluded_ids)

    @rx.var
    def docs_total_pages(self) -> int:
        if self.docs_total_matching <= 0:
            return 1
        return max(1, math.ceil(self.docs_total_matching / max(1, self.docs_limit)))

    @rx.var
    def bulk_confirm_title(self) -> str:
        n = self.bulk_confirm_count
        noun = "document" if n == 1 else "documents"
        if self.bulk_confirm_action == "permanent_delete":
            return f"Permanently delete {n:,} {noun}?"
        return f"Move {n:,} {noun} to Trash?"

    @rx.var
    def bulk_confirm_description(self) -> str:
        if self.bulk_confirm_action == "permanent_delete":
            return (
                "These documents and their associated data will be permanently deleted. "
                "This action cannot be undone."
            )
        return (
            "These documents will no longer be used in chat answers. "
            "You can restore them from Trash."
        )

    @rx.var
    def bulk_visible_operations(self) -> list[BulkOperationItem]:
        dismissed = set(self.bulk_dismissed_op_ids)
        return [op for op in self.bulk_operations if op.operation_id not in dismissed]

    @rx.var
    def bulk_has_active_operations(self) -> bool:
        return any(op.is_active for op in self.bulk_operations)

    @rx.var
    def display_messages(self) -> list[ChatMessage]:
        """Attach formatted time + day-group divider (`Today 1:48 PM`, etc.) on each new day."""
        result: list[ChatMessage] = []
        last_day_key = ""
        for m in self.active_messages:
            day_key, label = _format_day_divider(m.created_at)
            divider = ""
            if day_key and day_key != last_day_key:
                divider = label
                last_day_key = day_key
            result.append(_clone_message(m, date_divider=divider, display_time=label or m.created_at))
        return result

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

    def _clear_bulk_selection(self, view: str | None = None) -> None:
        target = view or self.docs_view_mode
        if target == "trash":
            self.trash_selected_ids = []
            self.trash_all_matching = False
            self.trash_selection_token = ""
            self.trash_selection_total = 0
            self.trash_excluded_ids = []
        else:
            self.active_selected_ids = []
            self.active_all_matching = False
            self.active_selection_token = ""
            self.active_selection_total = 0
            self.active_excluded_ids = []
        self.bulk_error = ""

    def _clear_all_bulk_selections(self) -> None:
        self._clear_bulk_selection("active")
        self._clear_bulk_selection("trash")

    @rx.event
    async def set_docs_search(self, value: str):
        self.docs_search = value
        self.docs_offset = 0
        self._clear_bulk_selection(self.docs_view_mode)
        self.docs_search_generation += 1
        gen = self.docs_search_generation
        yield AppState.debounced_docs_search(gen)

    @rx.event(background=True)
    async def debounced_docs_search(self, generation: int):
        await asyncio.sleep(0.25)
        async with self:
            if self.docs_search_generation != generation:
                return
            limit = self.docs_limit
            only_deleted = self.docs_view_mode == "trash"
            search = self.docs_search
            state = "all" if only_deleted else self.docs_state_filter
            token = self.access_token
        res = await RagBackendClient(DEFAULT_BACKEND_URL, token).list_documents(
            limit=limit,
            offset=0,
            only_deleted=only_deleted,
            search=search,
            state=state,
            include_meta=True,
        )
        async with self:
            if self.docs_search_generation != generation:
                return
            if res.ok and isinstance(res.data, dict):
                rows = res.data.get("items") or []
                self.documents = [_doc_from_dict(r) for r in rows if isinstance(r, dict)]
                self.docs_total_matching = int(res.data.get("total") or 0)
                self.docs_has_more = bool(res.data.get("has_more", False))
            elif not res.ok and res.status_code != 401:
                self.docs_error = res.error

    @rx.event
    async def set_docs_state_filter(self, value: str | list[str]):
        self.docs_state_filter = value[0] if isinstance(value, list) and value else str(value)
        self.docs_offset = 0
        self._clear_bulk_selection("active")
        async for ev in self.load_documents():
            yield ev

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
        self.opening_thread_id = thread_id
        yield
        try:
            if self._is_on_chat_route():
                async for ev in self.select_thread(thread_id):
                    yield ev
            else:
                self.active_thread_id = thread_id
                yield rx.redirect(f"/chat/{thread_id}")
        finally:
            self.opening_thread_id = ""

    @rx.event
    async def start_new_chat_and_navigate(self):
        self.close_mobile_nav()
        if self._is_on_chat_route():
            async for ev in self.new_chat():
                yield ev
        else:
            self.active_thread_id = ""
            self.active_messages = []
            self.chat_error = ""
            self.editing_message_id = ""
            self.chat_input = ""
            self.query_mode = "answers"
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

    @rx.event(background=True)
    async def copy_message_text(self, msg_id: str, text: str, label: str = "Copied"):
        async with self:
            self.copied_message_id = msg_id
            yield rx.set_clipboard(text)
            yield rx.toast.success(label, duration=1800)
        await asyncio.sleep(1.8)
        async with self:
            if self.copied_message_id == msg_id:
                self.copied_message_id = ""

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
        self._record_last_auth_method("email")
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
        self._record_last_auth_method("email")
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
        self._record_last_auth_method(provider)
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
        self.signing_out = True
        yield
        try:
            if self.access_token:
                await self._client().auth_logout()
            self._clear_session_and_workspace()
            yield rx.toast.info("Signed out", duration=1600)
            yield rx.redirect("/login")
        finally:
            self.signing_out = False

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
        yield sync_browser_meta(
            "Settings & Account · RAG Studio",
            "Manage workspace preferences, defaults, API connectivity, rate limits, and account details.",
        )
        self._sync_prefs_from_storage()

    # ------------------------------------------------------------------
    # Documents, Trash, Restore, Purge, Retrieval Toggle, Bulk Selection
    # ------------------------------------------------------------------
    def _apply_docs_meta_payload(self, payload) -> None:
        if isinstance(payload, dict) and "items" in payload:
            rows = payload.get("items") or []
            self.documents = [_doc_from_dict(r) for r in rows if isinstance(r, dict)]
            self.docs_total_matching = int(payload.get("total") or 0)
            self.docs_has_more = bool(payload.get("has_more", False))
        else:
            rows = payload if isinstance(payload, list) else []
            self.documents = [_doc_from_dict(r) for r in rows if isinstance(r, dict)]
            self.docs_total_matching = len(rows)
            self.docs_has_more = len(rows) >= self.docs_limit

    @rx.event
    async def load_documents(self):
        self.docs_loading = True
        self.docs_error = ""
        yield
        only_deleted = self.docs_view_mode == "trash"
        state_filter = "all" if only_deleted else self.docs_state_filter
        res = await self._call_authed(
            lambda c: c.list_documents(
                limit=self.docs_limit,
                offset=self.docs_offset,
                only_deleted=only_deleted,
                search=self.docs_search,
                state=state_filter,
                include_meta=True,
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
        self._apply_docs_meta_payload(res.data)
        # Step back to the last valid page if current page became empty after deletions.
        if not self.documents and self.docs_offset > 0 and self.docs_total_matching > 0:
            self.docs_offset = max(0, ((self.docs_total_matching - 1) // max(1, self.docs_limit)) * self.docs_limit)
            res2 = await self._call_authed(
                lambda c: c.list_documents(
                    limit=self.docs_limit,
                    offset=self.docs_offset,
                    only_deleted=only_deleted,
                    search=self.docs_search,
                    state=state_filter,
                    include_meta=True,
                )
            )
            if res2.ok:
                self._apply_docs_meta_payload(res2.data)

        if self.docs_view_mode == "active" and not self.docs_search.strip() and self.docs_state_filter == "all":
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
        next_mode = mode[0] if isinstance(mode, list) and mode else str(mode)
        if next_mode == self.docs_view_mode:
            return
        self._clear_all_bulk_selections()
        self.docs_view_mode = next_mode
        self.docs_offset = 0
        self.bulk_confirm_open = False
        async for ev in self.load_documents():
            yield ev
        await self.load_document_summary_and_sources()

    @rx.event
    async def load_bulk_operations(self):
        res = await self._call_authed(lambda c: c.list_bulk_operations(limit=10))
        if res.ok and isinstance(res.data, list):
            self.bulk_operations = [_bulk_op_from_dict(r) for r in res.data if isinstance(r, dict)]
            for op in self.bulk_operations:
                if op.is_terminal and op.operation_id not in self.bulk_reported_terminal_ids:
                    # On initial load, mark already-completed historical operations as already reported.
                    self.bulk_reported_terminal_ids = [*self.bulk_reported_terminal_ids, op.operation_id][-50:]

    @rx.event
    async def on_documents_load(self):
        self.close_mobile_nav()
        self.polling_active = False
        if not await self._ensure_authenticated():
            yield rx.redirect("/login")
            return
        yield sync_browser_meta(
            "Knowledge Base · RAG Studio",
            "Browse, search, manage, and organize documents, videos, and extracted visuals powering your RAG workspace.",
        )
        self.docs_loading = True
        self.docs_error = ""
        self.bulk_error = ""
        yield
        only_deleted = self.docs_view_mode == "trash"
        state_filter = "all" if only_deleted else self.docs_state_filter
        docs_coro = self._call_authed(
            lambda c: c.list_documents(
                limit=self.docs_limit,
                offset=self.docs_offset,
                only_deleted=only_deleted,
                search=self.docs_search,
                state=state_filter,
                include_meta=True,
            )
        )
        sum_coro = self._call_authed(lambda c: c.document_summary())
        opts_coro = self._call_authed(lambda c: c.list_documents(limit=100, offset=0, only_deleted=False))
        ops_coro = self._call_authed(lambda c: c.list_bulk_operations(limit=10))
        docs_res, sum_res, opts_res, ops_res = await asyncio.gather(docs_coro, sum_coro, opts_coro, ops_coro)

        if docs_res.status_code == 401:
            self._clear_session_and_workspace()
            self.docs_loading = False
            yield rx.redirect("/login")
            return
        if not docs_res.ok:
            self.docs_error = docs_res.error
        else:
            self._apply_docs_meta_payload(docs_res.data)

        if sum_res.ok and isinstance(sum_res.data, dict):
            self.docs_summary_total = int(sum_res.data.get("active_total") or 0)
            self.docs_summary_ready = int(sum_res.data.get("ready") or 0)
            self.docs_summary_pending = int(sum_res.data.get("pending") or 0)
            self.docs_summary_failed = int(sum_res.data.get("failed") or 0)
        if opts_res.ok and isinstance(opts_res.data, list):
            self.chat_source_options = [_doc_from_dict(r) for r in opts_res.data if isinstance(r, dict)]
            eligible_ids = {d.id for d in self.eligible_chat_documents}
            if self.selected_doc_ids:
                self.selected_doc_ids = [x for x in self.selected_doc_ids if x in eligible_ids]
            elif self.auto_select_ready_docs and eligible_ids:
                self.selected_doc_ids = [d.id for d in self.eligible_chat_documents][:10]
        if ops_res.ok and isinstance(ops_res.data, list):
            loaded_ops = [_bulk_op_from_dict(r) for r in ops_res.data if isinstance(r, dict)]
            # Keep only active ops + non-dismissed most recent ops.
            self.bulk_operations = [
                op for op in loaded_ops if op.is_active or op.operation_id not in self.bulk_dismissed_op_ids
            ]
            # Seed reported IDs for already-terminal ops so page load doesn't replay old toasts.
            seen_term = set(self.bulk_reported_terminal_ids)
            for op in self.bulk_operations:
                if op.is_terminal:
                    seen_term.add(op.operation_id)
            self.bulk_reported_terminal_ids = list(seen_term)[-50:]
            if any(op.is_active for op in self.bulk_operations):
                self.bulk_polling_active = True
                self.bulk_poll_generation += 1
                yield AppState.poll_bulk_operations_loop(self.bulk_poll_generation)
        self.docs_loading = False
        if self.docs_view_mode == "active" and any(d.state == "pending" for d in self.documents):
            self.polling_active = True
            self.poll_generation += 1
            yield AppState.poll_docs_loop(self.poll_generation)

    @rx.event
    def toggle_select_document(self, doc_id: str, checked: bool) -> None:
        if not doc_id:
            return
        if self.docs_view_mode == "trash":
            if self.trash_all_matching:
                excluded = set(self.trash_excluded_ids)
                if checked:
                    excluded.discard(doc_id)
                else:
                    excluded.add(doc_id)
                self.trash_excluded_ids = list(excluded)
            else:
                selected = set(self.trash_selected_ids)
                if checked:
                    selected.add(doc_id)
                else:
                    selected.discard(doc_id)
                self.trash_selected_ids = list(selected)
        else:
            if self.active_all_matching:
                excluded = set(self.active_excluded_ids)
                if checked:
                    excluded.discard(doc_id)
                else:
                    excluded.add(doc_id)
                self.active_excluded_ids = list(excluded)
            else:
                selected = set(self.active_selected_ids)
                if checked:
                    selected.add(doc_id)
                else:
                    selected.discard(doc_id)
                self.active_selected_ids = list(selected)
        self.bulk_error = ""

    @rx.event
    def toggle_select_current_page(self, checked: bool | str) -> None:
        """Header tri-state checkbox toggles only the current page's eligible documents."""
        should_select = (self.bulk_page_selected_count < self.bulk_page_eligible_count)
        page_ids = [d.id for d in self.documents if not d.bulk_busy]
        if not page_ids:
            return
        if self.docs_view_mode == "trash":
            if not should_select and self.trash_all_matching:
                self._clear_bulk_selection("trash")
                return
            if self.trash_all_matching:
                excluded = set(self.trash_excluded_ids) - set(page_ids)
                self.trash_excluded_ids = list(excluded)
            else:
                selected = set(self.trash_selected_ids)
                if should_select:
                    selected.update(page_ids)
                else:
                    selected.difference_update(page_ids)
                self.trash_selected_ids = list(selected)
        else:
            if not should_select and self.active_all_matching:
                self._clear_bulk_selection("active")
                return
            if self.active_all_matching:
                excluded = set(self.active_excluded_ids) - set(page_ids)
                self.active_excluded_ids = list(excluded)
            else:
                selected = set(self.active_selected_ids)
                if should_select:
                    selected.update(page_ids)
                else:
                    selected.difference_update(page_ids)
                self.active_selected_ids = list(selected)
        self.bulk_error = ""

    @rx.event
    async def select_all_matching_documents(self):
        if self.bulk_selecting_all:
            return
        self.bulk_selecting_all = True
        self.bulk_error = ""
        yield
        try:
            view = self.docs_view_mode
            state_filter = "all" if view == "trash" else self.docs_state_filter
            res = await self._call_authed(
                lambda c: c.create_selection_token(
                    view=view,
                    search=self.docs_search,
                    state=state_filter,
                )
            )
            if not res.ok or not isinstance(res.data, dict):
                self.bulk_error = res.error or "Could not create selection scope."
                return
            token = str(res.data.get("selection_token") or "")
            count = int(res.data.get("count") or 0)
            if count <= 0 or not token:
                self.bulk_error = "No matching documents available to select."
                return
            if view == "trash":
                self.trash_all_matching = True
                self.trash_selection_token = token
                self.trash_selection_total = count
                self.trash_excluded_ids = []
                self.trash_selected_ids = []
            else:
                self.active_all_matching = True
                self.active_selection_token = token
                self.active_selection_total = count
                self.active_excluded_ids = []
                self.active_selected_ids = []
            self.docs_total_matching = count
        finally:
            self.bulk_selecting_all = False

    @rx.event
    def clear_bulk_selection(self) -> None:
        self._clear_bulk_selection(self.docs_view_mode)

    @rx.event
    def open_bulk_confirm_dialog(self, action: str):
        if self.bulk_selected_count <= 0:
            return
        if action not in {"move_to_trash", "permanent_delete"}:
            return
        if action == "permanent_delete" and self.docs_view_mode != "trash":
            return
        if action == "move_to_trash" and self.docs_view_mode != "active":
            return
        self.bulk_confirm_action = action
        self.bulk_confirm_count = self.bulk_selected_count
        self.bulk_confirm_idempotency_key = f"bulk-{uuid4()}"
        self.bulk_error = ""
        self.bulk_confirm_open = True

    @rx.event
    def close_bulk_confirm_dialog(self, open_val: bool = False) -> None:
        if self.bulk_submitting:
            return
        self.bulk_confirm_open = bool(open_val)

    @rx.event
    async def submit_bulk_delete(self):
        if self.bulk_submitting or not self.bulk_confirm_open:
            return
        action = self.bulk_confirm_action
        confirmed_count = self.bulk_confirm_count
        idem_key = self.bulk_confirm_idempotency_key or f"bulk-{uuid4()}"
        is_trash = self.docs_view_mode == "trash"
        all_match = self.trash_all_matching if is_trash else self.active_all_matching
        if all_match:
            token = self.trash_selection_token if is_trash else self.active_selection_token
            excluded = self.trash_excluded_ids if is_trash else self.active_excluded_ids
            selection = {
                "mode": "all_matching",
                "selection_token": token,
                "excluded_ids": list(excluded),
            }
        else:
            ids = self.trash_selected_ids if is_trash else self.active_selected_ids
            selection = {
                "mode": "explicit",
                "document_ids": list(ids),
            }

        self.bulk_submitting = True
        self.bulk_error = ""
        yield
        try:
            res = await self._call_authed(
                lambda c: c.bulk_delete_documents(
                    action=action,
                    selection=selection,
                    idempotency_key=idem_key,
                    confirmed_count=confirmed_count,
                )
            )
            if not res.ok:
                if res.error_code == "SELECTION_CHANGED":
                    new_count = int(res.error_detail.get("current_count") or 0)
                    if new_count > 0:
                        if all_match:
                            if is_trash:
                                self.trash_selection_total = new_count + len(self.trash_excluded_ids)
                            else:
                                self.active_selection_total = new_count + len(self.active_excluded_ids)
                        self.docs_total_matching = max(self.docs_total_matching, new_count)
                        self.bulk_confirm_count = new_count
                        self.bulk_confirm_idempotency_key = f"bulk-{uuid4()}"
                    self.bulk_error = res.error or "The selection changed. Please review the updated count and confirm again."
                    yield rx.toast.warning(self.bulk_error, duration=4000)
                elif res.error_code == "INVALID_SELECTION_TOKEN":
                    self.bulk_confirm_open = False
                    self._clear_bulk_selection(self.docs_view_mode)
                    self.bulk_error = res.error
                    yield rx.toast.warning("Selection expired. Please select documents again.", duration=4000)
                else:
                    # Preserve selection so the user can safely retry.
                    self.bulk_error = res.error or "Could not start bulk operation."
                    yield rx.toast.error(self.bulk_error, duration=4000)
                return

            payload = res.data if isinstance(res.data, dict) else {}
            op_id = str(payload.get("operation_id") or "")
            total = int(payload.get("total") or confirmed_count)
            status = str(payload.get("status") or "queued")
            op_item = _bulk_op_from_dict({
                "operation_id": op_id,
                "action": action,
                "state": status,
                "total": total,
                "processed": 0,
                "succeeded": 0,
                "skipped": 0,
                "failed": 0,
                "pending_cleanup": 0,
            })
            self.bulk_operations = [
                op_item,
                *[o for o in self.bulk_operations if o.operation_id != op_id],
            ][:8]
            self.bulk_confirm_open = False
            self._clear_bulk_selection(self.docs_view_mode)
            verb = "move to Trash" if action == "move_to_trash" else "permanent deletion"
            yield rx.toast.info(f"Queued {verb} for {total:,} {'document' if total == 1 else 'documents'}.", duration=3000)
            self.bulk_polling_active = True
            self.bulk_poll_generation += 1
            yield AppState.poll_bulk_operations_loop(self.bulk_poll_generation)
        finally:
            self.bulk_submitting = False

    @rx.event(background=True)
    async def poll_bulk_operations_loop(self, generation: int = 0):
        """Lightweight backoff+jitter polling for active bulk ops; stops on terminal state."""
        failures = 0
        while True:
            async with self:
                if not self.bulk_polling_active or self.bulk_poll_generation != generation:
                    return
                active_ids = [op.operation_id for op in self.bulk_operations if op.is_active]
                if not active_ids:
                    self.bulk_polling_active = False
                    return
                token = self.access_token
                refresh_tok = self.refresh_token
                only_deleted = self.docs_view_mode == "trash"
                search = self.docs_search
                state_filter = "all" if only_deleted else self.docs_state_filter
                limit = self.docs_limit
                offset = self.docs_offset

            base_sleep = 1.0 if failures == 0 else min(20.0, 1.5 * (2 ** min(failures, 4)))
            await asyncio.sleep(base_sleep * random.uniform(0.8, 1.2))

            client = RagBackendClient(DEFAULT_BACKEND_URL, token)
            results = await asyncio.gather(*(client.get_bulk_operation(oid) for oid in active_ids))
            if any(r.status_code == 401 for r in results) and refresh_tok:
                ref_res = await RagBackendClient(DEFAULT_BACKEND_URL).auth_refresh(refresh_tok)
                if ref_res.ok and isinstance(ref_res.data, dict) and ref_res.data.get("access_token"):
                    new_token = str(ref_res.data["access_token"])
                    async with self:
                        self._apply_session(ref_res.data)
                    client = RagBackendClient(DEFAULT_BACKEND_URL, new_token)
                    results = await asyncio.gather(*(client.get_bulk_operation(oid) for oid in active_ids))

            if all(not r.ok for r in results):
                if any(r.status_code in {0, 408, 429} or r.status_code >= 500 for r in results):
                    failures += 1
                    continue
                async with self:
                    self.bulk_polling_active = False
                return

            failures = 0
            needs_refresh = False
            toasts: list[tuple[str, str]] = []
            async with self:
                if not self.bulk_polling_active or self.bulk_poll_generation != generation:
                    return
                updated_map = {op.operation_id: op for op in self.bulk_operations}
                reported = set(self.bulk_reported_terminal_ids)
                refreshed_cleanup = set(self.bulk_refreshed_cleanup_ids)
                for oid, res in zip(active_ids, results):
                    if not res.ok or not isinstance(res.data, dict):
                        continue
                    op = _bulk_op_from_dict(res.data)
                    updated_map[oid] = op
                    if op.state == "pending_cleanup" and oid not in refreshed_cleanup:
                        refreshed_cleanup.add(oid)
                        needs_refresh = True
                    if op.is_terminal and oid not in reported:
                        reported.add(oid)
                        needs_refresh = True
                        level = "success" if op.state == "completed" else ("warning" if op.state == "completed_with_errors" else "error")
                        toasts.append((level, op.summary))
                self.bulk_operations = sorted(
                    updated_map.values(),
                    key=lambda o: (0 if o.is_active else 1, o.updated_at),
                    reverse=False,
                )[:8]
                # Keep active ops first.
                self.bulk_operations = [
                    *[o for o in self.bulk_operations if o.is_active],
                    *[o for o in self.bulk_operations if not o.is_active],
                ]
                self.bulk_reported_terminal_ids = list(reported)[-50:]
                self.bulk_refreshed_cleanup_ids = list(refreshed_cleanup)[-50:]
                still_active = any(op.is_active for op in self.bulk_operations)
                if not still_active:
                    self.bulk_polling_active = False

            if needs_refresh:
                docs_res, sum_res, opts_res = await asyncio.gather(
                    client.list_documents(
                        limit=limit,
                        offset=offset,
                        only_deleted=only_deleted,
                        search=search,
                        state=state_filter,
                        include_meta=True,
                    ),
                    client.document_summary(),
                    client.list_documents(limit=100, offset=0, only_deleted=False),
                )
                if docs_res.ok and isinstance(docs_res.data, dict):
                    rows = docs_res.data.get("items") or []
                    total = int(docs_res.data.get("total") or 0)
                    if not rows and offset > 0 and total > 0:
                        new_offset = max(0, ((total - 1) // max(1, limit)) * limit)
                        retry_res = await client.list_documents(
                            limit=limit,
                            offset=new_offset,
                            only_deleted=only_deleted,
                            search=search,
                            state=state_filter,
                            include_meta=True,
                        )
                        if retry_res.ok:
                            docs_res = retry_res
                            offset = new_offset
                async with self:
                    if docs_res.ok:
                        self.docs_offset = offset
                        self._apply_docs_meta_payload(docs_res.data)
                    if sum_res.ok and isinstance(sum_res.data, dict):
                        self.docs_summary_total = int(sum_res.data.get("active_total") or 0)
                        self.docs_summary_ready = int(sum_res.data.get("ready") or 0)
                        self.docs_summary_pending = int(sum_res.data.get("pending") or 0)
                        self.docs_summary_failed = int(sum_res.data.get("failed") or 0)
                    if opts_res.ok and isinstance(opts_res.data, list):
                        self.chat_source_options = [_doc_from_dict(r) for r in opts_res.data if isinstance(r, dict)]
                        eligible_ids = {d.id for d in self.eligible_chat_documents}
                        self.selected_doc_ids = [x for x in self.selected_doc_ids if x in eligible_ids]

            for level, msg in toasts:
                if level == "success":
                    yield rx.toast.success(msg, duration=4000)
                elif level == "warning":
                    yield rx.toast.warning(msg, duration=5000)
                else:
                    yield rx.toast.error(msg, duration=5000)

            if not still_active:
                return

    @rx.event
    def dismiss_bulk_operation(self, operation_id: str) -> None:
        """Dismiss progress card from UI — never cancels an accepted backend operation."""
        if operation_id and operation_id not in self.bulk_dismissed_op_ids:
            self.bulk_dismissed_op_ids = [*self.bulk_dismissed_op_ids, operation_id][-50:]

    @rx.event
    async def open_bulk_failures(self, operation_id: str):
        self.bulk_failures_op_id = operation_id
        self.bulk_failures_items = []
        self.bulk_failures_loading = True
        self.bulk_failures_open = True
        yield
        try:
            res = await self._call_authed(lambda c: c.list_bulk_operation_items(operation_id, state="failed", limit=100))
            if not res.ok or not isinstance(res.data, dict):
                self.bulk_error = res.error or "Could not load failed items."
                return
            items = res.data.get("items") or []
            self.bulk_failures_items = [
                BulkFailedItem(
                    document_id=str(it.get("document_id") or ""),
                    document_name=str(it.get("document_name") or str(it.get("document_id") or "")[:8]),
                    state=str(it.get("state") or "failed"),
                    error_code=str(it.get("error_code") or "error"),
                    error_message=str(it.get("error_message") or "Operation failed."),
                    attempts=int(it.get("attempts") or 0),
                )
                for it in items if isinstance(it, dict)
            ]
        finally:
            self.bulk_failures_loading = False

    @rx.event
    def close_bulk_failures(self, open_val: bool = False) -> None:
        self.bulk_failures_open = bool(open_val)

    @rx.event
    async def retry_bulk_operation_failures(self, operation_id: str):
        if not operation_id or self.bulk_retrying_op_id:
            return
        self.bulk_retrying_op_id = operation_id
        yield
        try:
            res = await self._call_authed(lambda c: c.retry_bulk_operation(operation_id))
            if not res.ok or not isinstance(res.data, dict):
                yield rx.toast.error(res.error or "Could not retry failed items.")
                return
            op = _bulk_op_from_dict(res.data)
            self.bulk_operations = [
                op,
                *[o for o in self.bulk_operations if o.operation_id != operation_id],
            ][:8]
            self.bulk_reported_terminal_ids = [x for x in self.bulk_reported_terminal_ids if x != operation_id]
            self.bulk_dismissed_op_ids = [x for x in self.bulk_dismissed_op_ids if x != operation_id]
            self.bulk_failures_open = False
            yield rx.toast.info("Retrying failed items.", duration=2600)
            self.bulk_polling_active = True
            self.bulk_poll_generation += 1
            yield AppState.poll_bulk_operations_loop(self.bulk_poll_generation)
        finally:
            self.bulk_retrying_op_id = ""

    @rx.event(background=True)
    async def poll_docs_loop(self, generation: int = 0):
        """Lightly poll /v1/documents while any document is pending; stops automatically when settled."""
        failures = 0
        retry_delay = 0
        while True:
            async with self:
                if not self.polling_active or self.poll_generation != generation:
                    return
                if self.docs_view_mode != "active" or not any(d.state == "pending" for d in self.documents):
                    self.polling_active = False
                    return
                interval = max(max(3, min(10, self.poll_interval_sec)), retry_delay)
                limit = self.docs_limit
                offset = self.docs_offset
                search = self.docs_search
                state_filter = self.docs_state_filter
                token = self.access_token
                refresh_tok = self.refresh_token
            await asyncio.sleep(interval)
            client = RagBackendClient(DEFAULT_BACKEND_URL, token)
            docs_res, sum_res = await asyncio.gather(
                client.list_documents(
                    limit=limit,
                    offset=offset,
                    only_deleted=False,
                    search=search,
                    state=state_filter,
                    include_meta=True,
                ),
                client.document_summary(),
            )
            if docs_res.status_code == 401 and refresh_tok:
                ref_res = await RagBackendClient(DEFAULT_BACKEND_URL).auth_refresh(refresh_tok)
                if ref_res.ok and isinstance(ref_res.data, dict) and ref_res.data.get("access_token"):
                    new_token = str(ref_res.data["access_token"])
                    async with self:
                        self._apply_session(ref_res.data)
                    client = RagBackendClient(DEFAULT_BACKEND_URL, new_token)
                    docs_res, sum_res = await asyncio.gather(
                        client.list_documents(
                            limit=limit,
                            offset=offset,
                            only_deleted=False,
                            search=search,
                            state=state_filter,
                            include_meta=True,
                        ),
                        client.document_summary(),
                    )
            async with self:
                if not self.polling_active or self.poll_generation != generation:
                    return
                if not docs_res.ok:
                    if docs_res.status_code in {0, 408, 429} or docs_res.status_code >= 500:
                        failures += 1
                        retry_delay = min(30, 2 ** min(failures, 5))
                        continue
                    self.polling_active = False
                    return
                failures = 0
                retry_delay = 0
                self._apply_docs_meta_payload(docs_res.data)
                if sum_res.ok and isinstance(sum_res.data, dict):
                    self.docs_summary_total = int(sum_res.data.get("active_total") or 0)
                    self.docs_summary_ready = int(sum_res.data.get("ready") or 0)
                    self.docs_summary_pending = int(sum_res.data.get("pending") or 0)
                    self.docs_summary_failed = int(sum_res.data.get("failed") or 0)
                if not any(d.state == "pending" for d in self.documents):
                    self.polling_active = False
                    return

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
                cloud_public_id=d.cloud_public_id, storage_mode=d.storage_mode,
                part_count=d.part_count, chunk_count=d.chunk_count,
                retrieval_enabled=enabled if d.id == doc_id else d.retrieval_enabled,
                deleted_at=d.deleted_at, created_at=d.created_at,
                process_images=d.process_images, chunk_size=d.chunk_size,
                chunk_overlap=d.chunk_overlap, options_json=d.options_json,
                job_id=d.job_id, job_state=d.job_state, job_stage=d.job_stage,
                job_stage_label=d.job_stage_label, job_progress=d.job_progress,
                job_work_count=d.job_work_count, job_error=d.job_error,
                has_determinate_progress=d.has_determinate_progress,
                bulk_busy=d.bulk_busy,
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
        if not target_id or self.trashing_doc:
            return
        self.trashing_doc = True
        self.busy_doc_id = target_id
        yield
        try:
            async for ev in self.trash_document(target_id):
                yield ev
            self.confirm_trash_open = False
        finally:
            self.trashing_doc = False
            self.busy_doc_id = ""

    @rx.event
    async def confirm_purge_document(self):
        target_id = self.confirm_purge_id
        if not target_id or self.purging_doc:
            return
        self.purging_doc = True
        self.busy_doc_id = target_id
        yield
        try:
            async for ev in self.purge_document_forever(target_id):
                yield ev
            self.confirm_purge_open = False
        finally:
            self.purging_doc = False
            self.busy_doc_id = ""

    @rx.event
    async def trash_document(self, doc_id: str):
        self.busy_doc_id = doc_id
        yield
        try:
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
        finally:
            if not self.trashing_doc:
                self.busy_doc_id = ""

    @rx.event
    async def restore_document(self, doc_id: str):
        self.restoring_doc = True
        self.busy_doc_id = doc_id
        yield
        try:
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
        finally:
            self.restoring_doc = False
            self.busy_doc_id = ""

    @rx.event
    async def purge_document_forever(self, doc_id: str):
        self.busy_doc_id = doc_id
        yield
        try:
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
        finally:
            if not self.purging_doc:
                self.busy_doc_id = ""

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

    @rx.var
    def staged_upload_count(self) -> int:
        return len(self.staged_uploads)

    @rx.var
    def visible_staged_uploads(self) -> list[StagedUploadFile]:
        if len(self.staged_uploads) > _UPLOAD_VISIBLE_TILE_LIMIT:
            return self.staged_uploads[:_UPLOAD_VISIBLE_TILE_LIMIT]
        return self.staged_uploads

    @rx.var
    def overflow_staged_count(self) -> int:
        return max(0, len(self.staged_uploads) - _UPLOAD_VISIBLE_TILE_LIMIT)

    def _delete_staged_file(self, file_id: str) -> None:
        entry = _STAGED_UPLOAD_PATHS.pop(file_id, None)
        if entry and entry.get("path"):
            Path(entry["path"]).unlink(missing_ok=True)

    def _clear_all_staged_uploads(self) -> None:
        for item in self.staged_uploads:
            self._delete_staged_file(item.id)
        self.staged_uploads = []
        self.upload_preview_open = False
        self.upload_preview_file = StagedUploadFile()
        self.upload_preview_mode = "grid"

    @rx.event
    async def stage_upload_files(self, files: list[rx.UploadFile]):
        """Stage dropped/selected files locally for instant preview, individual removal, and batch upload."""
        if not files:
            return
        self.upload_error = ""
        self.staging_files = True
        yield
        raw_limit_bytes = max(
            int(self.upload_max_bytes or _MAX_FRONTEND_UPLOAD_BYTES),
            int(self.upload_max_raw_split_bytes or _MAX_FRONTEND_RAW_SPLIT_BYTES),
        )
        raw_limit_label = self.upload_raw_limit_label
        staged_dir = rx.get_upload_dir() / "staged"
        staged_dir.mkdir(parents=True, exist_ok=True)
        existing_keys = {(f.name, f.size_bytes) for f in self.staged_uploads}
        added: list[StagedUploadFile] = []
        errors: list[str] = []
        try:
            for file in files:
                filename = file.filename or "upload"
                suffix = Path(filename).suffix.lower()
                if suffix not in SUPPORTED_FORMATS:
                    errors.append(f"Unsupported file type: {suffix or filename}")
                    continue
                file_size = getattr(file, "size", None)
                if file_size is not None and int(file_size) > raw_limit_bytes:
                    errors.append(f"'{filename}' exceeds the maximum allowed size ({raw_limit_label}).")
                    continue
                data = await file.read(raw_limit_bytes + 1)
                if len(data) > raw_limit_bytes:
                    errors.append(f"'{filename}' exceeds the maximum allowed size ({raw_limit_label}).")
                    continue
                key = (filename, len(data))
                if key in existing_keys:
                    continue
                token = uuid4().hex
                rel_name = f"staged/{token}{suffix}"
                disk_path = staged_dir / f"{token}{suffix}"
                await asyncio.to_thread(disk_path.write_bytes, data)
                validation_err = await asyncio.to_thread(_validate_staged_file, disk_path, filename)
                if validation_err:
                    disk_path.unlink(missing_ok=True)
                    errors.append(validation_err)
                    continue
                kind = _classify_upload_kind(suffix)
                text_preview = ""
                if kind == "text":
                    try:
                        text_preview = data[:10_000].decode("utf-8", errors="replace")
                    except Exception:
                        text_preview = ""
                elif suffix == ".docx":
                    try:
                        text_preview = await asyncio.to_thread(_extract_docx_preview, disk_path)
                    except Exception:
                        text_preview = ""
                        disk_path.unlink(missing_ok=True)
                        errors.append(f"'{filename}' appears to be damaged or unreadable.")
                        continue
                _STAGED_UPLOAD_PATHS[token] = {
                    "path": str(disk_path),
                    "owner": self.user_id or self.user_email,
                    "created_at": time.monotonic(),
                }
                added.append(
                    StagedUploadFile(
                        id=token,
                        name=filename,
                        suffix=suffix.lstrip(".").upper() or "FILE",
                        kind="text" if (suffix == ".docx" and text_preview) else kind,
                        size_label=_format_file_size(len(data)),
                        size_bytes=len(data),
                        content_type=file.content_type or "application/octet-stream",
                        preview_url=rel_name,
                        text_preview=text_preview,
                    )
                )
                existing_keys.add(key)
            if added:
                self.staged_uploads = [*self.staged_uploads, *added]
            if errors:
                self.upload_error = " ".join(errors[:2])
        finally:
            self.staging_files = False

    @rx.event
    def remove_staged_upload(self, file_id: str) -> None:
        self._delete_staged_file(file_id)
        remaining = [f for f in self.staged_uploads if f.id != file_id]
        self.staged_uploads = remaining
        if not remaining:
            self.upload_preview_open = False
            self.upload_preview_file = StagedUploadFile()
            self.upload_preview_mode = "grid"
        elif self.upload_preview_open and self.upload_preview_mode == "single" and self.upload_preview_file.id == file_id:
            self.upload_preview_mode = "grid"
            self.upload_preview_file = StagedUploadFile()

    @rx.event
    def open_upload_preview(self, file_id: str) -> None:
        for item in self.staged_uploads:
            if item.id == file_id:
                self.upload_preview_file = item
                self.upload_preview_mode = "single"
                self.upload_preview_open = True
                return

    @rx.event
    def open_upload_grid_preview(self) -> None:
        if self.staged_uploads:
            self.upload_preview_mode = "grid"
            self.upload_preview_open = True

    @rx.event
    def close_upload_preview(self, open_val: bool = False) -> None:
        self.upload_preview_open = bool(open_val)

    @rx.event
    async def submit_staged_uploads(self):
        """Upload staged files using the existing validation and oversize confirmation flow."""
        self.upload_error = ""
        if not self.staged_uploads:
            self.upload_error = "Select or drop at least one supported file."
            return
        if self.upload_chunk_overlap >= self.upload_chunk_size:
            self.upload_error = "chunk_overlap must be smaller than chunk_size."
            return
        limit_bytes = max(1, int(self.upload_max_bytes or _MAX_FRONTEND_UPLOAD_BYTES))
        self.uploading = True
        yield
        last_job_id = ""
        uploaded_count = 0
        try:
            for item in list(self.staged_uploads):
                entry = _STAGED_UPLOAD_PATHS.get(item.id)
                if not entry or entry.get("owner") != (self.user_id or self.user_email):
                    continue
                disk_path = Path(entry["path"])
                if not disk_path.is_file():
                    self.remove_staged_upload(item.id)
                    continue
                suffix = Path(item.name).suffix.lower()
                if suffix in IMAGE_FORMATS and not self.upload_process_images:
                    self.upload_error = "Standalone images require 'Process images & OCR' to be enabled."
                    return
                data = disk_path.read_bytes()
                if len(data) > limit_bytes:
                    _cleanup_stale_pending_uploads()
                    _PENDING_OVERSIZE_DIR.mkdir(parents=True, exist_ok=True)
                    token = uuid4().hex
                    tmp_path = _PENDING_OVERSIZE_DIR / f"{token}{suffix}"
                    tmp_path.write_bytes(data)
                    _PENDING_OVERSIZE_UPLOADS[token] = {
                        "path": str(tmp_path),
                        "filename": item.name,
                        "content_type": item.content_type,
                        "size": len(data),
                        "owner": self.user_id or self.user_email,
                        "created_at": time.monotonic(),
                    }
                    self.oversize_token = token
                    self.oversize_filename = item.name
                    self.oversize_size_mb = f"{len(data) / (1024 * 1024):.1f}"
                    self.oversize_is_pdf = suffix == ".pdf"
                    self.oversize_est_parts = max(2, math.ceil(len(data) / (9 * 1024 * 1024)))
                    self.oversize_process_images = bool(self.upload_process_images)
                    self.oversize_chunk_size = int(self.upload_chunk_size)
                    self.oversize_chunk_overlap = int(self.upload_chunk_overlap)
                    self.oversize_dialog_open = True
                    self.remove_staged_upload(item.id)
                    return
                res = await self._call_authed(
                    lambda c: c.upload_document(
                        filename=item.name,
                        content=data,
                        content_type=item.content_type,
                        process_images=self.upload_process_images,
                        chunk_size=self.upload_chunk_size,
                        chunk_overlap=self.upload_chunk_overlap,
                        oversize_mode="reject",
                    )
                )
                if not res.ok:
                    self.upload_error = res.error
                    return
                payload = res.data if isinstance(res.data, dict) else {}
                last_job_id = str(payload.get("job_id", ""))
                doc_id = str(payload.get("document_id", ""))
                if last_job_id:
                    job_stub = JobItem(id=last_job_id, document_id=doc_id, state="queued", stage="queued", progress=0)
                    self.recent_jobs = [job_stub, *[j for j in self.recent_jobs if j.id != last_job_id]][:8]
                self.remove_staged_upload(item.id)
                uploaded_count += 1
        except Exception as exc:
            self.upload_error = f"Upload failed: {exc}"
            return
        finally:
            self.uploading = False
        if uploaded_count == 1 and last_job_id:
            yield rx.toast.success("Upload accepted — tracking ingestion job", duration=2500)
            yield rx.redirect(f"/documents/jobs/{last_job_id}")
        elif uploaded_count > 1:
            yield rx.toast.success(f"{uploaded_count} files uploaded — tracking ingestion jobs", duration=2500)
            yield rx.redirect("/documents")

    @rx.event
    async def on_upload_page_load(self):
        self.close_mobile_nav()
        self.polling_active = False
        if not await self._ensure_authenticated():
            yield rx.redirect("/login")
            return
        self.upload_error = ""
        yield sync_browser_meta(
            "Upload Document · RAG Studio",
            "Upload PDFs, Office files, Markdown, HTML, emails, or images with automatic text and visual extraction.",
        )
        self.oversize_dialog_open = False
        self.oversize_token = ""
        self._clear_all_staged_uploads()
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
        yield sync_browser_meta(
            "Import YouTube Video · RAG Studio",
            "Index YouTube video transcripts with timestamps for searchable Q&A and grounded citations.",
        )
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
                    return
                data = await file.read(raw_limit_bytes + 1)
                if len(data) > raw_limit_bytes:
                    self.upload_error = (
                        f"'{filename}' exceeds the maximum allowed size ({raw_limit_label}). "
                        "Upload was stopped and no further steps were started — please compress or split the file first."
                    )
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
            return
        tmp_path = Path(entry["path"])
        if not tmp_path.is_file():
            self.upload_error = "Pending upload file is no longer available. Please select it again."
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
        self.doc_assets = []
        self.doc_assets_loading = False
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
            d_title, d_desc = document_meta(doc.name, doc.source_type)
            yield sync_browser_meta(d_title, d_desc)
            async for ev in self.load_document_preview(doc.id):
                yield ev
            async for ev in self.load_document_assets(doc.id):
                yield ev

    @rx.event
    async def load_document_assets(self, doc_id: str = ""):
        target = (doc_id or self.active_document.id).strip()
        if not target:
            return
        self.doc_assets_loading = True
        yield
        res = await self._call_authed(lambda c: c.get_document_assets(target))
        self.doc_assets_loading = False
        if res.ok and isinstance(res.data, dict):
            raw = res.data.get("assets") or []
            self.doc_assets = [_asset_from_dict(a) for a in raw if isinstance(a, dict)]
        else:
            self.doc_assets = []

    @rx.event
    def open_asset_lightbox(self, asset: AssetItem):
        self.active_asset = asset
        self.asset_lightbox_open = True

    @rx.event
    def close_asset_lightbox(self, open_state: bool = False):
        if not open_state:
            self.asset_lightbox_open = False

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
            j_title, j_desc = job_meta(job.document_name, job.state, job.progress, job.stage)
            yield sync_browser_meta(j_title, j_desc)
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
        try:
            res = await self._call_authed(lambda c: c.list_chat_threads(limit=50))
            if not res.ok:
                self.chat_error = res.error
                return
            rows = res.data if isinstance(res.data, list) else []
            self.threads = [_thread_from_dict(r) for r in rows if isinstance(r, dict)]
            if select_first and self.threads and not self.active_thread_id:
                non_empty = next((t for t in self.threads if t.message_count > 0), None)
                target = non_empty or self.threads[0]
                self.active_thread_id = target.id
                self.chats_loaded = True
                self.chats_loading = False
                yield
                async for ev in self.load_active_thread_messages():
                    yield ev
            await self._cleanup_unused_empty_threads(keep_thread_id=self.active_thread_id)
        finally:
            self.chats_loaded = True
            self.chats_loading = False

    @rx.event
    async def load_active_thread_messages(self):
        if not self.active_thread_id:
            self.active_messages = []
            self.thread_messages_loading = False
            return
        self.thread_messages_loading = True
        yield
        try:
            res = await self._call_authed(lambda c: c.get_chat_thread(self.active_thread_id))
            if not res.ok:
                if res.status_code == 404:
                    self.active_thread_id = ""
                    self.active_messages = []
                    self.chat_error = ""
                    c_title, c_desc = chat_meta("New chat", "")
                    yield sync_browser_meta(c_title, c_desc)
                    yield sync_browser_url("/chat")
                    yield rx.toast.error("Chat not found")
                    return
                self.chat_error = res.error
                return
            if isinstance(res.data, dict):
                raw_msgs = res.data.get("messages") or []
                self.active_messages = [_message_from_dict(m) for m in raw_msgs if isinstance(m, dict)]
                t_title = str(res.data.get("title") or self.active_thread_title or "New chat")
                first_q = next(
                    (str(m.get("content") or "") for m in raw_msgs if isinstance(m, dict) and m.get("role") == "user" and str(m.get("content") or "").strip()),
                    "",
                )
                c_title, c_desc = chat_meta(t_title, first_q)
                yield sync_browser_meta(c_title, c_desc)
        finally:
            self.thread_messages_loading = False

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
    async def load_sidebar_data(self):
        """Bootstrap profile, sidebar chats, and sidebar widgets together on any app page."""
        from rag_studio.widget_state import WidgetState

        if self.sidebar_bootstrap_inflight:
            return
        widget_state = await self.get_state(WidgetState)
        if self.chats_loaded and widget_state.sidebar_widgets_loaded and self.is_authenticated:
            return

        self.sidebar_bootstrap_inflight = True
        if not self.is_authenticated:
            self.auth_checking = True
        if not self.chats_loaded and len(self.threads) == 0:
            self.chats_loading = True
        if not widget_state.sidebar_widgets_loaded and len(widget_state.sidebar_widgets) == 0:
            widget_state.sidebar_widgets_loading = True
        yield
        try:
            ok = await self._ensure_authenticated()
            if not ok:
                widget_state.sidebar_widgets = []
                widget_state.sidebar_widgets_loading = False
                widget_state.sidebar_widgets_loaded = False
                self.chats_loading = False
                return

            need_chats = not self.chats_loaded
            need_widgets = not widget_state.sidebar_widgets_loaded
            if need_chats or need_widgets:
                await self._fetch_sidebar_chats_and_widgets(
                    widget_state,
                    fetch_chats=need_chats,
                    fetch_widgets=need_widgets,
                )
        finally:
            self.sidebar_bootstrap_inflight = False

    async def _fetch_sidebar_chats_and_widgets(
        self,
        widget_state,
        *,
        fetch_chats: bool = True,
        fetch_widgets: bool = True,
    ) -> None:
        """Fetch sidebar conversations and widgets in parallel so neither waits behind the other."""
        from rag_studio.widget_state import WidgetSummary

        tasks = []
        if fetch_chats:
            self.chats_loading = True
            tasks.append(("chats", self._call_authed(lambda c: c.list_chat_threads(limit=50))))
        if fetch_widgets:
            widget_state.sidebar_widgets_loading = True
            tasks.append(("widgets", self._call_authed(lambda c: c.list_widgets())))
        if not tasks:
            return

        results = await asyncio.gather(*(coro for _, coro in tasks), return_exceptions=True)
        for (kind, _), res in zip(tasks, results):
            if kind == "chats":
                try:
                    if not isinstance(res, Exception) and res.ok:
                        rows = res.data if isinstance(res.data, list) else []
                        self.threads = [_thread_from_dict(r) for r in rows if isinstance(r, dict)]
                    elif not isinstance(res, Exception) and not self.chat_error:
                        self.chat_error = res.error
                finally:
                    self.chats_loaded = True
                    self.chats_loading = False
            elif kind == "widgets":
                try:
                    if not isinstance(res, Exception) and res.ok and isinstance(res.data, list):
                        widget_state.sidebar_widgets = [
                            WidgetSummary(
                                id=str(r.get("id") or ""),
                                public_id=str(r.get("public_id") or ""),
                                name=str(r.get("name") or ""),
                                display_name=str(r.get("display_name") or r.get("name") or ""),
                                status=str(r.get("status") or "draft"),
                                is_enabled=bool(r.get("is_enabled", True)),
                                published_version=int(r.get("published_version") or 0),
                                primary_color=str(r.get("primary_color") or "#f97316"),
                                launcher_icon=str(r.get("launcher_icon") or "message"),
                                launcher_bg_color=str(r.get("launcher_bg_color") or r.get("primary_color") or "#f97316"),
                                launcher_icon_color=str(r.get("launcher_icon_color") or "#ffffff"),
                                updated_at=str(r.get("updated_at") or ""),
                            )
                            for r in res.data[:12]
                        ]
                finally:
                    widget_state.sidebar_widgets_loaded = True
                    widget_state.sidebar_widgets_loading = False

    @rx.event
    async def on_chat_load(self):
        from rag_studio.widget_state import WidgetState

        self.close_mobile_nav()
        self.polling_active = False
        widget_state = await self.get_state(WidgetState)
        if not self.is_authenticated:
            self.auth_checking = True
        if not self.chats_loaded and len(self.threads) == 0:
            self.chats_loading = True
        if not widget_state.sidebar_widgets_loaded and len(widget_state.sidebar_widgets) == 0:
            widget_state.sidebar_widgets_loading = True
        yield

        if not await self._ensure_authenticated():
            widget_state.sidebar_widgets = []
            widget_state.sidebar_widgets_loading = False
            widget_state.sidebar_widgets_loaded = False
            self.chats_loading = False
            yield rx.redirect("/login")
            return

        self.docs_view_mode = "active"
        self._sync_prefs_from_storage()
        self.query_k = self.default_k
        # Always open chat on Smart Answer until the user switches modes.
        self.query_mode = "answers"

        # Load sidebar chats AND widgets FIRST in parallel — never block them behind health/docs!
        await self._fetch_sidebar_chats_and_widgets(
            widget_state,
            fetch_chats=True,
            fetch_widgets=True,
        )
        route_tid = self._extract_route_thread_id()
        if route_tid:
            self.active_thread_id = route_tid
            yield
            async for ev in self.load_active_thread_messages():
                yield ev
        else:
            self.active_thread_id = ""
            self.active_messages = []
            self.chat_error = ""
            c_title, c_desc = chat_meta("New chat", "")
            yield sync_browser_meta(c_title, c_desc)
            yield
        await self._cleanup_unused_empty_threads(keep_thread_id=self.active_thread_id)

        # Fetch active documents once (no duplicate limit=20 + limit=100) and summary KPIs in parallel.
        docs_res, sum_res = await asyncio.gather(
            self._call_authed(lambda c: c.list_documents(limit=100, offset=0, only_deleted=False)),
            self._call_authed(lambda c: c.document_summary()),
        )
        if docs_res.ok and isinstance(docs_res.data, list):
            all_docs = [_doc_from_dict(r) for r in docs_res.data if isinstance(r, dict)]
            self.chat_source_options = all_docs
            self.documents = all_docs[: self.docs_limit]
            self.docs_has_more = len(all_docs) > self.docs_limit
            eligible_ids = {d.id for d in self.eligible_chat_documents}
            if self.selected_doc_ids:
                self.selected_doc_ids = [x for x in self.selected_doc_ids if x in eligible_ids]
            elif self.auto_select_ready_docs and eligible_ids:
                self.selected_doc_ids = [d.id for d in self.eligible_chat_documents][:10]
        if sum_res.ok and isinstance(sum_res.data, dict):
            self.docs_summary_total = int(sum_res.data.get("active_total") or 0)
            self.docs_summary_ready = int(sum_res.data.get("ready") or 0)
            self.docs_summary_pending = int(sum_res.data.get("pending") or 0)
            self.docs_summary_failed = int(sum_res.data.get("failed") or 0)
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
        self.query_mode = "answers"
        c_title, c_desc = chat_meta("New chat", "")
        yield sync_browser_meta(c_title, c_desc)
        yield sync_browser_url("/chat")
        if old_id:
            await self._cleanup_unused_empty_threads(keep_thread_id="")

    @rx.event
    async def select_thread(self, thread_id: str):
        prev_id = self.active_thread_id
        self.active_thread_id = thread_id
        self.active_messages = []
        self.chat_error = ""
        self.editing_message_id = ""
        self.skip_typing_flag = True
        self.chats_drawer_open = False
        self.opening_thread_id = thread_id
        yield sync_browser_url(f"/chat/{thread_id}")
        yield
        try:
            if prev_id and prev_id != thread_id:
                await self._cleanup_unused_empty_threads(keep_thread_id=thread_id)
            async for ev in self.load_active_thread_messages():
                yield ev
        finally:
            self.opening_thread_id = ""

    @rx.event
    async def toggle_pin_thread(self, thread: ChatThread):
        new_pin = not thread.is_pinned
        self.busy_thread_id = thread.id
        yield
        try:
            res = await self._call_authed(lambda c: c.update_chat_thread(thread.id, is_pinned=new_pin))
            if not res.ok:
                yield rx.toast.error(res.error)
                return
            yield rx.toast.success("Chat pinned" if new_pin else "Chat unpinned", duration=1600)
            async for ev in self.load_chat_threads(select_first=False):
                yield ev
        finally:
            self.busy_thread_id = ""

    def prompt_rename_thread(self, thread: ChatThread) -> None:
        self.rename_chat_id = thread.id
        self.rename_chat_title = thread.title
        self.rename_chat_open = True

    def set_rename_chat_title(self, value: str) -> None:
        self.rename_chat_title = value

    def close_rename_chat(self, open_val: bool = False) -> None:
        if not self.renaming_chat:
            self.rename_chat_open = open_val

    @rx.event
    async def confirm_rename_thread(self):
        new_title = self.rename_chat_title.strip()
        tid = self.rename_chat_id
        if not tid or not new_title or self.renaming_chat:
            return
        self.renaming_chat = True
        self.busy_thread_id = tid
        yield
        try:
            res = await self._call_authed(lambda c: c.update_chat_thread(tid, title=new_title))
            if not res.ok:
                yield rx.toast.error(res.error)
                return
            self.rename_chat_open = False
            yield rx.toast.success("Chat renamed", duration=1600)
            if self.active_thread_id == tid:
                first_q = next((m.content for m in self.active_messages if m.role == "user" and m.content.strip()), "")
                c_title, c_desc = chat_meta(new_title, first_q)
                yield sync_browser_meta(c_title, c_desc)
            async for ev in self.load_chat_threads(select_first=False):
                yield ev
        finally:
            self.renaming_chat = False
            self.busy_thread_id = ""

    def prompt_delete_thread(self, thread: ChatThread) -> None:
        self.delete_chat_id = thread.id
        self.delete_chat_title = thread.title
        self.delete_chat_open = True

    def close_delete_chat(self, open_val: bool = False) -> None:
        if not self.deleting_chat:
            self.delete_chat_open = open_val

    @rx.event
    async def confirm_delete_thread(self):
        tid = self.delete_chat_id
        if not tid or self.deleting_chat:
            return
        self.deleting_chat = True
        self.busy_thread_id = tid
        yield
        try:
            res = await self._call_authed(lambda c: c.delete_chat_thread(tid))
            if not res.ok:
                yield rx.toast.error(res.error)
                return
            self.delete_chat_open = False
            deleted_active = self.active_thread_id == tid
            if deleted_active:
                self.active_thread_id = ""
                self.active_messages = []
                c_title, c_desc = chat_meta("New chat", "")
                yield sync_browser_meta(c_title, c_desc)
                yield sync_browser_url("/chat")
            yield rx.toast.success("Chat deleted", duration=1800)
            async for ev in self.load_chat_threads(select_first=False):
                yield ev
        finally:
            self.deleting_chat = False
            self.busy_thread_id = ""

    @rx.event
    async def duplicate_thread(self, thread_id: str):
        self.busy_thread_id = thread_id
        yield
        try:
            res = await self._call_authed(lambda c: c.duplicate_chat_thread(thread_id))
            if not res.ok or not isinstance(res.data, dict):
                yield rx.toast.error(res.error or "Could not duplicate chat")
                return
            new_thread = _thread_from_dict(res.data)
            self.active_thread_id = new_thread.id
            yield sync_browser_url(f"/chat/{new_thread.id}")
            yield rx.toast.success("Chat duplicated", duration=1800)
            async for ev in self.load_chat_threads(select_first=False):
                yield ev
            async for ev in self.load_active_thread_messages():
                yield ev
        finally:
            self.busy_thread_id = ""

    @rx.event
    async def copy_thread_markdown(self, thread_id: str):
        self.busy_thread_id = thread_id
        yield
        try:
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
        finally:
            self.busy_thread_id = ""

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
        raw_assets: list[dict] = []
        if mode == "answers" and isinstance(res.data, dict):
            answer_text = str(res.data.get("answer", ""))
            raw_sources = res.data.get("sources") or []
            raw_assets = res.data.get("assets") or []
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

        live_assets = [_asset_from_dict(a) for a in raw_assets if isinstance(a, dict)]
        saved = await self._call_authed(
            lambda c: c.append_chat_message(
                thread_id,
                role="assistant",
                content=answer_text,
                mode=mode,
                sources=raw_sources,
                assets=raw_assets,
                source_provenance=source_provenance,
            )
        )
        if saved.ok and isinstance(saved.data, dict):
            final_msg = _clone_message(_message_from_dict(saved.data), assets=live_assets)
        else:
            citations = [_citation_from_dict(i + 1, r) for i, r in enumerate(raw_sources) if isinstance(r, dict)]
            final_msg = ChatMessage(
                role="assistant", content=answer_text, mode=mode,
                sources=citations, unique_sources=_group_sources(citations),
                assets=live_assets,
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
            had_thread = bool(self.active_thread_id)
            thread_id = await self._ensure_db_thread()
            if not thread_id:
                return
            if not had_thread:
                yield sync_browser_url(f"/chat/{thread_id}")
            auto_title = q[:48] + ("…" if len(q) > 48 else "")
            saved = await self._call_authed(
                lambda c: c.append_chat_message(thread_id, role="user", content=q, mode=self.query_mode, auto_title=auto_title)
            )
            if not saved.ok or not isinstance(saved.data, dict):
                self.chat_error = saved.error or "Failed to save message to database."
                return
            self.active_messages = [*self.active_messages, _message_from_dict(saved.data)]
            self.chat_input = ""
            c_title, c_desc = chat_meta(
                self.active_thread_title if self.active_thread_title != "New chat" else auto_title,
                q,
            )
            yield sync_browser_meta(c_title, c_desc)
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
        self.rewinding_message_id = target.id
        yield
        try:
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
        finally:
            self.rewinding_message_id = ""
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
        self.rewinding_message_id = assistant_msg_id
        yield
        try:
            rw = await self._call_authed(lambda c: c.rewind_chat_thread(self.active_thread_id, from_ordinal=target.ordinal, include_ordinal=True))
            if not rw.ok:
                self.chat_error = rw.error or "Could not regenerate response. Please retry."
                yield rx.toast.error(self.chat_error)
                return
            self.active_messages = msgs[:idx]
        finally:
            self.rewinding_message_id = ""
        async for ev in self._run_rag_turn(self.active_thread_id, prompt):
            yield ev

    def export_chat_markdown(self):
        from rag_studio.export_utils import export_markdown_bytes

        _, data = export_markdown_bytes(self.active_thread_title, self.active_messages)
        return [rx.set_clipboard(data.decode("utf-8")), rx.toast.success("Conversation copied as Markdown")]

    def export_chat_text(self):
        blocks: list[str] = []
        for m in self.active_messages:
            if m.is_typing or m.error:
                continue
            body = (m.content or "").strip()
            if not body:
                continue
            label = "User:" if m.role == "user" else "Assistant:"
            blocks.append(f"{label}\n{body}")
        text = "\n\n".join(blocks)
        if not text:
            return rx.toast.info("No messages to copy yet.")
        return [rx.set_clipboard(text), rx.toast.success("Conversation copied as plain text (.txt)")]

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
