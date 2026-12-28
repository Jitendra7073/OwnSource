"""Owner-isolated document ingestion, preview, transcript, retrieval toggle, trash, and purge endpoints."""

import json
import logging
from pathlib import Path
from typing import Annotated
from urllib.parse import urlencode
from urllib.request import urlopen
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, ValidationError

from api.dependencies import CurrentUser, bearer_scheme, protected
from api.schemas import IngestionOptions, JobAccepted, RetrievalToggleRequest, YouTubeRequest
from core.audit import emit_audit_event
from core.auth import verify_supabase_token
from core.config import get_settings
from core.policy import Classification, Principal, ResourceAttributes, authorize
from core.security import sign_preview_token, verify_preview_token
from db import repository
from services.storage import UploadTooLarge, delete_original, generate_signed_preview_url, stage_upload

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/v1/documents", tags=["documents"])


def _fetch_youtube_title(video_id: str) -> str:
    """Resolve the real YouTube title via public oEmbed (no API key), falling back safely."""
    fallback = f"YouTube {video_id}"
    try:
        query = urlencode({"url": f"https://www.youtube.com/watch?v={video_id}", "format": "json"})
        with urlopen(f"https://www.youtube.com/oembed?{query}", timeout=4) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        title = str(data.get("title") or "").strip()
        return title[:200] if title else fallback
    except Exception:
        logger.warning("Could not fetch oEmbed title for YouTube video %s; using fallback", video_id)
        return fallback


@router.post("", status_code=202, response_model=JobAccepted, dependencies=protected)
def upload_document(
    user: CurrentUser,
    file: Annotated[UploadFile, File()],
    process_images: Annotated[bool, Form()] = False,
    chunk_size: Annotated[int, Form(ge=200, le=2000)] = 1000,
    chunk_overlap: Annotated[int, Form(ge=0, le=500)] = 200,
    oversize_mode: Annotated[str, Form()] = "reject",
):
    from rag_pipeline.DataLoading import IMAGE_FORMATS, SUPPORTED_FORMATS

    name = Path((file.filename or "").replace("\\", "/")).name
    suffix = Path(name).suffix.lower()
    if suffix not in SUPPORTED_FORMATS:
        raise HTTPException(415, "Unsupported file extension")
    if suffix in IMAGE_FORMATS and not process_images:
        raise HTTPException(422, "Standalone images require process_images=true")
    clean_mode = (oversize_mode or "reject").strip().lower()
    if clean_mode not in {"reject", "split", "rag_only"}:
        raise HTTPException(422, "oversize_mode must be 'reject', 'split', or 'rag_only'")
    if clean_mode == "split" and suffix != ".pdf":
        raise HTTPException(422, "Automatic splitting is only supported for PDF files. Choose 'rag_only' instead.")
    try:
        options = IngestionOptions(
            process_images=process_images,
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
        )
    except ValidationError:
        raise HTTPException(422, "chunk_overlap must be smaller than chunk_size") from None

    document_id = uuid4()
    settings = get_settings()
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
        if path.stat().st_size <= base_limit:
            storage_mode = "single"
        return repository.register_document(
            user.user_id,
            name,
            "file",
            str(path),
            options.model_dump(),
            document_id,
            storage_mode=storage_mode,
        )
    except UploadTooLarge as exc:
        raise HTTPException(413, str(exc)) from exc
    except ValueError as exc:
        if path is not None:
            path.unlink(missing_ok=True)
        raise HTTPException(422, str(exc)) from exc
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
    return repository.register_document(
        user.user_id,
        title,
        "youtube",
        body.video_id,
        body.model_dump(exclude={"video_id"}),
    )


@router.get("", dependencies=protected)
def list_documents(
    user: CurrentUser,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    include_deleted: Annotated[bool, Query()] = False,
    only_deleted: Annotated[bool, Query()] = False,
    search: Annotated[str | None, Query(max_length=120)] = None,
):
    return repository.list_documents(
        user.user_id,
        limit=limit,
        offset=offset,
        include_deleted=include_deleted,
        only_deleted=only_deleted,
        search=search,
    )


@router.get("/summary", dependencies=protected)
def get_document_summary(user: CurrentUser):
    return repository.get_document_counts(user.user_id)


@router.get("/limits", dependencies=protected)
def get_document_limits():
    settings = get_settings()
    return {
        "max_upload_bytes": settings.max_upload_bytes,
        "max_upload_mb": round(settings.max_upload_bytes / (1024 * 1024), 1),
        "max_raw_split_bytes": settings.max_raw_split_bytes,
        "max_raw_split_mb": round(settings.max_raw_split_bytes / (1024 * 1024), 1),
        "storage_backend": settings.storage_backend,
    }


@router.get("/{document_id}", dependencies=protected)
def get_document(user: CurrentUser, document_id: UUID):
    document = repository.document_status(user.user_id, document_id)
    if not document:
        raise HTTPException(404, "Document not found")
    return document


@router.get("/{document_id}/preview-url", dependencies=protected)
def get_document_preview_url(user: CurrentUser, document_id: UUID):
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


@router.get("/{document_id}/transcript", dependencies=protected)
def get_document_transcript(user: CurrentUser, document_id: UUID):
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
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=120"},
    )


@router.patch("/{document_id}/retrieval", dependencies=protected)
def toggle_retrieval(user: CurrentUser, document_id: UUID, body: RetrievalToggleRequest):
    updated = repository.set_document_retrieval(user.user_id, document_id, body.retrieval_enabled)
    if not updated:
        raise HTTPException(404, "Active document not found (restore from trash first)")
    return updated


class ClassificationUpdateRequest(BaseModel):
    classification: str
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
    return {"status": "trashed", **deleted}


@router.post("/{document_id}/restore", dependencies=protected)
def restore_document(user: CurrentUser, document_id: UUID):
    restored = repository.restore_document(user.user_id, document_id)
    if not restored:
        raise HTTPException(404, "Trashed document not found")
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
            storage_cleanup = delete_original(
                result.get("cloud_public_id"),
                result.get("source_ref"),
                storage_parts=result.get("storage_parts"),
            )
            needs_cloud = bool(result.get("cloud_public_id") or result.get("storage_parts"))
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
    return {
        "status": "deleted" if cleanup_ok else "deletion_pending_cleanup",
        "document_id": document_id,
        "deletion_job_id": deletion_job_id,
        "deleted_chunks": result["deleted_chunks"],
        **storage_cleanup,
    }
