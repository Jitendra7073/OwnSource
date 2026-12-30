"""Offline checks. Run from frontend with python -m unittest discover -s tests."""
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import httpx
from starlette.datastructures import UploadFile

from rag_studio.api_client import _friendly_error, RagBackendClient
from rag_studio.export_utils import export_pdf_bytes, export_docx_bytes
from rag_studio.rag_studio import staged_preview
from rag_studio.state import (
    AppState, ChatMessage, DocumentItem, DEFAULT_BACKEND_URL, _STAGED_UPLOAD_PATHS, _PENDING_OVERSIZE_UPLOADS,
    _preview_link, _PENDING_TTL_SEC,
)


class FrontendTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.state = AppState(_reflex_internal_init=True)
        self.state._apply_session({"access_token": "secret", "refresh_token": "refresh",
                                   "user": {"id": "user"}})
        self.addCleanup(self.state._clear_session_and_workspace)

    def test_private_session(self):
        self.assertTrue(self.state.is_authenticated)
        self.assertEqual(self.state._client().access_token, "secret")
        for key in AppState.vars:
            self.assertNotIn(key.lstrip("_"), {
                "access_token", "refresh_token", "pending_code_verifier",
                "login_password", "signup_password", "signup_confirm_password",
            })

    async def test_callback_rejects_wrong_state_and_consumes_valid_state_once(self):
        params = {"state": "wrong", "error": "cancelled"}
        session = SimpleNamespace(
            router=SimpleNamespace(url=SimpleNamespace(query_parameters=params)),
            _pending_oauth_provider="google", _pending_code_verifier="private",
            _pending_oauth_state="expected", _oauth_expires_at=float("inf"),
        )
        for value, error in [("wrong", "expired"), ("expected", "cancelled"), ("expected", "expired")]:
            params["state"] = value
            async for _ in AppState.on_oauth_callback_load.fn(session):
                self.fail("Unexpected redirect")
            self.assertIn(error, session.auth_error)
        self.assertFalse(session._pending_code_verifier)

    async def stage(self):
        upload = UploadFile(BytesIO(b"%PDF-1.7\n" + b"a" * 300000), filename="test.pdf")
        async for _ in self.state.stage_upload_files([upload]):
            pass
        item = self.state.staged_uploads[0]
        self.assertNotIn("/_upload", item.preview_url)
        return item.id, Path(_STAGED_UPLOAD_PATHS[item.id]["path"])

    def test_pdf_frame_sources(self):
        self.state.active_document = DocumentItem(id="123", name="report.PDF")
        for kind in ("cloudinary", "cloudinary_parts"):
            self.state.preview_kind = kind
            self.state.preview_url = "https://api.cloudinary.com/v1_1/demo/raw/download?signature=test"
            self.assertTrue(self.state.preview_is_pdf)
            self.state.preview_url = "https://api.cloudinary.com.example.com/v1_1/demo/raw/download?signature=test"
            self.assertFalse(self.state.preview_is_pdf)
        self.state.preview_kind = "local"
        self.state.preview_url = f"{DEFAULT_BACKEND_URL.rstrip('/')}/v1/documents/123/file?sig=test"
        self.assertTrue(self.state.preview_is_pdf)

    async def test_expiry_and_logout(self):
        token, path = await self.stage()
        request = SimpleNamespace(path_params={"token": token})
        response = await staged_preview(request)
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        self.assertEqual(response.media_type, "application/pdf")
        self.assertNotIn("sandbox", response.headers["content-security-policy"])
        AppState(_reflex_internal_init=True).remove_staged_upload(token)
        self.assertTrue(path.exists())
        _STAGED_UPLOAD_PATHS[token]["created_at"] -= _PENDING_TTL_SEC
        self.assertEqual((await staged_preview(request)).status_code, 404)
        self.state._clear_session_and_workspace()
        self.assertFalse(path.exists())
        self.assertNotIn(token, _STAGED_UPLOAD_PATHS)

    async def test_cancel_oversize(self):
        token, path = await self.stage()
        self.state.upload_max_bytes = 100
        with patch.object(RagBackendClient, "upload_document", side_effect=AssertionError):
            async for _ in self.state.submit_staged_uploads():
                pass
        self.assertNotIn(token, _STAGED_UPLOAD_PATHS)
        pending = self.state.oversize_token
        self.assertIn(pending, _PENDING_OVERSIZE_UPLOADS)
        self.state.on_oversize_open_change(False)
        self.assertNotIn(pending, _PENDING_OVERSIZE_UPLOADS)
        self.assertFalse(path.exists())

    def test_links_and_errors(self):
        for value in ("javascript:alert(1)", "//external", "/\\external", "data:text/html,foo"):
            self.assertFalse(_preview_link(value))
        self.assertEqual(_preview_link("/file"), "/file")
        self.assertNotIn("trace", _friendly_error(httpx.Response(500, json={"detail": "trace"})))
        self.assertEqual(_friendly_error(httpx.Response(422, json={"detail": ["bad", {"msg": "field"}]})), "bad; field")

    @patch("rag_studio.export_utils._fetch_image_bytes", return_value=None)
    def test_exports(self, _):
        messages = [ChatMessage(role="assistant", content="a\x01b\n\n- item\n\n![chart](https://example.org/a.png)")]
        self.assertTrue(export_pdf_bytes("Test", messages)[1].startswith(b"%PDF"))
        with ZipFile(BytesIO(export_docx_bytes("Test", messages)[1])) as doc:
            self.assertIn(b"Image omitted: chart", doc.read("word/document.xml"))
