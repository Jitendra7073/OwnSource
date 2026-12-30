"""Owner-isolated document ingestion, preview, transcript, retrieval toggle, trash, and purge endpoints."""

import json
import logging
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlencode
import httpx
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ValidationError

from api.dependencies import CurrentUser, bearer_scheme, protected
from api.schemas import (
    BulkDeleteAccepted,
    BulkDeleteRequest,
    IngestionOptions,
    JobAccepted,
    RetrievalToggleRequest,
    SelectionTokenRequest,
    YouTubeRequest,
)
from core.audit import emit_audit_event
from core.auth import verify_supabase_token
from core.config import get_settings
from core.ingestion_guard import IngestionPolicyError, validate_file_signature
from core.policy import Classification, Principal, ResourceAttributes, authorize
from core.security import sign_preview_token, verify_preview_token
from db import bulk_repository, repository
from services.fetch_cache import build_cache_key, fetch_cache
from services.storage import UploadTooLarge, delete_original, generate_signed_preview_url, stage_upload

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/documents", tags=["documents"])


def _fetch_youtube_title(video_id: str) -> str:
    """Resolve the real YouTube title via public oEmbed (no API key), falling back safely."""
    fallback = f"YouTube {video_id}"
    try:
        query = urlencode({"url": f"https://www.youtube.com/watch?v={video_id}", "format": "json"})
        with httpx.stream("GET", f"https://www.youtube.com/oembed?{query}", timeout=4, follow_redirects=False) as resp:
            resp.raise_for_status()
            data = json.loads(next(resp.iter_bytes(65537)))
        title = str(data.get("title") or "").strip()
        return title[:200] if title else fallback
    except Exception:
        logger.warning("Could not fetch oEmbed title for YouTube video %s; using fallback", video_id)
        return fallback


@router.post("", status_code=202, response_model=JobAccepted, dependencies=protected)
def upload_document(
    user: CurrentUser,
    file: Annotated[UploadFile, File()],
    process_images: Annotated[bool | None, Form()] = None,
    chunk_size: Annotated[int, Form(ge=200, le=2000)] = 1000,
    chunk_overlap: Annotated[int, Form(ge=0, le=500)] = 200,
    oversize_mode: Annotated[Literal["reject", "split", "rag_only"], Form()] = "reject",
):
    from rag_pipeline.DataLoading import IMAGE_FORMATS, SUPPORTED_FORMATS

    settings = get_settings()
    resolved_process_images = settings.asset_extract_default if process_images is None else bool(process_images)
    name = Path((file.filename or "").replace("\\", "/")).name
    suffix = Path(name).suffix.lower()
    if suffix not in SUPPORTED_FORMATS:
        raise HTTPException(415, "Unsupported file extension")
    if suffix in IMAGE_FORMATS and not resolved_process_images:
        raise HTTPException(422, "Standalone images require process_images=true")
    clean_mode = (oversize_mode or "reject").strip().lower()
    if clean_mode not in {"reject", "split", "rag_only"}:
        raise HTTPException(422, "oversize_mode must be 'reject', 'split', or 'rag_only'")
    if clean_mode == "split" and suffix != ".pdf":
        raise HTTPException(422, "Automatic splitting is only supported for PDF files. Choose 'rag_only' instead.")
    try:
        options = IngestionOptions(
            process_images=resolved_process_images,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )
    except ValidationError:
        raise HTTPException(422, "chunk_overlap must be smaller than chunk_size") from None

    document_id = uuid4()
    base_limit = settings.max_upload_bytes
    effective_limit = base_limit if clean_mode == "reject" else settings.max_raw_split_bytes
    storage_mode = "single" if clean_mode == "reject" else clean_mode

    if file.size is not None and file.size > effective_limit:
        actual_mb = file.size / (1024 * 1024)
        limit_mb = effective_limit / (1024 * 1024)
        limit_label = f"{int(limit_mb)}" if abs(limit_mb - round(limit_mb)) < 0.05 else f"{limit_mb:.1f}"
        reason = " (cloud storage limit)" if (clean_mode == "reject" and settings.storage_backend == "cloudinary") else " (maximum allowed file size)"
        file.file.close()
        raise HTTPException(
            413,
            f"'{name}' is {actual_mb:.1f} MB, which exceeds the {limit_label} MB upload limit{reason}. "
            "Upload was stopped and no processing was started.",
        )

    # Normal small files stay 'single' even if client passed an oversize_mode flag.
    if file.size is not None and file.size <= base_limit:
        storage_mode = "single"

    path: Path | None = None
    try:
        reason_hint = " (cloud storage limit)" if (clean_mode == "reject" and settings.storage_backend == "cloudinary") else " (maximum allowed file size)"
        path = stage_upload(file.file, name, document_id, max_bytes=effective_limit, reason_hint=reason_hint)
        # Validate signature, archive structure, PDF/image/text integrity BEFORE persisting or queueing ingestion.
        validate_file_signature(path)
        if path.stat().st_size <= base_limit:
            storage_mode = "single"
        accepted = repository.register_document(
            user.user_id,
            name,
            "file",
            str(path),
            options.model_dump(),
            document_id,
            storage_mode=storage_mode,
        )
        fetch_cache.invalidate_many([("documents", user.user_id), ("jobs", user.user_id)])
        return accepted
    except UploadTooLarge as exc:
        raise HTTPException(413, {"code": "FILE_TOO_LARGE", "message": str(exc)}) from exc
    except IngestionPolicyError as exc:
        if path is not None:
            path.unlink(missing_ok=True)
        emit_audit_event(
            "document_upload_rejected",
            decision="deny",
            tenant_id=user.user_id,
            resource_type="document",
            resource_id=document_id,
            rule_id=exc.code,
            metadata={"extension": suffix},
        )
        raise HTTPException(exc.http_status, {"code": exc.code, "message": str(exc)}) from exc
    except ValueError as exc:
        if path is not None:
            path.unlink(missing_ok=True)
        raise HTTPException(422, {"code": "FILE_CORRUPTED", "message": str(exc)}) from exc
    except Exception:
        if path is not None:
            path.unlink(missing_ok=True)
        logger.exception("Could not register document %s", document_id)
        raise HTTPException(503, "Could not register upload; check service health") from None
    finally:
        file.file.close()


