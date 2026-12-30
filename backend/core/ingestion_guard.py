"""Pre-parse and pre-embedding ingestion security guard (F06 / T6 / T7).

Implements DATA_PROTECTION_STRATEGY.md admission defaults:
- Magic-byte / file-signature validation (does not trust extension alone).
- ZIP / OOXML expansion-bomb guard (max 200 MiB uncompressed, max compression ratio).
- PDF page limit (500 pages) and encrypted-PDF rejection when pypdf is installed.
- Image megapixel (25 MP) and multi-frame (100 frames) ceilings when Pillow is installed.
- Chunk ceiling (20,000 chunks/document).
- Pre-embedding screening for high-confidence secrets and unsupported L3/L4 regulated markers.
- Security labels are NEVER read from uploaded document text or metadata.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import logging
from pathlib import Path
import re
from typing import Literal
import zipfile

from core.output_guard import scan_sensitive_secrets
from core.policy import Classification

logger = logging.getLogger(__name__)

# Admission ceilings from DATA_PROTECTION_STRATEGY.md
MAX_PAGES = 500
MAX_EXPANDED_BYTES = 200 * 1024 * 1024  # 200 MiB
MAX_ZIP_RATIO = 100.0
MAX_ZIP_ENTRIES = 10_000
MAX_IMAGE_PIXELS = 25_000_000  # 25 MP
MAX_IMAGE_FRAMES = 100
MAX_CHUNKS_PER_DOCUMENT = 20_000

_ZIP_BASED_EXTS = frozenset({".docx", ".pptx", ".xlsx", ".odt", ".ods", ".odp", ".epub"})
_MAGIC_SIGNATURES: dict[str, tuple[bytes, ...]] = {
    ".pdf": (b"%PDF-",),
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".jpg": (b"\xff\xd8\xff",),
    ".jpeg": (b"\xff\xd8\xff",),
    ".bmp": (b"BM",),
    ".tif": (b"II*\x00", b"MM\x00*"),
    ".tiff": (b"II*\x00", b"MM\x00*"),
    ".webp": (b"RIFF",),
    ".docx": (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"),
    ".pptx": (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"),
    ".xlsx": (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"),
    ".odt": (b"PK\x03\x04",),
    ".ods": (b"PK\x03\x04",),
    ".odp": (b"PK\x03\x04",),
    ".epub": (b"PK\x03\x04",),
    ".msg": (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",),
}

# High-confidence L4 regulated/restricted content markers (quarantined before embedding!).
_REGULATED_MARKERS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("regulated_ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    ("regulated_aadhaar", re.compile(r"\b[2-9]\d{3}[\s\-]\d{4}[\s\-]\d{4}\b")),
    ("regulated_pan", re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")),
    ("regulated_phi_marker", re.compile(r"(?i)\b(?:medical\s+record\s+number|mrn\s*[:#]\s*\d{5,}|hipaa\s+protected)\b")),
)

# Metadata keys that untrusted document content MUST NEVER be allowed to set.
_PROTECTED_METADATA_KEYS = frozenset({
    "classification",
    "tenant_id",
    "owner_id",
    "allowed_groups",
    "allowed_users",
    "public_approved",
    "policy_version",
    "lifecycle_state",
})

ScreeningVerdict = Literal["passed", "quarantined", "rejected"]


@dataclass(frozen=True)
class ScreeningResult:
    verdict: ScreeningVerdict
    findings: tuple[str, ...]
    suggested_classification: Classification
    quarantine_reason: str = ""


class IngestionPolicyError(ValueError):
    """Raised when an uploaded file violates format, signature, structure, or resource-ceiling rules."""

    def __init__(self, message: str, *, code: str = "FILE_CORRUPTED", http_status: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status


# ECMA-376 OOXML and OpenDocument required package entries (never treat arbitrary ZIPs as valid Office docs).
_OOXML_REQUIRED_ENTRIES: dict[str, tuple[str, ...]] = {
    ".docx": ("[Content_Types].xml", "word/document.xml"),
    ".pptx": ("[Content_Types].xml", "ppt/presentation.xml"),
    ".xlsx": ("[Content_Types].xml", "xl/workbook.xml"),
    ".odt": ("content.xml", "META-INF/manifest.xml"),
    ".ods": ("content.xml", "META-INF/manifest.xml"),
    ".odp": ("content.xml", "META-INF/manifest.xml"),
}

_TEXT_VALIDATION_EXTS = frozenset({
    ".txt", ".log", ".json", ".jsonl", ".yaml", ".yml", ".xml",
    ".html", ".htm", ".xhtml", ".md", ".markdown", ".csv",
    ".adoc", ".asciidoc", ".vtt",
})

_MACRO_MARKERS = ("vbaproject.bin", "vbadata.xml")


def compute_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while block := fh.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def validate_file_signature(path: Path) -> None:
    """Validate file header magic bytes match declared extension (prevents spoofing)."""
    suffix = path.suffix.lower()
    expected = _MAGIC_SIGNATURES.get(suffix)
    if not path.is_file():
        raise IngestionPolicyError("Uploaded file could not be read.", code="FILE_CORRUPTED", http_status=422)
    with path.open("rb") as fh:
        head = fh.read(16)
    if not head:
        raise IngestionPolicyError(
            "This file is empty. Please select a valid document.",
            code="EMPTY_FILE",
            http_status=422,
        )
    if not expected:
        return
    if suffix == ".webp":
        if not (head.startswith(b"RIFF") and head[8:12] == b"WEBP"):
            raise IngestionPolicyError(
                "The file content does not match its extension. Please verify the original file format.",
                code="FILE_TYPE_MISMATCH",
                http_status=422,
            )
        return
    if not any(head.startswith(sig) for sig in expected):
        raise IngestionPolicyError(
            f"The file content does not match the expected {suffix} format. Please verify the original file.",
            code="FILE_TYPE_MISMATCH",
            http_status=422,
        )


def check_zip_expansion_bomb(
    path: Path,
    *,
    max_expanded_bytes: int = MAX_EXPANDED_BYTES,
    max_ratio: float = MAX_ZIP_RATIO,
    max_entries: int = MAX_ZIP_ENTRIES,
) -> None:
    """Reject ZIP/OOXML archives exceeding safety ceilings, containing macros, or missing required package entries."""
    suffix = path.suffix.lower()
    if suffix not in _ZIP_BASED_EXTS:
        return
    compressed_size = max(1, path.stat().st_size)
    try:
        with zipfile.ZipFile(path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > max_entries:
                raise IngestionPolicyError(
                    f"Archive contains too many entries ({len(infos)} > {max_entries}).",
                    code="ARCHIVE_LIMIT_EXCEEDED",
                    http_status=422,
                )
            total_uncompressed = 0
            names_lower: set[str] = set()
            for info in infos:
                norm_name = info.filename.replace("\\", "/")
                # Reject zip-slip traversal paths inside archives.
                if info.filename.startswith(("/", "\\")) or ":" in norm_name or ".." in Path(norm_name).parts:
                    raise IngestionPolicyError(
                        "Archive contains an unsafe path traversal entry.",
                        code="UNSAFE_ARCHIVE_PATH",
                        http_status=422,
                    )
                lower_name = norm_name.lower()
                if any(lower_name.endswith(marker) for marker in _MACRO_MARKERS):
                    raise IngestionPolicyError(
                        "Macro-enabled Office documents are not allowed. Save an unlocked copy without macros and upload again.",
                        code="MACRO_CONTENT_REJECTED",
                        http_status=422,
                    )
                if lower_name in names_lower or info.flag_bits & 1 or (info.external_attr >> 16) & 0o170000 == 0o120000:
                    raise IngestionPolicyError("Unsafe archive member", code="UNSAFE_ARCHIVE_PATH", http_status=422)
                names_lower.add(lower_name)
                total_uncompressed += max(0, info.file_size)
                if total_uncompressed > max_expanded_bytes:
                    raise IngestionPolicyError(
                        "Archive expanded content exceeds the 200 MiB safety ceiling.",
                        code="ARCHIVE_LIMIT_EXCEEDED",
                        http_status=422,
                    )
            if (total_uncompressed / compressed_size) > max_ratio:
                raise IngestionPolicyError(
                    "Archive compression ratio exceeds the safety ceiling.",
                    code="ARCHIVE_LIMIT_EXCEEDED",
                    http_status=422,
                )
            total = 0
            for info in infos:
                with zf.open(info) as member:
                    while chunk := member.read(65536):
                        total += len(chunk)
                        if total > max_expanded_bytes or total > max_ratio * compressed_size:
                            raise IngestionPolicyError("Archive expansion limit exceeded", code="ARCHIVE_LIMIT_EXCEEDED", http_status=422)
            required = _OOXML_REQUIRED_ENTRIES.get(suffix)
            if suffix == ".epub":
                required = ("mimetype", "META-INF/container.xml")
            if required:
                missing = [req for req in required if req.lower() not in names_lower]
                if missing:
                    raise IngestionPolicyError(
                        f"This file does not appear to be a valid {suffix.upper().lstrip('.')} document (missing package structure).",
                        code="FILE_TYPE_MISMATCH",
                        http_status=422,
                    )
    except IngestionPolicyError:
        raise
    except (zipfile.BadZipFile, EOFError, OSError, RuntimeError) as exc:
        raise IngestionPolicyError(
            "This document appears to be damaged or incomplete. Please open it on your device, save a new copy, and upload it again.",
            code="FILE_CORRUPTED",
            http_status=422,
        ) from exc


def check_pdf_limits(path: Path, *, max_pages: int = MAX_PAGES) -> None:
    """Reject encrypted PDFs, unreadable PDFs, and PDFs exceeding the page ceiling when pypdf is installed."""
    if path.suffix.lower() != ".pdf":
        return
    try:
        from pypdf import PdfReader
    except ModuleNotFoundError:
        logger.debug("pypdf unavailable; skipping PDF page/encryption inspection")
        return
    try:
        reader = PdfReader(str(path), strict=False)
        if reader.is_encrypted:
            raise IngestionPolicyError(
                "This document is password-protected. Please upload an unlocked copy.",
                code="ENCRYPTED_FILE",
                http_status=422,
            )
        page_count = len(reader.pages)
        if page_count == 0:
            raise IngestionPolicyError(
                "This PDF contains no readable pages. Please save a new copy and upload it again.",
                code="FILE_CORRUPTED",
                http_status=422,
            )
        if page_count > max_pages:
            raise IngestionPolicyError(
                f"This PDF exceeds the maximum page limit ({page_count} > {max_pages} pages).",
                code="FILE_TOO_LARGE",
                http_status=413,
            )
    except IngestionPolicyError:
        raise
    except Exception as exc:
        raise IngestionPolicyError(
            "This PDF appears to be damaged or incomplete. Please open it on your device, save a new copy, and upload it again.",
            code="FILE_CORRUPTED",
            http_status=422,
        ) from exc


def check_image_limits(
    path: Path,
    *,
    max_pixels: int = MAX_IMAGE_PIXELS,
    max_frames: int = MAX_IMAGE_FRAMES,
) -> None:
    """Reject decompression-bomb or unreadable images when Pillow is installed."""
    if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}:
        return
    try:
        from PIL import Image
    except ModuleNotFoundError:
        return
    try:
        with Image.open(path) as img:
            w, h = img.size
            if w * h > max_pixels:
                raise IngestionPolicyError(
                    f"This image exceeds the maximum resolution ceiling ({w}x{h} > {max_pixels} px).",
                    code="FILE_TOO_LARGE",
                    http_status=413,
                )
            frames = getattr(img, "n_frames", 1)
            if frames > max_frames:
                raise IngestionPolicyError(
                    f"This image exceeds the maximum frame ceiling ({frames} > {max_frames}).",
                    code="FILE_TOO_LARGE",
                    http_status=413,
                )
            img.verify()
    except IngestionPolicyError:
        raise
    except Exception as exc:
        raise IngestionPolicyError(
            "This image appears to be damaged or incomplete. Please re-export it and upload again.",
            code="FILE_CORRUPTED",
            http_status=422,
        ) from exc


def check_text_encoding(path: Path) -> None:
    """Reject binary payloads masquerading as plain-text, CSV, or markup files."""
    if path.suffix.lower() not in _TEXT_VALIDATION_EXTS:
        return
    with path.open("rb") as fh:
        sample = fh.read(65_536)
    if not sample:
        raise IngestionPolicyError(
            "This file is empty. Please select a valid document.",
            code="EMPTY_FILE",
            http_status=422,
        )
    # UTF-16 BOM legitimately contains NUL bytes; otherwise NUL indicates binary spoofing.
    has_utf16_bom = sample.startswith((b"\xff\xfe", b"\xfe\xff"))
    if not has_utf16_bom and b"\x00" in sample[:8192]:
        raise IngestionPolicyError(
            "The file content does not match a text document. Please verify the original file format.",
            code="FILE_TYPE_MISMATCH",
            http_status=422,
        )


def validate_file_before_parse(path: Path) -> None:
    """Run all deterministic pre-parse security checks."""
    validate_file_signature(path)
    check_zip_expansion_bomb(path)
    check_pdf_limits(path)
    check_image_limits(path)
    check_text_encoding(path)


def strip_untrusted_security_metadata(metadata: dict | None) -> dict:
    """Ensure uploaded content can NEVER inject trusted security/ACL/classification fields."""
    if not isinstance(metadata, dict):
        return {}
    return {k: v for k, v in metadata.items() if str(k).lower() not in _PROTECTED_METADATA_KEYS}


def screen_extracted_text(texts: list[str], *, assigned_classification: Classification = Classification.L1_INTERNAL) -> ScreeningResult:
    """Screen extracted document text BEFORE embedding or index publication (F06 / T7).

    - Any high-confidence secret quarantines the document immediately (secrets prohibited in corpus).
    - Regulated PII markers (SSN, Aadhaar, PAN, PHI MRN) quarantine for review under launch L0-L2 policy.
    - Never downgrades `assigned_classification` (untrusted text cannot request L0_PUBLIC).
    """
    findings: list[str] = []
    for text in texts:
        if not text:
            continue
        for rule_id in scan_sensitive_secrets(text):
            if rule_id not in findings:
                findings.append(rule_id)
        for rule_id, pattern in _REGULATED_MARKERS:
            if pattern.search(text) and rule_id not in findings:
                findings.append(rule_id)

    if any(not f.startswith("regulated_") for f in findings):
        return ScreeningResult(
            verdict="quarantined",
            findings=tuple(findings),
            suggested_classification=Classification.L3_RESTRICTED,
            quarantine_reason="High-confidence secret detected in extracted content",
        )
    if findings:
        return ScreeningResult(
            verdict="quarantined",
            findings=tuple(findings),
            suggested_classification=Classification.L4_REGULATED,
            quarantine_reason="Regulated/restricted identifier detected; unsupported for launch corpus",
        )
    return ScreeningResult(
        verdict="passed",
        findings=(),
        suggested_classification=assigned_classification,
    )


def enforce_chunk_ceiling(chunks: list, *, max_chunks: int = MAX_CHUNKS_PER_DOCUMENT) -> None:
    if len(chunks) > max_chunks:
        raise IngestionPolicyError(
            f"Document produced too many chunks ({len(chunks)} > {max_chunks} ceiling)"
        )
