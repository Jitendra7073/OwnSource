"""Document parsing via Unstructured.io (element-typed extraction, OCR, tables) + optional vision descriptions.

Heavy models are loaded lazily only when needed and reused across files.
"""

from functools import lru_cache
from io import BytesIO
import os
from pathlib import Path
import re
from time import perf_counter
import warnings

from langchain_core.documents import Document

# Supported file types
# Plain text is read directly; structured documents/PDFs/images use Unstructured.

TEXT_FORMATS = {".txt", ".log", ".json", ".jsonl", ".yaml", ".yml", ".xml"}
IMAGE_FORMATS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}
DOCUMENT_FORMATS = {
    ".pdf", ".docx", ".pptx", ".xlsx", ".html", ".htm", ".xhtml",
    ".md", ".markdown", ".csv", ".adoc", ".asciidoc", ".epub",
    ".odt", ".ods", ".odp", ".eml", ".msg", ".vtt",
}
SUPPORTED_FORMATS = TEXT_FORMATS | IMAGE_FORMATS | DOCUMENT_FORMATS

_VALID_STRATEGIES = {"auto", "fast", "hi_res", "ocr_only"}
_WS_RE = re.compile(r"\s+")
_PAGE_NUMBER_LINE_RE = re.compile(r"^(?:page\s+)?\d+(?:\s*(?:of|/)\s*\d+)?$", re.IGNORECASE)
_FURNITURE_CATEGORIES = {"Header", "Footer", "PageBreak"}
_LINEBREAK_HYPHEN_RE = re.compile(r"\b([A-Za-z]{2,})-[ \t\r\n]+([a-z]{2,})\b")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
# Keep hyphens (remove only the stray wrap space) for unambiguous compound modifiers.
_COMPOUND_PREFIXES = frozenset({
    "all", "cross", "domain", "end", "few", "fine", "full", "half", "knowledge",
    "long", "multi", "non", "open", "post", "pre", "question", "real", "self",
    "semi", "task", "well", "zero",
})


def _fix_hyphen_break(match: re.Match[str]) -> str:
    left, right = match.group(1), match.group(2)
    if left.lower() in _COMPOUND_PREFIXES:
        return f"{left}-{right}"
    return f"{left}{right}"


def clean_extracted_text(text: str, *, dehyphenate: bool = True) -> str:
    """Normalize control/soft-hyphen artifacts, fix PDF line-break hyphens, and drop adjacent duplicate sentences."""
    if not text:
        return ""
    cleaned = text.replace("\x00", "").replace("\ufeff", "").replace("\u00ad", "")
    if dehyphenate:
        cleaned = _LINEBREAK_HYPHEN_RE.sub(_fix_hyphen_break, cleaned)
    # Deduplicate consecutive identical sentences produced by some two-column PDF extractors.
    parts = _SENTENCE_SPLIT_RE.split(cleaned)
    if len(parts) > 1:
        deduped: list[str] = []
        prev_norm = ""
        for part in parts:
            norm = _WS_RE.sub(" ", part).strip().casefold()
            if len(norm) >= 20 and norm == prev_norm:
                continue
            deduped.append(part)
            prev_norm = norm
        cleaned = " ".join(deduped)
    return cleaned.strip()


def _partition_strategy() -> str:
    raw = os.getenv("UNSTRUCTURED_STRATEGY", "auto").strip().lower()
    return raw if raw in _VALID_STRATEGIES else "auto"


@lru_cache(maxsize=1)
def create_image_describer():
    """Load and cache the vision model only when an image needs describing."""
    from transformers import pipeline

    return pipeline(
        "image-text-to-text",
        model="HuggingFaceTB/SmolVLM-256M-Instruct",
        device="cpu",
    )


def describe_image(image):
    """Return a model-generated interpretation, not verified extracted facts."""
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "image", "image": image.convert("RGB")},
                {
                    "type": "text",
                    "text": (
                        "Describe this image for document search. For charts, describe visible "
                        "axes, labels and trends; for diagrams, describe objects and connections. "
                        "Only describe what is visible. Do not invent unreadable values."
                    ),
                },
            ],
        }
    ]

    result = create_image_describer()(
        text=messages,
        max_new_tokens=200,
        generate_kwargs={"do_sample": False},
        return_full_text=False,
    )

    return result[0]["generated_text"].strip()


def _ocr_languages() -> list[str]:
    raw = os.getenv("OCR_LANGUAGES", "eng")
    langs = [item.strip() for item in raw.split(",") if item.strip()]
    return langs or ["eng"]