@router.post("/youtube", status_code=202, response_model=JobAccepted, dependencies=protected)
def youtube_document(user: CurrentUser, body: YouTubeRequest):
    title = _fetch_youtube_title(body.video_id)
    accepted = repository.register_document(
        user.user_id,
        title,
        "youtube",
        body.video_id,
        body.model_dump(exclude={"video_id"}),
    )
    fetch_cache.invalidate_many([("documents", user.user_id), ("jobs", user.user_id)])
    return accepted


def _documents_list_ttl(rows) -> int:
    items = rows.get("items") if isinstance(rows, dict) else rows
    if isinstance(items, list) and any(isinstance(r, dict) and r.get("state") == "pending" for r in items):
        return 3
    return get_settings().fetch_cache_default_ttl_sec


@router.get("", dependencies=protected)
def list_documents(
    user: CurrentUser,
    response: Response,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    include_deleted: Annotated[bool, Query()] = False,
    only_deleted: Annotated[bool, Query()] = False,
    search: Annotated[str | None, Query(max_length=120)] = None,
    state: Annotated[Literal["all", "ready", "pending", "failed"], Query()] = "all",
    include_meta: Annotated[bool, Query()] = False,
):
    key = build_cache_key("list", limit, offset, include_deleted, only_deleted, (search or "").lower(), state, include_meta)
    return fetch_cache.fetch(
        namespace="documents",
        scope=user.user_id,
        key=key,
        loader=lambda: (
            repository.list_documents_with_meta(
                user.user_id,
                limit=limit,
                offset=offset,
                include_deleted=include_deleted,
                only_deleted=only_deleted,
                search=search,
                state=state,
            )
            if include_meta
            else repository.list_documents(
                user.user_id,
                limit=limit,
                offset=offset,
                include_deleted=include_deleted,
                only_deleted=only_deleted,
                search=search,
                state=state,
            )
        ),
        ttl_fn=_documents_list_ttl,
        response=response,
    )


@router.post("/selection-token", dependencies=protected)
def create_selection_token(user: CurrentUser, body: SelectionTokenRequest):
    try:
        return bulk_repository.issue_selection_token(
            user.user_id,
            view=body.view,
            search=body.search,
            state=body.state,
        )
    except bulk_repository.BulkOperationError as exc:
        raise HTTPException(exc.http_status, {"code": exc.code, "message": exc.message, **exc.extra}) from None


