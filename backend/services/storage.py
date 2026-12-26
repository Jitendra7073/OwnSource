"""Bounded local staging plus authenticated Cloudinary storage (upload, sign, download, delete)."""

import logging
from pathlib import Path
import time
import urllib.request

from core.config import get_settings

logger = logging.getLogger(__name__)


class UploadTooLarge(ValueError):
    pass


def _format_mb(num_bytes: int) -> str:
    mb = num_bytes / (1024 * 1024)
    return f"{int(mb)}" if abs(mb - round(mb)) < 0.05 else f"{mb:.1f}"


def stage_upload(stream, filename, document_id, *, max_bytes: int | None = None, reason_hint: str = ""):
    settings = get_settings()
    settings.storage_dir.mkdir(parents=True, exist_ok=True)
    effective_limit = int(max_bytes) if max_bytes is not None else settings.max_upload_bytes
    # Client filenames never determine directories or storage identifiers.
    path = settings.storage_dir / f"{document_id}{Path(filename).suffix.lower()}"
    temporary = path.with_suffix(path.suffix + ".part")
    size = 0
    try:
        with temporary.open("xb") as output:
            while block := stream.read(1024 * 1024):
                size += len(block)
                if size > effective_limit:
                    limit_mb = _format_mb(effective_limit)
                    reason = reason_hint or (" (cloud storage limit)" if settings.storage_backend == "cloudinary" and max_bytes is None else "")
                    raise UploadTooLarge(
                        f"File is too large. Maximum allowed upload size is {limit_mb} MB{reason}. "
                        "Upload was stopped and no processing was started."
                    )
                output.write(block)
        if not size:
            raise ValueError("File is empty")
        temporary.replace(path)
        return path
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def store_original(path, document_id, owner_id=None, *, public_id_suffix: str = ""):
    import cloudinary.uploader

    backend = get_settings().storage_backend
    if backend == "local":
        return None
    if backend != "cloudinary":
        raise ValueError("STORAGE_BACKEND must be cloudinary or local")
    folder = f"rag/{owner_id}" if owner_id else "rag"
    stem = f"{document_id}{public_id_suffix}" if public_id_suffix else f"{document_id}"
    result = cloudinary.uploader.upload_large(
        str(path),
        resource_type="raw",
        type="authenticated",
        public_id=f"{folder}/{stem}{Path(path).suffix}",
        overwrite=True,
        timeout=120,
    )
    return result["public_id"]


def generate_signed_preview_url(public_id: str, *, expires_in_sec: int = 900) -> dict:
    """Create a short-lived signed download/preview URL for an authenticated Cloudinary raw file."""
    import cloudinary.utils

    expires_at = int(time.time()) + max(60, min(3600, expires_in_sec))
    url = cloudinary.utils.private_download_url(
        public_id,
        "",
        resource_type="raw",
        type="authenticated",
        expires_at=expires_at,
    )
    return {"url": url, "expires_at": expires_at, "public_id": public_id}


def restore_original_to_local(public_id: str, destination: Path) -> Path:
    """Re-download an already stored Cloudinary original so retries never require re-upload."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    signed = generate_signed_preview_url(public_id, expires_in_sec=300)
    tmp = destination.with_suffix(destination.suffix + ".part")
    try:
        with urllib.request.urlopen(signed["url"], timeout=120) as resp, tmp.open("wb") as out:
            while chunk := resp.read(1024 * 1024):
                out.write(chunk)
        tmp.replace(destination)
        return destination
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _destroy_cloudinary_asset(public_id: str) -> bool:
    import cloudinary.uploader

    try:
        res = cloudinary.uploader.destroy(
            public_id,
            resource_type="raw",
            type="authenticated",
            invalidate=True,
        )
        ok = res.get("result") in {"ok", "not found"}
        if not ok:
            logger.warning("Cloudinary destroy returned unexpected result for %s: %s", public_id, res)
        return ok
    except Exception:
        logger.exception("Failed to delete Cloudinary asset %s", public_id)
        return False


def delete_original(
    public_id: str | None,
    local_path: str | None,
    *,
    storage_parts: list[dict] | None = None,
) -> dict:
    """Best-effort cleanup of Cloudinary asset(s) and local staged file during permanent purge."""
    cloud_ids: list[str] = []
    if public_id:
        cloud_ids.append(str(public_id))
    for part in storage_parts or []:
        if isinstance(part, dict) and part.get("cloud_public_id"):
            pid = str(part["cloud_public_id"])
            if pid not in cloud_ids:
                cloud_ids.append(pid)

    cloud_deleted_count = 0
    cloud_deleted = False
    if cloud_ids and get_settings().storage_backend == "cloudinary":
        for cid in cloud_ids:
            if _destroy_cloudinary_asset(cid):
                cloud_deleted_count += 1
        cloud_deleted = cloud_deleted_count == len(cloud_ids)

    local_deleted = False
    if local_path:
        try:
            path = Path(local_path)
            if path.is_file():
                path.unlink()
                local_deleted = True
        except Exception:
            logger.exception("Failed to remove local staged file %s", local_path)
            local_deleted = False
    return {
        "cloud_deleted": cloud_deleted,
        "cloud_deleted_count": cloud_deleted_count,
        "cloud_total_count": len(cloud_ids),
        "local_deleted": local_deleted,
    }
