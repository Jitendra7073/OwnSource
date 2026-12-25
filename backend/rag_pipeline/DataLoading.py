"""Local document access, OCR, tables, and image descriptions.

Heavy parsers/models are loaded only when needed and reused across files.
"""

from functools import lru_cache
import html
from io import BytesIO
from pathlib import Path
from time import perf_counter
import warnings

from langchain_core.documents import Document

# Supported file types
# Plain text is read directly; structured documents use Docling.

TEXT_FORMATS = {".txt", ".log", ".json", ".jsonl", ".yaml", ".yml", ".xml"}
IMAGE_FORMATS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}
DOCUMENT_FORMATS = {
    ".pdf", ".docx", ".pptx", ".xlsx", ".html", ".htm", ".xhtml",
    ".md", ".markdown", ".csv", ".adoc", ".asciidoc", ".epub",
    ".odt", ".ods", ".odp", ".eml", ".msg", ".vtt",
}
SUPPORTED_FORMATS = TEXT_FORMATS | IMAGE_FORMATS | DOCUMENT_FORMATS


@lru_cache(maxsize=2)
def create_document_converter(process_images=False):
    """Create the local parser once and reuse it for subsequent files."""
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions, RapidOcrOptions
    from docling.document_converter import (
        DocumentConverter,
        ImageFormatOption,
        PdfFormatOption,
    )

    # Enable text recognition, table extraction, and access to embedded images.
    options = PdfPipelineOptions(
        do_ocr=True,
        do_table_structure=True,
        ocr_options=RapidOcrOptions(),
        generate_picture_images=process_images,
        images_scale=2.0,
        enable_remote_services=False,
    )

    return DocumentConverter(
        format_options={
            InputFormat.PDF: PdfFormatOption(pipeline_options=options),
            InputFormat.IMAGE: ImageFormatOption(pipeline_options=options),
        }
    )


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
    # Pair the image with instructions for its searchable description.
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


def _converted_document(source, *, process_images=False):
    """Convert a file or image stream, rejecting incomplete conversions."""
    from docling.datamodel.base_models import ConversionStatus

    result = create_document_converter(process_images=process_images).convert(source)

    if result.status != ConversionStatus.SUCCESS:
        raise ValueError(f"Document conversion was incomplete: {result.status}")

    return result.document


def _image_documents(image, metadata, *, include_ocr):
    """Extract embedded-image text as well as a searchable visual description."""
    documents = []

    # OCR extracts words from an image separately from its visual description.
    if include_ocr:
        from docling.datamodel.base_models import DocumentStream

        # Keep the temporary PNG in memory instead of writing it to disk.
        buffer = BytesIO()
        image.convert("RGB").save(buffer, format="PNG")
        buffer.seek(0)

        parsed = _converted_document(DocumentStream(name="figure.png", stream=buffer))
        text = parsed.export_to_markdown().strip()

        if text:
            documents.append(
                Document(
                    page_content=text,
                    metadata={**metadata, "content_type": "image_ocr"},
                )
            )

    # Label model-generated descriptions so they are distinct from extracted text.
    description = describe_image(image)

    if description:
        documents.append(
            Document(
                page_content=(
                    "[AI-generated image description; may contain errors]\n"
                    + description
                ),
                metadata={**metadata, "content_type": "image_description"},
            )
        )

    return documents


def load_local_file(file_path, *, process_images=False):
    """Return LangChain documents with source metadata from one local file."""
    # Validate the path and select the reader using the file extension.
    path = Path(file_path).resolve(strict=True)

    if not path.is_file():
        raise ValueError(f"Expected a file: {path}")

    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_FORMATS:
        raise ValueError(f"Unsupported document format: {suffix}")

    # Retain the original file information in every extracted document.
    metadata = {
        "source": str(path),
        "filename": path.name,
        "format": suffix,
    }

    # Plain-text files do not need layout analysis or OCR.
    if suffix in TEXT_FORMATS:
        text = path.read_text(encoding="utf-8-sig").strip()
        return [Document(page_content=text, metadata=metadata)] if text else []

    # Skip standalone images entirely unless image processing is enabled.
    if suffix in IMAGE_FORMATS and not process_images:
        print(f"  Skipping image (image processing disabled): {path.name}", flush=True)
        return []

    # Process every frame in multi-page TIFFs, not just the first image.
    if suffix in IMAGE_FORMATS:
        from PIL import Image, ImageSequence

        documents = []

        with Image.open(path) as image:
            for page, frame in enumerate(ImageSequence.Iterator(image), start=1):
                documents.extend(
                    _image_documents(
                        frame.copy(),
                        {**metadata, "page": page},
                        include_ocr=True,
                    )
                )

        return documents

    # Markdown carries extracted headings, lists, and table structure.
    print(f"  Parsing text, tables and OCR: {path.name}", flush=True)
    started = perf_counter()
    parsed = _converted_document(path, process_images=process_images)
    print(
        f"  Parsing finished in {perf_counter() - started:.1f}s; "
        + (f"{len(parsed.pictures)} figures to process." if process_images
         else "Image processing disabled; skipping figures."),
        flush=True,
    )
    text = html.unescape(parsed.export_to_markdown()).strip()
    documents = [Document(page_content=text, metadata=metadata)] if text else []

    if not process_images:
        return documents

    # Handle each figure independently so failures do not discard document text.
    for number, picture in enumerate(parsed.pictures, start=1):
        print(
            f"  Figure {number}/{len(parsed.pictures)}: {path.name}",
            flush=True,
        )
        try:
            image = picture.get_image(parsed)
        except Exception as exc:
            warnings.warn(
                f"Could not read figure {number} in {path.name}: {exc}",
                stacklevel=2,
            )
            continue

        if image is None:
            warnings.warn(f"Could not read figure {number} in {path.name}", stacklevel=2)
            continue

        picture_metadata = {**metadata, "figure": number}
        if picture.prov:
            picture_metadata["page"] = picture.prov[0].page_no

        try:
            documents.extend(
                _image_documents(image, picture_metadata, include_ocr=True)
            )
        except Exception as exc:
            warnings.warn(
                f"Could not process figure {number} in {path.name}: {exc}",
                stacklevel=2,
            )

    return documents


def load_data_folder(folder_path, *, process_images=False):
    """Recursively load supported files; report failures without losing good files."""
    folder = Path(folder_path).resolve(strict=True)

    if not folder.is_dir():
        raise ValueError(f"Expected a data folder: {folder}")

    documents = []

    # Traverse subfolders in a predictable order, ignoring hidden files/folders.
    paths = [
        path for path in sorted(folder.rglob("*"))
        if path.is_file()
        and not any(part.startswith(".") for part in path.relative_to(folder).parts)
    ]

    for file_number, path in enumerate(paths, start=1):
        if not path.is_file() or any(
            part.startswith(".") for part in path.relative_to(folder).parts
        ):
            continue

        if path.suffix.lower() not in SUPPORTED_FORMATS:
            warnings.warn(f"Skipping unsupported file: {path.name}", stacklevel=2)
            continue

        # Report individual failures while continuing with the remaining files.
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
            f"  Loaded {len(loaded)} document sections in "
            f"{perf_counter() - started:.1f}s.",
            flush=True,
        )

    # Stop before indexing if no usable content was found.
    if not documents:
        raise ValueError(
            f"No readable documents found in {folder}. Check the loading warnings."
        )

    return documents