@router.post("/bulk-delete", status_code=202, response_model=BulkDeleteAccepted, dependencies=protected)
def bulk_delete_documents(
    user: CurrentUser,
    body: BulkDeleteRequest,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
):
    if not idempotency_key or not idempotency_key.strip():
        raise HTTPException(
            422,
            {"code": "MISSING_IDEMPOTENCY_KEY", "message": "Idempotency-Key header is required."},
        )
    try:
        op, replayed = bulk_repository.create_bulk_operation(
            user.user_id,
            action=body.action,
            selection=body.selection.model_dump(),
            idempotency_key=idempotency_key.strip(),
            confirmed_count=body.confirmed_count,
        )
    except bulk_repository.BulkOperationError as exc:
        emit_audit_event(
            "bulk_document_operation_rejected",
            decision="deny",
            tenant_id=user.user_id,
            resource_type="bulk_operation",
            rule_id=exc.code,
            metadata={"action": body.action, "mode": body.selection.mode},
        )
        raise HTTPException(exc.http_status, {"code": exc.code, "message": exc.message, **exc.extra}) from None

    if not replayed:
        emit_audit_event(
            "bulk_document_operation_accepted",
            decision="tombstone" if body.action == "permanent_delete" else "allow",
            tenant_id=user.user_id,
            resource_type="bulk_operation",
            resource_id=op["operation_id"],
            metadata={
                "action": body.action,
                "mode": body.selection.mode,
                "total": op["total"],
            },
        )
        fetch_cache.invalidate_many([("documents", user.user_id)])

    return BulkDeleteAccepted(
        operation_id=op["operation_id"],
        status=op["state"],
        total=op["total"],
        action=op["action"],
        replayed=replayed,
        status_url=f"/v1/documents/bulk-operations/{op['operation_id']}",
    )


@router.get("/bulk-operations", dependencies=protected)
def list_bulk_operations(
    user: CurrentUser,
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
):
    return bulk_repository.list_bulk_operations(user.user_id, limit=limit)


@router.get("/bulk-operations/{operation_id}", dependencies=protected)
def get_bulk_operation(user: CurrentUser, operation_id: UUID):
    op = bulk_repository.get_bulk_operation(user.user_id, operation_id)
    if not op:
        raise HTTPException(404, "Bulk operation not found")
    return op


@router.get("/bulk-operations/{operation_id}/items", dependencies=protected)
def list_bulk_operation_items(
    user: CurrentUser,
    operation_id: UUID,
    state: Annotated[Literal["all", "pending", "succeeded", "skipped", "failed", "pending_cleanup"], Query()] = "failed",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    after_document_id: Annotated[UUID | None, Query()] = None,
):
    try:
        res = bulk_repository.list_bulk_operation_items(
            user.user_id,
            operation_id,
            state=state,
            limit=limit,
            after_document_id=after_document_id,
        )
    except bulk_repository.BulkOperationError as exc:
        raise HTTPException(exc.http_status, {"code": exc.code, "message": exc.message, **exc.extra}) from None
    if res is None:
        raise HTTPException(404, "Bulk operation not found")
    return res


@router.post("/bulk-operations/{operation_id}/retry", status_code=202, dependencies=protected)
def retry_bulk_operation(user: CurrentUser, operation_id: UUID):
    op = bulk_repository.retry_failed_bulk_operation(user.user_id, operation_id)
    if not op:
        raise HTTPException(404, "Bulk operation not found")
    emit_audit_event(
        "bulk_document_operation_retried",
        decision="allow",
        tenant_id=user.user_id,
        resource_type="bulk_operation",
        resource_id=operation_id,
        metadata={"action": op["action"], "state": op["state"], "total": op["total"]},
    )
    fetch_cache.invalidate_many([("documents", user.user_id)])
    return op


@router.get("/summary", dependencies=protected)
def get_document_summary(user: CurrentUser, response: Response):
    return fetch_cache.fetch(
        namespace="documents",
        scope=user.user_id,
        key="summary",
        loader=lambda: repository.get_document_counts(user.user_id),
        ttl_fn=lambda row: 3 if isinstance(row, dict) and int(row.get("pending") or 0) > 0 else get_settings().fetch_cache_default_ttl_sec,
        response=response,
    )


