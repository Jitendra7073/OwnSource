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


def _partition_file(source: Path, *, process_images: bool = False):
    """Partition a local file into typed Unstructured elements."""
    from unstructured.partition.auto import partition

    strategy = _partition_strategy()
    kwargs: dict = {
        "filename": str(source),
        "strategy": strategy,
        "infer_table_structure": True,
        "include_page_breaks": False,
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
        text = str(getattr(el, "text", "") or "").strip()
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
            meta["unstructured_element"] = el.to_dict()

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
        text = path.read_text(encoding="utf-8-sig").strip()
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


def load_data_folder(folder_path, *, process_images=False):
    """Recursively load supported files; report failures without losing good files."""
    folder = Path(folder_path).resolve(strict=True)
    if not folder.is_dir():
        raise ValueError(f"Expected a data folder: {folder}")

    documents = []
    paths = [
        path for path in sorted(folder.rglob("*"))
        if path.is_file()
        and not any(part.startswith(".") for part in path.relative_to(folder).parts)
    ]

    for file_number, path in enumerate(paths, start=1):
        if path.suffix.lower() not in SUPPORTED_FORMATS:
            warnings.warn(f"Skipping unsupported file: {path.name}", stacklevel=2)
            continue

        print(
            f"[Loading {file_number}/{len(paths)}] {path.name} "
            f"({path.stat().st_size / 1_000_000:.2f} MB)",
            flush=True,
        )
        started = perf_counter()
        try:
            loaded = load_local_file(path, process_images=process_images)
        except Exception as exc:
            warnings.warn(f"Could not load {path.name}: {exc}", stacklevel=2)
            continue

        if not loaded and not (path.suffix.lower() in IMAGE_FORMATS and not process_images):
            warnings.warn(f"No readable content in {path.name}", stacklevel=2)

        documents.extend(loaded)
        print(
            f"  Loaded {len(loaded)} document element(s) in "
            f"{perf_counter() - started:.1f}s.",
            flush=True,
        )

    if not documents:
        raise ValueError(
            f"No readable documents found in {folder}. Check the loading warnings."
        )
    return documents
