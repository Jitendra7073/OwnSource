"""Bounded local staging plus authenticated Cloudinary storage (upload, sign, download, delete)."""

from io import BytesIO
import logging
from pathlib import Path
import shutil
import time
import httpx

from core.config import get_settings
from core.security import sign_preview_token

logger = logging.getLogger(__name__)

_ASSET_EXT_BY_MIME = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
}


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


def cloudinary_download(url: str):
    parsed = httpx.URL(url)
    if parsed.scheme != "https" or parsed.host != "api.cloudinary.com" or parsed.port not in (None, 443):
        raise ValueError("Invalid storage endpoint")
    return httpx.stream("GET", url, timeout=20, follow_redirects=False, headers={"Accept-Encoding": "identity"})


def restore_original_to_local(public_id: str, destination: Path) -> Path:
    """Re-download an already stored Cloudinary original so retries never require re-upload."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    signed = generate_signed_preview_url(public_id, expires_in_sec=300)
    tmp = destination.with_suffix(destination.suffix + ".part")
    try:
        with cloudinary_download(signed["url"]) as resp, tmp.open("xb") as out:
            resp.raise_for_status()
            for chunk in resp.iter_bytes(65536):
                if out.tell() + len(chunk) > get_settings().max_raw_split_bytes:
                    raise UploadTooLarge("Stored document exceeds size limit")
                out.write(chunk)
        tmp.replace(destination)
        return destination
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _destroy_cloudinary_asset(public_id: str, *, resource_type: str = "raw") -> bool:
    import cloudinary.uploader

    try:
        res = cloudinary.uploader.destroy(
            public_id,
            resource_type=resource_type,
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


def store_asset_bytes(
    data: bytes,
    document_id,
    asset_id,
    *,
    owner_id=None,
    mime_type: str = "image/png",
) -> tuple[str, str]:
    """Persist an extracted visual asset in Cloudinary (authenticated image) with local fallback.

    Returns `(storage_backend, storage_key)`.
    """
    settings = get_settings()
    ext = _ASSET_EXT_BY_MIME.get((mime_type or "").lower(), ".png")
    if settings.storage_backend == "cloudinary":
        import cloudinary.uploader

        folder = f"rag/{owner_id}/{document_id}/assets" if owner_id else f"rag/{document_id}/assets"
        result = cloudinary.uploader.upload(
            BytesIO(data),
            resource_type="image",
            type="authenticated",
            public_id=f"{folder}/{asset_id}",
            format=ext.lstrip("."),
            overwrite=True,
            timeout=60,
        )
        public_id = str(result.get("public_id") or "")
        if public_id:
            return "cloudinary", public_id
        raise RuntimeError("Cloudinary returned no asset ID")

    rel_path = Path("assets") / str(document_id) / f"{asset_id}{ext}"
    full_path = (settings.storage_dir / rel_path).resolve()
    full_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = full_path.with_suffix(full_path.suffix + ".part")
    try:
        tmp.write_bytes(data)
        tmp.replace(full_path)
    finally:
        tmp.unlink(missing_ok=True)
    return "local", rel_path.as_posix()


def sign_asset_url(
    *,
    document_id,
    asset_id,
    owner_id,
    storage_backend: str,
    storage_key: str,
    expires_in_sec: int = 900,
) -> dict:
    """Create a short-lived signed view & download URL for a stored visual asset."""
    settings = get_settings()
    ttl = max(60, min(3600, int(expires_in_sec)))
    expires_at = int(time.time()) + ttl
    if storage_backend == "cloudinary" and storage_key:
        import cloudinary.utils

        ext = Path(storage_key).suffix.lstrip(".") or "png"
        view_url = cloudinary.utils.private_download_url(
            storage_key, ext, resource_type="image", type="authenticated", expires_at=expires_at,
        )
        download_url = cloudinary.utils.private_download_url(
            storage_key,
            ext,
            resource_type="image",
            type="authenticated",
            expires_at=expires_at,
            attachment=True,
        )
        return {"url": view_url, "download_url": download_url, "expires_at": expires_at}

    # Local fallback / `STORAGE_BACKEND=local`: HMAC-signed API route.
    sig, exp = sign_preview_token(document_id, owner_id, settings.widget_hmac_secret, asset_id=asset_id, ttl_sec=ttl)
    base = settings.public_api_base_url.rstrip("/")
    view_url = f"{base}/v1/documents/{document_id}/assets/{asset_id}?uid={owner_id}&exp={exp}&sig={sig}"
    download_url = f"{view_url}&download=true"
    return {"url": view_url, "download_url": download_url, "expires_at": exp}


def resolve_local_asset_path(storage_key: str) -> Path | None:
    """Resolve a local asset storage key strictly within `storage_dir` (prevents traversal)."""
    if not storage_key:
        return None
    root = get_settings().storage_dir.resolve()
    candidate = (root / storage_key).resolve()
    if not candidate.is_relative_to(root) or not candidate.is_file():
        return None
    return candidate


def delete_asset_storage(
    asset_storage_keys: list[dict] | None,
    *,
    document_id=None,
) -> dict:
    """Best-effort cleanup of extracted visual assets in Cloudinary and local disk."""
    cloud_keys: list[str] = []
    local_keys: list[str] = []
    for entry in asset_storage_keys or []:
        if not isinstance(entry, dict):
            continue
        key = str(entry.get("storage_key") or "").strip()
        backend = str(entry.get("storage_backend") or "cloudinary").strip().lower()
        if not key:
            continue
        if backend == "cloudinary" and key not in cloud_keys:
            cloud_keys.append(key)
        elif backend == "local" and key not in local_keys:
            local_keys.append(key)

    cloud_deleted = 0
    if cloud_keys and get_settings().storage_backend == "cloudinary":
        for ck in cloud_keys:
            if _destroy_cloudinary_asset(ck, resource_type="image"):
                cloud_deleted += 1

    local_deleted = 0
    settings = get_settings()
    for lk in local_keys:
        path = resolve_local_asset_path(lk)
        if path is not None:
            try:
                path.unlink(missing_ok=True)
                local_deleted += 1
            except Exception:
                logger.warning("Failed to remove local asset %s", lk)
    if document_id is not None:
        doc_asset_dir = (settings.storage_dir / "assets" / str(document_id)).resolve()
        if doc_asset_dir.is_relative_to(settings.storage_dir.resolve()) and doc_asset_dir.is_dir():
            try:
                shutil.rmtree(doc_asset_dir, ignore_errors=True)
            except Exception:
                pass
    return {
        "asset_cloud_total": len(cloud_keys),
        "asset_cloud_deleted": cloud_deleted,
        "asset_local_deleted": local_deleted,
    }


def delete_original(
    public_id: str | None,
    local_path: str | None,
    *,
    storage_parts: list[dict] | None = None,
    asset_storage_keys: list[dict] | None = None,
    document_id=None,
) -> dict:
    """Best-effort cleanup of Cloudinary asset(s), extracted visual assets, and local staged file."""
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
            if _destroy_cloudinary_asset(cid, resource_type="raw"):
                cloud_deleted_count += 1
        cloud_deleted = cloud_deleted_count == len(cloud_ids)

    asset_res = delete_asset_storage(asset_storage_keys, document_id=document_id)
    assets_ok = (asset_res["asset_cloud_total"] == 0) or (
        asset_res["asset_cloud_deleted"] == asset_res["asset_cloud_total"]
    )
    if asset_res["asset_cloud_total"] > 0 and not cloud_ids:
        cloud_deleted = assets_ok
    elif asset_res["asset_cloud_total"] > 0:
        cloud_deleted = cloud_deleted and assets_ok

    local_deleted = False
    local_already_deleted = False
    if local_path:
        try:
            path = Path(local_path).resolve()
            if not path.is_relative_to(get_settings().storage_dir.resolve()):
                raise ValueError("Outside storage root")
            if path.is_file():
                path.unlink()
                local_deleted = True
            else:
                local_already_deleted = True
        except Exception:
            logger.exception("Failed to remove local staged file %s", local_path)
            local_deleted = False
    return {
        "cloud_deleted": cloud_deleted,
        "cloud_deleted_count": cloud_deleted_count,
        "cloud_total_count": len(cloud_ids),
        "local_deleted": local_deleted,
        "local_already_deleted": local_already_deleted,
        **asset_res,
    }