def _partition_file(source: Path, *, process_images: bool = False):
    """Partition a local file into typed Unstructured elements."""
    from unstructured.partition.auto import partition

    strategy = _partition_strategy()
    kwargs: dict = {
        "filename": str(source),
        "strategy": strategy,
        "infer_table_structure": True,
        "include_page_breaks": False,
        "languages": _ocr_languages(),
    }
    if process_images and source.suffix.lower() == ".pdf":
        kwargs["extract_images_in_pdf"] = True
        kwargs["extract_image_block_types"] = ["Image"]
        kwargs["extract_image_block_to_payload"] = True
    return partition(**kwargs)


def _elements_to_documents(elements, base_metadata: dict) -> list[Document]:
    """Convert typed Unstructured elements into LangChain Documents.

    Deduplicates repeated running Headers/Footers across pages and drops bare
    page numbers while preserving unique footer blocks (e.g., contact/legal info).
    Attaches `unstructured_element` transiently so `Indexing.chunk_documents()`
    can run `unstructured.chunking.title.chunk_by_title()` natively.
    """
    documents: list[Document] = []
    seen_furniture: set[str] = set()
    body_norms: set[str] = set()

    # Collect normalized body text first so footers duplicating body lines aren't repeated.
    for el in elements:
        category = str(getattr(el, "category", "") or "")
        text = str(getattr(el, "text", "") or "").strip()
        if text and category not in _FURNITURE_CATEGORIES:
            body_norms.add(_WS_RE.sub(" ", text).casefold())

    for el in elements:
        category = str(getattr(el, "category", "") or "")
        if category == "PageBreak":
            continue
        raw_text = str(getattr(el, "text", "") or "").strip()
        if not raw_text:
            continue
        text = clean_extracted_text(raw_text, dehyphenate=(category not in {"Table", "Formula"}))
        if not text:
            continue
        norm = _WS_RE.sub(" ", text).casefold()
        if category in {"Header", "Footer"}:
            if _PAGE_NUMBER_LINE_RE.match(norm) or norm in body_norms or norm in seen_furniture:
                continue
            seen_furniture.add(norm)

        el_meta = getattr(el, "metadata", None)
        meta = {**base_metadata, "category": category or "NarrativeText"}
        page_no = getattr(el_meta, "page_number", None) if el_meta is not None else None
        if page_no is not None:
            meta["page"] = page_no
        element_id = getattr(el, "id", None)
        if element_id:
            meta["element_id"] = str(element_id)
        parent_id = getattr(el_meta, "parent_id", None) if el_meta is not None else None
        if parent_id:
            meta["parent_id"] = str(parent_id)
        text_as_html = getattr(el_meta, "text_as_html", None) if el_meta is not None else None
        if text_as_html:
            meta["text_as_html"] = str(text_as_html)
        if hasattr(el, "to_dict"):
            el_dict = el.to_dict()
            if isinstance(el_dict, dict):
                el_dict["text"] = text
            meta["unstructured_element"] = el_dict

        documents.append(Document(page_content=text, metadata=meta))
    return documents


def _extract_image_descriptions(elements, base_metadata: dict) -> list[Document]:
    """Generate optional VLM descriptions for embedded images extracted by Unstructured."""
    import base64
    from PIL import Image

    extra: list[Document] = []
    fig_no = 0
    for el in elements:
        el_meta = getattr(el, "metadata", None)
        b64 = getattr(el_meta, "image_base64", None) if el_meta is not None else None
        if not b64:
            continue
        fig_no += 1
        try:
            raw = base64.b64decode(b64)
            with Image.open(BytesIO(raw)) as img:
                description = describe_image(img)
        except Exception as exc:
            warnings.warn(f"Could not describe figure {fig_no}: {exc}", stacklevel=2)
            continue
        if description:
            meta = {**base_metadata, "figure": fig_no, "content_type": "image_description"}
            page_no = getattr(el_meta, "page_number", None)
            if page_no is not None:
                meta["page"] = page_no
            extra.append(
                Document(
                    page_content="[AI-generated image description; may contain errors]\n" + description,
                    metadata=meta,
                )
            )
    return extra


