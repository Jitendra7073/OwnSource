"""Brand-consistent page metadata, Open Graph tags, and XSS-safe live browser tab syncing."""

from __future__ import annotations

import json

import reflex as rx

APP_NAME = "Queriport"
FAVICON_URL = "/favicon.svg"
SOCIAL_IMAGE_URL = "/social/social-avatar-512.png"

DEFAULT_META_DESCRIPTION = (
    "Queriport is a private RAG-based AI platform for uploading documents, chatting with your "
    "knowledge base, generating cited answers, and creating embeddable AI chat widgets."
)


def page_meta(title: str, description: str) -> list[dict[str, str]]:
    """Build static SEO + Open Graph + Twitter metadata dicts for `app.add_page(...)`."""
    return [
        {"name": "description", "content": description},
        {"property": "og:site_name", "content": APP_NAME},
        {"property": "og:type", "content": "website"},
        {"property": "og:title", "content": title},
        {"property": "og:description", "content": description},
        {"property": "og:image", "content": SOCIAL_IMAGE_URL},
        {"name": "twitter:card", "content": "summary"},
        {"name": "twitter:title", "content": title},
        {"name": "twitter:description", "content": description},
        {"name": "twitter:image", "content": SOCIAL_IMAGE_URL},
    ]


def sync_browser_meta(title: str, description: str = DEFAULT_META_DESCRIPTION):
    """Dynamically update browser tab title and meta description safely (JSON-escaped, no XSS)."""
    clean_title = (title or APP_NAME).strip()[:160]
    clean_desc = (description or DEFAULT_META_DESCRIPTION).strip()[:280]
    js_title = json.dumps(clean_title)
    js_desc = json.dumps(clean_desc)
    script = (
        "(function(){"
        f"var t={js_title},d={js_desc};"
        "document.title=t;"
        "function setMeta(attr,key,val){"
        "var el=document.querySelector('meta['+attr+'=\"'+key+'\"]');"
        "if(!el){el=document.createElement('meta');el.setAttribute(attr,key);document.head.appendChild(el);}"
        "el.setAttribute('content',val);"
        "}"
        "setMeta('name','description',d);"
        "setMeta('property','og:title',t);"
        "setMeta('property','og:description',d);"
        "setMeta('name','twitter:title',t);"
        "setMeta('name','twitter:description',d);"
        "})();"
    )
    return rx.call_script(script)


def sync_browser_url(path: str):
    """Update the browser URL bar cleanly without reloading or resetting Reflex state."""
    clean_path = (path or "/chat").strip()
    if not clean_path.startswith("/"):
        clean_path = "/" + clean_path
    js_path = json.dumps(clean_path)
    return rx.call_script(
        f"(function(){{var p={js_path};"
        "if(window.location.pathname!==p){window.history.replaceState(null,'',p+window.location.search);}"
        "})();"
    )


def chat_meta(thread_title: str = "", first_user_message: str = "") -> tuple[str, str]:
    clean_title = (thread_title or "").strip()
    if not clean_title or clean_title.lower() == "new chat":
        return (
            f"New Chat · {APP_NAME}",
            "Start a grounded conversation over your uploaded documents, videos, and visual assets.",
        )
    short_title = clean_title[:72] + ("…" if len(clean_title) > 72 else "")
    topic = (first_user_message or clean_title).strip().replace("\n", " ")
    if len(topic) > 140:
        topic = topic[:137].rstrip() + "…"
    return (
        f"{short_title} · Chat · {APP_NAME}",
        f"Active Queriport conversation on: {topic}",
    )


def widget_meta(widget_name: str = "", widget_desc: str = "") -> tuple[str, str]:
    clean_name = (widget_name or "").strip()
    if not clean_name:
        return (
            f"Manage Widget · {APP_NAME}",
            "Customize appearance, behavior, allowed origins, knowledge base, and embed scripts for your chatbot widget.",
        )
    desc = (widget_desc or "").strip() or (
        f"Customize branding, allowed origins, knowledge base, and embed code for '{clean_name}'."
    )
    return (
        f"{clean_name[:72]} · Embed Widget · {APP_NAME}",
        desc[:220],
    )


def document_meta(doc_name: str = "", source_type: str = "file") -> tuple[str, str]:
    clean_name = (doc_name or "").strip()
    if not clean_name:
        return (
            f"Document Details · {APP_NAME}",
            "Preview your source file, inspect indexed sections and extracted visuals, and manage retrieval access.",
        )
    kind_label = "YouTube video" if source_type == "youtube" else "document"
    return (
        f"{clean_name[:72]} · Knowledge Base · {APP_NAME}",
        f"Preview, indexed sections, extracted visuals, and retrieval controls for {kind_label} '{clean_name}'.",
    )


def job_meta(doc_name: str = "", state: str = "", progress: int = 0, stage: str = "") -> tuple[str, str]:
    clean_name = (doc_name or "").strip()
    status_bits = [b for b in (state.strip().title(), f"{int(progress)}%" if progress else "") if b]
    suffix = f" ({' · '.join(status_bits)})" if status_bits else ""
    if not clean_name:
        return (
            f"Ingestion Job{suffix} · {APP_NAME}",
            "Monitor real-time parsing, visual asset analysis, chunking, embedding, and indexing progress.",
        )
    stage_text = f" — stage: {stage}" if stage else ""
    return (
        f"{clean_name[:60]}{suffix} · Job Status · {APP_NAME}",
        f"Live ingestion tracker for '{clean_name}'{stage_text}.",
    )
