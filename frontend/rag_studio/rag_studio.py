"""RAG Studio Reflex app entry point with brand favicon, rich per-page metadata, and route registration."""

from __future__ import annotations

import mimetypes
from pathlib import Path
import time

import reflex as rx
from starlette.applications import Starlette
from starlette.responses import FileResponse, Response
from starlette.routing import Route

from rag_studio.meta import FAVICON_URL, page_meta
from rag_studio.pages.auth_callback import auth_callback_page
from rag_studio.pages.chat import chat_page
from rag_studio.pages.document_detail import document_detail_page
from rag_studio.pages.document_upload import document_upload_page
from rag_studio.pages.document_youtube import document_youtube_page
from rag_studio.pages.documents import documents_page
from rag_studio.pages.job_detail import job_detail_page
from rag_studio.pages.login import login_page
from rag_studio.pages.settings import settings_page
from rag_studio.pages.signup import signup_page
from rag_studio.pages.widgets import widget_detail_page, widget_new_page, widgets_list_page
from rag_studio.state import AppState, IMAGE_FORMATS, _PENDING_TTL_SEC, _STAGED_UPLOAD_PATHS
from rag_studio.widget_state import WidgetState


async def staged_preview(request):
    entry = _STAGED_UPLOAD_PATHS.get(request.path_params["token"])
    if not entry or time.monotonic() - entry["created_at"] >= _PENDING_TTL_SEC:
        return Response(status_code=404)
    path = Path(entry["path"])
    if path.suffix not in (*IMAGE_FORMATS, ".pdf") or not path.is_file():
        return Response(status_code=404)
    return FileResponse(path, media_type=mimetypes.guess_type(path.name)[0], headers={
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "script-src 'none'; base-uri 'none'; form-action 'none'" if path.suffix == ".pdf" else "sandbox",
    })


app = rx.App(
    api_transformer=Starlette(routes=[Route("/staged-preview/{token}", staged_preview)]),
    stylesheets=["/custom.css"],
    head_components=[
        rx.el.meta(name="referrer", content="strict-origin"),
        rx.script("try { for (const key of ['rag_access_token','rag_refresh_token','rag_oauth_verifier','rag_oauth_provider']) localStorage.removeItem(key) } catch {}"),
        rx.el.link(rel="icon", type="image/svg+xml", href=FAVICON_URL),
        rx.el.link(rel="shortcut icon", href=FAVICON_URL),
        rx.el.link(rel="apple-touch-icon", href=FAVICON_URL),
        rx.el.meta(name="theme-color", content="#f97316"),
        rx.el.meta(name="application-name", content="RAG Studio"),
        rx.el.link(rel="preconnect", href="https://fonts.googleapis.com"),
        rx.el.link(rel="preconnect", href="https://fonts.gstatic.com", cross_origin="anonymous"),
        rx.el.link(
            rel="stylesheet",
            href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&display=swap",
        ),
    ],
)

# Public Authentication Routes (Supabase Auth + Google / GitHub OAuth)
_LOGIN_TITLE = "Sign In · RAG Studio"
_LOGIN_DESC = "Sign in to access your private knowledge base, grounded AI chat, and embeddable widgets."
app.add_page(
    login_page,
    route="/login",
    title=_LOGIN_TITLE,
    description=_LOGIN_DESC,
    image=FAVICON_URL,
    meta=page_meta(_LOGIN_TITLE, _LOGIN_DESC),
    on_load=AppState.on_auth_page_load,
)

_SIGNUP_TITLE = "Create Account · RAG Studio"
_SIGNUP_DESC = "Create your RAG Studio workspace to upload documents, extract visuals, and build grounded AI assistants."
app.add_page(
    signup_page,
    route="/signup",
    title=_SIGNUP_TITLE,
    description=_SIGNUP_DESC,
    image=FAVICON_URL,
    meta=page_meta(_SIGNUP_TITLE, _SIGNUP_DESC),
    on_load=AppState.on_auth_page_load,
)

_CALLBACK_TITLE = "Completing Sign In · RAG Studio"
_CALLBACK_DESC = "Verifying your authentication session and redirecting to your RAG Studio workspace."
app.add_page(
    auth_callback_page,
    route="/auth/callback",
    title=_CALLBACK_TITLE,
    description=_CALLBACK_DESC,
    image=FAVICON_URL,
    meta=page_meta(_CALLBACK_TITLE, _CALLBACK_DESC),
    on_load=AppState.on_oauth_callback_load,
)

# Protected Chat Studio (primary landing route + explicit /chat route)
_CHAT_TITLE = "Chat · RAG Studio"
_CHAT_DESC = "Ask grounded questions across your documents, videos, and extracted visual assets with cited answers."
app.add_page(
    chat_page,
    route="/",
    title=_CHAT_TITLE,
    description=_CHAT_DESC,
    image=FAVICON_URL,
    meta=page_meta(_CHAT_TITLE, _CHAT_DESC),
    on_load=AppState.on_chat_load,
)
app.add_page(
    chat_page,
    route="/chat",
    title=_CHAT_TITLE,
    description=_CHAT_DESC,
    image=FAVICON_URL,
    meta=page_meta(_CHAT_TITLE, _CHAT_DESC),
    on_load=AppState.on_chat_load,
)
app.add_page(
    chat_page,
    route="/chat/[thread_id]",
    title=_CHAT_TITLE,
    description=_CHAT_DESC,
    image=FAVICON_URL,
    meta=page_meta(_CHAT_TITLE, _CHAT_DESC),
    on_load=AppState.on_chat_load,
)

