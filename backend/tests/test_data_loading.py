"""Loader behavior tests; model inference is mocked, never downloaded."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import warnings

from rag_pipeline import DataLoading as loader


class DataLoadingTests(unittest.TestCase):
    def test_default_skips_figures_but_keeps_text(self):
        parsed = Mock(pictures=[Mock()])
        parsed.export_to_markdown.return_value = "Extracted text"
        with TemporaryDirectory() as directory:
            path = Path(directory) / "report.pdf"
            path.touch()
            with patch.object(loader, "_converted_document", return_value=parsed) as convert, patch.object(loader, "_image_documents") as images:
                docs = loader.load_local_file(path)
            self.assertEqual(docs[0].page_content, "Extracted text")
            images.assert_not_called()
            convert.assert_called_once_with(path.resolve(), process_images=False)

    def test_default_skips_standalone_images(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "photo.png"
            path.touch()
            with patch.object(loader, "_image_documents") as images:
                self.assertEqual(loader.load_local_file(path), [])
            images.assert_not_called()

    def test_image_is_inside_chat_content(self):
        image = Mock()
        pipeline = Mock(return_value=[{"generated_text": "A diagram"}])
        with patch.object(loader, "create_image_describer", return_value=pipeline):
            self.assertEqual(loader.describe_image(image), "A diagram")
        arguments = pipeline.call_args.kwargs
        self.assertNotIn("images", arguments)
        self.assertIs(
            arguments["text"][0]["content"][0]["image"],
            image.convert.return_value,
        )

    def test_recursive_text_and_source_metadata(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "nested").mkdir()
            source = root / "nested" / "notes.TXT"
            source.write_text("\ufeffUseful information", encoding="utf-8")
            (root / ".hidden.txt").write_text("ignore", encoding="utf-8")
            docs = loader.load_data_folder(root)
            self.assertEqual(len(docs), 1)
            self.assertEqual(docs[0].page_content, "Useful information")
            self.assertEqual(docs[0].metadata["source"], str(source.resolve()))

    def test_bad_files_do_not_discard_good_files(self):
        with TemporaryDirectory() as directory, warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            root = Path(directory)
            (root / "ok.txt").write_text("Valid", encoding="utf-8")
            (root / "bad.txt").write_bytes(b"\xff\xff")
            (root / "unsupported.exe").write_bytes(b"data")
            self.assertEqual(len(loader.load_data_folder(root)), 1)
            self.assertEqual(len(caught), 2)

    def test_empty_folder_stops(self):
        with TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "No readable documents"):
                loader.load_data_folder(directory)

    def test_tables_and_figure_metadata(self):
        table = "# Results\n\n| A | B |\n| --- | --- |\n| 1 | 2 |"
        picture = Mock(prov=[SimpleNamespace(page_no=3)])
        parsed = Mock(pictures=[picture])
        parsed.export_to_markdown.return_value = table
        with TemporaryDirectory() as directory:
            path = Path(directory) / "report.pdf"
            path.touch()
            with patch.object(loader, "_converted_document", return_value=parsed), patch.object(
                loader, "_image_documents", return_value=[]
            ) as image_loader:
                docs = loader.load_local_file(path, process_images=True)
            self.assertEqual(docs[0].page_content, table)
            self.assertEqual(image_loader.call_args.args[1]["page"], 3)
            self.assertEqual(image_loader.call_args.args[1]["figure"], 1)

    def test_figure_failure_keeps_extracted_document(self):
        parsed = Mock(pictures=[Mock(prov=[])])
        parsed.export_to_markdown.return_value = "Keep this text"
        with TemporaryDirectory() as directory:
            path = Path(directory) / "report.docx"
            path.touch()
            with patch.object(loader, "_converted_document", return_value=parsed), patch.object(
                loader, "_image_documents", side_effect=RuntimeError("model unavailable")
            ), self.assertWarnsRegex(UserWarning, "Could not process figure"):
                docs = loader.load_local_file(path, process_images=True)
            self.assertEqual(docs[0].page_content, "Keep this text")


if __name__ == "__main__":
    unittest.main()