@router.get("/limits", dependencies=protected)
def get_document_limits(response: Response):
    def _load_limits():
        settings = get_settings()
        return {
            "max_upload_bytes": settings.max_upload_bytes,
            "max_upload_mb": round(settings.max_upload_bytes / (1024 * 1024), 1),
            "max_raw_split_bytes": settings.max_raw_split_bytes,
            "max_raw_split_mb": round(settings.max_raw_split_bytes / (1024 * 1024), 1),
            "storage_backend": settings.storage_backend,
        }

    return fetch_cache.fetch(
        namespace="global",
        scope="global",
        key="document_limits",
        loader=_load_limits,
        ttl_sec=300,
        response=response,
    )


@router.get("/{document_id}", dependencies=protected)
def get_document(user: CurrentUser, document_id: UUID, response: Response):
    document = fetch_cache.fetch(
        namespace="documents",
        scope=user.user_id,
        key=f"doc:{document_id}",
        loader=lambda: repository.document_status(user.user_id, document_id),
        ttl_fn=lambda row: 3 if isinstance(row, dict) and row.get("state") == "pending" else get_settings().fetch_cache_default_ttl_sec,
        response=response,
    )
    if not document:
        raise HTTPException(404, "Document not found")
    return document


@router.get("/{document_id}/preview-url", dependencies=protected)
def get_document_preview_url(user: CurrentUser, document_id: UUID, response: Response):
    def _load_preview():
        document = repository.document_status(user.user_id, document_id)
        if not document or document.get("deleted_at") is not None or document.get("lifecycle_state") in {"tombstoned", "quarantined"}:
            raise HTTPException(404, "Document not found")
        if document["source_type"] == "youtube":
            video_id = document["source_ref"]
            return {
                "kind": "youtube",
                "video_id": video_id,
                "embed_url": f"https://www.youtube-nocookie.com/embed/{video_id}",
                "url": f"https://www.youtube.com/watch?v={video_id}",
                "name": document["name"],
                "cloud_public_id": None,
            }
        storage_mode = document.get("storage_mode") or "single"
        storage_parts = document.get("storage_parts") or []
        if storage_mode == "rag_only":
            return {
                "kind": "rag_only",
                "storage_mode": "rag_only",
                "url": "",
                "parts": [],
                "name": document["name"],
                "cloud_public_id": None,
            }
        if storage_mode == "split" and storage_parts and get_settings().storage_backend == "cloudinary":
            signed_parts = []
            try:
                for part in sorted(storage_parts, key=lambda p: int(p.get("part") or 0)):
                    pid = part.get("cloud_public_id")
                    if not pid:
                        continue
                    signed = generate_signed_preview_url(pid, expires_in_sec=900)
                    signed_parts.append({
                        "part": int(part.get("part") or len(signed_parts) + 1),
                        "page_start": int(part.get("page_start") or 1),
                        "page_end": int(part.get("page_end") or 1),
                        "bytes": int(part.get("bytes") or 0),
                        "url": signed["url"],
                        "expires_at": signed["expires_at"],
                        "cloud_public_id": pid,
                    })
            except Exception:
                logger.exception("Could not sign split Cloudinary preview URLs for %s", document_id)
                raise HTTPException(502, "Could not generate preview URLs for document parts") from None
            if signed_parts:
                return {
                    "kind": "cloudinary_parts",
                    "storage_mode": "split",
                    "url": signed_parts[0]["url"],
                    "expires_at": signed_parts[0]["expires_at"],
                    "parts": signed_parts,
                    "name": document["name"],
                    "cloud_public_id": signed_parts[0]["cloud_public_id"],
                }

        public_id = document.get("cloud_public_id")
        if public_id and get_settings().storage_backend == "cloudinary":
            try:
                signed = generate_signed_preview_url(public_id, expires_in_sec=900)
            except Exception:
                logger.exception("Could not sign Cloudinary preview URL for %s", document_id)
                raise HTTPException(502, "Could not generate Cloudinary preview URL") from None
            return {
                "kind": "cloudinary",
                "storage_mode": "single",
                "url": signed["url"],
                "expires_at": signed["expires_at"],
                "cloud_public_id": public_id,
                "name": document["name"],
            }
        local_path = Path(document["source_ref"])
        if local_path.is_file():
            sig, exp = sign_preview_token(
                document_id, user.user_id, get_settings().widget_hmac_secret, ttl_sec=300
            )
            return {
                "kind": "local",
                "url": f"/v1/documents/{document_id}/file?uid={user.user_id}&exp={exp}&sig={sig}",
                "expires_at": exp,
                "name": document["name"],
                "cloud_public_id": public_id,
            }
        raise HTTPException(404, "No stored original file available for preview yet")

    return fetch_cache.fetch(
        namespace="documents",
        scope=user.user_id,
        key=f"preview:{document_id}",
        loader=_load_preview,
        ttl_sec=60,
        response=response,
    )


