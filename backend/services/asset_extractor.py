"""Universal, fallback-protected visual asset extractor for all supported document formats.

Extracts any visual (photos, logos, diagrams, charts, screenshots, scans, tables-as-images,
equations, signatures, vector graphics) into safe normalized PNG/JPEG/WEBP bytes with
SHA-256 + perceptual dhash deduplication and strict resource/SSRF/zip-slip safety bounds.

Never raises on a single bad image; caller always receives whatever assets succeeded.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import email
from email import policy as email_policy
import hashlib
from io import BytesIO
import logging
from pathlib import Path
import re
from typing import Any
import zipfile

from core.ingestion_guard import (
    MAX_EXPANDED_BYTES,
    MAX_IMAGE_FRAMES,
    MAX_IMAGE_PIXELS,
    MAX_ZIP_ENTRIES,
    MAX_ZIP_RATIO,
    check_zip_expansion_bomb,
)

logger = logging.getLogger(__name__)

TEXT_ONLY_FORMATS = frozenset({".txt", ".log", ".json", ".jsonl", ".yaml", ".yml", ".xml", ".csv", ".vtt"})
IMAGE_FORMATS = frozenset({".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"})
ZIP_DOCUMENT_FORMATS = frozenset({".docx", ".pptx", ".xlsx", ".odt", ".ods", ".odp", ".epub"})
MARKUP_FORMATS = frozenset({".html", ".htm", ".xhtml", ".md", ".markdown"})
EMAIL_FORMATS = frozenset({".eml", ".msg"})

_SAFE_MEDIA_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif"})
_DATA_URI_RE = re.compile(
    r"data:(image/(?:png|jpe?g|webp|gif|bmp|tiff));base64,([A-Za-z0-9+/=\s]+)",
    re.IGNORECASE,
)
_HTML_IMG_TAG_RE = re.compile(r"<img\b([^>]*)>", re.IGNORECASE | re.DOTALL)
_HTML_ATTR_SRC_RE = re.compile(r"""\bsrc=["'](data:image/[^"']+)["']""", re.IGNORECASE | re.DOTALL)
_HTML_ATTR_ALT_RE = re.compile(r"""\balt=["']([^"']{1,240})["']""", re.IGNORECASE | re.DOTALL)
_MD_IMG_RE = re.compile(
    r"""!\[([^\]]{0,240})\]\((data:image/[^)]+)\)""",
    re.IGNORECASE,
)
_SLIDE_NUM_RE = re.compile(r"(?:slide|page|sheet|image|fig)[_-]?(\d+)", re.IGNORECASE)
_MIN_ASSET_BYTES_EMBEDDED = 128  # Tiny header/corrupt floor; junk filtering uses dimension + variance checks.


@dataclass
class ExtractedAsset:
    asset_index: int
    data: bytes
    mime_type: str
    width: int
    height: int
    byte_size: int
    sha256: str
    dhash: str
    page: int | None = None
    occurrences: list[dict[str, Any]] = field(default_factory=list)
    section: str = ""
    source_extractor: str = "unknown"
    caption_hint: str = ""
    original_filename: str = ""


def _compute_dhash(pil_img, hash_size: int = 8) -> str:
    """Compute a 64-bit difference hash using Pillow only (zero extra dependencies)."""
    try:
        from PIL import Image

        gray = pil_img.convert("L").resize((hash_size + 1, hash_size), Image.Resampling.LANCZOS)
        pixels = list(gray.get_flattened_data() if hasattr(gray, "get_flattened_data") else gray.getdata())
        bits = 0
        for row in range(hash_size):
            row_start = row * (hash_size + 1)
            for col in range(hash_size):
                bits = (bits << 1) | (1 if pixels[row_start + col] > pixels[row_start + col + 1] else 0)
        return f"{bits:0{(hash_size * hash_size) // 4}x}"
    except Exception:
        return ""


def _dhash_distance(h1: str, h2: str) -> int:
    if not h1 or not h2 or len(h1) != len(h2):
        return 999
    try:
        return (int(h1, 16) ^ int(h2, 16)).bit_count()
    except ValueError:
        return 999


def _is_near_uniform(pil_img) -> bool:
    """Reject solid-color divider bars or blank whitespace crops."""
    try:
        from PIL import ImageStat

        small = pil_img.convert("RGB").resize((32, 32))
        stat = ImageStat.Stat(small)
        return max(stat.stddev) < 2.5
    except Exception:
        return False


def _normalize_image_bytes(
    raw_bytes: bytes | None,
    *,
    pil_image=None,
    is_standalone: bool = False,
    min_dimension_px: int = 48,
    max_asset_bytes: int = 5 * 1024 * 1024,
    max_pixels: int = MAX_IMAGE_PIXELS,
) -> tuple[bytes, str, int, int, str, str] | None:
    """Validate, sanitize to safe PNG/JPEG/WEBP, check noise/size bounds, and hash.

    Returns `(data, mime_type, width, height, sha256, dhash)` or `None` if rejected/unusable.
    """
    from PIL import Image

    try:
        if pil_image is not None:
            img = pil_image.copy()
        elif raw_bytes:
            if len(raw_bytes) > max_asset_bytes * 4:
                return None
            if not is_standalone and len(raw_bytes) < _MIN_ASSET_BYTES_EMBEDDED:
                return None
            with Image.open(BytesIO(raw_bytes)) as opened:
                w0, h0 = opened.size
                if w0 * h0 > max_pixels:
                    logger.debug("Skipping oversized asset (%dx%d > %d px)", w0, h0, max_pixels)
                    return None
                img = opened.copy()
        else:
            return None
    except Exception:
        return None

    try:
        width, height = img.size
        if width <= 0 or height <= 0 or width * height > max_pixels:
            return None
        if not is_standalone:
            if min(width, height) < min_dimension_px:
                return None
            # Reject extreme hairlines/rules (e.g., 800x4 decorative border).
            aspect = max(width / max(1, height), height / max(1, width))
            if aspect > 18.0 and min(width, height) < 64:
                return None
            if _is_near_uniform(img):
                return None

        has_alpha = img.mode in {"RGBA", "LA", "PA"} or ("transparency" in img.info)
        if has_alpha:
            safe_img = img.convert("RGBA")
        else:
            safe_img = img.convert("RGB")

        # Encode as PNG first; fall back to JPEG when non-alpha PNG exceeds max_asset_bytes.
        buf = BytesIO()
        safe_img.save(buf, format="PNG", optimize=True)
        out_bytes = buf.getvalue()
        mime_type = "image/png"

        if len(out_bytes) > max_asset_bytes:
            rgb = safe_img.convert("RGB")
            quality = 88
            while quality >= 55:
                jbuf = BytesIO()
                rgb.save(jbuf, format="JPEG", quality=quality, optimize=True)
                candidate = jbuf.getvalue()
                if len(candidate) <= max_asset_bytes:
                    out_bytes = candidate
                    mime_type = "image/jpeg"
                    break
                quality -= 11
            else:
                # Downscale proportionally as a last resort so large scans still remain retrievable.
                scale = (max_asset_bytes / max(1, len(out_bytes))) ** 0.5 * 0.85
                scale = max(0.25, min(0.9, scale))
                nw = max(min_dimension_px, int(width * scale))
                nh = max(min_dimension_px, int(height * scale))
                resized = rgb.resize((nw, nh), Image.Resampling.LANCZOS)
                jbuf = BytesIO()
                resized.save(jbuf, format="JPEG", quality=80, optimize=True)
                out_bytes = jbuf.getvalue()
                mime_type = "image/jpeg"
                if len(out_bytes) > max_asset_bytes:
                    return None
                width, height = nw, nh

        sha256 = hashlib.sha256(out_bytes).hexdigest()
        dhash = _compute_dhash(safe_img)
        return out_bytes, mime_type, width, height, sha256, dhash
    except Exception:
        return None
    finally:
        try:
            img.close()
        except Exception:
            pass


def _make_asset_collector(
    *,
    is_standalone: bool = False,
    min_dimension_px: int = 48,
    max_assets: int = 50,
    max_asset_bytes: int = 5 * 1024 * 1024,
    page_offset: int = 0,
    dhash_threshold: int = 4,
):
    assets: list[ExtractedAsset] = []
    by_sha: dict[str, ExtractedAsset] = {}

    def _record_occurrence(existing: ExtractedAsset, page: int | None, bbox: Any = None, caption_hint: str = "", section: str = ""):
        occ: dict[str, Any] = {}
        if page is not None:
            occ["page"] = page
        if bbox is not None:
            occ["bbox"] = bbox
        if occ and occ not in existing.occurrences:
            existing.occurrences.append(occ)
        if existing.page is None and page is not None:
            existing.page = page
        if not existing.caption_hint and caption_hint:
            existing.caption_hint = caption_hint[:400]
        if not existing.section and section:
            existing.section = section[:160]

    def add(
        *,
        raw_bytes: bytes | None = None,
        pil_image=None,
        page: int | None = None,
        bbox: Any = None,
        section: str = "",
        source_extractor: str = "unknown",
        caption_hint: str = "",
        original_filename: str = "",
    ) -> bool:
        norm = _normalize_image_bytes(
            raw_bytes,
            pil_image=pil_image,
            is_standalone=is_standalone,
            min_dimension_px=min_dimension_px,
            max_asset_bytes=max_asset_bytes,
        )
        if norm is None:
            return False
        data, mime_type, width, height, sha256, dhash = norm
        adj_page = (page + page_offset) if (page is not None and page_offset) else page

        # Exact SHA-256 deduplication inside document.
        if sha256 in by_sha:
            _record_occurrence(by_sha[sha256], adj_page, bbox, caption_hint, section)
            return True

        # Perceptual dhash deduplication (catches repeated logos/watermarks re-encoded slightly differently).
        if not is_standalone and dhash:
            for existing in assets:
                if _dhash_distance(existing.dhash, dhash) <= dhash_threshold:
                    _record_occurrence(existing, adj_page, bbox, caption_hint, section)
                    return True

        if len(assets) >= max_assets:
            return False

        occ: list[dict[str, Any]] = []
        if adj_page is not None or bbox is not None:
            entry: dict[str, Any] = {}
            if adj_page is not None:
                entry["page"] = adj_page
            if bbox is not None:
                entry["bbox"] = bbox
            occ.append(entry)

        item = ExtractedAsset(
            asset_index=len(assets),
            data=data,
            mime_type=mime_type,
            width=width,
            height=height,
            byte_size=len(data),
            sha256=sha256,
            dhash=dhash,
            page=adj_page,
            occurrences=occ,
            section=(section or "")[:160],
            source_extractor=source_extractor,
            caption_hint=(caption_hint or "")[:400],
            original_filename=(original_filename or "")[:180],
        )
        assets.append(item)
        by_sha[sha256] = item
        return True

    return assets, add


# ---------------------------------------------------------------------------
# Format-specific extractor tiers
# ---------------------------------------------------------------------------

def _extract_with_docling(path: Path, add) -> int:
    """Primary layout-aware extractor: catches both raster AND vector visuals (logos, diagrams, charts)."""
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    pipeline_opts = PdfPipelineOptions()
    pipeline_opts.generate_picture_images = True
    pipeline_opts.images_scale = 2.0
    # Keep OCR off here because the existing text loader handles text/OCR; focus on crisp visual crops.
    if hasattr(pipeline_opts, "do_ocr"):
        pipeline_opts.do_ocr = False
    if hasattr(pipeline_opts, "do_table_structure"):
        pipeline_opts.do_table_structure = False

    format_options = {}
    if path.suffix.lower() == ".pdf":
        format_options[InputFormat.PDF] = PdfFormatOption(pipeline_options=pipeline_opts)

    converter = DocumentConverter(format_options=format_options) if format_options else DocumentConverter()
    result = converter.convert(str(path))
    doc = result.document
    before = 0
    count = 0
    for pic in getattr(doc, "pictures", None) or []:
        try:
            pil_img = pic.get_image(doc)
        except Exception:
            pil_img = None
        if pil_img is None:
            continue
        page_no = None
        bbox = None
        prov_list = getattr(pic, "prov", None) or []
        if prov_list:
            prov = prov_list[0]
            raw_page = getattr(prov, "page_no", None)
            if raw_page is not None:
                try:
                    page_no = int(raw_page)
                except (TypeError, ValueError):
                    page_no = None
            raw_bbox = getattr(prov, "bbox", None)
            if raw_bbox is not None:
                try:
                    bbox = [
                        round(float(raw_bbox.l), 1),
                        round(float(raw_bbox.t), 1),
                        round(float(raw_bbox.r), 1),
                        round(float(raw_bbox.b), 1),
                    ]
                except Exception:
                    bbox = None
        caption_hint = ""
        try:
            cap_text = pic.caption_text(doc)
            if cap_text:
                caption_hint = str(cap_text).strip()
        except Exception:
            pass
        if add(
            pil_image=pil_img,
            page=page_no,
            bbox=bbox,
            source_extractor="docling",
            caption_hint=caption_hint,
        ):
            count += 1
    return count - before


def _extract_from_unstructured_elements(elements, add) -> int:
    """Reuse already-partitioned Unstructured elements when they carry `image_base64`."""
    count = 0
    for el in elements or []:
        el_meta = getattr(el, "metadata", None)
        b64 = getattr(el_meta, "image_base64", None) if el_meta is not None else None
        if not b64:
            continue
        try:
            raw = base64.b64decode(b64)
        except Exception:
            continue
        page_no = getattr(el_meta, "page_number", None) if el_meta is not None else None
        caption_hint = str(getattr(el, "text", "") or "").strip()
        if add(
            raw_bytes=raw,
            page=int(page_no) if page_no is not None else None,
            source_extractor="unstructured",
            caption_hint=caption_hint,
        ):
            count += 1
    return count


def _extract_pdf_with_unstructured(path: Path, add) -> int:
    from unstructured.partition.pdf import partition_pdf

    elements = partition_pdf(
        filename=str(path),
        strategy="hi_res",
        extract_images_in_pdf=True,
        extract_image_block_types=["Image"],
        extract_image_block_to_payload=True,
        include_page_breaks=False,
    )
    return _extract_from_unstructured_elements(elements, add)


def _extract_pdf_with_pymupdf(path: Path, add, *, max_pages_fallback: int = 10) -> int:
    import fitz  # PyMuPDF

    count = 0
    with fitz.open(str(path)) as pdf:
        for page_idx, page in enumerate(pdf, start=1):
            seen_xrefs: set[int] = set()
            for img_info in page.get_images(full=True):
                xref = int(img_info[0])
                if xref in seen_xrefs:
                    continue
                seen_xrefs.add(xref)
                try:
                    extracted = pdf.extract_image(xref)
                    raw = extracted.get("image")
                    if raw and add(raw_bytes=raw, page=page_idx, source_extractor="pymupdf"):
                        count += 1
                except Exception:
                    continue
        # Last-resort visual safety net: if a PDF yielded 0 embedded images but contains vector
        # drawings or scanned pages, render up to `max_pages_fallback` pages as visual snapshots.
        if count == 0 and len(pdf) > 0:
            for page_idx in range(1, min(len(pdf), max_pages_fallback) + 1):
                page = pdf[page_idx - 1]
                try:
                    if not (page.get_drawings() or len(page.get_text().strip()) < 40):
                        continue
                    pix = page.get_pixmap(dpi=150, alpha=False)
                    if add(
                        raw_bytes=pix.tobytes("png"),
                        page=page_idx,
                        source_extractor="pymupdf_page_render",
                        caption_hint=f"Rendered page {page_idx}",
                    ):
                        count += 1
                except Exception:
                    continue
    return count


def _extract_pdf_with_pypdf(path: Path, add) -> int:
    from pypdf import PdfReader

    count = 0
    reader = PdfReader(str(path))
    for page_idx, page in enumerate(reader.pages, start=1):
        for img_file in getattr(page, "images", None) or []:
            try:
                raw = getattr(img_file, "data", None)
                name = str(getattr(img_file, "name", "") or "")
                if raw and add(
                    raw_bytes=raw,
                    page=page_idx,
                    source_extractor="pypdf",
                    original_filename=name,
                ):
                    count += 1
            except Exception:
                continue
    return count


def _extract_zip_media(path: Path, add, *, max_asset_bytes: int) -> int:
    """Safely extract embedded raster media from DOCX/PPTX/XLSX/ODT/ODS/ODP/EPUB archives."""
    check_zip_expansion_bomb(
        path,
        max_expanded_bytes=MAX_EXPANDED_BYTES,
        max_ratio=MAX_ZIP_RATIO,
        max_entries=MAX_ZIP_ENTRIES,
    )
    count = 0
    with zipfile.ZipFile(path, "r") as zf:
        for info in sorted(zf.infolist(), key=lambda i: i.filename):
            if info.is_dir():
                continue
            member_path = info.filename.replace("\\", "/")
            if member_path.startswith("/") or ".." in Path(member_path).parts:
                continue
            ext = Path(member_path).suffix.lower()
            if ext not in _SAFE_MEDIA_EXTS:
                continue
            low = member_path.lower()
            if not any(
                seg in low
                for seg in ("/media/", "/pictures/", "/images/", "/image/", "media/", "pictures/", "images/")
            ):
                continue
            if info.file_size <= 0 or info.file_size > max_asset_bytes * 4:
                continue
            try:
                raw = zf.read(info)
            except Exception:
                continue
            page_no = None
            m = _SLIDE_NUM_RE.search(Path(member_path).stem)
            if m:
                try:
                    page_no = int(m.group(1))
                except ValueError:
                    page_no = None
            if add(
                raw_bytes=raw,
                page=page_no,
                source_extractor="zip_media",
                original_filename=Path(member_path).name,
            ):
                count += 1
    return count


def _extract_markup_data_uris(path: Path, add) -> int:
    """Extract embedded data:image base64 URIs from HTML/Markdown without fetching remote URLs (no SSRF)."""
    try:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
    except Exception:
        return 0

    count = 0
    seen_uris: set[str] = set()

    def _consume_uri(uri: str, alt: str = "") -> None:
        nonlocal count
        if uri in seen_uris:
            return
        seen_uris.add(uri)
        m = _DATA_URI_RE.match(uri.strip())
        if not m:
            return
        try:
            raw = base64.b64decode(re.sub(r"\s+", "", m.group(2)), validate=False)
        except Exception:
            return
        if add(raw_bytes=raw, source_extractor="data_uri", caption_hint=alt):
            count += 1

    for attrs in _HTML_IMG_TAG_RE.findall(text):
        src_m = _HTML_ATTR_SRC_RE.search(attrs)
        if not src_m:
            continue
        alt_m = _HTML_ATTR_ALT_RE.search(attrs)
        _consume_uri(src_m.group(1), alt=alt_m.group(1).strip() if alt_m else "")
    for alt, uri in _MD_IMG_RE.findall(text):
        _consume_uri(uri, alt=alt)
    for m in _DATA_URI_RE.finditer(text):
        _consume_uri(f"data:{m.group(1)};base64,{m.group(2)}")
    return count


def _extract_email_images(path: Path, add) -> int:
    """Extract embedded/attached images from .eml (stdlib) and .msg (optional extract_msg)."""
    count = 0
    if path.suffix.lower() == ".eml":
        try:
            msg = email.message_from_bytes(path.read_bytes(), policy=email_policy.default)
            for part in msg.walk():
                ctype = (part.get_content_type() or "").lower()
                if not ctype.startswith("image/"):
                    continue
                if ctype == "image/svg+xml":
                    continue  # Never persist raw SVG (stored XSS risk).
                payload = part.get_payload(decode=True)
                if not payload:
                    continue
                fname = str(part.get_filename() or "")
                if add(
                    raw_bytes=payload,
                    source_extractor="email_mime",
                    original_filename=fname,
                    caption_hint=Path(fname).stem if fname else "",
                ):
                    count += 1
        except Exception as exc:
            logger.warning("EML image extraction failed for %s: %s", path.name, exc)
        return count

    # .msg fallback
    try:
        import extract_msg  # type: ignore

        msg_obj = extract_msg.Message(str(path))
        try:
            for att in getattr(msg_obj, "attachments", None) or []:
                fname = str(getattr(att, "longFilename", None) or getattr(att, "shortFilename", None) or "")
                if Path(fname).suffix.lower() not in _SAFE_MEDIA_EXTS:
                    continue
                data = getattr(att, "data", None)
                if isinstance(data, (bytes, bytearray)) and add(
                    raw_bytes=bytes(data),
                    source_extractor="msg_attachment",
                    original_filename=fname,
                    caption_hint=Path(fname).stem,
                ):
                    count += 1
        finally:
            msg_obj.close()
    except ModuleNotFoundError:
        logger.debug("extract_msg not installed; skipping .msg embedded images for %s", path.name)
    except Exception as exc:
        logger.warning("MSG image extraction failed for %s: %s", path.name, exc)
    return count


def _extract_standalone_image(path: Path, add) -> int:
    """Preserve standalone image files (and every frame of multi-page TIFF up to safety ceiling)."""
    from PIL import Image, ImageSequence

    count = 0
    try:
        with Image.open(path) as img:
            total = min(MAX_IMAGE_FRAMES, max(1, int(getattr(img, "n_frames", 1))))
            for page_no, frame in enumerate(ImageSequence.Iterator(img), start=1):
                if page_no > total:
                    break
                if add(
                    pil_image=frame,
                    page=page_no,
                    source_extractor="standalone_image",
                    original_filename=path.name,
                    caption_hint=path.stem,
                ):
                    count += 1
    except Exception as exc:
        logger.warning("Standalone image normalization failed for %s: %s", path.name, exc)
        # Last-resort raw byte preservation for readable standard image files.
        try:
            raw = path.read_bytes()
            if add(raw_bytes=raw, page=1, source_extractor="standalone_raw", original_filename=path.name):
                count += 1
        except Exception:
            pass
    return count


# ---------------------------------------------------------------------------
# Public orchestrator
# ---------------------------------------------------------------------------

def extract_document_assets(
    file_path: str | Path,
    *,
    unstructured_elements: list | None = None,
    min_dimension_px: int = 48,
    max_assets: int = 50,
    max_asset_bytes: int = 5 * 1024 * 1024,
    page_offset: int = 0,
) -> list[ExtractedAsset]:
    """Run the universal fallback-protected visual extraction chain for any supported file."""
    path = Path(file_path).resolve()
    if not path.is_file():
        return []

    suffix = path.suffix.lower()
    if suffix in TEXT_ONLY_FORMATS:
        return []

    is_standalone = suffix in IMAGE_FORMATS
    assets, add = _make_asset_collector(
        is_standalone=is_standalone,
        min_dimension_px=min_dimension_px,
        max_assets=max_assets,
        max_asset_bytes=max_asset_bytes,
        page_offset=page_offset,
    )

    # First reuse any image payloads already extracted by the text loader (zero double work).
    if unstructured_elements:
        try:
            _extract_from_unstructured_elements(unstructured_elements, add)
        except Exception as exc:
            logger.warning("Unstructured payload reuse failed for %s: %s", path.name, exc)

    if is_standalone:
        _extract_standalone_image(path, add)
        return assets

    if suffix == ".pdf":
        # Chain: Docling (raster + vector) -> Unstructured hi_res -> PyMuPDF -> pypdf
        if not assets:
            for name, fn in (
                ("docling", _extract_with_docling),
                ("unstructured", _extract_pdf_with_unstructured),
                ("pymupdf", _extract_pdf_with_pymupdf),
                ("pypdf", _extract_pdf_with_pypdf),
            ):
                try:
                    found = fn(path, add)
                    logger.info("asset_extract format=.pdf extractor=%s found=%d", name, found)
                    if assets:
                        break
                except ModuleNotFoundError:
                    logger.debug("asset_extract extractor=%s unavailable; falling back", name)
                except Exception as exc:
                    logger.warning("asset_extract extractor=%s failed for %s: %s; falling back", name, path.name, exc)
        return assets

    if suffix in ZIP_DOCUMENT_FORMATS:
        try:
            found = _extract_zip_media(path, add, max_asset_bytes=max_asset_bytes)
            logger.info("asset_extract format=%s extractor=zip_media found=%d", suffix, found)
        except Exception as exc:
            logger.warning("ZIP media extraction failed for %s: %s", path.name, exc)
        if not assets:
            try:
                found = _extract_with_docling(path, add)
                logger.info("asset_extract format=%s extractor=docling_fallback found=%d", suffix, found)
            except ModuleNotFoundError:
                logger.debug("Docling unavailable for %s fallback", suffix)
            except Exception as exc:
                logger.warning("Docling fallback failed for %s: %s", path.name, exc)
        return assets

    if suffix in MARKUP_FORMATS:
        _extract_markup_data_uris(path, add)
        return assets

    if suffix in EMAIL_FORMATS:
        _extract_email_images(path, add)
        return assets

    # Unknown supported format fallback: try Docling opportunistically.
    try:
        _extract_with_docling(path, add)
    except Exception:
        pass
    return assets
