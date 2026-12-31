# Queriport Frontend

Responsive, mobile-first **Reflex** web application (`reflex>=0.12,<1`, installed `0.12.1.post1`) for Queriport. Built with Radix Themes (`jade` accent, `sage` grays, local variable **Space Grotesk**), Forest Ink (`#243E36`) / Signal Mint (`#B8F2C2`) / Midnight Forest (`#162921`) / Warm Paper (`#F4F3E8`) semantic tokens, the **TURN** logo mark, **Contour to Core** loading animation, Light/Dark/System themes, and end-user workflows for chat, document management, YouTube import, embeddable widgets, and preferences.

For the full repository overview, see [../README.md](../README.md). For the API and workers, see [../backend/README.md](../backend/README.md).

---

## Tech Stack & Configuration

- **Framework**: Reflex (`0.12.1.post1`) configured in `rxconfig.py` (`app_name="rag_studio"`, `frontend_port=3000`, `backend_port=8001`, `RadixThemesPlugin`, `SitemapPlugin` disabled).
- **HTTP client**: `httpx>=0.27,<1` (loop-scoped pooled `AsyncClient` with off-loop SSL context init).
- **Exports**: `reportlab>=4.2,<5` (PDF), `python-docx>=1.1,<2` (Word `.docx`), `Pillow>=12,<14` (images).
- **Styling**: `assets/custom.css` + local variable font `assets/fonts/SpaceGrotesk-VariableFont_wght.ttf` (zero external font CDN requests) + `assets/site.webmanifest` + approved `assets/brand/` TURN marks + top-right **Light / Dark / System** `theme_menu()`.

---

## Routes

Defined in `rag_studio/rag_studio.py` (static `/documents/*` routes are registered before dynamic `/documents/[document_id]`):

| Route | Page Module | Title | Auth | Purpose |
| --- | --- | --- | --- | --- |
| `/login` | `pages/login.py` | `Sign In · Queriport` | Public | Email/password login + Google & GitHub OAuth (official SVG marks) |
| `/signup` | `pages/signup.py` | `Sign Up · Queriport` | Public | Account creation + password visibility toggles + OAuth |
| `/auth/callback` | `pages/auth_callback.py` | `Signing In · Queriport` | Public | OAuth PKCE callback exchange |
| `/` | `pages/chat.py` | `Chat · Queriport` | Protected | Primary Chat Studio landing screen |
| `/chat` | `pages/chat.py` | `Chat · Queriport` | Protected | Chat Studio (same view as `/`) |
| `/documents` | `pages/documents.py` | `Knowledge Base · Queriport` | Protected | Active/Trash inventory, search, filters, `Use in chat` switch, `⋯` row menu |
| `/documents/upload` | `pages/document_upload.py` | `Upload Document · Queriport` | Protected | Clean file dropzone, image scan toggle, collapsed advanced options |
| `/documents/youtube` | `pages/document_youtube.py` | `YouTube Import · Queriport` | Protected | YouTube URL/ID input with live thumbnail preview |
| `/documents/jobs/[job_id]` | `pages/job_detail.py` | `Job Status · Queriport` | Protected | Live 6-stage ingestion tracker with background polling & retry |
| `/documents/[document_id]` | `pages/document_detail.py` | `Document Details · Queriport` | Protected | PDF/image/download preview, YouTube Video + Transcript tabs, `Use in chat` toggle |
| `/widgets` | `pages/widgets.py` | `Widgets · Queriport` | Protected | Embeddable chat widget list & management |
| `/widgets/new` | `pages/widgets.py` | `New Widget · Queriport` | Protected | Create an embeddable chat widget |
| `/widgets/[widget_id]` | `pages/widgets.py` | `Widget Builder · Queriport` | Protected | Configure, preview, customize, and publish embeddable widgets |
| `/settings` | `pages/settings.py` | `Settings · Queriport` | Protected | End-user Account, Chat & Reading Preferences, and Reset defaults |

OAuth sign-in must return to the same tab within ten minutes. Configure the Supabase redirect allowlist for the Studio origin and `/auth/callback` path and verify the returned URL preserves the `state` query parameter.

**Layout widths:** Auth cards (`/login`, `/signup`, `/auth/callback`) center at `440px`. All workspace pages under `app_shell` align to `max_width="1120px"` with responsive padding (`16px` / `20px` / `28px`). Chat uses a full-bleed shell with a centered `760px`–`780px` reading/composer column.

---

## Key Features

- **Chat Studio (`pages/chat.py`, `state.py`)**:
  - Resizable desktop sidebar (`210px`–`420px`), single-line truncated chat titles with full-title hover tooltips, pin/rename/duplicate/copy/delete via `⋯` menu, and a working mobile slide-out drawer.
  - **Smart Answer** (default) vs **Source Search** mode selector. Source Search renders matching passages directly inline as quoted Markdown.
  - Collapsed-by-default **Thought process** toggle with text-shimmer sweep and 3D step-rotate animation (no box/background around responses).
  - Collapsed-by-default **Referenced sources** cards grouped by unique file/video (not raw chunks) with a passages modal showing clean quoted text, page labels, copy buttons, and document links.
  - **Compact active composer** (`1 → 6 rows → scroll`, `Enter` sends, `Shift+Enter` newline) using a clean native `<textarea>`, `+` options menu (`Sources`, `Upload file`, `Import YouTube`), and searchable source picker modal.
  - **Zero-egress local link hovercards** — Hovering any `http`/`https` link in a response shows a local browser preview popover (hostname + URL, no external requests); clicking opens directly in a new tab (`target="_blank" rel="noopener noreferrer"`).
  - **Request dot rail & scroll buttons** — Left-side dot rail (desktop/tablet) with hover preview cards jumping to specific user turns, plus floating scroll-to-top / scroll-to-bottom buttons.
  - **Rich exports** — Export menu with **PDF**, **Word**, **Markdown**, and **Copy Markdown** (`export_utils.py`), rendering headings, lists, bold/italic/code, code blocks, wrapped tables, and images.
