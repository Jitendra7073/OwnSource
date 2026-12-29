"""Unit tests for universal visual asset extraction, tiered description fallbacks, storage, and signing."""

from __future__ import annotations

import base64
from email.message import EmailMessage
from io import BytesIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType
import unittest
from unittest.mock import patch
from uuid import uuid4
import zipfile

from PIL import Image, ImageDraw

# Provide minimal stubs when running unit tests outside the full DB/cloud runtime environment.
if "psycopg" not in sys.modules:
    _psycopg = ModuleType("psycopg")
    _psycopg.__path__ = []  # type: ignore[attr-defined]
    _psycopg_rows = ModuleType("psycopg.rows")
    _psycopg_rows.dict_row = object  # type: ignore[attr-defined]
    _psycopg_types = ModuleType("psycopg.types")
    _psycopg_types.__path__ = []  # type: ignore[attr-defined]
    _psycopg_json = ModuleType("psycopg.types.json")
    _psycopg_json.Jsonb = lambda val: val  # type: ignore[attr-defined]
    _psycopg_pool = ModuleType("psycopg_pool")
    _psycopg_pool.ConnectionPool = object  # type: ignore[attr-defined]
    sys.modules["psycopg"] = _psycopg
    sys.modules["psycopg.rows"] = _psycopg_rows
    sys.modules["psycopg.types"] = _psycopg_types
    sys.modules["psycopg.types.json"] = _psycopg_json
    sys.modules["psycopg_pool"] = _psycopg_pool

if "cloudinary" not in sys.modules:
    _cld = ModuleType("cloudinary")
    _cld_uploader = ModuleType("cloudinary.uploader")
    _cld_uploader.upload = lambda *a, **kw: {}  # type: ignore[attr-defined]
    _cld_uploader.destroy = lambda *a, **kw: {"result": "ok"}  # type: ignore[attr-defined]
    _cld_utils = ModuleType("cloudinary.utils")
    _cld.uploader = _cld_uploader  # type: ignore[attr-defined]
    _cld.utils = _cld_utils  # type: ignore[attr-defined]
    sys.modules["cloudinary"] = _cld
    sys.modules["cloudinary.uploader"] = _cld_uploader
    sys.modules["cloudinary.utils"] = _cld_utils

from services import asset_describer as describer
from services import asset_extractor as extractor
from services import asset_service
from services import storage