@router.get("/{document_id}/transcript", dependencies=protected)
def get_document_transcript(user: CurrentUser, document_id: UUID, response: Response):
    def _load_transcript():
        document = repository.document_status(user.user_id, document_id)
        if not document or document.get("deleted_at") is not None or document.get("lifecycle_state") in {"tombstoned", "quarantined"}:
            raise HTTPException(404, "Document not found")
        rows = repository.get_document_chunks(user.user_id, document_id)
        return {
            "document_id": document_id,
            "source_type": document["source_type"],
            "state": document["state"],
            "chunk_count": len(rows),
            "transcript": "\n\n".join(row["content"] for row in rows),
            "chunks": rows,
        }

    return fetch_cache.fetch(
        namespace="documents",
        scope=user.user_id,
        key=f"transcript:{document_id}",
        loader=_load_transcript,
        ttl_fn=lambda data: 60 if isinstance(data, dict) and data.get("state") == "ready" else 3,
        response=response,
    )


@router.get("/{document_id}/assets", dependencies=protected)
def get_document_assets(user: CurrentUser, document_id: UUID, response: Response):
    from services.asset_service import sign_asset_row

    def _load_assets():
        document = repository.document_status(user.user_id, document_id)
        if not document or document.get("deleted_at") is not None or document.get("lifecycle_state") in {"tombstoned", "quarantined"}:
            raise HTTPException(404, "Document not found")
        rows = repository.list_document_assets(user.user_id, document_id)
        enrich_state = str(document.get("asset_enrichment_state") or "none")
        return {
            "document_id": document_id,
            "asset_count": len(rows),
            "asset_enrichment_state": enrich_state,
            "assets": [sign_asset_row(user.user_id, row) for row in rows],
        }

    ttl = min(60, max(10, get_settings().asset_url_ttl_sec // 3))
    return fetch_cache.fetch(
        namespace="documents",
        scope=user.user_id,
        key=f"assets:{document_id}",
        loader=_load_assets,
        ttl_sec=ttl,
        response=response,
    )


@router.get("/{document_id}/assets/{asset_id}")
def stream_document_asset(
    document_id: UUID,
    asset_id: UUID,
    download: Annotated[bool, Query()] = False,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)] = None,
    uid: Annotated[UUID | None, Query()] = None,
    exp: Annotated[int | None, Query()] = None,
    sig: Annotated[str | None, Query()] = None,
):
    """Serve a locally stored extracted visual asset via Bearer JWT or short-lived HMAC signature."""
    from fastapi.responses import RedirectResponse
    from services.storage import resolve_local_asset_path, sign_asset_url

    if credentials and credentials.scheme.lower() == "bearer":
        owner_id = verify_supabase_token(credentials.credentials).user_id
    elif uid is not None and exp is not None and sig:
        if not verify_preview_token(document_id, uid, exp, sig, get_settings().widget_hmac_secret, asset_id=asset_id):
            raise HTTPException(403, "Invalid or expired asset signature")
        owner_id = uid
    else:
        raise HTTPException(401, "Missing Bearer access token or valid asset signature")

    asset = repository.get_document_asset(owner_id, document_id, asset_id)
    if not asset or not asset.get("is_retrievable") or asset.get("storage_status") != "stored":
        raise HTTPException(404, "Visual asset not found")

    if asset.get("storage_backend") == "cloudinary" and asset.get("storage_key"):
        signed = sign_asset_url(
            document_id=document_id,
            asset_id=asset_id,
            owner_id=owner_id,
            storage_backend="cloudinary",
            storage_key=asset["storage_key"],
            expires_in_sec=300,
        )
        return RedirectResponse(signed["download_url"] if download else signed["url"], status_code=307)

    path = resolve_local_asset_path(str(asset.get("storage_key") or ""))
    if path is None:
        raise HTTPException(404, "Visual asset file not found")
    if asset.get("mime_type") not in {"image/png", "image/jpeg", "image/webp"}:
        raise HTTPException(415, "Unsupported asset type")
    safe_ext = path.suffix.lower() or ".png"
    safe_name = f"asset-{asset.get('asset_index', 0)}{safe_ext}"
    disposition = "attachment" if download else "inline"
    return FileResponse(
        path,
        media_type=str(asset.get("mime_type") or "image/png"),
        filename=safe_name,
        content_disposition_type=disposition,
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store", "Content-Security-Policy": "sandbox"},
    )


