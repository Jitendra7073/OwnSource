"""Verify a built control/runtime image without credentials or external services."""

import argparse
from importlib import import_module, metadata
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from unittest.mock import patch


MARKER = "Container smoke marker 7319"
PARTITIONS = "auto csv docx email epub html image md msg odt pdf pptx text xlsx".split()
SUPPORTED_FORMATS = set(
    ".txt .log .json .jsonl .yaml .yml .xml .png .jpg .jpeg .tif .tiff .bmp .webp "
    ".pdf .docx .pptx .xlsx .html .htm .xhtml .md .markdown .csv .adoc .asciidoc "
    ".epub .odt .ods .odp .eml .msg .vtt".split()
)


def check_inventory(role, names=None):
    if names is None:
        names = (dist.metadata["Name"] for dist in metadata.distributions())
    forbidden = []
    for name in names:
        normalized = name.lower().replace("_", "-").replace(".", "-")
        if (
            normalized in {"openai-whisper", "triton", "onnxruntime-gpu"}
            or normalized.startswith("nvidia-")
            or role == "control" and normalized.startswith(
                ("torch", "docling", "unstructured", "transformers", "onnx", "sentence-transformers")
            )
        ):
            forbidden.append(name)
    if forbidden:
        raise RuntimeError(f"Unexpected {role} image packages: {', '.join(sorted(forbidden))}")


def check_control():
    for name in (
        "db.migrate", "workers.dispatcher", "workers.bulk_deletion_worker", "workers.deletion_worker",
    ):
        import_module(name)
    app = import_module("workers.celery_app").celery_app
    app.loader.import_default_modules()
    missing = {"rag.ingest", "rag.enrich_assets"} - set(app.tasks)
    if missing:
        raise RuntimeError(f"Missing Celery tasks: {sorted(missing)}")


def require_marker(label, text):
    if "7319" not in text:
        raise RuntimeError(f"{label} did not extract the fixture marker")


def check_documents():
    from docx import Document
    import fitz
    from openpyxl import Workbook
    from PIL import Image, ImageDraw, ImageFont
    from pptx import Presentation
    from rag_pipeline.DataLoading import load_local_file
    from services.asset_describer import _describe_with_local_fallback
    from services.asset_extractor import extract_document_assets
    from unstructured.partition.pdf import partition_pdf

    for executable in ("tesseract", "pdftoppm"):
        if shutil.which(executable) is None:
            raise RuntimeError(f"Missing OCR/PDF executable: {executable}")
    with tempfile.TemporaryDirectory(prefix="rag-image-check-") as directory:
        root = Path(directory)
        fixtures = {
            "sample.txt": MARKER,
            "sample.csv": "name,value\ncontainer,7319\n",
            "sample.md": f"# Smoke report\n\n{MARKER}\n",
            "sample.html": f"<html><body><h1>Smoke report</h1><p>{MARKER}</p></body></html>",
            "sample.eml": (
                "From: smoke@example.invalid\nTo: check@example.invalid\nSubject: Smoke report\n"
                f"MIME-Version: 1.0\nContent-Type: text/plain; charset=utf-8\n\n{MARKER}\n"
            ),
        }
        for filename, content in fixtures.items():
            (root / filename).write_text(content, encoding="utf-8")
        document = Document()
        document.add_paragraph(MARKER)
        document.save(root / "sample.docx")
        presentation = Presentation()
        slide = presentation.slides.add_slide(presentation.slide_layouts[1])
        slide.shapes.title.text = "Smoke report"
        slide.placeholders[1].text = MARKER
        presentation.save(root / "sample.pptx")
        workbook = Workbook()
        workbook.active.append(["name", "value"])
        workbook.active.append(["container", 7319])
        workbook.save(root / "sample.xlsx")
        workbook.close()
        for path in sorted(root.iterdir()):
            documents = load_local_file(path)
            require_marker(path.suffix, " ".join(doc.page_content for doc in documents))
            print(f"PASS extraction {path.suffix}", flush=True)

        pdf_path = root / "sample.pdf"
        with fitz.open() as pdf:
            pdf.new_page().insert_text((72, 72), MARKER)
            pdf.save(pdf_path)
        # Avoid implicit layout-model downloads in the default image contract.
        elements = partition_pdf(filename=str(pdf_path), strategy="fast")
        require_marker("text PDF", " ".join(str(element) for element in elements))
        image_path = root / "scanned.png"
        image = Image.new("RGB", (1000, 180), "white")
        ImageDraw.Draw(image).text((40, 50), MARKER, font=ImageFont.load_default(size=40), fill="black")
        image.save(image_path)
        result = subprocess.run(
            ["tesseract", str(image_path), "stdout", "--psm", "6"],
            check=True, capture_output=True, text=True,
        )
        require_marker("scanned image OCR", result.stdout)
        assets = extract_document_assets(image_path)
        if not assets:
            raise RuntimeError("Application did not extract the scanned image asset")
        description = _describe_with_local_fallback(assets[0], enable_local_vlm=False)
        require_marker("application image OCR", description.visible_text if description else "")
        print("PASS text PDF and scanned image OCR", flush=True)