def _image_documents(image, metadata, *, include_ocr):
    """Extract embedded-image text via Unstructured OCR plus a visual description."""
    documents = []
    if include_ocr:
        from unstructured.partition.image import partition_image

        buffer = BytesIO()
        image.convert("RGB").save(buffer, format="PNG")
        buffer.seek(0)
        parsed_elements = partition_image(file=buffer, strategy="ocr_only")
        documents.extend(_elements_to_documents(parsed_elements, {**metadata, "content_type": "image_ocr"}))

    description = describe_image(image)
    if description:
        documents.append(
            Document(
                page_content="[AI-generated image description; may contain errors]\n" + description,
                metadata={**metadata, "content_type": "image_description"},
            )
        )
    return documents


def _pdf_has_scanned_pages(path: Path) -> bool:
    """Fast PyMuPDF check: enable OCR in Docling only if at least one page lacks a real text layer."""
    try:
        import fitz

        with fitz.open(str(path)) as pdf:
            for page in pdf:
                if len((page.get_text("text") or "").strip()) < 40:
                    return True
        return False
    except Exception:
        return True


def _repair_pdf_with_pymupdf(path: Path) -> Path | None:
    """Re-serialize a malformed PDF stream into a temp file before retrying fallback parsing."""
    import tempfile

    try:
        import fitz

        fd, tmp_name = tempfile.mkstemp(suffix=".pdf")
        os.close(fd)
        repaired = Path(tmp_name)
        with fitz.open(str(path)) as pdf:
            pdf.save(str(repaired), garbage=4, deflate=True)
        return repaired
    except Exception:
        return None


def _parse_pdf_with_docling_single_pass(
    path: Path,
    base_metadata: dict,
    *,
    extract_assets: bool,
    min_dimension_px: int,
    max_assets: int,
    max_asset_bytes: int,
    page_offset: int = 0,
):
    """Single-pass Docling parse returning reading-order text/table Documents AND extracted visuals."""
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption
    from docling_core.types.doc import PictureItem, SectionHeaderItem, TableItem, TitleItem

    needs_ocr = _pdf_has_scanned_pages(path)
    pipeline_opts = PdfPipelineOptions()
    pipeline_opts.do_table_structure = True
    pipeline_opts.do_ocr = needs_ocr
    pipeline_opts.generate_picture_images = bool(extract_assets)
    pipeline_opts.images_scale = 2.0

    converter = DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_opts)}
    )
    result = converter.convert(str(path))
    doc = result.document

    documents: list[Document] = []
    extracted_assets = []
    add_asset = None
    if extract_assets:
        from services.asset_extractor import _make_asset_collector

        extracted_assets, add_asset = _make_asset_collector(
            is_standalone=False,
            min_dimension_px=min_dimension_px,
            max_assets=max_assets,
            max_asset_bytes=max_asset_bytes,
            page_offset=page_offset,
        )

    for item, _level in doc.iterate_items():
        page_no = None
        bbox = None
        prov_list = getattr(item, "prov", None) or []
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

        if isinstance(item, PictureItem):
            if add_asset is not None:
                try:
                    pil_img = item.get_image(doc)
                except Exception:
                    pil_img = None
                if pil_img is not None:
                    cap_hint = ""
                    try:
                        cap_text = item.caption_text(doc)
                        if cap_text:
                            cap_hint = str(cap_text).strip()
                    except Exception:
                        pass
                    add_asset(
                        pil_image=pil_img,
                        page=page_no,
                        bbox=bbox,
                        source_extractor="docling",
                        caption_hint=cap_hint,
                    )
            continue

        if isinstance(item, TableItem):
            table_md = ""
            table_html = ""
            try:
                table_md = str(item.export_to_markdown(doc=doc) or "").strip()
            except Exception:
                pass
            try:
                table_html = str(item.export_to_html(doc=doc) or "").strip()
            except Exception:
                pass
            content = table_md or table_html
            if not content:
                continue
            meta = {**base_metadata, "category": "Table"}
            if page_no is not None:
                meta["page"] = page_no
            if table_html:
                meta["text_as_html"] = table_html
            documents.append(Document(page_content=content, metadata=meta))
            continue

        raw_text = str(getattr(item, "text", "") or "").strip()
        if not raw_text:
            continue
        cleaned = clean_extracted_text(raw_text, dehyphenate=True)
        if not cleaned:
            continue
        category = "Title" if isinstance(item, (SectionHeaderItem, TitleItem)) else "NarrativeText"
        meta = {**base_metadata, "category": category}
        if page_no is not None:
            meta["page"] = page_no
        documents.append(Document(page_content=cleaned, metadata=meta))

    return documents, extracted_assets