# Protected Documents & nested routes — static routes MUST precede dynamic [document_id].
_DOCS_TITLE = "Knowledge Base · RAG Studio"
_DOCS_DESC = "Browse, search, manage, and organize documents, videos, and extracted visuals powering your RAG workspace."
app.add_page(
    documents_page,
    route="/documents",
    title=_DOCS_TITLE,
    description=_DOCS_DESC,
    image=FAVICON_URL,
    meta=page_meta(_DOCS_TITLE, _DOCS_DESC),
    on_load=AppState.on_documents_load,
)

_UPLOAD_TITLE = "Upload Document · RAG Studio"
_UPLOAD_DESC = "Upload PDFs, Office files, Markdown, HTML, emails, or images with automatic text and visual extraction."
app.add_page(
    document_upload_page,
    route="/documents/upload",
    title=_UPLOAD_TITLE,
    description=_UPLOAD_DESC,
    image=FAVICON_URL,
    meta=page_meta(_UPLOAD_TITLE, _UPLOAD_DESC),
    on_load=AppState.on_upload_page_load,
)

_YT_TITLE = "Import YouTube Video · RAG Studio"
_YT_DESC = "Index YouTube video transcripts with timestamps for searchable Q&A and grounded citations."
app.add_page(
    document_youtube_page,
    route="/documents/youtube",
    title=_YT_TITLE,
    description=_YT_DESC,
    image=FAVICON_URL,
    meta=page_meta(_YT_TITLE, _YT_DESC),
    on_load=AppState.on_youtube_page_load,
)

_JOB_TITLE = "Ingestion Job · RAG Studio"
_JOB_DESC = "Monitor real-time parsing, visual analysis, chunking, embedding, and indexing progress."
app.add_page(
    job_detail_page,
    route="/documents/jobs/[job_id]",
    title=_JOB_TITLE,
    description=_JOB_DESC,
    image=FAVICON_URL,
    meta=page_meta(_JOB_TITLE, _JOB_DESC),
    on_load=AppState.load_job_detail,
)

_DOC_DETAIL_TITLE = "Document Details · RAG Studio"
_DOC_DETAIL_DESC = "Preview your source file, inspect indexed sections and extracted visuals, and manage retrieval access."
app.add_page(
    document_detail_page,
    route="/documents/[document_id]",
    title=_DOC_DETAIL_TITLE,
    description=_DOC_DETAIL_DESC,
    image=FAVICON_URL,
    meta=page_meta(_DOC_DETAIL_TITLE, _DOC_DETAIL_DESC),
    on_load=AppState.load_document_detail,
)

# Protected Embeddable Widget Studio — static /widgets/new MUST precede dynamic [widget_id].
_WIDGETS_TITLE = "Embed Widgets · RAG Studio"
_WIDGETS_DESC = "Create, customize, publish, and manage embeddable RAG chatbot widgets for your websites."
app.add_page(
    widgets_list_page,
    route="/widgets",
    title=_WIDGETS_TITLE,
    description=_WIDGETS_DESC,
    image=FAVICON_URL,
    meta=page_meta(_WIDGETS_TITLE, _WIDGETS_DESC),
    on_load=WidgetState.on_widgets_list_load,
)

_WIDGET_NEW_TITLE = "New Embed Widget · RAG Studio"
_WIDGET_NEW_DESC = "Configure a new embeddable chatbot widget with custom branding, allowed origins, and knowledge sources."
app.add_page(
    widget_new_page,
    route="/widgets/new",
    title=_WIDGET_NEW_TITLE,
    description=_WIDGET_NEW_DESC,
    image=FAVICON_URL,
    meta=page_meta(_WIDGET_NEW_TITLE, _WIDGET_NEW_DESC),
    on_load=WidgetState.on_widget_new_load,
)

_WIDGET_DETAIL_TITLE = "Manage Widget · RAG Studio"
_WIDGET_DETAIL_DESC = "Customize appearance, behavior, allowed origins, knowledge base, and embed code for your chatbot widget."
app.add_page(
    widget_detail_page,
    route="/widgets/[widget_id]",
    title=_WIDGET_DETAIL_TITLE,
    description=_WIDGET_DETAIL_DESC,
    image=FAVICON_URL,
    meta=page_meta(_WIDGET_DETAIL_TITLE, _WIDGET_DETAIL_DESC),
    on_load=WidgetState.on_widget_detail_load,
)

# Protected Settings console
_SETTINGS_TITLE = "Settings & Account · RAG Studio"
_SETTINGS_DESC = "Manage workspace preferences, defaults, API connectivity, rate limits, and account details."
app.add_page(
    settings_page,
    route="/settings",
    title=_SETTINGS_TITLE,
    description=_SETTINGS_DESC,
    image=FAVICON_URL,
    meta=page_meta(_SETTINGS_TITLE, _SETTINGS_DESC),
    on_load=AppState.on_settings_load,
)