def check_runtime():
    torch = import_module("torch")
    if torch.version.cuda is not None:
        raise RuntimeError("Runtime must use CPU-only Torch")
    for partition in PARTITIONS:
        import_module(f"unstructured.partition.{partition}")
    for name in (
        "unstructured.chunking.title", "unstructured_inference", "docling.document_converter",
        "docling.datamodel.pipeline_options", "rapidocr", "onnxruntime",
        "services.asset_extractor", "services.asset_describer",
    ):
        import_module(name)
    if import_module("rag_pipeline.DataLoading").SUPPORTED_FORMATS != SUPPORTED_FORMATS:
        raise RuntimeError("Advertised document formats changed")
    check_documents()


def check_models():
    from core.config import get_settings
    from services.models import embeddings
    from services.reranker import _load_cross_encoder

    vector = embeddings().embed_query(MARKER)
    if len(vector) != 384 or not all(math.isfinite(value) for value in vector):
        raise RuntimeError("Embedding must contain 384 finite values")
    if not math.isclose(sum(value * value for value in vector), 1.0, abs_tol=1e-4):
        raise RuntimeError("Embedding must remain normalized")
    reranker = _load_cross_encoder(get_settings().reranker_model)
    if reranker is None:
        raise RuntimeError("Reranker unavailable; graceful fallback is not a passing model check")
    scores = reranker.predict(
        [(MARKER, MARKER), (MARKER, "An unrelated ocean topic")],
        batch_size=2, show_progress_bar=False,
    )
    if len(scores) != 2 or not all(math.isfinite(float(score)) for score in scores):
        raise RuntimeError("Reranker must produce two finite scores")
    print("PASS offline embeddings and reranker inference", flush=True)


def check_application_pdfs():
    import fitz
    from PIL import Image, ImageDraw, ImageFont
    from rag_pipeline import DataLoading

    with tempfile.TemporaryDirectory(prefix="rag-pdf-check-") as directory:
        root = Path(directory)
        table_path = root / "table.pdf"
        with fitz.open() as pdf:
            page = pdf.new_page()
            page.insert_text((72, 72), MARKER, fontsize=16)
            columns, rows = (72, 250, 375, 525), (130, 180, 230, 280)
            for x in columns:
                page.draw_line((x, rows[0]), (x, rows[-1]))
            for y in rows:
                page.draw_line((columns[0], y), (columns[-1], y))
            for row, values in enumerate((
                ("Item", "Quantity", "Value"), ("Smoke marker", "7319", "42"), ("Example", "12", "84"),
            )):
                for column, value in enumerate(values):
                    page.insert_text((columns[column] + 10, rows[row] + 30), value, fontsize=12)
            pdf.save(table_path)
        image = Image.new("RGB", (1000, 180), "white")
        ImageDraw.Draw(image).text((40, 50), MARKER, font=ImageFont.load_default(size=40), fill="black")
        image_path = root / "scanned.png"
        image.save(image_path)
        scanned_path = root / "scanned.pdf"
        with fitz.open() as pdf:
            page = pdf.new_page(width=720, height=300)
            page.insert_image(fitz.Rect(36, 36, 684, 153), filename=str(image_path))
            pdf.save(scanned_path)

        successful = set()
        primary_parser = DataLoading._parse_pdf_with_docling_single_pass

        def record_primary(path, *args, **kwargs):
            result = primary_parser(path, *args, **kwargs)
            if result[0]:
                successful.add(Path(path).name)
            return result

        with patch.object(DataLoading, "_parse_pdf_with_docling_single_pass", side_effect=record_primary):
            for path in (table_path, scanned_path):
                documents, _ = DataLoading.load_pdf_single_pass(path)
                if path.name not in successful:
                    raise RuntimeError(f"Docling primary pipeline unavailable for {path.name}; fallback is not a passing check")
                require_marker(path.name, " ".join(doc.page_content for doc in documents))
                if path == table_path and not any(doc.metadata.get("category") == "Table" for doc in documents):
                    raise RuntimeError("Application PDF pipeline did not preserve the fixture table")
                print(f"PASS application PDF {path.name}", flush=True)
        with patch.object(
            DataLoading, "_parse_pdf_with_docling_single_pass", side_effect=RuntimeError("forced smoke fallback"),
        ):
            documents, _ = DataLoading.load_pdf_single_pass(table_path)
            require_marker("application PDF repair/fallback", " ".join(doc.page_content for doc in documents))
        print("PASS application PDF repair/fallback", flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=("control", "runtime"))
    parser.add_argument("--models", action="store_true", help="Also require locally cached model inference")
    args = parser.parse_args(argv)
    if args.models and args.role != "runtime":
        parser.error("--models requires the runtime role")
    os.environ["HF_HUB_OFFLINE"] = "1"
    check_inventory(args.role)
    if args.role == "control":
        check_control()
    else:
        check_runtime()
        if args.models:
            check_models()
            check_application_pdfs()
    print(f"PASS {args.role} image contract", flush=True)


if __name__ == "__main__":
    main()
