"""Queriport Reflex app entry point with TURN brand assets, local Space Grotesk preload, metadata, and route registration."""

from __future__ import annotations

import mimetypes
from pathlib import Path
import time

import reflex as rx
from starlette.applications import Starlette
from starlette.responses import FileResponse, Response
from starlette.routing import Route

from rag_studio.meta import APP_NAME, FAVICON_URL, SOCIAL_IMAGE_URL, page_meta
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
    toaster=rx.toast.provider(
        position="top-right",
        rich_colors=True,
        expand=True,
        close_button=False,
    ),
    head_components=[
        rx.el.meta(name="referrer", content="strict-origin"),
        rx.el.meta(name="color-scheme", content="light dark"),
        rx.script("try { for (const key of ['rag_access_token','rag_refresh_token','rag_oauth_verifier','rag_oauth_provider']) localStorage.removeItem(key) } catch {}"),
        rx.el.link(
            rel="preload",
            href="/fonts/SpaceGrotesk-VariableFont_wght.ttf",
            type="font/ttf",
            cross_origin="anonymous",
            custom_attrs={"as": "font"},
        ),
        rx.el.link(rel="icon", type="image/svg+xml", href=FAVICON_URL),
        rx.el.link(rel="icon", href="/favicon.ico"),
        rx.el.link(rel="apple-touch-icon", sizes="180x180", href="/app-icons/apple-touch-icon.png"),
        rx.el.link(rel="manifest", href="/site.webmanifest"),
        rx.el.meta(name="theme-color", content="#243E36", custom_attrs={"media": "(prefers-color-scheme: light)"}),
        rx.el.meta(name="theme-color", content="#162921", custom_attrs={"media": "(prefers-color-scheme: dark)"}),
        rx.el.meta(name="application-name", content=APP_NAME),
    ],
)

# Public Authentication Routes (Supabase Auth + Google / GitHub OAuth)
_LOGIN_TITLE = f"Sign In · {APP_NAME}"
_LOGIN_DESC = "Sign in to access your private knowledge base, grounded AI chat, and embeddable widgets."
app.add_page(
    login_page,
    route="/login",
    title=_LOGIN_TITLE,
    description=_LOGIN_DESC,
    image=SOCIAL_IMAGE_URL,
    meta=page_meta(_LOGIN_TITLE, _LOGIN_DESC),
    on_load=AppState.on_auth_page_load,
)

_SIGNUP_TITLE = f"Create Account · {APP_NAME}"
_SIGNUP_DESC = "Create your Queriport workspace to upload documents, extract visuals, and build grounded AI assistants."
app.add_page(
    signup_page,
    route="/signup",
    title=_SIGNUP_TITLE,
    description=_SIGNUP_DESC,
    image=SOCIAL_IMAGE_URL,
    meta=page_meta(_SIGNUP_TITLE, _SIGNUP_DESC),
    on_load=AppState.on_auth_page_load,
)

_CALLBACK_TITLE = f"Completing Sign In · {APP_NAME}"
_CALLBACK_DESC = "Verifying your authentication session and redirecting to your Queriport workspace."
app.add_page(
    auth_callback_page,
    route="/auth/callback",
    title=_CALLBACK_TITLE,
    description=_CALLBACK_DESC,
    image=SOCIAL_IMAGE_URL,
    meta=page_meta(_CALLBACK_TITLE, _CALLBACK_DESC),
    on_load=AppState.on_oauth_callback_load,
)

# Protected Chat Studio (primary landing route + explicit /chat route)
_CHAT_TITLE = f"Chat · {APP_NAME}"
_CHAT_DESC = "Ask grounded questions across your documents, videos, and extracted visual assets with cited answers."
app.add_page(
    chat_page,
    route="/",
    title=_CHAT_TITLE,
    description=_CHAT_DESC,
    image=SOCIAL_IMAGE_URL,
    meta=page_meta(_CHAT_TITLE, _CHAT_DESC),
    on_load=AppState.on_chat_load,
)
app.add_page(
    chat_page,
    route="/chat",
    title=_CHAT_TITLE,
    description=_CHAT_DESC,
    image=SOCIAL_IMAGE_URL,
    meta=page_meta(_CHAT_TITLE, _CHAT_DESC),
    on_load=AppState.on_chat_load,
)
app.add_page(
    chat_page,
    route="/chat/[thread_id]",
    title=_CHAT_TITLE,
    description=_CHAT_DESC,
    image=SOCIAL_IMAGE_URL,
    meta=page_meta(_CHAT_TITLE, _CHAT_DESC),
    on_load=AppState.on_chat_load,
)