- **Knowledge Base & Ingestion (`pages/documents*.py`, `pages/job_detail.py`)**:
  - Active/Trash views, soft delete, restore, permanent purge confirmation dialogs, and per-document `Use in chat` toggle.
  - Live background job polling (`poll_job_loop`) with Cloudinary resume banner and retry button.
  - YouTube detail view with **Video** and **Transcript** tabs.
- **Settings (`pages/settings.py`)**:
  - Clean, non-technical controls for **Default response mode**, **Answer depth** (`Focused`/`Balanced`/`Thorough`), **Auto-select ready sources**, **Scan images & charts on upload**, and **Reset to default**.

---

## Project Structure

```text
frontend/
├── rxconfig.py                     # Reflex config, ports, theme plugin
├── requirements.txt                # Python dependencies
├── .env.example                    # Template for RAG_BACKEND_URL
├── assets/custom.css               # Typography, dark/light Markdown contrast, shimmer, composer & hovercard CSS
└── rag_studio/
    ├── rag_studio.py               # App entry point & route registration
    ├── state.py                    # Central AppState (auth, chats, documents, jobs, settings, exports)
    ├── api_client.py               # Pooled httpx client wrapping all backend endpoints
    ├── export_utils.py             # Markdown, PDF (ReportLab), and Word (python-docx) exporters
    ├── components/
    │   ├── layout.py               # App shell, resizable sidebar, mobile drawer, profile menu
    │   └── ui.py                   # Brand mark, theme_menu, thinking_accordion, badges, cards, headers
    └── pages/                      # Route page modules (listed above)
```

---

## Quick Start

```powershell
cd frontend
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
Copy-Item .env.example .env
# Edit .env if your backend is not running at http://127.0.0.1:8000

.venv\Scripts\reflex run
```

Open **http://localhost:3000**.

---

## Environment Variables & Browser `localStorage`

**Environment variables (`frontend/.env`, loaded via `rxconfig.py` `env_file=".env"`):**

| Variable | Default | Purpose |
| --- | --- | --- |
| `RAG_BACKEND_URL` | `http://127.0.0.1:8000` | Base URL for the FastAPI backend |
| `REFLEX_SECRET_KEY` | *(required in prod)* | Session signing key (min 32 bytes; comma-separated for rotation). Generate with `python -c "import secrets; print(secrets.token_hex(32))"`. Set directly as a platform env var in production. |

**Browser `localStorage` keys (`AppState`):**

| Key | Purpose |
| --- | --- |
| `rag_backend_url` | Editable backend URL stored client-side |
| `rag_pref_query_mode` | Default mode (`answers` or `retrieve`) |
| `rag_pref_answer_depth` | Answer depth (`3`, `5`, or `8`) |
| `rag_pref_auto_select_docs` | Auto-select ready sources on chat load |
| `rag_pref_process_images` | Default image/chart OCR toggle on upload |

Theme choice (`light` / `dark` / `system`) is persisted by Reflex's built-in `ColorModeContext`.

---

## Invariants

- **Silent token refresh** — `_ensure_authenticated()` and `_call_authed(fn)` call `POST /v1/auth/refresh` once on missing token or HTTP `401`, replay the request on success, or clear state and redirect to `/login` on failure.
- **No orphan empty chats** — Clicking **New Chat** resets to a blank canvas without creating a DB row (threads are created only on the first sent message), and `_cleanup_unused_empty_threads()` removes leftover 0-message threads on load and thread switch.
- **Loop-scoped HTTP pooling** — `api_client.py` caches one `httpx.AsyncClient` per event loop via `WeakKeyDictionary` and creates its `certifi` SSL context off-loop (`asyncio.to_thread`) to avoid blocking Reflex's event loop.
- **Citations collapsed by default** — `show_citations` always starts `False` until the user clicks **`N sources ▾`**.
- **Consistent navigation & hover contrast** — Dropdown menu items use neutral hover colors in both Light and Dark themes; interactive controls show `cursor: pointer`, and disabled controls show `cursor: not-allowed`.
- **Static routes before dynamic routes** — `/documents/upload`, `/documents/youtube`, and `/documents/jobs/[job_id]` are registered before `/documents/[document_id]` in `rag_studio.py`.

---

## Side Effects

- Calls backend HTTP endpoints (no client-side HTTP caching or transport retries).
- Keeps tokens and PKCE data in private Reflex state for the current tab. A new tab or expired Reflex session may require signing in again. Browser storage retains UI preferences.
- Stages uploads in a private process-local temporary directory. Image and PDF preview links are bearer capabilities valid for up to ten minutes. Route staging and preview requests to the same worker and set the public Reflex API URL.
- Runs client-side delegated DOM listeners for `Enter`-to-send, textarea auto-grow, and zero-egress local link hovercards (no external favicon or screenshot requests).
- Triggers browser file downloads for PDF, Word, and Markdown exports, and writes to clipboard on copy actions.

---

## Verification & Build

Compile check (fast dry verification):

```powershell
cd frontend
.venv\Scripts\reflex compile --dry
```

Full compile:

```powershell
.venv\Scripts\reflex compile
```

Production static/frontend export:

```powershell
.venv\Scripts\reflex export
```