def _make_patterned_png(width: int = 120, height: int = 100, *, color=(20, 90, 200), accent=(250, 140, 20)) -> bytes:
    """Generate a non-uniform PNG that passes the blank/solid-color noise filter."""
    img = Image.new("RGB", (width, height), color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([10, 10, width - 10, height - 10], outline=accent, width=6)
    draw.ellipse([width // 4, height // 4, (width * 3) // 4, (height * 3) // 4], fill=accent)
    draw.line([(0, 0), (width, height)], fill=(255, 255, 255), width=3)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class AssetExtractorTests(unittest.TestCase):
    def test_text_only_format_fast_path(self):
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / "notes.txt"
            p.write_text("hello world", encoding="utf-8")
            self.assertEqual(extractor.extract_document_assets(p), [])

    def test_standalone_png_and_multipage_tiff(self):
        with TemporaryDirectory() as tmp:
            png_path = Path(tmp) / "brand_mark.png"
            png_path.write_bytes(_make_patterned_png(140, 80))
            assets = extractor.extract_document_assets(png_path)
            self.assertEqual(len(assets), 1)
            self.assertEqual(assets[0].page, 1)
            self.assertEqual(assets[0].mime_type, "image/png")
            self.assertEqual((assets[0].width, assets[0].height), (140, 80))

            # Two distinct frames in TIFF
            f1 = Image.open(BytesIO(_make_patterned_png(100, 100, color=(10, 40, 120), accent=(240, 180, 10))))
            f2 = Image.open(BytesIO(_make_patterned_png(100, 100, color=(120, 20, 40), accent=(20, 220, 140))))
            tiff_path = Path(tmp) / "scan.tiff"
            f1.save(tiff_path, format="TIFF", save_all=True, append_images=[f2])
            tiff_assets = extractor.extract_document_assets(tiff_path)
            self.assertEqual(len(tiff_assets), 2)
            self.assertEqual([a.page for a in tiff_assets], [1, 2])

    def test_docx_zip_extraction_filters_junk_dedups_and_blocks_traversal(self):
        good_img = _make_patterned_png(120, 90)
        tiny_img = _make_patterned_png(20, 20)
        blank_img_buf = BytesIO()
        Image.new("RGB", (120, 90), (255, 255, 255)).save(blank_img_buf, format="PNG")
        blank_img = blank_img_buf.getvalue()

        with TemporaryDirectory() as tmp:
            docx_path = Path(tmp) / "proposal.docx"
            with zipfile.ZipFile(docx_path, "w") as zf:
                zf.writestr("[Content_Types].xml", "<Types/>")
                zf.writestr("word/document.xml", "<w:document/>")
                zf.writestr("word/media/image1.png", good_img)
                zf.writestr("word/media/image2.png", good_img)  # duplicate!
                zf.writestr("word/media/icon_tiny.png", tiny_img)  # too small!
                zf.writestr("word/media/spacer.png", blank_img)  # solid uniform!
                zf.writestr("word/media/logo.svg", "<svg><script>alert(1)</script></svg>")  # XSS blocked!
            assets = extractor.extract_document_assets(docx_path)
            self.assertEqual(len(assets), 1)
            self.assertEqual(len(assets[0].occurrences), 2)
            self.assertEqual(assets[0].mime_type, "image/png")

    def test_markup_data_uri_extracts_local_and_ignores_remote_urls(self):
        b64 = base64.b64encode(_make_patterned_png(110, 90)).decode("ascii")
        html = (
            f'<img src="https://evil.example/ssrf.png" alt="Remote" />'
            f'<img alt="System Diagram" src="data:image/png;base64,{b64}" />'
        )
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / "page.html"
            p.write_text(html, encoding="utf-8")
            assets = extractor.extract_document_assets(p)
            self.assertEqual(len(assets), 1)
            self.assertEqual(assets[0].caption_hint, "System Diagram")
            self.assertEqual(assets[0].source_extractor, "data_uri")

    def test_eml_extracts_raster_and_blocks_svg(self):
        msg = EmailMessage()
        msg["Subject"] = "Proposal"
        msg.set_content("See attached images.")
        msg.add_attachment(_make_patterned_png(120, 80), maintype="image", subtype="png", filename="chart.png")
        msg.add_attachment(b"<svg onload=alert(1)></svg>", maintype="image", subtype="svg+xml", filename="bad.svg")
        with TemporaryDirectory() as tmp:
            p = Path(tmp) / "mail.eml"
            p.write_bytes(msg.as_bytes())
            assets = extractor.extract_document_assets(p)
            self.assertEqual(len(assets), 1)
            self.assertEqual(assets[0].original_filename, "chart.png")

    def test_pdf_fallback_chain_recovers_when_docling_and_unstructured_fail(self):
        sample_png = _make_patterned_png(130, 90)
        with TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "sample.pdf"
            pdf_path.write_bytes(b"%PDF-1.4\n%%EOF")

            def _fake_pymupdf(_path, add):
                add(raw_bytes=sample_png, page=2, source_extractor="pymupdf")
                return 1

            with patch.object(extractor, "_extract_with_docling", side_effect=RuntimeError("docling boom")), patch.object(
                extractor, "_extract_pdf_with_unstructured", side_effect=ModuleNotFoundError("no unstructured")
            ), patch.object(extractor, "_extract_pdf_with_pymupdf", side_effect=_fake_pymupdf):
                assets = extractor.extract_document_assets(pdf_path)

            self.assertEqual(len(assets), 1)
            self.assertEqual(assets[0].page, 2)
            self.assertEqual(assets[0].source_extractor, "pymupdf")


class AssetDescriberTests(unittest.TestCase):
    def _dummy_asset(self, idx: int = 0) -> extractor.ExtractedAsset:
        raw = _make_patterned_png(120, 80)
        return extractor.ExtractedAsset(
            asset_index=idx,
            data=raw,
            mime_type="image/png",
            width=120,
            height=80,
            byte_size=len(raw),
            sha256=f"sha-{idx}",
            dhash="0000000000000000",
            page=idx + 1,
            occurrences=[{"page": idx + 1}],
            section="Overview",
            caption_hint=f"Figure {idx + 1}",
        )

    def test_parse_json_description_handles_fences_and_decorative_rule(self):
        raw = """```json
        {"asset_type": "diagram", "title": "RAG Pipeline", "description": "Shows upload and retrieval", "visible_text": "pgvector", "search_tags": ["rag", "pgvector"], "is_decorative": true}
        ```"""
        parsed = describer._parse_json_description(raw)
        assert parsed is not None
        self.assertEqual(parsed.asset_type, "diagram")
        # Non-decorative asset_type must NEVER be flagged decorative.
        self.assertFalse(parsed.is_decorative)
        self.assertEqual(parsed.search_tags, ["rag", "pgvector"])

    def test_circuit_breaker_falls_back_to_metadata_floor(self):
        assets = [self._dummy_asset(i) for i in range(4)]
        with patch.dict("os.environ", {"GOOGLE_API_KEY": "test-key"}), patch.object(
            describer, "_describe_with_gemini", side_effect=RuntimeError("429 quota")
        ) as gmock, patch.object(describer, "_describe_with_local_fallback", return_value=None):
            results = describer.describe_assets(
                assets,
                document_name="Deck.pdf",
                backend="gemini",
                circuit_breaker_limit=2,
            )
        # Only called twice before circuit breaker tripped for assets 3 and 4.
        self.assertEqual(gmock.call_count, 2)
        self.assertEqual(len(results), 4)
        self.assertTrue(all(r.description_status == "metadata_only" for r in results))
        chunk_text = describer.format_asset_chunk_text(assets[0], results[0])
        self.assertIn("[Visual Asset]", chunk_text)
        self.assertNotIn("unknown", chunk_text.lower())
        self.assertIn("Page: 1", chunk_text)


class AssetServiceAndStorageTests(unittest.TestCase):
    def test_visual_query_helpers(self):
        self.assertTrue(asset_service.is_visual_query("Give me the QubicleX Logo image"))
        self.assertTrue(asset_service.is_visual_query("show the architecture diagram on page 3"))
        self.assertTrue(asset_service.is_visual_query("चित्र संख्या 3 दिखाइए"))
        self.assertFalse(asset_service.is_visual_query("What is the pricing tier?"))
        self.assertFalse(asset_service.is_visual_query("Explain the system architecture of microservices"))
        self.assertTrue(asset_service.is_exhaustive_visual_query("Show all images in this PDF"))
        self.assertEqual(asset_service.extract_requested_pages("check page 2, p. 5 and Page 11"), [2, 5, 11])
        self.assertEqual(asset_service.extract_requested_figures("In Figure 2 and चित्र संख्या 3"), [2, 3])

    def test_collect_and_sign_skips_unsolicited_and_matches_exact_figure(self):
        doc_id, owner_id = uuid4(), uuid4()
        assets = [
            {"id": uuid4(), "document_id": doc_id, "asset_index": 0, "title": "Overview tree", "description": "", "visible_text": "", "page": 2, "occurrences": [], "storage_backend": "local", "storage_key": "k1"},
            {"id": uuid4(), "document_id": doc_id, "asset_index": 1, "title": "RAG workflow", "description": "", "visible_text": "", "page": 3, "occurrences": [], "storage_backend": "local", "storage_key": "k2"},
        ]
        with patch.object(asset_service.repository, "list_assets_for_documents", return_value=assets), patch.object(
            asset_service, "sign_asset_url", return_value={"url": "https://example/img", "download_url": "https://example/img"}
        ):
            self.assertEqual(
                asset_service.collect_and_sign_assets(
                    owner_id,
                    "What is the full form of RAG?",
                    [{"document_id": doc_id, "ordinal": 10, "metadata": {"asset_id": str(assets[0]["id"]), "page": 2}}],
                    [doc_id],
                ),
                [],
            )
            fig2 = asset_service.collect_and_sign_assets(owner_id, "In Figure 2, what color is used?", [], [doc_id])
            self.assertEqual([a["page"] for a in fig2], [3])
            missing_fig = asset_service.collect_and_sign_assets(owner_id, "Show Figure 99", [], [doc_id])
            self.assertEqual(missing_fig, [])

    def test_storable_asset_refs_strip_expiring_urls(self):
        refs = asset_service.build_storable_asset_refs([
            {
                "asset_id": str(uuid4()),
                "document_id": str(uuid4()),
                "title": "Chart",
                "asset_type": "chart",
                "page": 4,
                "url": "https://signed.example/secret?sig=123",
                "download_url": "https://signed.example/dl?sig=123",
            }
        ])
        self.assertEqual(len(refs), 1)
        self.assertNotIn("url", refs[0])
        self.assertNotIn("download_url", refs[0])

    def test_storage_falls_back_to_local_and_blocks_path_traversal(self):
        with TemporaryDirectory() as tmp:
            fake_settings = type(
                "S",
                (),
                {
                    "storage_backend": "cloudinary",
                    "storage_dir": Path(tmp),
                    "widget_hmac_secret": "test-secret",
                    "public_api_base_url": "http://127.0.0.1:8000",
                },
            )()
            doc_id = uuid4()
            asset_id = uuid4()
            data = _make_patterned_png(100, 80)
            with patch.object(storage, "get_settings", return_value=fake_settings), patch(
                "cloudinary.uploader.upload", side_effect=RuntimeError("cloudinary down")
            ):
                backend, key = storage.store_asset_bytes(data, doc_id, asset_id, mime_type="image/png")
                self.assertEqual(backend, "local")
                self.assertIsNotNone(storage.resolve_local_asset_path(key))
                self.assertIsNone(storage.resolve_local_asset_path("../../etc/passwd"))
                signed = storage.sign_asset_url(
                    document_id=doc_id,
                    asset_id=asset_id,
                    owner_id=uuid4(),
                    storage_backend="local",
                    storage_key=key,
                )
                self.assertIn(f"/v1/documents/{doc_id}/assets/{asset_id}", signed["url"])
                cleanup = storage.delete_asset_storage(
                    [{"storage_backend": "local", "storage_key": key}],
                    document_id=doc_id,
                )
                self.assertEqual(cleanup["asset_local_deleted"], 1)


if __name__ == "__main__":
    unittest.main()