def load_pdf_single_pass(
    file_path,
    *,
    extract_assets: bool = False,
    min_dimension_px: int = 48,
    max_assets: int = 50,
    max_asset_bytes: int = 5 * 1024 * 1024,
    page_offset: int = 0,
    on_progress=None,
):
    """Parse a PDF ONCE with Docling (text + tables + headings + picture crops); Unstructured fallback."""
    path = Path(file_path).resolve(strict=True)

    def notify(message, fraction=0, **counts):
        if on_progress is not None:
            on_progress(message, fraction, **counts)

    metadata = {
        "source": str(path),
        "filename": path.name,
        "format": ".pdf",
    }

    notify("Analyzing PDF layout, tables, and visuals in a single pass.", 0.05)
    started = perf_counter()
    try:
        docs, assets = _parse_pdf_with_docling_single_pass(
            path,
            metadata,
            extract_assets=extract_assets,
            min_dimension_px=min_dimension_px,
            max_assets=max_assets,
            max_asset_bytes=max_asset_bytes,
            page_offset=page_offset,
        )
        if docs or assets:
            print(
                f"  Docling single-pass extracted {len(docs)} text/table block(s) and "
                f"{len(assets)} visual(s) in {perf_counter() - started:.1f}s.",
                flush=True,
            )
            notify("Document elements and visuals extracted", 1)
            return docs, assets
    except Exception as exc:
        print(f"  Docling single-pass failed ({type(exc).__name__}: {exc}); falling back to Unstructured.", flush=True)

    # Fallback: repair PDF stream via PyMuPDF if possible, then run Unstructured (+ asset fallback).
    repaired_path = _repair_pdf_with_pymupdf(path)
    target_path = repaired_path or path
    try:
        docs = load_local_file(target_path, process_images=False, on_progress=on_progress)
        assets = []
        if extract_assets:
            from services.asset_extractor import extract_document_assets

            assets = extract_document_assets(
                target_path,
                min_dimension_px=min_dimension_px,
                max_assets=max_assets,
                max_asset_bytes=max_asset_bytes,
                page_offset=page_offset,
            )
        return docs, assets
    finally:
        if repaired_path is not None:
            try:
                repaired_path.unlink(missing_ok=True)
            except OSError:
                pass


def load_local_file(file_path, *, process_images=False, on_progress=None):
    """Return LangChain Documents with typed Unstructured element metadata for one local file."""
    path = Path(file_path).resolve(strict=True)

    def notify(message, fraction=0, **counts):
        if on_progress is not None:
            on_progress(message, fraction, **counts)

    if not path.is_file():
        raise ValueError(f"Expected a file: {path}")

    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_FORMATS:
        raise ValueError(f"Unsupported document format: {suffix}")

    metadata = {
        "source": str(path),
        "filename": path.name,
        "format": suffix,
    }

    if suffix in TEXT_FORMATS:
        notify("Reading document text")
        raw_text = path.read_text(encoding="utf-8-sig").strip()
        is_prose = suffix in {".txt", ".log"}
        text = clean_extracted_text(raw_text, dehyphenate=is_prose)
        notify("Document text extracted", 1)
        return [Document(page_content=text, metadata=metadata)] if text else []

    if suffix in IMAGE_FORMATS and not process_images:
        print(f"  Skipping image (image processing disabled): {path.name}", flush=True)
        return []

    if suffix in IMAGE_FORMATS:
        from PIL import Image, ImageSequence

        documents = []
        with Image.open(path) as image:
            total_frames = max(1, int(getattr(image, "n_frames", 1)))
            for page, frame in enumerate(ImageSequence.Iterator(image), start=1):
                notify(
                    "Recognizing text and describing image pages",
                    (page - 1) / total_frames,
                    completed=page - 1,
                    total=total_frames,
                    unit="pages",
                )
                documents.extend(
                    _image_documents(frame.copy(), {**metadata, "page": page}, include_ocr=True)
                )
        notify("Image pages processed", 1)
        return documents

    print(f"  Partitioning elements with Unstructured ({_partition_strategy()}): {path.name}", flush=True)
    notify("Partitioning document into titled sections, paragraphs, lists, and tables.")
    started = perf_counter()
    elements = _partition_file(path, process_images=process_images)
    print(f"  Partitioned {len(elements)} element(s) in {perf_counter() - started:.1f}s.", flush=True)

    documents = _elements_to_documents(elements, metadata)
    if process_images:
        notify("Describing extracted figures", 0.8)
        documents.extend(_extract_image_descriptions(elements, metadata))

    notify("Document elements extracted", 1)
    return documents
