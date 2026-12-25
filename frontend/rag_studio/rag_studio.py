"""RAG Studio Reflex app entry point with unified typography and route registration."""

from __future__ import annotations

import reflex as rx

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
from rag_studio.state import AppState
from rag_studio.widget_state import WidgetState

app = rx.App(
    stylesheets=["/custom.css"],
    head_components=[
        rx.el.link(rel="preconnect", href="https://fonts.googleapis.com"),
        rx.el.link(rel="preconnect", href="https://fonts.gstatic.com", cross_origin="anonymous"),
        rx.el.link(
            rel="stylesheet",
            href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&display=swap",
        ),
    ],
)

# Public Authentication Routes (Supabase Auth + Google / GitHub OAuth)
app.add_page(login_page, route="/login", title="Sign In · RAG Studio", on_load=AppState.on_auth_page_load)
app.add_page(signup_page, route="/signup", title="Sign Up · RAG Studio", on_load=AppState.on_auth_page_load)
app.add_page(auth_callback_page, route="/auth/callback", title="Signing In · RAG Studio", on_load=AppState.on_oauth_callback_load)

# Protected Chat Studio (primary landing route + explicit /chat route)
app.add_page(chat_page, route="/", title="Chat · RAG Studio", on_load=AppState.on_chat_load)
app.add_page(chat_page, route="/chat", title="Chat · RAG Studio", on_load=AppState.on_chat_load)

# Protected Documents & nested routes — static routes MUST precede dynamic [document_id].
app.add_page(documents_page, route="/documents", title="Knowledge Base · RAG Studio", on_load=AppState.on_documents_load)
app.add_page(document_upload_page, route="/documents/upload", title="Upload Document · RAG Studio", on_load=AppState.on_upload_page_load)
app.add_page(document_youtube_page, route="/documents/youtube", title="YouTube Import · RAG Studio", on_load=AppState.on_youtube_page_load)
app.add_page(job_detail_page, route="/documents/jobs/[job_id]", title="Job Status · RAG Studio", on_load=AppState.load_job_detail)
app.add_page(document_detail_page, route="/documents/[document_id]", title="Document Details · RAG Studio", on_load=AppState.load_document_detail)

# Protected Embeddable Widget Studio — static /widgets/new MUST precede dynamic [widget_id].
app.add_page(widgets_list_page, route="/widgets", title="Embed Widgets · RAG Studio", on_load=WidgetState.on_widgets_list_load)
app.add_page(widget_new_page, route="/widgets/new", title="New Widget · RAG Studio", on_load=WidgetState.on_widget_new_load)
app.add_page(widget_detail_page, route="/widgets/[widget_id]", title="Manage Widget · RAG Studio", on_load=WidgetState.on_widget_detail_load)

# Protected Settings console
app.add_page(settings_page, route="/settings", title="Settings · RAG Studio", on_load=AppState.on_settings_load)
