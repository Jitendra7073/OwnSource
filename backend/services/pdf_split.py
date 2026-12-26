"""Page-boundary PDF splitter keeping every part safely under cloud storage size limits.

Preserves selectable text, headings, and clickable hyperlinks via `pypdf`.
Never splits raw bytes, so every output file is a valid standalone PDF.
"""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
from uuid import UUID

DEFAULT_PART_TARGET_BYTES = 9 * 1024 * 1024   # 9.0 MiB (safe headroom below Cloudinary 10 MiB cap)
DEFAULT_SINGLE_PAGE_LIMIT = int(9.5 * 1024 * 1024)


class UnsplittablePdfError(ValueError):
    """Raised when a PDF cannot be safely partitioned into size-bounded parts."""


def _serialize_pages(reader, start_idx: int, end_idx_exclusive: int) -> bytes:
    from pypdf import PdfWriter

    writer = PdfWriter()
    for page_idx in range(start_idx, end_idx_exclusive):
        writer.add_page(reader.pages[page_idx])
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def split_pdf_by_size(
    source_path: Path,
    out_dir: Path,
    document_id: UUID | str,
    *,
    max_part_bytes: int = DEFAULT_PART_TARGET_BYTES,
    single_page_limit_bytes: int = DEFAULT_SINGLE_PAGE_LIMIT,
) -> list[dict]:
    """Split `source_path` along page boundaries into parts each `<= max_part_bytes`.

    Returns an ordered list of dicts:
        `{"part": int, "path": Path, "page_start": int, "page_end": int, "bytes": int}`
    where `page_start` and `page_end` are 1-based inclusive page numbers.
    """
    from pypdf import PdfReader

    if max_part_bytes <= 0:
        raise ValueError("max_part_bytes must be positive")
    effective_page_limit = max(max_part_bytes, single_page_limit_bytes)

    try:
        reader = PdfReader(str(source_path))
    except Exception as exc:
        raise UnsplittablePdfError(f"Could not read PDF for splitting: {exc}") from exc

    if getattr(reader, "is_encrypted", False):
        raise UnsplittablePdfError("Encrypted or password-protected PDFs cannot be split automatically.")

    total_pages = len(reader.pages)
    if total_pages == 0:
        raise UnsplittablePdfError("PDF contains no pages.")

    out_dir.mkdir(parents=True, exist_ok=True)
    parts: list[dict] = []
    created_paths: list[Path] = []
    file_size = max(1, source_path.stat().st_size)

    try:
        start = 0
        part_num = 1
        while start < total_pages:
            # Estimate an initial batch size to reduce redundant serializations.
            remaining_pages = total_pages - start
            est = max(1, min(remaining_pages, int(total_pages * (max_part_bytes / file_size) * 0.9)))
            hi = start + est
            best_end = start
            best_bytes: bytes | None = None

            # Expand conservatively if the estimate easily fits under the limit.
            probe_bytes = _serialize_pages(reader, start, hi)
            if len(probe_bytes) <= max_part_bytes:
                best_end = hi
                best_bytes = probe_bytes
                while best_end < total_pages:
                    step = max(1, min(total_pages - best_end, est))
                    cand_end = best_end + step
                    cand_bytes = _serialize_pages(reader, start, cand_end)
                    if len(cand_bytes) <= max_part_bytes:
                        best_end = cand_end
                        best_bytes = cand_bytes
                    else:
                        hi = cand_end
                        break
                else:
                    hi = total_pages
                # Binary search exact upper boundary inside (best_end, hi).
                lo = best_end + 1
                hi_b = hi - 1
                while lo <= hi_b:
                    mid = (lo + hi_b) // 2
                    mid_bytes = _serialize_pages(reader, start, mid)
                    if len(mid_bytes) <= max_part_bytes:
                        best_end = mid
                        best_bytes = mid_bytes
                        lo = mid + 1
                    else:
                        hi_b = mid - 1
            else:
                # Estimate exceeded limit: binary search downward inside [start+1, hi-1].
                lo = start + 1
                hi_b = hi - 1
                while lo <= hi_b:
                    mid = (lo + hi_b) // 2
                    mid_bytes = _serialize_pages(reader, start, mid)
                    if len(mid_bytes) <= max_part_bytes:
                        best_end = mid
                        best_bytes = mid_bytes
                        lo = mid + 1
                    else:
                        hi_b = mid - 1

            # Handle single page exceeding max_part_bytes (allow up to single_page_limit_bytes, else fail).
            if best_bytes is None:
                single_bytes = _serialize_pages(reader, start, start + 1)
                if len(single_bytes) > effective_page_limit:
                    single_mb = len(single_bytes) / (1024 * 1024)
                    lim_mb = effective_page_limit / (1024 * 1024)
                    raise UnsplittablePdfError(
                        f"Page {start + 1} alone is {single_mb:.1f} MB, above the {lim_mb:.1f} MB per-part cloud limit."
                    )
                best_end = start + 1
                best_bytes = single_bytes

            part_path = out_dir / f"{document_id}_p{part_num}.pdf"
            part_path.write_bytes(best_bytes)
            created_paths.append(part_path)
            parts.append({
                "part": part_num,
                "path": part_path,
                "page_start": start + 1,
                "page_end": best_end,
                "bytes": len(best_bytes),
            })
            start = best_end
            part_num += 1
        return parts
    except Exception:
        for p in created_paths:
            p.unlink(missing_ok=True)
        raise