@router.get("/{document_id}/file")
def stream_local_document_file(
    document_id: UUID,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)] = None,
    uid: Annotated[UUID | None, Query()] = None,
    exp: Annotated[int | None, Query()] = None,
    sig: Annotated[str | None, Query()] = None,
):
    """Stream local staged original via either Bearer JWT or short-lived HMAC preview signature."""
    from rag_pipeline.DataLoading import IMAGE_FORMATS

    if credentials and credentials.scheme.lower() == "bearer":
        owner_id = verify_supabase_token(credentials.credentials).user_id
    elif uid is not None and exp is not None and sig:
        if not verify_preview_token(document_id, uid, exp, sig, get_settings().widget_hmac_secret):
            raise HTTPException(403, "Invalid or expired preview signature")
        owner_id = uid
    else:
        raise HTTPException(401, "Missing Bearer access token or valid preview signature")

    document = repository.document_status(owner_id, document_id)
    if (
        not document
        or document["source_type"] != "file"
        or document.get("deleted_at") is not None
        or document.get("lifecycle_state") in {"tombstoned", "quarantined"}
    ):
        raise HTTPException(404, "Document file not found")
    storage_root = get_settings().storage_dir.resolve()
    path = Path(document["source_ref"]).resolve()
    if not path.is_relative_to(storage_root) or not path.is_file():
        raise HTTPException(404, "Local staged file not found")
    safe_inline = path.suffix.lower() in ({".pdf"} | IMAGE_FORMATS)
    disposition = "inline" if safe_inline else "attachment"
    return FileResponse(
        path,
        filename=document["name"],
        content_disposition_type=disposition,
        headers={
            "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store",
            "Content-Security-Policy": "script-src 'none'; base-uri 'none'; form-action 'none'" if path.suffix.lower() == ".pdf" else "sandbox",
        },
    )


@router.patch("/{document_id}/retrieval", dependencies=protected)
def toggle_retrieval(user: CurrentUser, document_id: UUID, body: RetrievalToggleRequest):
    updated = repository.set_document_retrieval(user.user_id, document_id, body.retrieval_enabled)
    if not updated:
        raise HTTPException(404, "Active document not found (restore from trash first)")
    fetch_cache.invalidate_many([("documents", user.user_id), ("chats", user.user_id), ("widgets", user.user_id)])
    return updated


class ClassificationUpdateRequest(BaseModel):
    classification: Literal["L0_PUBLIC", "L1_INTERNAL", "L2_CONFIDENTIAL", "L3_RESTRICTED", "L4_REGULATED"]
    public_approved: bool = False


