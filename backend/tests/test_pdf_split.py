"""Unit tests for Hybrid oversized-file PDF splitting and multi-part Cloudinary cleanup."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from core.config import clear_settings_cache
from services.pdf_split import UnsplittablePdfError, split_pdf_by_size
from services.storage import delete_original

try:
    import pypdf  # noqa: F401
    _HAS_PYPDF = True
except ModuleNotFoundError:
    _HAS_PYPDF = False


def _make_pdf_bytes(num_pages: int, *, payload_per_page: int = 8000, add_link: bool = False) -> bytes:
    from pypdf import PdfWriter
    from pypdf.generic import (
        ArrayObject,
        DecodedStreamObject,
        DictionaryObject,
        FloatObject,
        NameObject,
        TextStringObject,
    )

    writer = PdfWriter()
    for i in range(num_pages):
        page = writer.add_blank_page(width=612, height=792)
        # Embed incompressible-ish deterministic text so each page has real size.
        text = f"Page {i + 1} " + "".join(chr(65 + ((i * 31 + j * 17) % 26)) for j in range(payload_per_page))
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 8 Tf 20 750 Td ({text[:200]}) Tj ET\n% {text}".encode("latin-1"))
        page[NameObject("/Contents")] = writer._add_object(stream)
        if add_link and i == 0:
            annot = DictionaryObject({
                NameObject("/Type"): NameObject("/Annot"),
                NameObject("/Subtype"): NameObject("/Link"),
                NameObject("/Rect"): ArrayObject([FloatObject(10), FloatObject(10), FloatObject(200), FloatObject(40)]),
                NameObject("/Border"): ArrayObject([FloatObject(0), FloatObject(0), FloatObject(0)]),
                NameObject("/A"): DictionaryObject({
                    NameObject("/S"): NameObject("/URI"),
                    NameObject("/URI"): TextStringObject("https://dealvanta-mu.vercel.app/"),
                }),
            })
            page[NameObject("/Annots")] = ArrayObject([writer._add_object(annot)])
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


class PdfSplitAndPurgeTests(unittest.TestCase):
    def tearDown(self) -> None:
        clear_settings_cache()

    @unittest.skipUnless(_HAS_PYPDF, "pypdf not installed in this Python environment")
    def test_split_pdf_preserves_all_pages_links_and_bounds(self) -> None:
        from pypdf import PdfReader

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "big.pdf"
            out_dir = Path(tmp) / "parts"
            src.write_bytes(_make_pdf_bytes(6, payload_per_page=10000, add_link=True))
            src_size = src.stat().st_size
            target = max(12000, src_size // 3)

            parts = split_pdf_by_size(
                src,
                out_dir,
                "doc123",
                max_part_bytes=target,
                single_page_limit_bytes=target * 2,
            )
            self.assertGreaterEqual(len(parts), 2)

            seen_pages = 0
            expected_start = 1
            for p in parts:
                self.assertEqual(p["page_start"], expected_start)
                self.assertGreaterEqual(p["page_end"], p["page_start"])
                self.assertTrue(p["path"].is_file())
                self.assertLessEqual(p["bytes"], target)
                reader = PdfReader(str(p["path"]))
                page_count = len(reader.pages)
                self.assertEqual(page_count, p["page_end"] - p["page_start"] + 1)
                seen_pages += page_count
                expected_start = p["page_end"] + 1

            self.assertEqual(seen_pages, 6)
            # Confirm hyperlink annotation survived on page 1 of part 1!
            first_reader = PdfReader(str(parts[0]["path"]))
            annots = first_reader.pages[0].get("/Annots") or []
            uris = [str(a.get_object().get("/A", {}).get("/URI", "")) for a in annots]
            self.assertIn("https://dealvanta-mu.vercel.app/", uris)

    @unittest.skipUnless(_HAS_PYPDF, "pypdf not installed in this Python environment")
    def test_split_pdf_rejects_huge_single_page_and_cleans_up(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "huge_page.pdf"
            out_dir = Path(tmp) / "parts"
            src.write_bytes(_make_pdf_bytes(2, payload_per_page=15000))
            with self.assertRaises(UnsplittablePdfError):
                split_pdf_by_size(
                    src,
                    out_dir,
                    "doc999",
                    max_part_bytes=1000,
                    single_page_limit_bytes=2000,
                )
            remaining = list(out_dir.glob("doc999_p*.pdf")) if out_dir.exists() else []
            self.assertEqual(remaining, [])

    @unittest.skipUnless(_HAS_PYPDF, "pypdf not installed in this Python environment")
    def test_split_pdf_rejects_encrypted_pdf(self) -> None:
        from pypdf import PdfWriter

        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "locked.pdf"
            writer = PdfWriter()
            writer.add_blank_page(width=200, height=200)
            writer.encrypt("secret")
            with src.open("wb") as fh:
                writer.write(fh)
            with self.assertRaises(UnsplittablePdfError):
                split_pdf_by_size(src, Path(tmp) / "parts", "docenc")

    def test_delete_original_destroys_every_split_part(self) -> None:
        import sys
        from types import ModuleType

        destroyed: list[str] = []

        def fake_destroy(public_id, **_kwargs):
            destroyed.append(public_id)
            return {"result": "ok"}

        fake_uploader = ModuleType("cloudinary.uploader")
        fake_uploader.destroy = fake_destroy
        fake_cloudinary = ModuleType("cloudinary")
        fake_cloudinary.uploader = fake_uploader

        with patch.dict("os.environ", {"STORAGE_BACKEND": "cloudinary"}, clear=False), patch.dict(
            sys.modules, {"cloudinary": fake_cloudinary, "cloudinary.uploader": fake_uploader}
        ):
            clear_settings_cache()
            res = delete_original(
                "rag/u/doc_p1.pdf",
                None,
                storage_parts=[
                    {"part": 1, "cloud_public_id": "rag/u/doc_p1.pdf"},
                    {"part": 2, "cloud_public_id": "rag/u/doc_p2.pdf"},
                    {"part": 3, "cloud_public_id": "rag/u/doc_p3.pdf"},
                ],
            )
        self.assertTrue(res["cloud_deleted"])
        self.assertEqual(res["cloud_deleted_count"], 3)
        self.assertEqual(res["cloud_total_count"], 3)
        self.assertEqual(destroyed, ["rag/u/doc_p1.pdf", "rag/u/doc_p2.pdf", "rag/u/doc_p3.pdf"])

    def test_delete_original_logs_failure_and_reports_false(self) -> None:
        import sys
        from types import ModuleType

        def failing_destroy(*_args, **_kwargs):
            raise RuntimeError("network down")

        fake_uploader = ModuleType("cloudinary.uploader")
        fake_uploader.destroy = failing_destroy
        fake_cloudinary = ModuleType("cloudinary")
        fake_cloudinary.uploader = fake_uploader

        with patch.dict("os.environ", {"STORAGE_BACKEND": "cloudinary"}, clear=False), patch.dict(
            sys.modules, {"cloudinary": fake_cloudinary, "cloudinary.uploader": fake_uploader}
        ), self.assertLogs("services.storage", level="ERROR"):
            clear_settings_cache()
            res = delete_original(
                None,
                None,
                storage_parts=[{"part": 1, "cloud_public_id": "rag/u/doc_p1.pdf"}],
            )
        self.assertFalse(res["cloud_deleted"])
        self.assertEqual(res["cloud_deleted_count"], 0)
        self.assertEqual(res["cloud_total_count"], 1)


if __name__ == "__main__":
    unittest.main()
