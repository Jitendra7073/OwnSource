"""Bounded local staging plus authenticated Cloudinary storage (upload, sign, download, delete)."""

from pathlib import Path
import time
import urllib.request

from core.config import get_settings


class UploadTooLarge(ValueError):
    pass


def stage_upload(stream, filename, document_id):
    settings = get_settings()
    settings.storage_dir.mkdir(parents=True, exist_ok=True)
    # Client filenames never determine directories or storage identifiers.
    path = settings.storage_dir / f"{document_id}{Path(filename).suffix.lower()}"
    temporary = path.with_suffix(path.suffix + ".part")
    size = 0
    try:
        with temporary.open("xb") as output:
            while block := stream.read(1024 * 1024):
                size += len(block)
                if size > settings.max_upload_bytes:
                    raise UploadTooLarge("Upload exceeds MAX_UPLOAD_BYTES")
                output.write(block)
        if not size:
            raise ValueError("File is empty")
        temporary.replace(path)
        return path
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def store_original(path, document_id, owner_id=None):
    import cloudinary.uploader

    backend = get_settings().storage_backend
    if backend == "local":
        return None
    if backend != "cloudinary":
        raise ValueError("STORAGE_BACKEND must be cloudinary or local")
    folder = f"rag/{owner_id}" if owner_id else "rag"
    result = cloudinary.uploader.upload_large(
        str(path),
        resource_type="raw",
        type="authenticated",
        public_id=f"{folder}/{document_id}{Path(path).suffix}",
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


def delete_original(public_id: str | None, local_path: str | None) -> dict:
    """Best-effort cleanup of Cloudinary asset and local staged file during permanent purge."""
    cloud_deleted = False
    local_deleted = False
    if public_id and get_settings().storage_backend == "cloudinary":
        import cloudinary.uploader

        try:
            res = cloudinary.uploader.destroy(
                public_id,
                resource_type="raw",
                type="authenticated",
                invalidate=True,
            )
            cloud_deleted = res.get("result") in {"ok", "not found"}
        except Exception:
            cloud_deleted = False
    if local_path:
        try:
            path = Path(local_path)
            if path.is_file():
                path.unlink()
                local_deleted = True
        except Exception:
            local_deleted = False
    return {"cloud_deleted": cloud_deleted, "local_deleted": local_deleted}