@router.patch("/{document_id}/classification", dependencies=protected)
def update_classification(user: CurrentUser, document_id: UUID, body: ClassificationUpdateRequest):
    principal = Principal.personal_user(user.user_id, session_id=user.session_id)
    target_class = Classification.parse(body.classification)
    decision = authorize(
        principal,
        "document:classify",
        ResourceAttributes(
            resource_id=document_id,
            tenant_id=user.user_id,
            owner_id=user.user_id,
            classification=target_class,
        ),
    )
    if not decision.allow:
        emit_audit_event(
            "document_classify_denied",
            decision="deny",
            principal_hash=principal.fingerprint(),
            tenant_id=user.user_id,
            resource_type="document",
            resource_id=document_id,
            rule_id=decision.rule_id,
        )
        raise HTTPException(403, decision.reason)
    if body.public_approved:
        approve_decision = authorize(
            principal,
            "document:approve_public",
            ResourceAttributes(
                resource_id=document_id,
                tenant_id=user.user_id,
                owner_id=user.user_id,
                classification=target_class,
            ),
        )
        if not approve_decision.allow:
            emit_audit_event(
                "document_public_approval_denied",
                decision="deny",
                principal_hash=principal.fingerprint(),
                tenant_id=user.user_id,
                resource_type="document",
                resource_id=document_id,
                rule_id=approve_decision.rule_id,
            )
            raise HTTPException(422, approve_decision.reason)
    try:
        updated = repository.set_document_classification(
            user.user_id,
            document_id,
            classification=body.classification,
            public_approved=body.public_approved,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    if not updated:
        raise HTTPException(404, "Active document not found")
    fetch_cache.invalidate_many([("documents", user.user_id), ("chats", user.user_id), ("widgets", user.user_id)])
    emit_audit_event(
        "document_classification_updated",
        decision="allow",
        principal_hash=principal.fingerprint(),
        tenant_id=user.user_id,
        resource_type="document",
        resource_id=document_id,
        policy_version=updated.get("policy_version"),
        metadata={"classification": updated.get("classification"), "public_approved": bool(updated.get("public_approved"))},
    )
    return updated


@router.delete("/{document_id}", dependencies=protected)
def soft_delete_document(user: CurrentUser, document_id: UUID):
    deleted = repository.soft_delete_document(user.user_id, document_id)
    if not deleted:
        raise HTTPException(404, "Active document not found")
    fetch_cache.invalidate_many([("documents", user.user_id), ("chats", user.user_id), ("widgets", user.user_id), ("jobs", user.user_id)])
    return {"status": "trashed", **deleted}


@router.post("/{document_id}/restore", dependencies=protected)
def restore_document(user: CurrentUser, document_id: UUID):
    restored = repository.restore_document(user.user_id, document_id)
    if not restored:
        raise HTTPException(404, "Trashed document not found")
    fetch_cache.invalidate_many([("documents", user.user_id), ("chats", user.user_id), ("widgets", user.user_id)])
    return restored


@router.delete("/{document_id}/permanent", dependencies=protected)
def purge_document(user: CurrentUser, document_id: UUID, force: Annotated[bool, Query()] = False):
    result, status = repository.permanently_delete_document(
        user.user_id, document_id, require_trashed=not force
    )
    if status == "not_found":
        raise HTTPException(404, "Document not found")
    if status == "not_trashed":
        raise HTTPException(409, "Move the document to trash first, or pass ?force=true")
    storage_cleanup = {"cloud_deleted": True, "local_deleted": True}
    cleanup_ok = True
    cleanup_error = None
    if result["source_type"] == "file":
        try:
            asset_keys = list(result.get("asset_storage_keys") or [])
            storage_cleanup = delete_original(
                result.get("cloud_public_id"),
                result.get("source_ref"),
                storage_parts=result.get("storage_parts"),
                asset_storage_keys=asset_keys,
                document_id=document_id,
            )
            has_cloud_assets = any(
                isinstance(k, dict) and k.get("storage_backend") == "cloudinary" and k.get("storage_key")
                for k in asset_keys
            )
            needs_cloud = bool(result.get("cloud_public_id") or result.get("storage_parts") or has_cloud_assets)
            cleanup_ok = (not needs_cloud) or bool(storage_cleanup.get("cloud_deleted"))
            if not cleanup_ok:
                cleanup_error = "external_object_delete_incomplete"
        except Exception as exc:
            cleanup_ok = False
            cleanup_error = f"{type(exc).__name__}"
            storage_cleanup = {"cloud_deleted": False, "local_deleted": False}
    deletion_job_id = result.get("deletion_job_id")
    if deletion_job_id:
        repository.mark_deletion_job_result(
            deletion_job_id,
            succeeded=cleanup_ok,
            error=cleanup_error,
        )
    emit_audit_event(
        "document_permanent_delete",
        decision="tombstone",
        tenant_id=user.user_id,
        resource_type="document",
        resource_id=document_id,
        metadata={"cleanup_ok": cleanup_ok, "deletion_job_id": str(deletion_job_id) if deletion_job_id else None},
    )
    fetch_cache.invalidate_many([("documents", user.user_id), ("chats", user.user_id), ("widgets", user.user_id), ("jobs", user.user_id)])
    return {
        "status": "deleted" if cleanup_ok else "deletion_pending_cleanup",
        "document_id": document_id,
        "deletion_job_id": deletion_job_id,
        "deleted_chunks": result["deleted_chunks"],
        **storage_cleanup,
    }
