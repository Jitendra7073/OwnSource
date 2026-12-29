"""Loader behavior tests for Unstructured element partitioning; ML models are mocked."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from rag_pipeline import DataLoading as loader


def _fake_element(text: str, category: str = "NarrativeText", *, page_number=None, element_id=None, parent_id=None):
    meta = SimpleNamespace(page_number=page_number, parent_id=parent_id, text_as_html=None, image_base64=None)
    return SimpleNamespace(
        text=text,
        category=category,
        id=element_id,
        metadata=meta,
        to_dict=lambda: {"type": category, "text": text, "metadata": {"page_number": page_number}},
    )


class DataLoadingTests(unittest.TestCase):
    def test_text_reports_real_completion(self):
        events = []
        with TemporaryDirectory() as directory:
            path = Path(directory) / "notes.txt"
            path.write_text("Useful text", encoding="utf-8")
            docs = loader.load_local_file(path, on_progress=lambda message, fraction, **counts: events.append(fraction))
        self.assertEqual(docs[0].page_content, "Useful text")
        self.assertEqual(events, [0, 1])

    def test_parser_failure_never_reports_completion(self):
        events = []
        with TemporaryDirectory() as directory:
            path = Path(directory) / "broken.pdf"
            path.touch()
            with patch.object(loader, "_partition_file", side_effect=ValueError("bad PDF")):
                with self.assertRaises(ValueError):
                    loader.load_local_file(path, on_progress=lambda message, fraction, **counts: events.append(fraction))
        self.assertEqual(events, [0])

    def test_default_skips_figures_and_preserves_element_metadata(self):
        elements = [
            _fake_element("Pricing", "Title", page_number=1, element_id="e1"),
            _fake_element("Annual plans include support.", "NarrativeText", page_number=1, parent_id="e1"),
        ]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "report.pdf"
            path.touch()
            with patch.object(loader, "_partition_file", return_value=elements) as part, patch.object(
                loader, "_extract_image_descriptions"
            ) as images:
                docs = loader.load_local_file(path)
            self.assertEqual(len(docs), 2)
            self.assertEqual(docs[0].metadata["category"], "Title")
            self.assertEqual(docs[0].metadata["page"], 1)
            self.assertEqual(docs[1].metadata["parent_id"], "e1")
            images.assert_not_called()
            part.assert_called_once_with(path.resolve(), process_images=False)

    def test_furniture_deduplicates_running_headers_and_keeps_unique_footer(self):
        elements = [
            _fake_element("Company Header", "Header", page_number=1),
            _fake_element("Page 1 of 2", "Footer", page_number=1),
            _fake_element("Main content.", "NarrativeText", page_number=1),
            _fake_element("Company Header", "Header", page_number=2),
            _fake_element("Email: info@example.com", "Footer", page_number=2),
            _fake_element("Page 2 of 2", "Footer", page_number=2),
            _fake_element("", "PageBreak", page_number=2),
        ]
        docs = loader._elements_to_documents(elements, {"source": "doc.pdf", "format": ".pdf"})
        texts = [d.page_content for d in docs]
        self.assertEqual(texts.count("Company Header"), 1)
        self.assertIn("Email: info@example.com", texts)
        self.assertNotIn("Page 1 of 2", texts)
        self.assertNotIn("Page 2 of 2", texts)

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
        self.assertIs(arguments["text"][0]["content"][0]["image"], image.convert.return_value)

    def test_clean_extracted_text_dehyphenates_and_dedups_adjacent_sentences(self):
        raw = (
            "LLMs show impres- sive domain- specific calcu- lation. "
            "Repeated sentence for testing deduplication. "
            "Repeated sentence for testing deduplication."
        )
        cleaned = loader.clean_extracted_text(raw)
        self.assertIn("impressive", cleaned)
        self.assertIn("domain-specific", cleaned)
        self.assertIn("calculation", cleaned)
        self.assertEqual(cleaned.count("Repeated sentence for testing deduplication."), 1)


if __name__ == "__main__":
    unittest.main()