# Protected Documents & nested routes — static routes MUST precede dynamic [document_id].
_DOCS_TITLE = f"Knowledge Base · {APP_NAME}"
_DOCS_DESC = "Browse, search, manage, and organize documents, videos, and extracted visuals powering your Queriport workspace."
app.add_page(
    documents_page,
    route="/documents",
    title=_DOCS_TITLE,
    description=_DOCS_DESC,
    image=SOCIAL_IMAGE_URL,
    meta=page_meta(_DOCS_TITLE, _DOCS_DESC),
    on_load=AppState.on_documents_load,
)

_UPLOAD_TITLE = f"Upload Document · {APP_NAME}"
_UPLOAD_DESC = "Upload PDFs, Office files, Markdown, HTML, emails, or images with automatic text and visual extraction."
app.add_page(
    document_upload_page,
    route="/documents/upload",
    title=_UPLOAD_TITLE,
    description=_UPLOAD_DESC,
    image=SOCIAL_IMAGE_URL,
    meta=page_meta(_UPLOAD_TITLE, _UPLOAD_DESC),
    on_load=AppState.on_upload_page_load,
)

_YT_TITLE = f"Import YouTube Video · {APP_NAME}"
_YT_DESC = "Index YouTube video transcripts with timestamps for searchable Q&A and grounded citations."
app.add_page(
    document_youtube_page,
    route="/documents/youtube",
    title=_YT_TITLE,
    description=_YT_DESC,
    image=SOCIAL_IMAGE_URL,
    meta=page_meta(_YT_TITLE, _YT_DESC),
    on_load=AppState.on_youtube_page_load,
)

_JOB_TITLE = f"Ingestion Job · {APP_NAME}"
_JOB_DESC = "Monitor real-time parsing, visual analysis, chunking, embedding, and indexing progress."
app.add_page(
    job_detail_page,
    route="/documents/jobs/[job_id]",
    title=_JOB_TITLE,
    description=_JOB_DESC,
    image=SOCIAL_IMAGE_URL,
    meta=page_meta(_JOB_TITLE, _JOB_DESC),
    on_load=AppState.load_job_detail,
)

_DOC_DETAIL_TITLE = f"Document Details · {APP_NAME}"
_DOC_DETAIL_DESC = "Preview your source file, inspect indexed sections and extracted visuals, and manage retrieval access."
app.add_page(
    document_detail_page,
    route="/documents/[document_id]",
    title=_DOC_DETAIL_TITLE,
    description=_DOC_DETAIL_DESC,
    image=SOCIAL_IMAGE_URL,
    meta=page_meta(_DOC_DETAIL_TITLE, _DOC_DETAIL_DESC),
    on_load=AppState.load_document_detail,
)

# Protected Embeddable Widget Studio — static /widgets/new MUST precede dynamic [widget_id].
_WIDGETS_TITLE = f"Embed Widgets · {APP_NAME}"
_WIDGETS_DESC = "Create, customize, publish, and manage embeddable Queriport AI chatbot widgets for your websites."
app.add_page(
    widgets_list_page,
    route="/widgets",
    title=_WIDGETS_TITLE,
    description=_WIDGETS_DESC,
    image=SOCIAL_IMAGE_URL,
    meta=page_meta(_WIDGETS_TITLE, _WIDGETS_DESC),
    on_load=WidgetState.on_widgets_list_load,
)

_WIDGET_NEW_TITLE = f"New Embed Widget · {APP_NAME}"
_WIDGET_NEW_DESC = "Configure a new embeddable chatbot widget with custom branding, allowed origins, and knowledge sources."
app.add_page(
    widget_new_page,
    route="/widgets/new",
    title=_WIDGET_NEW_TITLE,
    description=_WIDGET_NEW_DESC,
    image=SOCIAL_IMAGE_URL,
    meta=page_meta(_WIDGET_NEW_TITLE, _WIDGET_NEW_DESC),
    on_load=WidgetState.on_widget_new_load,
)

_WIDGET_DETAIL_TITLE = f"Manage Widget · {APP_NAME}"
_WIDGET_DETAIL_DESC = "Customize appearance, behavior, allowed origins, knowledge base, and embed code for your chatbot widget."
app.add_page(
    widget_detail_page,
    route="/widgets/[widget_id]",
    title=_WIDGET_DETAIL_TITLE,
    description=_WIDGET_DETAIL_DESC,
    image=SOCIAL_IMAGE_URL,
    meta=page_meta(_WIDGET_DETAIL_TITLE, _WIDGET_DETAIL_DESC),
    on_load=WidgetState.on_widget_detail_load,
)

# Protected Settings console
_SETTINGS_TITLE = f"Settings & Account · {APP_NAME}"
_SETTINGS_DESC = "Manage workspace preferences, defaults, and account details."
app.add_page(
    settings_page,
    route="/settings",
    title=_SETTINGS_TITLE,
    description=_SETTINGS_DESC,
    image=SOCIAL_IMAGE_URL,
    meta=page_meta(_SETTINGS_TITLE, _SETTINGS_DESC),
    on_load=AppState.on_settings_load,
)
