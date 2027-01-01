"""Dependency-contract checks that run without ML packages or external services."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts import check_image


class ImageContractTests(unittest.TestCase):
    def test_speech_and_gpu_packages_are_rejected_in_both_roles(self):
        for role in ("control", "runtime"):
            for package in ("openai_whisper", "triton", "nvidia-cublas-cu12", "onnxruntime-gpu"):
                with self.subTest(role=role, package=package), self.assertRaises(RuntimeError):
                    check_image.check_inventory(role, ["fastapi", package])

    def test_control_rejects_transitive_ml_packages(self):
        for package in ("torchvision", "docling-core", "unstructured-inference", "transformers", "onnxruntime"):
            with self.subTest(package=package), self.assertRaises(RuntimeError):
                check_image.check_inventory("control", [package])

    def test_runtime_retains_required_cpu_parsing_dependencies(self):
        check_image.check_inventory(
            "runtime", ["torch", "docling", "unstructured", "numba", "opencv-python", "opencv-python-headless"],
        )

    def test_inventory_reads_distribution_metadata(self):
        with patch.object(check_image.metadata, "distributions", return_value=[
            SimpleNamespace(metadata={"Name": "openai-whisper"}),
        ]), self.assertRaisesRegex(RuntimeError, "openai-whisper"):
            check_image.check_inventory("runtime")

    def test_control_loads_task_registration_without_executing_tasks(self):
        app = SimpleNamespace(loader=SimpleNamespace(import_default_modules=Mock()), tasks={
            "rag.ingest": Mock(), "rag.enrich_assets": Mock(),
        })
        with patch.object(check_image, "import_module", return_value=SimpleNamespace(celery_app=app)):
            check_image.check_control()
        app.loader.import_default_modules.assert_called_once_with()
        for task in app.tasks.values():
            task.assert_not_called()

    def test_control_fails_when_enrichment_registration_is_missing(self):
        app = SimpleNamespace(loader=SimpleNamespace(import_default_modules=Mock()), tasks={"rag.ingest": Mock()})
        with patch.object(check_image, "import_module", return_value=SimpleNamespace(celery_app=app)):
            with self.assertRaisesRegex(RuntimeError, "rag.enrich_assets"):
                check_image.check_control()

    def test_runtime_rejects_cuda_before_parsing(self):
        with patch.object(check_image, "import_module", return_value=SimpleNamespace(version=SimpleNamespace(cuda="13"))):
            with self.assertRaisesRegex(RuntimeError, "CPU-only"):
                check_image.check_runtime()

    def test_extraction_cannot_pass_on_empty_or_unrelated_output(self):
        for text in ("", "No extracted document content"):
            with self.subTest(text=text), self.assertRaises(RuntimeError):
                check_image.require_marker("PDF", text)
        check_image.require_marker("PDF", "Container smoke marker 7319")

    def test_models_are_not_implicitly_required_for_runtime_contract(self):
        with patch.object(check_image, "check_inventory"), patch.object(check_image, "check_runtime") as runtime:
            with (
                patch.object(check_image, "check_models") as models,
                patch.object(check_image, "check_application_pdfs") as pdfs,
                redirect_stdout(StringIO()), patch.dict(check_image.os.environ),
            ):
                check_image.main(["runtime"])
            runtime.assert_called_once_with()
            models.assert_not_called()
            pdfs.assert_not_called()

    def test_models_option_runs_inference_and_application_pdf_checks(self):
        checks = []
        with (
            patch.object(check_image, "check_inventory"), patch.object(check_image, "check_runtime"),
            patch.object(check_image, "check_models", side_effect=lambda: checks.append("models")),
            patch.object(check_image, "check_application_pdfs", side_effect=lambda: checks.append("pdfs")),
            redirect_stdout(StringIO()), patch.dict(check_image.os.environ),
        ):
            check_image.main(["runtime", "--models"])
        self.assertEqual(checks, ["models", "pdfs"])

    def test_models_option_is_invalid_for_control(self):
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit):
            check_image.main(["control", "--models"])


if __name__ == "__main__":
    unittest.main()
