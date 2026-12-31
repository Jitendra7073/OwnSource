# Frontend & Embeddable Widget Code Review

**Repository:** `d:\Learning sources\RAG System`  
**Scope:** `frontend/` (excluding `node_modules`, `.web`, `__pycache__`, `.venv`, and live `.env`) + `backend/static/widget/` (with read-only backend verification of `widget_public.py`, `auth.py`, `app.py`, `dependencies.py`, `widget_security.py`, `widgets.py`).  
**Stack verified on disk:** Reflex `0.12.1.post1`, React `19.3.1`, React Router `8.5.5`, Vite `8.3.8`, Radix Themes `3.3.0`, `socket.io-client` `4.8.4`.

---

## 1. Executive Summary & Production Blockers Table

### Bottom Line
The dashboard is **not** Server-Side Rendered (SSR) and **not** Static Site Generated (SSG). It compiles to a **Client-Side Rendered (CSR) Single-Page Application (SPA)** (`frontend/.web/react-router.config.js`: `"ssr": false`) backed by a stateful Python WebSocket server (`/_event` via Socket.IO). All authenticated user data, **including Supabase JWTs, refresh tokens, PKCE verifiers, and plaintext login/signup passwords**, flows through Reflex's WebSocket state and `localStorage` instead of `HttpOnly` cookies.

Two architectural choices create immediate security and performance failures under real traffic:
1. **Sensitive token & file exposure**: `access_token`, `refresh_token`, and `pending_code_verifier` sit in JavaScript-readable `localStorage` (`state.py:L880-L892`), passwords round-trip through Python state in plaintext (`state.py:L904-L908`), and staged user uploads are served on Reflex's **unauthenticated** `/_upload` static mount with no TTL cleanup and no wipe on logout (`state.py:L3079-L3170`, `reflex_components_core/plugin.py:L72-L76`).
2. **State/re-render amplification**: `AppState` holds **207 public serialized variables and 51 `@rx.var` computed properties** (zero backend-only `_private` vars). `_typewriter_reveal` mutates `active_messages` roughly every 18 ms (`state.py:L4262-L4301`), cascading full-array recomputation and WebSocket JSON deltas for `active_messages`, `display_messages`, and `request_markers`, and triggering full `ReactMarkdown` + KaTeX + Prism re-renders on every frame.

### Severity Summary

| Severity | Count | Summary |
| --- | :---: | --- |
| **Blocker** | **9 unique** (`18` file entries) | Auth tokens in `localStorage` bypassing backend `HttpOnly` cookies; unauthenticated persistent `/_upload/staged/*` file exposure; plaintext passwords synced via WebSocket; `rx.call_script` unescaped string interpolation (`chat.py:L646`); broken double-toggle source picker checkbox (`chat.py:L297,L328`); widget `⋯` Retry menu duplicates user message & desyncs server (`widget.js:L798-L807`); `100vh` breaking mobile viewport/keyboard across the entire app; full-RAM blocking file reads in async handlers (`state.py:L3224,L3458`); `_typewriter_reveal` O(N) WebSocket delta storm + full Markdown re-parse every 18 ms (`state.py:L4262-L4301`). |
| **Major** | **140 file entries** | OAuth missing `state` parameter + `http://` allowed; unbounded `_REFRESH_LOCKS` leak; `debounced_docs_search` silently breaks on 401; sequential loops in bulk classification, widget detail load, and empty-thread cleanup; `207`-var monolithic `AppState` and `116`-var `WidgetState` with zero private vars; `rx.foreach` index keys (`13` in chat, `8` in docs); missing `target="_blank" rel="noopener noreferrer"` on Markdown links until pointer/click; heavy 4-font widget iframe load; undefined CSS var `--wgt-bot-text`; hovercard JS/CSS width mismatch (320 vs 340 px); `.wgt-more-menu` clipping; sub-44 px touch targets across app & widget; `resize: horizontal` sidebar; no SRI on `loader.js`; inconsistent `persistence` default (`memory` vs `local`); `widget.js` SSE multi-line `data:` bug & O(N²) streaming Markdown rebuilds; `widget.js` missing table/image rendering; `export_utils.py` silent image drops, `CJK` word-wrap mid-word breaks, Latin-1 font glyph corruption, equal-width table overflow; `widgets.py` controlled numeric inputs swallowing empty string; per-keystroke `postMessage` + `setTimeout` floods in preview sync; `Context Scope` stale copy; `auth_callback.py` referrer leak; `document_upload.py` unsandboxed PDF iframe + double `addEvents` in `stop_propagation`. |
| **Nit** | **29 file entries** | Dead `rx.cond(is_perm, "solid", "solid")` (`documents.py:L174`); `rx.html` for static SVG logos (`ui.py:L11`, `login.py:L65`); unused `csrf_token` param in `api_client.py`; `api_client.py` `422` message formatting assumes dict items; `ParagraphStyle` recreated per bullet in `export_utils.py`; DNS-rebinding TOCTOU window in `export_utils.py`; `custom.css` missing `prefers-reduced-motion` on shimmer/bounce/caret/dot-rail animations; `widget.css` missing `prefers-reduced-motion`; `widget.js` `postToParent` uses `"*"` for pre-init error; `widget.js` `appendInline` regex gaps; `meta.py` overwrites `document.title` without checking route; `document_detail.py` `min_width="140px"` crowding; duplicate/unused `handle_document_upload` dead code (`state.py:L3331-L3421`). |

### Production Blockers Table

| ID | Severity | File & Lines | Defect | Concrete Impact | Fix Direction |
| --- | :---: | --- | --- | --- | --- |
| **B1** | Blocker | `frontend/rag_studio/state.py:L880-L892` | `access_token`, `refresh_token`, and `pending_code_verifier` stored in `rx.LocalStorage` (and mirrored into Reflex WebSocket state). | Any XSS, browser extension, or compromised third-party script steals long-lived Supabase credentials. Backend's `HttpOnly` cookie + CSRF setup (`backend/api/routes/auth.py:L173-L199`) is completely bypassed. | Move auth session handling to server-side backend-only private state (`_access_token` / `_refresh_token` backed by Reflex server session store or Redis) or `HttpOnly; Secure; SameSite=Lax` cookies; remove tokens from `rx.LocalStorage` and public state vars. |
| **B2** | Blocker | `frontend/rag_studio/state.py:L3079-L3170`, `L1172-L1263`; `reflex_components_core/plugin.py:L72-L76` | Staged user uploads written to `rx.get_upload_dir()/staged/<uuid><ext>` and served via Reflex's unauthenticated `StaticFiles` `/_upload` mount. No TTL sweep and no cleanup inside `_clear_session_and_workspace()`. | Confidential user PDFs/DOCX/images remain on disk indefinitely after logout or tab close and are downloadable by anyone with the URL (no session check). | Replace `/_upload` staging with an authenticated backend endpoint or signed short-lived URL, add a periodic TTL sweeper matching `_cleanup_stale_pending_uploads`, and call `_clear_all_staged_uploads()` inside `_clear_session_and_workspace()` and `sign_out()`. |
| **B3** | Blocker | `frontend/rag_studio/state.py:L904-L908`, `L1680-L1697`; `login.py:L164-L202`; `signup.py:L55-L115` | `login_password`, `signup_password`, and `signup_confirm_password` are public Reflex state fields updated on every keystroke (`on_change`). | Plaintext password characters travel over WebSocket `/_event` frames on every keypress, are echoed back in state deltas, appear in browser DevTools WS logs, and sit in Python state RAM/logs until submit. | Wrap login/signup fields in `rx.form` and read values once on `on_submit` (uncontrolled inputs), or authenticate via standard HTTPS `POST` fetch directly to FastAPI setting `HttpOnly` cookies. |
| **B4** | Blocker | `frontend/rag_studio/pages/chat.py:L645-L647` | Raw JS string interpolation inside `rx.call_script`: `"document.getElementById('rag-msg-" + marker.msg_id + "')?.scrollIntoView(...)"`. Compiled JSX executes this via `new Function(...)` / `eval()` (`state.js`). | If `msg_id` ever contains `'`, `\`, or JS payload (e.g., corrupted DB record or upstream bug), it executes arbitrary JavaScript on the authenticated studio origin (DOM XSS → steals `localStorage` JWTs). | Pass `msg_id` via `json.dumps` or use a delegated JS click listener reading a `data-target-msg-id` attribute so untrusted strings never enter `eval()`. |
| **B5** | Blocker | `frontend/rag_studio/pages/chat.py:L296-L330` | `_source_picker_row` attaches `AppState.toggle_doc_selection(doc.id)` to **both** `rx.checkbox(on_change=...)` and the parent `rx.hstack(on_click=...)` with no `stop_propagation`. | Clicking directly on the checkbox fires `toggle_doc_selection` twice in one click, immediately reverting the toggle and making the checkbox appear broken. | Stop event propagation on the checkbox wrapper or make the entire row a single `<label>` wrapping the checkbox with only `on_change` handling state. |
| **B6** | Blocker | `backend/static/widget/widget.js:L798-L807` | Assistant `⋯` menu `Retry` slices `state.messages = state.messages.slice(0, msgIdx)` (keeping the original user message at index `msgIdx - 1`) and then calls `submitMessage(q)`, which pushes a **second copy** of the user message. It also never calls any backend rewind/truncate endpoint. | Duplicated user bubbles in the UI during the session and duplicated/divergent conversation history in Postgres on page reload. | Strip the trailing user message (`slice(0, lastUserIdx)`) before calling `submitMessage(q)`, and add/call a server rewind endpoint so DB state stays consistent. |
| **B7** | Blocker | `layout.py:L811,L898,L908,L916`; `chat.py:L1523`; `custom.css:L117`; `widgets.py:L1341`; `login.py:L226`; `signup.py:L145`; `auth_callback.py:L105` | App uses hardcoded `height: 100vh` / `min-height: 100vh` everywhere (only `loader.js:L158` uses `100dvh`). | On iOS Safari and Android Chrome (dynamic address bar + soft keyboard), `100vh` exceeds the visible viewport by 50–300 px, clipping the chat composer, bottom dialogs, and mobile preview drawer off-screen. | Replace `100vh` with `100dvh` (keeping `100vh` immediately before as fallback for older browsers) and add `env(safe-area-inset-bottom)` padding to the composer and mobile drawer. |
| **B8** | Blocker | `frontend/rag_studio/state.py:L3224`, `L3458` | `disk_path.read_bytes()` in `submit_staged_uploads` and `tmp_path.read_bytes()` in `confirm_oversize_upload` perform synchronous blocking disk I/O reading up to **50 MiB** directly into Python RAM inside `async def` handlers. | Freezes the Reflex ASGI event loop for all connected users during disk read and allocates 50–100+ MB RAM per concurrent upload (easy OOM crash with a few users uploading large PDFs). | Wrap reads in `asyncio.to_thread` or stream files to FastAPI using `httpx` async streaming generator / file handle (`open(path, "rb")` inside threadpool) instead of materializing full byte arrays in state workers. |
| **B9** | Blocker | `frontend/rag_studio/state.py:L4262-L4301` | `_typewriter_reveal` runs a loop yielding every `0.018s` (~55 Hz) for up to ~110 frames, cloning the entire `self.active_messages` list on every tick. Both `display_messages` (`L1503`) and `request_markers` (`L1571`) depend on `active_messages`. | Every 18 ms tick forces Python to rebuild, serialize, and send **3 full message-list copies** (including all citation excerpts, sources, and assets) over the WebSocket, and forces React to re-run `ReactMarkdown` + KaTeX + Prism across the message list. | Stream chunks on the client (or send only the delta token string for the active message via a separate lightweight field like `streaming_text` / `streaming_msg_id`), throttle to 10–15 Hz (65–100 ms), or remove synthetic server-side typewriter sleeping altogether (the backend already buffered the full answer!). |

---

## 2. Rendering Architecture (SSR vs SSG vs CSR/SPA) & Data-to-DOM Pipeline

### Actual Rendering Mode Verified From `.web`
RAG Studio runs as a **Client-Side Rendered (CSR) Single-Page Application (SPA)** using React Router v8 (`framework`/Vite build) with SSR explicitly turned off:
- `frontend/.web/react-router.config.js`:
  ```js
  export default {"basename": "/", "future": {"unstable_optimizeDeps": true}, "ssr": false};
  ```
- **Initial HTML (`frontend/.web/app/_document.js`)**: Serves a near-empty HTML shell containing `<link>` tags (favicon, Google Fonts `Plus Jakarta Sans`), an inline blocking theme script (reads `localStorage.getItem("theme")` and toggles `light`/`dark` class on `<html>` to prevent flash), `<Meta />`, `<Links />`, and `<Scripts />`. **No route HTML content (chat, docs, login form, etc.) is pre-rendered on the server** — crawlers and slow connections see a blank page until JS downloads, parses, and mounts.
- **Hydration / Boot (`frontend/.web/app/entry.client.js`)**: Calls `hydrateRoot(document, createElement(HydratedRouter))` inside `startTransition`, initializes `StateProvider` with `initialState` (`frontend/.web/utils/context.jsx` — **18,115 bytes** of default empty state schema for 393 total fields), and opens a Socket.IO WebSocket (`/_event` using `socket.io-client` `4.8.4`).
- **Route Navigation (`frontend/.web/app/routes.js`)**: Client-side transitions via React Router `flatRoutes`. Each route module in `.web/app/routes/` is a separate compiled JS file (e.g., `[widgets].$[widget_id]._index.jsx` = `201 KB`, `[chat]._index.jsx` = `121 KB`, `[documents].$[document_id]._index.jsx` = `106 KB`). Navigating triggers the page's `on_load` event over Socket.IO, which fetches data in Python via `httpx` and pushes state deltas back.
- **Note on Embeddable Widget**: Unlike the dashboard, the widget (`/widget/v1/frame/{public_id}` and `/widget/v1/preview`) **is server-rendered minimal HTML** from FastAPI (`backend/api/routes/widget_public.py:L238-L263`) loading vanilla `widget.css` (16.3 KB) and `widget.js` (56.3 KB) with zero framework overhead and strict `script-src 'self'` CSP.

### Step-by-Step Data-to-DOM Pipeline

```mermaid
flowchart LR
  U["Browser Event (click / input)"] -->|"Socket.IO /_event JSON"| R["Reflex Backend (Python ASGI, port 8001)"]
  R -->|"httpx AsyncClient (Bearer JWT)"| API["FastAPI Backend (port 8000)"]
  API -->|"JSON response"| R
  R -->|"Mutate AppState / WidgetState"| D["Dirty Var + @rx.var Recompute"]
  D -->|"JSON State Delta over WebSocket"| S["React Store (applyDelta in state.js)"]
  S -->|"useStateContext(state, fields)"| V["React 19 Virtual DOM Diff"]
  V -->|"Patch nodes"| DOM["Real Browser DOM Mutation"]
```

1. **Event capture**: A click or keystroke (e.g., typing in `rx.el.textarea` bound to `AppState.set_chat_input` at `chat.py:L498-L505`) dispatches a `ReflexEvent` over the persistent Socket.IO WebSocket to `backend_port=8001` (`rxconfig.py:L8`). **Every single character typed** in login, signup, chat composer, document search, widget name, subtitle, and welcome message hits Python over the network and waits for a delta round-trip.
2. **Backend execution**: Reflex deserializes the session state, runs the event handler in Python (holding an exclusive state lock unless `@rx.event(background=True)`), and calls FastAPI (`httpx.AsyncClient`, `api_client.py:L106-L120`).
3. **Computed var invalidation**: In Reflex `0.12.1.post1`, `@rx.var` defaults to `cache=True, auto_deps=True` (verified via `inspect.signature(rx.var)`). **Zero** `@rx.var` methods declare explicit `deps`, and **zero** backend-only `_private` vars exist in either state class.
4. **Delta serialization**: Only mutated fields + invalidated `@rx.var` outputs are serialized to JSON and sent back over `/_event`.
5. **Client apply & subscription**: `applyDelta` updates the external store (`state.js`). Reflex `0.12` generates field-scoped `useStateContext(stateName, ["field_rx_state_"])` hooks (`chat.jsx`: 97 subscriptions; `widgets.jsx`: 206 subscriptions), which limits full-page re-renders **better** than pre-0.12 Reflex — **but** list-level subscriptions (`active_messages`, `display_messages`, `request_markers`, `filtered_documents`, `visible_sidebar_widgets`) still re-render the entire list component on any single item edit because `rx.foreach` compiles to `.map(...)` keyed by array index (`key: index_...`), not item `id`.
6. **DOM mutation**: React 19 diffs the virtual tree and patches the DOM. For `rx.markdown`, any change to `msg.content` re-runs the entire unified/remark/rehype pipeline (`remarkMath`, `remarkGfm`, `rehypeRaw`, `rehypeSanitize`, `rehypeKatex`, `rehypeUnwrapImages`, `SyntaxHighlighter`).

### State & Re-render Bottlenecks

| Bottleneck | Evidence | Measured Impact |
| --- | --- | --- |
| **Monolithic `AppState`** | `state.py` = **4,599 lines**, **207 public vars**, **51 `@rx.var`**, **0 private `_vars`**. `WidgetState` = **1,582 lines**, **116 public vars**, **9 `@rx.var`**, **0 private `_vars`**. | Initial `context.jsx` ships `12,148 B` for `AppState` + `4,668 B` for `WidgetState` on every page including `/login`. Any single-session state mutation locks `AppState` exclusively during non-background handlers (even unrelated UI clicks like toggling a dropdown wait behind `await`ed HTTP calls if `yield` is omitted). |
| **No private `_vars` for internal/sensitive data** | `AST` check confirmed `private: []` in both `AppState` and `WidgetState`. | Internal fields (`poll_generation`, `bulk_poll_generation`, `docs_search_generation`, `sidebar_bootstrap_inflight`, `skip_typing_flag`, `bulk_reported_terminal_ids`, `bulk_refreshed_cleanup_ids`, `bulk_confirm_idempotency_key`, `oversize_token`, `active_selection_token`, `trash_selection_token`, `backend_env_snippet`, `supported_formats_text`) are all serialized to the browser unnecessarily. |
| **Duplicate message arrays on every tick** | `active_messages` + `display_messages` (`state.py:L1503`) + `request_markers` (`state.py:L1571`). | `_typewriter_reveal` (`state.py:L4262-L4301`) fires every `18 ms`, cloning `active_messages` and forcing `display_messages` and `request_markers` to recompute and re-send **all** messages (with nested citations/sources/assets) over WS on every tick. |
| **Unkeyed `rx.foreach` lists** | Compiled `chat.jsx`: **13** `key: index_...`, **0** `key: item.id`. Compiled `documents.jsx`: **8** `key: index_...`. | Prepending/reordering pinned threads, deleting rows, or inserting day dividers forces React to tear down and re-mount wrong DOM rows (loses focus, resets scroll/hover states, restarts CSS enter animations). |
| **Server-roundtrip controlled inputs** | `chat_input`, `login_email`, `login_password`, `signup_*`, `source_search`, `chat_search`, `display_name`, `subtitle`, `welcome_message`, `starters_text`, `branding_text` all use Reflex `on_change` handlers hitting Python. | Typing latency = RTT + WebSocket overhead + Python state lock. On `widgets.py`, every keystroke in Appearance also executes `_preview_sync_script()` (`widget_state.py:L417-L437`), spawning `send()`, `setTimeout(send, 300)`, and `setTimeout(send, 900)` per keypress. |
| **Heavy background polling loops** | `poll_bulk_operations_loop` (every ~1 s, `state.py:L2617`), `poll_docs_loop` (every ≥3 s, `state.py:L2814`), `poll_job_loop` (every 1–10 s, `state.py:L3738`). | Each loop calls `list_documents` + `document_summary` over HTTP on every tick even when the browser tab is hidden/backgrounded (no `document.visibilityState` pause). On `poll_bulk_operations_loop`, there is no jittered idle backoff when active ops stay queued long. |
| **Sequential backend waterfalls** | `on_widget_detail_load` (`widget_state.py:L645-L680`) runs 5 sequential calls; `_cleanup_unused_empty_threads` (`state.py:L4051`) deletes threads in a serial `for` loop; `bulk_set_selected_classification` (`widget_state.py:L1311`) PATCHes docs one-by-one. | Page load times scale linearly with latency (`5 × RTT` on widget detail; `N × RTT` on bulk classification of `N` documents). |
| **Duplicate `app_components` weight** | `.web/app_components/rag_studio/pages/widgets.jsx` = **466 KB**, `chat.jsx` = **179 KB** (generated JS source before minify). | Large parse/compile time on initial load of `/widgets/[id]` and `/chat`. |
| **Dead/double data on `on_chat_load`** | `state.py:L4003-L4038` calls `list_documents(limit=100)` **and** `document_summary()`, storing `all_docs` into **both** `chat_source_options` (up to 100 items) and `documents` (20 items) inside public state. | Duplicates up to 20 full `DocumentItem` JSON objects in client state and WS deltas. |

### Concrete Plan to Make the App Lighter & Faster

#### 1. Dependency & Bundle Audit (`frontend/reflex.lock/package.json` & `frontend/requirements.txt`)
Disk sizes inside `frontend/.web/node_modules`:

| Package | Disk Size | Used By | Recommendation |
| --- | :---: | --- | --- |
| `lucide-react` `1.26.0` | `29.44 MB` | Icons (auto tree-shaken in Vite prod build, slow dev cold start) | Keep, ensure Vite prod build tree-shakes; avoid dynamic icon lookup maps. |
| `@radix-ui/themes` `3.3.0` | `4.68 MB` | Entire UI system | Keep (core dependency). |
| `katex` `0.16` + `rehype-katex` | `3.87 MB` | `rx.markdown` math (`chat.jsx` imports `katex/dist/katex.min.css` unconditionally) | Lazy-load KaTeX CSS/plugin only when a message contains `$`/`$$`, or disable math plugins if RAG answers do not emit LaTeX. |
| `react-syntax-highlighter` `16.1.2` | `2.09 MB` | `rx.markdown` code blocks (`PrismAsyncLight`) | Already async-light; ensure unused themes (`oneLight` and `oneDark` both imported) load conditionally. |
| `dompurify` `3.5.1` | `1.57 MB` | Imported in `widgets.jsx` solely for `rx.html(WidgetState.embed_highlighted_html)` | Replace `rx.html(highlight_code_vscode(...))` with pure Reflex/React components (`rx.foreach` or `rx.code_block`) or native syntax highlighter — removes `dompurify` completely from `/widgets`. |
| `socket.io-client` `4.8.4` | `1.34 MB` | Reflex event transport | Required by Reflex. |
| `react-dropzone`, `vaul`, `sonner`, `react-helmet`, `react-debounce-input` | `~0.6 MB` | Upload, mobile drawer, toasts, head tags | Required by Reflex built-ins. |

`frontend/requirements.txt`: Lean Python footprint (`reflex`, `httpx`, `python-dotenv`, `python-docx`, `reportlab`, `Pillow`). `python-docx` and `reportlab` are already lazy-imported inside `export_utils.py`. Note: `Pillow` is pinned `>=12,<14` (`requirements.txt:L6`) while `README.md:L13` still says `Pillow>=10` (doc drift).

#### 2. Prioritized Performance Action Plan
1. **Split `AppState` into domain substates** (`AuthState`, `ChatState`, `DocumentsState`, `UploadState`, `JobState`, `SettingsState`) — cuts state lock contention, shrinks WS schema per page, and removes 200+ unused fields from unrelated routes.
2. **Prefix non-UI fields with `_` (Reflex backend-only vars)** or move ephemeral tokens (`poll_generation`, `bulk_poll_generation`, `docs_search_generation`, `sidebar_bootstrap_inflight`, `skip_typing_flag`, `bulk_confirm_idempotency_key`, `oversize_token`, `active_selection_token`, `trash_selection_token`) out of public state.
3. **Eliminate server-driven typewriter sleeping** (`state.py:L4262-L4301`): either render instantly, stream genuine SSE tokens from FastAPI into a single lightweight `streaming_buffer` var throttled at 100 ms, or animate reveal purely in CSS/JS on the client. Cuts WS traffic on a chat turn by >95%.
4. **Stop re-sending full citation/source payloads for unchanged messages**: store messages once and separate `active_message_meta` / `streaming_delta`, and keep `display_messages` grouping lightweight without cloning nested `sources`/`excerpts`.
5. **Debounce uncontrolled inputs on client** (use `rx.el.input` / `rx.form` `on_submit` or `debounce_timeout` on `rx.debounce_input` for `chat_search`, `docs_search`, `source_search`, and Appearance fields) so Python isn't hit on every keypress.
6. **Parallelize waterfalls**: wrap the 5 calls in `on_widget_detail_load` with `asyncio.gather`; add a batch backend endpoint for `bulk_set_selected_classification` and batch thread delete for `_cleanup_unused_empty_threads`.
7. **Widget iframe font diet (`widget_public.py:L254`)**: currently loads **4 Google Font families** (`DM Sans`, `Inter`, `Plus Jakarta Sans`, `Roboto`, 15+ weights) inside **every** embedded widget iframe on third-party sites. Load **only** the single font configured in `config.appearance.font_family` (and skip Google Fonts entirely for `system`, `georgia`, `mono`).
8. **Pause polling when tab is hidden**: stop `poll_docs_loop`, `poll_job_loop`, and `poll_bulk_operations_loop` when `document.visibilityState === "hidden"` or user navigates away.
9. **Enable Vite gzip/Brotli pre-compression & long-term immutable caching** for hashed JS/CSS assets (`compress-static.js` exists in `.web` — verify deployment serves `.br`/`.gz` and `Cache-Control: public, max-age=31536000, immutable`).
10. **SSR / SSG trade-offs in Reflex**: Turning on SSR for `/login` and `/signup` is possible in React Router/Reflex, **but** authenticated dashboard routes (`/chat`, `/documents`, `/widgets`) gain almost nothing from SSR because their data lives behind Supabase tokens and requires WebSocket hydration anyway. Keep dashboard CSR, **add** a minimal lightweight static landing/skeleton fallback inside `_document.js`, and move auth to cookies so the browser doesn't block waiting for JS → WS → `auth_me()` before painting.

---

## 3. Component-by-Component & Page-by-Page Rendering + DOM Review

### `frontend/rxconfig.py` (`22` lines)
- **Role**: Configures Reflex ports (`3000`/`8001`), `.env` loading, Radix theme (`orange`/`sand`), disables `SitemapPlugin`.
- **Findings**:
  - **Major (`L4-L21`)**: No `cors_allowed_origins` explicitly configured for production; relies on Reflex defaults (`_cors_options()` returns `None` = same-origin only when unset, or wide-open `["*"]` headers/methods with `allow_credentials=True` if configured). Verify production proxy routes `/_event` and `/_upload` same-origin.
  - **Major (`L12`)**: Hardcodes `appearance="light"` at build time; users with dark preference rely on `_document.js` inline script to swap class before paint. Works on reload, but Reflex `ColorModeContext` hydration must agree or first frame flashes.

### `frontend/rag_studio/rag_studio.py` (`216` lines)
- **Role**: Instantiates `rx.App`, registers Google Font `<link>`, favicon, and 14 routes.
- **Findings**:
  - **Major (`L32-L35`)**: Loads 5 weights (`400;500;600;700;800`) of `Plus Jakarta Sans` from `fonts.googleapis.com` externally (render-blocking stylesheet, third-party IP leakage on every page load). Self-host variable WOFF2 under `assets/fonts/` for zero external round-trip and GDPR/CSP hygiene.
  - **Nit (`L25-L27`)**: `apple-touch-icon` points to `/favicon.svg` — iOS Safari ignores SVG for `apple-touch-icon` and requires a `180x180` PNG.
  - **Nit (`L10-L216`)**: No custom `404` page registered; Reflex falls back to default bare `[404]._index.jsx` (`368 B`).

### `frontend/rag_studio/meta.py` (`131` lines)
- **Role**: Generates SEO/OG metadata dicts and emits `rx.call_script` for dynamic `document.title` and `history.replaceState`.
- **Findings**:
  - **Major (`L18-L30`)**: `og:image` and `twitter:image` use relative `/favicon.svg`; social scrapers (Slack, X, LinkedIn) require an absolute `https://` URL and do not render SVG social preview images.
  - **Major (`L58-L68`)**: `sync_browser_url` uses `window.location.search` verbatim when replacing path — if someone opened `/chat?doc=<id>` and clicks **New Chat**, the stale `?doc=` query persists in the URL bar.
  - **Nit (`L33-L55`)**: Uses `json.dumps` properly (XSS-safe), though `sync_browser_meta` runs over WebSocket `eval()` instead of a client `<title>` / `react-helmet` tag.

### `frontend/rag_studio/api_client.py` (`660` lines)
- **Role**: Pooled loop-scoped `httpx.AsyncClient` wrapping every FastAPI endpoint.
- **Findings**:
  - **Major (`L106-L120`)**: `_LOOP_CLIENTS` stores an `httpx.AsyncClient` per event loop using `WeakKeyDictionary`, but clients are **never explicitly closed** (`await client.aclose()`) on shutdown, leaking sockets in worker restarts. Also no `event_loop` / pool-limit retry config and `max_keepalive_connections=20` across all users on a single process.
  - **Major (`L173-L174`)**: `except Exception as exc: return ApiResult(..., error=f"Network error: {exc}")` forwards raw Python exception strings (internal hostnames, TLS paths, proxy errors) directly to browser error banners.
  - **Major (`L58-L71`)**: `_friendly_error` falls back to `response.text[:240]`, which can echo raw backend HTML/tracebacks into the UI if an upstream proxy returns a 502 HTML page.
  - **Major (`L445`, `L488`)**: `timeout=180.0` (upload) and `timeout=130.0` (ask) hold Python coroutines open for 2–3 minutes; with Reflex's single-session state lock if not yielded cleanly, UI actions appear frozen.
  - **Nit (`L63-L64`)**: `str(item.get("msg", item))` crashes with `AttributeError` if FastAPI `detail` is a list of strings instead of dicts.
  - **Nit (`L129-L142`)**: `csrf_token` parameter and `X-CSRF-Token` header logic are completely unused dead code across the entire frontend.

### `frontend/rag_studio/export_utils.py` (`499` lines)
- **Role**: Parses Markdown into PDF (`reportlab`), Word (`.docx`), and Markdown (`.md`) byte buffers.
- **Findings**:
  - **Major (`L265`)**: `body_style` sets `wordWrap="CJK"`, which forces ReportLab to wrap English text mid-word inside paragraphs and lists instead of at whitespace boundaries.
  - **Major (`L248-L280`, `L413-L499`)**: ReportLab uses built-in `Helvetica` and `Courier` (WinAnsi/Latin-1 only). Any Unicode emoji, CJK, Hindi, Arabic, Greek math symbol, or typographic dash renders as black squares (`■`).
  - **Major (`L338-L341`)**: PDF table columns divide width equally (`col_w = content_width / col_count`). A 6+ column table or long URL column crushes text into 1-char vertical strips or overflows the table border.
  - **Major (`L362-L375`, `L486-L491`)**: Because `ALLOW_EXPORT_REMOTE_IMAGES` defaults to `false`, `_fetch_image_bytes` returns `None` and **silently drops every image** from exported PDF and DOCX files with no fallback `[Image: alt]` text.
  - **Major (`L27-L119`)**: `_parse_blocks` misses nested lists, multi-line blockquotes (`>`), horizontal rules (`---`), inline links (`[text](url)` render raw brackets/URLs), HTML entities, and fenced code blocks without a closing ```` ``` ```` (swallows the entire remainder of the message!).
  - **Major (`L185-L202`)**: `export_markdown_bytes` and `export_docx_bytes` rely on the backend-returned `m.content` verbatim; no sanitization of zero-width/control characters (ReportLab crashes on certain control bytes `<0x20` inside `Paragraph`).
  - **Nit (`L307-L309`)**: Instantiates a brand-new `ParagraphStyle("ListItem", ...)` object inside the loop for every single list item.
  - **Nit (`L122-L162`)**: `_is_public_https_url` resolves DNS separately from `opener.open(url)`, creating a classic DNS-rebinding TOCTOU window when `ALLOW_EXPORT_REMOTE_IMAGES=true`. (Mitigated today only by the env var defaulting to `false`.)
  - **Note on CSV injection**: No CSV export exists in `export_utils.py`.

### `frontend/rag_studio/state.py` (`4,599` lines)
- **Role**: Single monolithic state class handling auth, settings, documents, bulk ops, uploads, YouTube, jobs, chat, exports.
- **Re-render triggers**: Any change to any of `207` public fields sends a WS delta; `active_messages` mutations invalidate `display_messages` and `request_markers`; `documents` + `active_selected_ids` / `trash_selected_ids` mutations invalidate 11 bulk `@rx.var`s.
- **Findings**:
  - **Blocker (`L880-L892`)**: Tokens (`access_token`, `refresh_token`, `pending_code_verifier`) in `rx.LocalStorage`. (See **B1**.)
  - **Blocker (`L904-L908`)**: Plaintext passwords in public state. (See **B3**.)
  - **Blocker (`L3079-L3170`, `L1172-L1263`)**: Unauthenticated staged upload files, no TTL sweep, never wiped on logout. (See **B2**.)
  - **Blocker (`L3224`, `L3458`)**: Blocking `read_bytes()` of up to 50 MiB in async handlers. (See **B8**.)
  - **Blocker (`L4262-L4301`)**: `_typewriter_reveal` 18 ms full-array WS delta storm. (See **B9**.)
  - **Major (`L174-L179`)**: `_REFRESH_LOCKS: dict[str, asyncio.Lock]` never evicts expired session keys — unbounded memory leak in long-running servers.
  - **Major (`L1788-L1817`)**: `debounced_docs_search` calls `RagBackendClient(DEFAULT_BACKEND_URL, token)` directly with no 401 token refresh (`elif not res.ok and res.status_code != 401:`). Once the JWT expires, Knowledge Base search silently stops returning results.
  - **Major (`L2093-L2142`)**: OAuth PKCE flow issues no `state` CSRF parameter, accepts `http://` `authorize_url` (`L2104`), and falls back `provider = self.pending_oauth_provider or "google"` (`L2120`) if `localStorage` is wiped or the callback opens in another tab.
  - **Major (`L2617-L2752`, `L2814-L2876`, `L3738-L3793`)**: Background polling loops do not check tab visibility, can pile up if `poll_bulk_operations_loop` runs simultaneously with `poll_docs_loop`, and on `poll_bulk_operations_loop:L2644` the 401 refresh branch skips `_get_refresh_lock` (can race with `_try_refresh_tokens` and invalidate rotating refresh tokens!). Same lockless refresh race exists in `poll_docs_loop:L2843` and `poll_job_loop:L3752`!
  - **Major (`L4051-L4066`)**: `_cleanup_unused_empty_threads` loops serially `DELETE /v1/chats/{tid}` on every chat load and every thread switch.
  - **Major (`L4001`, `L4076`)**: Hardcodes `self.query_mode = "answers"` on `on_chat_load` and `new_chat`, **overriding** the user's saved `default_query_mode` preference (`pref_query_mode` from `/settings`)!
  - **Major (`L4451`)**: Error message reads `"Select at least one ready, enabled document in Context Scope."` — stale UI label (the UI calls it `Sources`).
  - **Major (`L1944-L1953`)**: `copy_message_text` is `@rx.event(background=True)` and sleeps `1.8s` holding a server task per copy click just to reset a checkmark icon; purely client-side JS timeout belongs in the browser.
  - **Major (`L2889-L2911`)**: `toggle_document_retrieval` rebuilds `DocumentItem` manually and **omits `is_selected`**, resetting selection highlight on non-filtered views (masked only because `filtered_documents` recomputes it), and **does not update `chat_source_options`** — so pausing a document on `/documents` leaves stale selection state until reload.
  - **Major (`L3207-L3272`)**: `submit_staged_uploads` silently returns mid-batch on the first oversize file (`return` at `L3249`), leaving remaining staged files un-uploaded with no summary of which succeeded vs waited, and calls `self.remove_staged_upload(item.id)` (`L3248`) which copies the file to `_PENDING_OVERSIZE_DIR` and unlinks the staged copy right away — if the user refreshes during the dialog, the file is gone.
  - **Major (`L3106`)**: `stage_upload_files` reads file bytes into RAM (`await file.read(raw_limit_bytes + 1)`) before checking ZIP/PDF/image validity (`_validate_staged_file`), and silently skips duplicate `(filename, size)` pairs (`L3101-L3102`) with zero user feedback.
  - **Major (`L4357-L4443`)**: `_run_rag_turn` appends the assistant message with `asyncio.create_task(_do_call())` — if the user clicks **New Chat** or switches threads while `_do_call()` is in flight, `_run_rag_turn` has **no thread-id/generation check**, so the old thread's answer gets appended directly into the **new** active thread UI (`self.active_messages = [*self.active_messages, start_msg]`)!
  - **Major (`L4511-L4542`)**: `regenerate_answer` checks `self.is_thinking | self.is_typing` without a race lock if two tabs/clicks trigger `rewind_chat_thread` simultaneously.
  - **Major (`L4010-L4013`)**: `on_chat_load` trusts `route_tid` immediately without cancelling an in-flight `_typewriter_reveal` on the previous thread (only `select_thread` sets `skip_typing_flag = True`, `on_chat_load` does not).
  - **Nit (`L3331-L3421`)**: `handle_document_upload` is dead duplicated code never referenced by any page (`document_upload.py` uses `stage_upload_files` + `submit_staged_uploads`).
  - **Nit (`L1675`)**: `set_backend_url` is a no-op lock; `backend_url` does not need to be a public state field at all.
  - **Nit (`L4035-L4039`)**: `on_chat_load` silently ignores invalid `?doc=` query params with no toast/warning.

### `frontend/rag_studio/widget_state.py` (`1,582` lines)
- **Role**: Separate Reflex state class for `/widgets`, `/widgets/new`, `/widgets/[widget_id]`, and sidebar quick-list.
- **Re-render triggers**: `116` public vars; `embed_highlighted_html` (`L787`) re-highlights via Python regex on every tab/lang change; `_preview_sync_script` (`L417`) fires on every appearance/layout/behavior edit.
- **Findings**:
  - **Major (`L417-L437`)**: `_preview_sync_script` executes `send(); f.onload=send; setTimeout(send, 300); setTimeout(send, 900);` on **every keystroke** across text inputs/textareas, flooding the iframe with stale `postMessage` configs and creating flickering re-renders.
  - **Major (`L645-L680`)**: `on_widget_detail_load` awaits 5 API calls sequentially (`_fetch_widgets_list` → `list_documents` → `get_widget` → `list_widget_versions` → `get_widget_analytics`), multiplying page load latency.
  - **Major (`L1311-L1360`)**: `bulk_set_selected_classification` issues sequential `PATCH` calls in a `for` loop — 50 documents = 50 serial round-trips.
  - **Major (`L310` vs `L504`)**: Default class field `persistence: str = "memory"` contradicts `_apply_widget_detail` fallback `or "local"` (and `loader.js:L237` `"local"` vs `widget.js:L1211,L1547` `"memory"`).
  - **Major (`L1158-L1168`)**: `set_int_field` swallows `ValueError` and returns `None` when a user clears a numeric input to type a new value (controlled input jumps back to the old value on every backspace).
  - **Major (`L1374-L1435`)**: `publish_current` duplicates the entire `update_widget` payload from `save_draft` and calls `_load_selected` again after `publish_widget` (extra 3 HTTP requests after already applying `res.data`).
  - **Major (`L1037-L1044`)**: `set_field_and_preview` sets attributes without type validation beyond `_EDITABLE_FIELDS` allowlist — e.g., sending `"invalid"` to `launcher_icon` or `theme` or `persistence` or an `http://`/`javascript:` string to `avatar_url` saves to draft state (server must reject on save/publish; client shows no inline validation error).
  - **Major (`L850-L883`)**: `load_sidebar_widgets` silently returns on API error (`if not res.ok: return`) with no error state, making failed auth/API look like "No active widgets yet".
  - **Major (`L1294-L1308`)**: `set_doc_classification` uses `busy_doc_id` (single string), allowing concurrent clicks on different rows to stomp each other's spinner/clear state (`finally: self.busy_doc_id = ""`).

### `frontend/rag_studio/components/form_controls.py` (`401` lines)
- **Role**: `info_popover`, `styled_input`, `styled_textarea`, `custom_dropdown`, `color_picker_field`, `highlight_code_vscode`.
- **Findings**:
  - **Major (`L29`)**: `info_popover` trigger button is `18px × 18px` — less than half of the `44px` minimum touch target.
  - **Major (`L196-L315`)**: `color_picker_field` lacks `<label htmlFor>` association, shows no inline validation feedback for invalid manual color strings (uses toast only), and preset swatch buttons (`L255-L270`) have no `aria-pressed`/selected indicator and no keyboard focus outline override (`padding: 0`, `border: 1px solid rgba(...)` blends with white swatch `#ffffff`).
  - **Major (`L326-L390`)**: `highlight_code_vscode` runs regex tokenizers inside Python on every tab switch; JS template literals containing `${...}` or regex literals `/foo/` mis-tokenize.
  - **Nit (`L41-L49`)**: `field_label` renders a `<p>`/`<span>` (`rx.text`), **not** a semantic `<label>` bound to inputs — screen readers announce inputs as unlabeled.

### `frontend/rag_studio/components/ui.py` (`651` lines)
- **Role**: `brand_mark`, `state_badge`, `source_type_badge`, `stat_card`, `error_banner`, `api_key_notice`, `theme_menu`, `thinking_accordion`, `thinking_indicator`, `empty_state`, `page_header`, skeletons.
- **Findings**:
  - **Major (`L181-L243`)**: `thinking_accordion` trigger is a clickable `rx.box` (`div`) with `on_click`, **not** a `<button>` — completely unreachable via keyboard Tab/Enter and lacks `aria-expanded` / `aria-controls`.
  - **Major (`L115-L120`)**: `theme_menu` uses `rx.icon_button` (`size="2"` = `32px × 32px`), below `44px` touch target.
  - **Major (`L191`)**: `rx.box(key=current_label)` inside `thinking_accordion` triggers animation restart by remounting the DOM node on every label change (`rag-step-rotate`). Acceptable, though no `prefers-reduced-motion` guard exists for `.rag-step-rotate` or `.rag-thinking-text-shimmer` (`custom.css:L199-L221`).
  - **Major (`L288-L320`)**: `stat_card` uses `rx.heading(value, size="6")` (renders `<h1>`!) multiple times per page on `/documents` and `/documents/[id]`, breaking heading hierarchy (`h1` used for KPI numbers).
  - **Nit (`L9-L24`)**: `brand_mark` renders inline `<svg>` via `rx.html(...)` instead of `<img src="/favicon.svg">` or `rx.el.svg`.

### `frontend/rag_studio/components/layout.py` (`920` lines)
- **Role**: Desktop resizable sidebar, mobile `vaul` drawer, profile menu, widget quick-access list, pinned/unpinned thread list, shared rename/delete chat dialogs.
- **Findings**:
  - **Blocker (`L811, L898, L908, L916`)**: `height="100vh"` everywhere instead of `100dvh`. (See **B7**.)
  - **Major (`L48-L121`)**: `_thread_row` clickable title area is an `rx.hstack` (`div`) with `on_click` — not a `<button>` or `<a href="/chat/{id}">` — breaks keyboard navigation, middle-click open-in-new-tab, and screen reader navigation.
  - **Major (`L326-L359`)**: `_sidebar_widget_row` same issue (`div` with `on_click` instead of `<a href="/widgets/{id}">`).
  - **Major (`L372-L396`)**: `_sidebar_section_header` clickable collapse header is a `div` without `role="button"`, `tabIndex`, or `aria-expanded`.
  - **Major (`L408-L430`)**: `_sidebar_icon_action` buttons are `24px × 24px` (`width="24px", height="24px"`).
  - **Major (`L117, L549`)**: Dropdown menus specify `side="right"`, which overflows off the right edge inside the `276px` mobile drawer on `320px–390px` screens (Radix may flip, or clip near narrow edges).
  - **Major (`L137-L143`)**: `_rename_chat_dialog` has no `Enter`-to-save form wrapper and no inline validation message when title is blank.
  - **Major (`L223, L230`)**: Profile name/email truncated at hardcoded `max_width="136px"`, which does not expand when the user resizes the sidebar up to `420px` (and clips even earlier if resized down to `210px`!).
  - **Major (`L919`)**: `on_mount=AppState.load_sidebar_data` runs alongside page `on_load` (`on_chat_load`), causing concurrent bootstrap calls and racing `sidebar_bootstrap_inflight` / `chats_loading` / `auth_checking` states.
  - **Nit (`L864` + `custom.css:L113`)**: `resize: horizontal` CSS handle sits invisibly on the bottom-right corner of the sidebar, does not work on touch, and does not persist width across reloads.

### `frontend/rag_studio/pages/chat.py` (`1,527` lines)
- **Role**: Primary Chat Studio — hero welcome, compact composer, messages, Markdown, citation groups/modals, asset lightbox, dot rail, scroll FABs, link hovercard.
- **Findings**:
  - **Blocker (`L296-L330`)**: Double-firing `toggle_doc_selection` on checkbox click. (See **B5**.)
  - **Blocker (`L645-L647`)**: Unescaped `marker.msg_id` interpolation inside `rx.call_script`. (See **B4**.)
  - **Blocker (`L1523`)**: `height="100vh"` instead of `100dvh`. (See **B7**.)
  - **Major (`L92-L108`)**: Markdown links (`rx.markdown`) do **not** render with `target="_blank" rel="noopener noreferrer"` initially (confirmed in compiled `.web/.../chat.jsx` `ComponentMap`). The delegated script only sets those attributes on `pointerover` or left `click` — middle-click (`auxclick`), right-click "open in new tab", and keyboard `Enter` before hover lack `rel="noopener noreferrer"` (reverse-tabnabbing / same-tab navigation loss).
  - **Major (`L49-L56` vs `custom.css:L520`)**: JS hovercard positioning hardcodes `var cw = 320; var ch = 96;` while CSS `.rag-link-hovercard` sets `width: 340px;` — clips 20 px off the right edge of the viewport on narrow screens!
  - **Major (`L639-L660`)**: `_request_dot_item` uses `rx.hover_card` on tiny `7px × 7px` dots (`custom.css:L472-L492`) with `div` `on_click` — unusable via keyboard and completely hidden below `md` (`display=["none", "none", "flex"]`).
  - **Major (`L1504`)**: `_ENTER_SEND_SCRIPT` attaches 6 permanent global `document` capture-phase listeners with `window.__ragComposerBound` guard, never removes them, and intercepts `Enter` on **every** `.rag-native-textarea` even if a future dialog uses the class. Also resets compact textarea height to `32px` unconditionally on send click even if `chat_input` failed validation (e.g., no sources selected!).
  - **Major (`L1025`)**: `rx.markdown` uses `rehypeRaw` followed by `rehypeSanitize` (good order — raw `<script>`/`onerror` HTML is stripped!). **However**, `rag-markdown` `<table>` (`custom.css:L414-L433`) has **no** horizontal scroll wrapper (`overflow-x: auto`) — a wide Markdown table blows out the `760px` column and triggers horizontal overflow inside `#rag-chat-scroll` (clipped by parent `overflow: hidden`!).
  - **Major (`L699-L735`)**: Floating scroll-to-top/bottom buttons (`position: absolute; right: 16px; bottom: 16px`) overlap the right edge of wide assistant message bubbles, code blocks, and tables on mobile (`320px–430px`) with no right margin reservation!
  - **Major (`L789-L824`)**: Action buttons (`Copy`, `Edit`, `Thumbs up/down`, `More`) are small ghost icons (`size="1"` = `24px`) with no visible active focus ring styling override and no ARIA `aria-pressed` on thumbs up/down.
  - **Major (`L561, L606`)**: Hero composer and active composer have no `<form>` semantics and no `aria-label` on the `<textarea>` (only `placeholder`).
  - **Major (`L1459`)**: Mobile/tablet padding `padding_x=["14px", "24px", "44px"]` leaves little space alongside floating scroll FABs; `hero_welcome` + `disclaimer_footer` do not guard short-height viewports (`landscape mobile`, `768px` height), pushing starter cards below the fold with no hint.
  - **Major (`L1195`)**: `rx.dropdown_menu.content(..., min_width="210px")` inside assistant actions sits at the bottom of the scroll area with no viewport padding protection on `320px`.
  - **Nit (`L1372-L1386`)**: 15 lines of commented-out dead badge code left in `hero_welcome`.

### `frontend/rag_studio/pages/documents.py` (`899` lines)
- **Role**: Knowledge Base table, Active/Trash switch, search, state filter, multi-select bulk actions, progress cards, failures modal.
- **Findings**:
  - **Major (`L102, L184`)**: `on_open_auto_focus=rx.call_script(...)` passes a `ReflexEvent` (`EventSpec`) into Radix's `onOpenAutoFocus` handler without calling `event.preventDefault()`, so Radix's own focus logic can race with `requestAnimationFrame` focus transfer!
  - **Major (`L800-L840`)**: On `320px–768px`, the 7-column `rx.table.root` requires horizontal scrolling (`overflow_x="auto"`), pushing Status, `Use in chat` switch, and `⋯` actions off-screen with no sticky first column, no scroll shadow hint, and no mobile card layout!
  - **Major (`L616`)**: `max_width="320px"` document name truncation eats excessive horizontal space on tablets while wasting space on `1920px+` monitors.
  - **Major (`L591, L598, L812`)**: `on_click=rx.stop_propagation` on checkbox cell is redundant or emits extra `_call_function` WS events (confirmed in compiled JSX pattern).
  - **Major (`L22-L30`)**: `TriStateCheckbox` inherits `RadixCheckbox` — verify keyboard `Space` works identically with `checked="indeterminate"`; no `data-state` contrast check for orange check on dark mode.
  - **Major (`L789`)**: `rx.segmented_control.root` for `All / Ready / Pending / Failed` has 4 items that can overflow or squeeze on `320px` screens if not wrapped or scrollable.
  - **Major (`L866-L892`)**: Pagination footer (`Page X of Y · N of M matching`) lacks `flex-wrap`, risking collision with `Prev / Next` buttons on `320px–375px`.
  - **Nit (`L174`)**: Dead ternary `variant=rx.cond(is_perm, "solid", "solid")`.

### `frontend/rag_studio/pages/document_upload.py` (`775` lines)
- **Role**: Multi-file dropzone, staged tile tray, preview modal (grid/single for image/PDF/text), image scan switch, chunk sliders, oversize PDF split dialog.
- **Findings**:
  - **Blocker (`L51, L368, L386`)**: Serves staged files via unauthenticated `/_upload/staged/...` URLs. (See **B2**.)
  - **Major (`L385-L392`)**: Staged PDF `<iframe src={rx.get_upload_url(item.preview_url)} height="600px">` has **no `sandbox` attribute** and fixed `height="600px"` (overflows short/landscape screens!).
  - **Major (`L165`)**: `on_click=[AppState.remove_staged_upload(item.id), rx.stop_propagation]` compiles to **two separate `addEvents(...)` calls** (`remove_staged_upload` first without `stopPropagation`, then a no-op `_call_function` with `stopPropagation: true`). If `stopPropagation` runs after or fails in Reflex's async dispatch, clicking `×` also fires the parent tile's `open_upload_preview`!
  - **Major (`L153-L166`)**: Remove button `×` is `22px × 22px` (`width="22px", height="22px"`), overlapping outside the corner (`top="-7px", right="-7px"`) where `overflow` clips or adjacent tiles collide on dense wrapping grids.
  - **Major (`L222`)**: Staged tile fixed `width="108px"` leaves awkward empty space on `320px` (only 2 tiles per row with `14px` gap + padding).
  - **Major (`L454`)**: Preview modal `rx.dialog.content` does not set `max_height="90dvh"; overflow_y="auto"` — PDF preview (`600px`) + header + buttons exceed `768px`-height laptop screens and clip the footer buttons (`Remove` / `Close`).
  - **Major (`L693-L768`)**: Oversize dialog has `on_open_change` missing! Pressing `Escape` or clicking outside does not clean up `oversize_token` or `_PENDING_OVERSIZE_UPLOADS` on disk (leaks temp file until TTL).
  - **Major (`L494-L545`)**: Dropzone has no keyboard-accessible `<button>` focus indicator or explicit `accept` MIME/extension attribute passed to `rx.upload(...)` — users only discover unsupported file types **after** dropping and reading bytes!

### `frontend/rag_studio/pages/document_detail.py` (`694` lines)
- **Role**: Document metadata, retrieval switch, PDF/image/split-part preview, YouTube Video/Transcript tabs, extracted visual asset grid, lightbox, collapsed technical details.
- **Findings**:
  - **Major (`L282-L294`)**: PDF preview `<iframe src={AppState.preview_url} height="600px">` has **no `sandbox` attribute** and fixed `600px` height (overflows short screens; on iOS Safari embedded PDF iframes only render page 1 without native viewer controls).
  - **Major (`L85-L105`)**: YouTube `<iframe src={AppState.preview_embed_url}>` has no `referrerpolicy="strict-origin-when-cross-origin"` or `sandbox` attribute (YouTube requires `allow-scripts allow-same-origin allow-presentation allow-popups`).
  - **Major (`L647`)**: Lightbox close icon button lacks `aria-label="Close"` (also true on `chat.py:L249,L349,L928`).
  - **Major (`L534`)**: Retrieval `rx.switch` is not disabled while `busy_doc_id == doc.id`, allowing rapid double-toggles.
  - **Major (`L326-L338`, `L655-L664`)**: `rx.image` lacks `loading="lazy"` and explicit `width`/`height` (causes layout shift / CLS on asset grid) and no `alt` fallback when `asset.title` is empty (`L270` preview image has no `alt` at all!).
  - **Nit (`L14`)**: `_meta_row` uses `min_width="140px"` alongside long UUID strings — wraps harshly on `320px` screens.

### `frontend/rag_studio/pages/document_youtube.py` (`227` lines)
- **Role**: YouTube URL/ID input, validation badge, thumbnail preview, chunk sliders, submit button.
- **Findings**:
  - **Major (`L92-L100`)**: Thumbnail preview `https://img.youtube.com/vi/{parsed_youtube_id}/hqdefault.jpg` fires an external request to YouTube immediately on input change (even for non-existent 11-char strings like `hello_world` — returns YouTube's gray 404 placeholder with zero `on_error` fallback!).
  - **Major (`L123-L202`)**: Shares `AppState.upload_advanced_open` with `/documents/upload` (`state.py:L1664`), causing toggling Advanced on one page to affect the other unexpectedly.
  - **Major (`L205-L216`)**: Submit button lacks `type="submit"` inside a `<form>` — pressing `Enter` in the YouTube input does nothing.

### `frontend/rag_studio/pages/job_detail.py` (`239` lines)
- **Role**: 9-step ingestion job tracker, Cloudinary resume callout, progress bar, telemetry table.
- **Findings**:
  - **Major (`L157-L169`)**: Grid has **9** `_stage_pill` items using `columns=rx.breakpoints(initial="3", md="5")`, producing an asymmetric orphan row of 4 on desktop (`5 + 4`). On `320px` with 3 columns, `"Embedding"` / `"Saving index"` / `"10–32%"` crowd tightly.
  - **Major (`L39`)**: `_detail_row` has `min_width="140px"` + unbreakable long `cloud_public_id` / UUID (`word-break: break-all` missing!) → overflows card horizontally on `320px–390px`.
  - **Major (`L106`)**: `rx.link(..., href=AppState.preview_url)` does not verify scheme (`https://` / `http://`) — if compromised/malformed backend payload returns `javascript:`, click executes JS.

### `frontend/rag_studio/pages/login.py` (`229` lines) & `signup.py` (`148` lines) & `auth_callback.py` (`109` lines)
- **Role**: Email/password login, signup, Google/GitHub OAuth PKCE redirect & callback.
- **Findings**:
  - **Blocker (`login.py:L164-L202`, `signup.py:L55-L115`)**: Controlled password inputs transmit plaintext passwords over WebSocket on every keystroke. (See **B3**.)
  - **Blocker (`login.py:L226`, `signup.py:L145`, `auth_callback.py:L105`)**: `min_height="100vh"` instead of `100dvh`. (See **B7**.)
  - **Major (`login.py:L146-L205`, `signup.py:L36-L120`)**: Neither page uses an HTML `<form>` element! Pressing `Enter` in the password box does **not** submit login or signup, and browser password managers / autofill heuristics degrade without `<form>` + `autoComplete="email"` / `"current-password"` / `"new-password"` / `name` attributes!
  - **Major (`auth_callback.py:L1-L109`)**: No `<meta name="referrer" content="no-referrer">`! While exchanging the OAuth `?code=...`, the full callback URL (including authorization code) stays in browser history and can leak via `Referer` if any external asset (like Google Fonts CSS on `_document.js`!) loads before redirect.
  - **Major (`login.py:L131-L137`)**: Fixed top-right `theme_menu()` (`top="16px"; right="16px"`) collides with the centered auth card on short landscape mobile screens (`<=500px` height) or `320px` width!
  - **Major (`login.py:L108-L114`)**: Exposes backend setup details (`"Add SUPABASE_URL, SUPABASE_ANON_KEY, and DATABASE_URL to backend/.env"`) directly to unauthenticated visitors whenever `/v1/auth/config` fails or returns unconfigured.
  - **Nit (`login.py:L65`)**: Uses `rx.html` for static Google/GitHub SVG icons.

### `frontend/rag_studio/pages/settings.py` (`195` lines)
- **Role**: Account card, Chat & Reading preferences, Reset defaults.
- **Findings**:
  - **Major (`L12-L28`)**: `_setting_row` wraps controls below text on narrow screens, **but** `rx.segmented_control.root` (`Smart Answer` / `Source Search`, `L89-L95`) has no `max_width="100%"` / overflow protection on `320px`.
  - **Major (`L101-L123`)**: `Focused / Balanced / Thorough` buttons lack `aria-pressed` state and `wrap="wrap"`.
  - **Major (`L62-L67`)**: `Sign out` button does not set `loading=AppState.signing_out` or `disabled=AppState.signing_out` (unlike `layout.py:L294`).
  - **Major (`L174-L181`)**: `Reset to default` runs immediately with no confirmation or undo toast.
  - **Major (`L16` + `state.py:L4001`)**: `Default response mode` claims to set the default, yet `on_chat_load` (`state.py:L4001`) and `new_chat` (`state.py:L4076`) **hardcode `self.query_mode = "answers"`**, silently ignoring `Source Search`!
  - **Nit (`L48`)**: Shows `AppState.user_provider` raw (`"email"` / `"google"` / `"github"`) uncapitalized.

### `frontend/rag_studio/pages/widgets.py` (`1,790` lines)
- **Role**: `/widgets` list, `/widgets/new` wizard, `/widgets/[widget_id]` 7-tab editor + VS Code snippet viewer + collapsible device-mockup preview iframe.
- **Findings**:
  - **Blocker (`L1341`)**: Preview drawer uses `max_height=["100vh", "100vh", "100vh", "calc(100vh - 36px)"]` instead of `100dvh`. (See **B7**.)
  - **Major (`L1188-L1203`)**: Preview `<iframe id="rag-widget-preview-frame">` has **no `sandbox` attribute** (relies solely on backend CSP). Also `on_mount=WidgetState.sync_preview` races with initial iframe load; `preview_iframe_url` is empty on first render before `on_widget_detail_load` populates it.
  - **Major (`L1339-L1343`, `L1774-L1781`)**: Preview panel is `width="430px"` fixed on `lg` (`1024px+` — breakpoint index 3 in Radix is `1280px` `lg`!), leaving `tabs_card` only `1024 - 264 - 430 - 74 ≈ 256px` at `1024px` (actually breakpoint 3 = `1280px` `lg`, so at `1280px`: `1280 - 264 - 430 - 74 = 512px`, and at `1024px` it switches to a `430px` fixed overlay drawer). At `1280px–1366px`, `512px` causes 3-column Appearance/Layout/Behavior grids (`md="3"`) to crush to `~150px` per field — **tiny cramped inputs & color pickers!**
  - **Major (`L1654`)**: Tab strip forces `flex_wrap: nowrap; width: max-content` inside `.rag-tabs-scroll` with `scrollbar-width: none` — on desktop/tablet narrow panes and mobile, users get **zero visual hint** (no fade/arrow) that tabs 5–7 (`Origins`, `Embed`, `History`) exist off-screen!
  - **Major (`L1000`)**: `rx.html(WidgetState.embed_highlighted_html)` forces Reflex to bundle/import `DOMPurify` (`1.57 MB` disk) purely to render pre-escaped Python HTML spans.
  - **Major (`L349`, `L454-L473`, `L539`, `L549`, `L699`)**: Controlled numeric inputs (`border_radius`, `launcher_size`, `offset_*`, `window_*`, `z_index`, `auto_open_delay_sec`, `rate_limit_rpm`, `retrieval_k`) reject empty intermediate strings in `set_int_field`, making editing awkward.
  - **Major (`L598`)**: `_doc_classification_select` has `min_width="132px"` inside `_doc_row` alongside `flex="1"` text and checkbox — crushes document titles to ~2 letters on `320px–375px` mobile screens (needs `wrap="wrap"`!).
  - **Major (`L1377-L1395`)**: `_widget_list_card` `rx.heading(w.name)` + `Manage` button uses no `title` tooltip for truncated long names.
  - **Major (`L1256-L1259`)**: Device switcher tabs contain icon-only `rx.tooltip` buttons with no `aria-label` — screen readers announce empty tabs and touch users see no labels!
  - **Major (`L1151-L1159`)**: `preview_mode` `"desktop"` uses `frame_width="100%"` inside a `430px` drawer (`~378px` inner screen!) — the "Desktop" preview actually renders a **378 px mobile-width viewport** of the widget, misleading users about desktop layout!
  - **Major (`L1746-L1764`)**: Status bar buttons (`Preview Widget`, `Save Draft`, `Publish`) take `width="100%"` on mobile (`initial`), stacking awkwardly across 2 lines with inconsistent widths.
  - **Nit (`L263-L300`)**: `_create_dialog` (`L193-L237`) and `_widget_chip` (`L148-L190`) are unused dead code left over from before `/widgets/new` became its own page!

### `frontend/assets/custom.css` (`1,024` lines)
- **Findings**:
  - **Blocker (`L117`)**: `.rag-sidebar-resizable { height: 100vh; }` — use `100dvh`. (See **B7**.)
  - **Major (`L113`)**: `resize: horizontal; overflow: hidden;` creates a tiny browser resize grip, unusable on touch, and clips focus outlines on children near the edge.
  - **Major (`L519-L520`)**: `.rag-link-hovercard` has `z-index: 9998` (can sit above dialogs/popovers) and `width: 340px` mismatching `chat.py:L51` (`cw = 320`).
  - **Major (`L962-L967`)**: `@media (prefers-reduced-motion: reduce)` only stops `.rag-skeleton` and `.rag-skeleton-accent`. It ignores `.rag-thinking-text-shimmer`, `.rag-step-rotate`, `.rag-thinking-dot`, `.rag-msg-enter`, `.rag-live-dot`, `.rag-typing-cursor`!
  - **Major (`L414-L433`)**: `.rag-markdown table` lacks `display: block; overflow-x: auto;` or a scroll container wrapper — overflows horizontally on narrow screens.
  - **Major (`L724-L729`)**: `.rag-page-safe` sets `overflow-x: hidden;` — **hides** horizontal bugs instead of fixing them, cutting off overflowing buttons/tables/code without letting users scroll to reach them!
  - **Major (`L99-L103`, `L641-L645`)**: Removes `outline: none !important` on inner `<input>` and dropdown focus states relying solely on soft `box-shadow` (`--gray-a3` is nearly invisible in high-contrast / Windows Forced Colors mode).
  - **Nit (`L286-L289`)**: Hardcoded `#27272a` / `#c8c8cc` / `#09090b` / `#ffffff` instead of Radix tokens (`--gray-12`, `--gray-11`) creates slight contrast inconsistencies across sand/gray surfaces.
  - **Nit (`L202-L209`)**: `.rag-thinking-text-shimmer` uses `color: transparent` with `background-clip: text` — invisible in older/forced-colors browsers unless wrapped in `@supports (-webkit-background-clip: text)`.

### `backend/static/widget/loader.js` (`373` lines)
- **Role**: Zero-dependency async cross-origin iframe bootstrapper mounted on third-party customer websites.
- **Findings**:
  - **Major (`L224-L227`)**: `sandbox="allow-scripts allow-same-origin allow-forms allow-popups allow-popups-to-escape-sandbox"`. On cross-origin deployments this is required for storage/fetch; **however**, if a customer deploys the widget backend on the **same origin** as the host website, combining `allow-scripts` + `allow-same-origin` completely removes sandbox isolation (iframe can access host DOM, cookies, `localStorage`). Enforce separate dedicated origin (e.g., `widget.example.com`) in docs and backend config validation.
  - **Major (`L129`, `L151-L176`)**: `applyGeometry` uses `window.innerWidth` (includes scrollbar width) and fires synchronously on every `resize` pixel with **no `requestAnimationFrame` / debounce** (`L318`). Also uses `transition: width 0.16s ease, height 0.16s ease` (`L145`) which janks during mobile keyboard open/close and pinch-zoom.
  - **Major (`L157-L158`)**: Mobile fullscreen uses `100dvh` (good!) **after** `100vh` fallback, **but** when `mobile_fullscreen` is `false` (`L160-L176`), `vw - edgeX` on a `320px` screen clamps `Math.max(280, finalW)` — can push the iframe wider than `vw` if `offset_x` > `40px`!
  - **Major (`L221`)**: `iframe.loading = "eager"` downloads fonts, CSS, JS, and creates the iframe immediately on third-party host page load even when the launcher is closed and never clicked — hurts host site LCP/bandwidth.
  - **Major (`L350-L363`)**: `initFromScripts` only runs once at `DOMContentLoaded` — breaks SPAs that inject the `<script>` tag dynamically *after* load? Actually dynamically appended `<script>` runs `initFromScripts()` when `readyState !== "loading"`, which **re-queries all** scripts (safe via `if (instances[publicId]) return`), **but** does not support passing a nonce or SRI cleanly; and no `data-position` / error callback hook exists.
  - **Major (generated snippets in `backend/api/routes/widgets.py:L81-L125`)**: Embed snippets (`<script src=".../loader.js" async>`) include **no Subresource Integrity (`integrity="sha384-..."`)** and no `crossorigin="anonymous"`. Note the trade-off: `/widget/v1/loader.js` is mutable (`max-age=300`), so adding SRI requires publishing versioned immutable URLs (`/widget/v1.0.x/loader.<hash>.js`) first.
  - **Nit (`L283-L286`)**: `destroyInstance` does not clear `copiedTimer` or signal the iframe before removal (minor).
  - **Nit (`L13`)**: `ID_RE = /^wgt_[A-Za-z0-9]{12,40}$/` matches backend; `window[GLOBAL_KEY]` exposes `_mount` publicly without prefixing/hiding.

### `backend/static/widget/widget.js` (`1,553` lines)
- **Role**: Vanilla JS iframe runtime powering both live embedded chat and dashboard draft preview. Uses DOM APIs cleanly with **zero `innerHTML` usage** (the 2 hits are comments!).
- **Findings**:
  - **Blocker (`L798-L807`)**: `⋯` menu `Retry` leaves the original user message in `state.messages` and pushes a duplicate via `submitMessage(q)` without rewinding the backend DB. (See **B6**.)
  - **Major (`L1364-L1435`)**: `readSseStream`:
    1. `dataLine += line.slice(5).trim()` (`L1393`) joins multi-line SSE `data:` fields without `\n`, corrupting JSON if the server sends multi-line frames.
    2. `flushActiveBubble` (`L1369-L1381`) calls `renderMarkdown(activeBubble, botMsg.content)` — clears `textContent = ""` and rebuilds the entire DOM tree on every `requestAnimationFrame`! O(N²) CPU work during long streaming responses, destroys visitor text selection, resets keyboard focus on links, and breaks screen readers mid-utterance (`aria-live="polite"` re-announces the whole answer repeatedly!).
  - **Major (`L199-L319`)**: `appendInline` and `renderMarkdown` limitations:
    - Regex `\[[^\]]+\]\([^)]+\)` fails on URLs containing parentheses (e.g., Wikipedia links) and nested bold/italic (`***bold italic***`).
    - **No support for Markdown tables, images `![alt](url)`, horizontal rules `---`, `h5`/`h6`, nested lists, or multi-line blockquotes.**
    - Also `renderMarkdown` checks `/^[-*]\s+/` without indented sub-items.
  - **Major (`L393-L404`, `L1504`)**: `postToParent` uses `target = "*"` when `!state.hostOrigin` (on `ready` and fatal `error`), exposing widget `publicId`, `layout`, and `title` to **any** framing page before origin verification completes! (Backend CSP `frame-ancestors` mitigates unauthorized framing, though defense-in-depth should avoid emitting widget config/title to unverified origins — wait to check `event.origin` or omit `title`/`layout`? Note: `ready` triggers `host-init`, so keeping `ready` minimal without `title`/`layout` until after `host-init` is strictly tighter.)
  - **Major (`L1211`, `L1547`)**: `persistence` fallback defaults to `"memory"` here, while `loader.js:L237` and `widget_state.py:L504` default to `"local"`.
  - **Major (`L1154`)**: Clicking `Expand` in the widget sets `isExpanded` with **no** mobile check (`isMobileFull` hides it visually only via CSS, leaving state toggled if resized back to desktop). Also no `aria-pressed`.
  - **Major (`L1501-L1516`)**: When `host-init` fails `isAllowedHostOrigin`, `state.errorBanner` is set without calling `renderMessages()` (relies on parent hiding iframe via fatal error — breaks if parent ignores `error`).
  - **Major (`L1504`)**: `host-init` trusts `event.origin` — safe against cross-origin spoofing, **good**. However, `widget.js:L1228` sends `parent_origin: state.hostOrigin` in the JSON body to `POST /v1/widget/public/.../sessions` — an attacker outside the iframe (curl) can spoof `parent_origin` freely since `POST` JSON bodies are unverified by browsers (inherent limitation; must rely on rate limits + CSP `frame-ancestors`, not `parent_origin` as a secret).
  - **Major (`L480-L482`)**: Focus management on close (`setOpen(false)`) does **not** return keyboard focus to the `.wgt-launcher` button; `Escape` key handler (`L1528-L1532`) works in live mode only, and `wgt-panel` (`role="dialog"`) has no focus trap when fullscreen on mobile!
  - **Major (`L939`, `L896`)**: `editBtn` opens an inline `<textarea>` without focusing it (`edTa.focus()`) and without `Escape`-to-cancel or `Enter`-to-save.
  - **Major (`L1486-L1494`)**: Preview mode accepts `config` without validating `data.config.appearance.font_stack` (though CSS variable only; no JS execution, still unallowlisted font string).
  - **Nit (`L516-L545`)**: `copyWithFeedback` uses `.catch(done)` — displays the green checkmark **"Copied"** even when `navigator.clipboard.writeText` **fails**!
  - **Nit (`L461, L480, L525, L1336`)**: Un-cleared `setTimeout` timers on unmount/close (`autoOpenTimer` is cleared, others are not).
  - **Nit (`L1379` vs `L954`)**: `lastFailedPrompt` only shows Retry on the last message, and `retry` button strips the prior user message properly (`L961-L964`), unlike the `⋯` menu (`L798-L807`).

### `backend/static/widget/widget.css` (`828` lines)
- **Role**: Complete stylesheet for the isolated widget iframe.
- **Findings**:
  - **Major (`L806`)**: `color: var(--wgt-bot-text);` — **undefined CSS variable** (line 19 defines `--wgt-bot-fg`). Card captions/links fall back to browser default blue/black/inherited color!
  - **Major (`L206`, `L532`, `L741`)**: Touch targets too small: `.wgt-icon-btn` `30×30 px`, `.wgt-act-btn` `24×24 px`, `.wgt-send-btn` `32×32 px` (all <44 px).
  - **Major (`L567-L579`)**: `.wgt-more-menu` is hardcoded `bottom: calc(100% + 6px); left: 0; min-width: 200px;` — clips off the top of short chat panels (`380px` height or keyboard open!) and off the right edge on narrow screens.
  - **Major (`L654`)**: `.wgt-edit-box { min-width: 220px; }` inside `.wgt-msg { max-width: 86%; }` — on a `300px` panel (`300 - 36 pad - 28 msgpad = 236px`, `86% = 203px`), `min-width: 220px` overflows the bubble container!
  - **Major (`L603`)**: `color-mix(in srgb, var(--wgt-primary) 15%, transparent)` lacks a fallback background declaration for older Safari (<16.2) / Firefox (<113) (contrast disappears on `.wgt-menu-badge`).
  - **Major (`L729`)**: `font-size: 13.5px` on `.wgt-textarea` triggers **automatic zoom-in on iOS Safari** when the user taps the input (iOS zooms any `<input>`/`<textarea>` with `font-size < 16px`, breaking the fullscreen chat layout!).
  - **Major (`L1-L828`)**: **Zero** `@media (prefers-reduced-motion: reduce)` rules — animations (`wgt-pop`, `wgt-msg-in`, `wgt-bounce`) always run.
  - **Major (`L288`, `L758`)**: Focus-visible outlines missing on `.wgt-starter-btn`, `.wgt-act-btn`, `.wgt-cite-toggle`, `.wgt-retry-btn`, `.wgt-send-btn`, and `.wgt-menu-item`.
  - **Nit (`L287-L294`)**: `wgt-bubble` has `word-wrap: break-word` (legacy alias) plus `overflow-wrap: anywhere` (redundant).

---

## 4. Full Responsiveness Audit (Every Component, Page & Breakpoint)

### Breakpoint Matrix

| Component / Page | Small Mobile (`320–375px`) | Std Mobile (`390–430px`) | Tablet Portrait (`768px`) | Tablet Landscape / Small Laptop (`1024px`) | Laptop (`1280–1366px`) | Desktop (`1440–1920px`) | Ultrawide (`2560px+`) | Short Height (`<=768px` / Landscape Mobile) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **App Shell / Sidebar (`layout.py`)** | `height: 100vh` clips bottom of `276px` drawer under mobile browser bar. `side="right"` menus clip inside drawer. | Same `100vh` issue. Profile card OK inside drawer. | `display=["none","none","flex"]`: sidebar appears at `768px` (`md`? Check Radix: `md` = `1024px`! Wait: Reflex breakpoints: index 0=`base`, 1=`sm` `520px`, 2=`md` `768px` → desktop sidebar kicks in at `768px` `264px` wide, leaving only **`504px`** for main content!). | `264px` sidebar leaves `760px` canvas. Acceptable, `resize: horizontal` awkward on touch. | Comfortable `1016–1102px` canvas. `max_width="1120px"` caps content pages cleanly. | Good; generous margins on `1920px`. | `max_width="1120px"` leaves large empty sidebars (~720px each side); chat column stays `760px`. | `100vh` + `overflow: hidden` clips content if height < 500px; drawer scroll works internally. |
| **Chat Studio (`chat.py`)** | `100vh` clips composer behind soft keyboard. Floating scroll FABs (`right:16px; bottom:16px`) overlap message bubbles. Wide MD tables overflow & clip. `min_width="210px"` menu OKish but tight. | Better width, same `100vh` keyboard clipping & FAB overlap & MD table overflow. | Desktop sidebar eats `264px` (`504px` left!). `padding_x="44px"` leaves only `416px` chat column — cramped! Dot rail appears (`display=["none","none","flex"]`) eating left edge! | `760px` canvas fits `760px` composer tightly with dot rail overlapping left padding. | Readable line length. | Optimal. | Very wide empty margins around `760px` column. | Hero welcome (logo + heading + composer + 3 cards + disclaimer) overflows vertically on landscape phone; scrolls OK inside `hero_welcome`, composer can be cut off. |
| **Source Picker & Citation Modals (`chat.py`)** | Missing `width="95vw"` / `max_height="90dvh"` on `_source_picker_modal` (`L398`) & `_citation_modal` (`L275`); buttons wrap tightly. | Fits width, `max_height="340px"` / `"420px"` scrolls internally. | Good. | Good. | Good. | Good. | Good. | Fixed `420px` + header + footer pushes dialog off `<=520px` landscape viewport. |
| **Knowledge Base Table (`documents.py`)** | 7-col table scrolls horizontally with zero scroll hint or sticky column. Pagination footer (`Page X of Y` + buttons) crowds. `All/Ready/Pending/Failed` control crowds. | Same horizontal table scroll; `Use in chat` & `⋯` off-screen. | `504px` canvas (sidebar open!) forces heavy horizontal scroll inside table. | `760px` still horizontally scrolls 7 columns. | Fits comfortably. | Fits cleanly. | Excess empty margin outside `1120px`. | Dialogs (`_shared_bulk_confirm_dialog`) lack `max_height` scroll. |
| **Upload Page (`document_upload.py`)** | Fixed `108px` tiles leave odd gaps; `22px` `×` overlaps edge. Modal PDF iframe `height="600px"` exceeds screen. | Same `600px` PDF height issue. | `504px` canvas forces upload card tight; grid modal `sm="3"` fits ~3 tiles. | Comfortable. | Optimal. | Optimal. | Wide margins. | `600px` PDF iframe + header + footer clips `Remove`/`Close` buttons off `<=768px` height! |
| **YouTube Import (`document_youtube.py`)** | Card stacks well; placeholder padding reasonable. | Good. | Good. | Good. | Optimal. | Optimal. | Wide margins. | `max_height="340px"` thumbnail + header pushes Import button below fold. |
| **Document Detail (`document_detail.py`)** | `_meta_row` `min_width="140px"` + unbreakable UUID overflows. `height="600px"` PDF iframe oversized. Hero header wraps awkwardly. | UUID still overflows inside `doc_tech_details_open`. | `504px` canvas with 4-col `stat_card` (`md="4"`) squeezes each KPI card to ~`100px`! | KPI cards ~`165px` — tight. | Optimal. | Optimal. | Wide margins. | `600px` PDF iframe exceeds viewport; lightbox `max_height="62vh"` OK. |
| **Job Detail (`job_detail.py`)** | 3-col stage pills (`9` items) crowd text. `_detail_row` `cloud_public_id` / UUID has no `word-break` → overflows card! | Same UUID overflow. | `504px` canvas with 5-col stage grid (`md="5"`) squeezes pills to `~85px` each! | Stage grid `5+4` orphan row. | Acceptable (`5+4` orphan row). | Optimal (`5+4` orphan row). | Wide margins. | Scrollable shell. |
| **Widgets Studio (`widgets.py`)** | Tab bar hides tabs 5–7 with hidden scrollbar. `_doc_row` `min_width="132px"` select crushes doc name! Fullscreen `100vh` preview drawer clips under mobile URL bar. | Same tab discovery + crushed doc names + `100vh` preview drawer. | `504px` canvas cramps 3-col color/font grids (`md="3"`) to `~130px` per picker! | `430px` preview drawer covers >40% of screen; `md="3"` grids inside `760px` cramped. | At `1280px`, sidebar (`264`) + preview (`430`) leaves **`512px`** for 7 tabs + 3-col grids → crushed inputs! | At `1440px+`, fits well. `preview_mode="desktop"` still only renders `~378px` inner width! | Wide margins outside `1120px`. | Preview `frame_height` (`520px` mobile) + controls exceed `600–700px` height; internal drawer scroll required. |
| **Settings (`settings.py`)** | `Smart Answer`/`Source Search` segmented control can crowd/clip; `Focused/Balanced/Thorough` lack `wrap="wrap"`. | OK. | OK. | OK. | Optimal. | Optimal. | Wide margins. | Scrollable shell. |
| **Login / Signup / Callback** | Fixed `theme_menu()` (`top:16px; right:16px`) sits near/over card corner. `min_height="100vh"` shifts with keyboard. | Better spacing. | Centered `440px` card. | Centered `440px` card. | Optimal. | Optimal. | Optimal. | Fixed `theme_menu()` collides with card header on `<=450px` landscape height; `padding_top="12vh"` on callback pushes spinner low. |
| **Embeddable Widget (`widget.css`/`widget.js`/`loader.js`)** | `font-size: 13.5px` on textarea triggers **iOS Safari auto-zoom**! `min-width: 220px` edit box overflows `86%` bubble. `non-fullscreen` mode clamps `280px` width overflowing `320px` if `offset_x > 40`. | Fullscreen `100dvh` works well. Tiny `24px`/`30px`/`32px` touch targets. `wgt-more-menu` clips top/right. | Window `390×600` floats cleanly. | Good. | Good. | Good. | Good. | On `<=500px` height (landscape / keyboard open), `wgt-more-menu` (`bottom: calc(100% + 6px)`) clips off top; `wgt-panel` header + footer leaves ~180px message area. |

### Cross-Cutting Responsiveness Defects Summary
- **Hardcoded `100vh` vs `100dvh`**: `layout.py:L811,L898,L908,L916`, `chat.py:L1523`, `custom.css:L117`, `widgets.py:L1341`, `login.py:L226`, `signup.py:L145`, `auth_callback.py:L105`.
- **Breakpoint jump mistake (`md` = `768px`)**: Desktop sidebar (`264px`), chat dot rail, 4-col `stat_card` (`document_detail.py`), 5-col stage grid (`job_detail.py`), and 3-col form grids (`widgets.py`) all kick in at `md` (`768px`), leaving only `~504px` of content area at `768px`! Switch sidebar breakpoint to `lg` (`1024px`) or shrink sidebar width on `md`.
- **Overflow-hiding instead of fixing**: `.rag-page-safe` (`custom.css:L724-L729`) sets `overflow-x: hidden`, masking real horizontal overflows.
- **Unbreakable long strings**: `job_detail.py:L39` and `document_detail.py` technical rows lack `word-break: break-all` / `min-width: 0`.
- **Touch targets `< 44px`**: `form_controls.py:L29` (`18px`), `document_upload.py:L160` (`22px`), `layout.py:L422` (`24px`), `widget.css:L532` (`24px`), `widget.css:L206` (`30px`), `widget.css:L741` (`32px`), `ui.py:L115` (`32px`), `chat.py:L665` (`~15×19px` dots).
- **Hover-only affordances**: Chat dot rail previews (`chat.py:L640`) and link hovercards (`chat.py:L92`) have no touch alternative; thread rename/delete require opening `⋯` (good on touch, good).
- **Z-index conflicts**: `rag-link-hovercard` (`9998`) > Radix portals (~`50`) > widget preview drawer (`60`) > chat dot rail/FABs (`15`). Centralize z-index scale in CSS custom properties.

---

## 5. Client-Side & Browser DevTools Security Review ("Inspect / Network Tab")

### Plain-English Guide: What Can and Cannot Be Hidden from DevTools
Anyone using a browser can press `F12` (Inspect / Network / Console / Application / Sources) and see **everything that enters their browser**. You cannot hide client-side code or data sent to the browser:
- **CANNOT be hidden from the user's browser**: All HTML, CSS, JavaScript (`widget.js`, `loader.js`, compiled React bundles), every WebSocket `/_event` message sent or received, every `localStorage`/`sessionStorage`/non-`HttpOnly` cookie, every `fetch`/image/iframe URL and response body, every `rx.State` public variable (all `207` `AppState` fields and `116` `WidgetState` fields!), and `data-rag-bootstrap` attributes on widget iframes.
- **CAN be hidden from browser DevTools (server-side only)**: Backend API keys (Gemini, Supabase service-role, Cloudinary secrets, `WIDGET_HMAC_SECRET`, `REFLEX_SECRET_KEY`), DB credentials, internal system prompts (`system_instructions`), document ownership IDs (`owner_id`), raw backend SQL/embeddings, and **Reflex private `_vars`** (prefixed with `_`, stored only in server Python RAM/Redis and never serialized over `/_event`). `HttpOnly` cookies also hide tokens from **JavaScript / XSS** (though the browser user can still inspect their own cookie value in DevTools Application tab).

### Data Exposure Map (Every Channel Crossing Into the Browser)

```mermaid
flowchart TD
  B["Browser (DevTools sees all client JS, Storage, WS, HTTP)"]
  B <-->|"Socket.IO /_event (EXPOSES: 207 AppState + 116 WidgetState vars, passwords on keystroke, JWTs)"| RX["Reflex Server (Python)"]
  RX -->|"httpx Bearer JWT (Hidden from Browser Network tab!)"| FA["FastAPI Backend"]
  B -->|"Direct GET /_upload/staged/* (UNAUTHENTICATED!)"| RX
  B -->|"Direct GET Cloudinary / local preview URL, YouTube img/iframe"| EXT["External / FastAPI Media"]
  HOST["Host Website"] -->|"Direct GET /widget/v1/loader.js & /frame/{id}"| FA
  IF["Widget Iframe (JS sees bootstrap JSON, session_token, SSE stream)"] <-->|"Direct fetch /v1/widget/*"| FA
```

#### 1. `api_client.py` (Reflex Python → FastAPI)
- Authenticated dashboard API calls (`list_documents`, `ask`, `retrieve`, `create_widget`, etc.) execute **server-side in Python** via `httpx`, so raw backend REST calls, headers, and unmapped fields **do not appear** in the browser's Network tab.
- **Exception**: Media URLs (`preview_url`, `preview_embed_url`, `asset.url`, `asset.download_url`), YouTube thumbnails (`document_youtube.py:L93`), and widget preview iframe (`preview_iframe_url`) load directly in the browser.
- **Leak risk**: `_friendly_error` (`api_client.py:L58-L71`) and `except Exception as exc` (`L173-L174`) copy raw response snippets and Python exception strings into public state (`docs_error`, `chat_error`, `job_error`).

#### 2. Reflex WebSocket `/_event` State Serialization (All `323` Public Vars!)
Verified directly from compiled `frontend/.web/utils/context.jsx` and Python AST:
- **`AppState` (`207` public fields + `51` `@rx.var`, `0` private `_vars`)** — **all** serialized to the client whenever mutated. Sensitive/internal fields exposed over `/_event`:
  - `access_token`, `refresh_token` (**Critical — B1**)
  - `login_password`, `signup_password`, `signup_confirm_password` (**Critical — B3**, plaintext echoed over WS on every keystroke!)
  - `pending_code_verifier` (OAuth PKCE secret verifier!)
  - `active_selection_token`, `trash_selection_token`, `oversize_token`
  - `bulk_confirm_idempotency_key`
  - `user_id`, `user_email`, `rl_policy`, `backend_env_snippet`, `upload_storage_backend`
  - Internal loop counters/flags (`poll_generation`, `bulk_poll_generation`, `docs_search_generation`, `sidebar_bootstrap_inflight`, `skip_typing_flag`, `bulk_reported_terminal_ids`, `bulk_refreshed_cleanup_ids`).
- **`WidgetState` (`116` public fields + `9` `@rx.var`, `0` private `_vars`)** — also note: `system_instructions` is exposed to the authenticated widget owner (expected for editing; must never leak to public widget iframe — verified `widget_public.py` strips it).

#### 3. Browser Storage & Cookies
| Key | Storage | Attribute / Risk |
| --- | --- | --- |
| `rag_access_token` | `localStorage` (`state.py:L880`) | **Blocker (B1)**: readable by any JS/XSS. Expires normally, refreshed silently. |
| `rag_refresh_token` | `localStorage` (`state.py:L881`) | **Blocker (B1)**: high-value long-lived rotating credential readable by any JS/XSS. |
| `rag_oauth_provider`, `rag_oauth_verifier` | `localStorage` (`state.py:L891-L892`) | **Major**: PKCE verifier persists in `localStorage` across tabs instead of short-lived `sessionStorage` or server-side session; never cleared if user abandons OAuth flow. |
| `rag_last_auth_method` | Cookie (`state.py:L894-L901`) | Low risk UX flag (`SameSite=Lax`, 30 days). Note: `secure=True if _LAST_AUTH_COOKIE_SECURE else None` only sets `Secure` if `FRONTEND_BASE_URL` env is `https://` at import time. |
| `rag_pref_*` | `localStorage` (`state.py:L916-L920`) | Low risk UI prefs. |
| `rag_wgt_sess_<publicId>` | Host site `localStorage` or `sessionStorage` (`loader.js:L30-L59`) | Opaque visitor token (`wgs_...`). Stored on **host website's origin**, so any XSS/third-party script (analytics, ads) on the customer's website can read and hijack the visitor's widget session! Defaulting to `memory` or `session` reduces blast radius; note `persistence` fallback mismatch (`memory` vs `local`). |
| Backend `HttpOnly` + CSRF cookies (`auth.py:L173-L199`) | Set by FastAPI `POST /v1/auth/login` | **Completely unused** by the frontend (because `httpx` in Reflex receives the cookie and throws it away; `backend/api/app.py:L79` also sets `allow_credentials=False`). |

#### 4. `export_utils.py`, Uploads, & Downloads
- Filenames sanitized via `_safe_filename` (`export_utils.py:L22-L24`: `[A-Za-z0-9]+` slug capped at 48 chars — safe against path traversal and header injection).
- `parse_xml` (`export_utils.py:L459,L477`) uses hardcoded constant XML strings (safe).
- `_fetch_image_bytes` (`L151-L180`) gated by `ALLOW_EXPORT_REMOTE_IMAGES=false`, validates HTTPS + public IP + redirects + MIME + 2 MB cap + `Image.MAX_IMAGE_PIXELS=25_000_000` (default-off guard; minor DNS-rebinding TOCTOU).
- `UploadedFilesHeadersMiddleware` (`reflex_components_core/plugin.py:L75`) adds `X-Content-Type-Options: nosniff` and `Content-Disposition: attachment` on non-PDFs (prevents inline HTML XSS on `/_upload`), **but lacks any authentication check** and staged files stay on disk indefinitely (**B2**).

#### 5. `rx.html`, `rx.markdown`, `rx.script`, `rx.call_script`, & `custom.css`
- **`rx.markdown` (`chat.py:L1025`)**: Compiled JSX uses `rehypeRaw` → `rehypeSanitize` (with `defaultSchema` allowing only `className` matching `/^language-./`, `math-inline`, `math-display` on `<code>`). Proper order prevents inline `<script>` / event-handler XSS. **However**, `ComponentMap` leaves `<a>` without `rel="noopener noreferrer"` until hover/left-click.
- **`rx.html` (`widgets.py:L1000`)**: Compiled JSX wraps dynamic string in `DOMPurify.sanitize(html, {FORBID_TAGS: ["style"], FORBID_ATTR: ["style"]})`. Safe against script/style injection; redundant bundle weight (`1.57 MB` disk).
- **`rx.html` (`ui.py:L11`, `login.py:L65`)**: Static hardcoded SVG strings only.
- **`rx.call_script` (`meta.py:L55,L64`, `widget_state.py:L437,L1093`)**: Properly JSON-escaped (and `widget_state.py:L429-L430` also escapes `<` as `\u003c`).
- **`rx.call_script` (`chat.py:L646`)**: **Blocker (B4)** — raw string concatenation of `marker.msg_id` into JS executed via `eval()`/`new Function()`!
- **`rx.script(_ENTER_SEND_SCRIPT)` (`chat.py:L1504`)**: Hardcoded trusted literal; uses `textContent` (no `innerHTML` XSS in hovercard). Good zero-egress fix (no longer calls `google.com/s2/favicons` or `api.microlink.io`, though `frontend/README.md:L141` still falsely says it does!).
- **`custom.css`**: No `expression()`, `@import`, or remote `url()` assets.

#### 6. Embeddable Widget Security (`loader.js`, `widget.js`, `widget.css`, `widget_public.py`, `widget_security.py`)
- **DOM XSS**: `widget.js` contains **zero** `innerHTML` / `outerHTML` / `document.write` / `eval` calls; all Markdown, citations, messages, and SVGs use `createElement` + `textContent` + `createElementNS`. `safeUrl()` restricts images/avatars to `https:` only; `SAFE_LINK_RE` restricts links to `http:`, `https:`, `mailto:` with `target="_blank" rel="noopener noreferrer"`. `safeHex()` validates strict `#RRGGBB`.
- **`postMessage` origin checks**:
  - `loader.js:L250-L253`: Checks `event.source === inst.iframe.contentWindow`, `event.origin === inst.widgetOrigin`, and `data.source === "rag-studio-widget"`.
  - `widget.js:L1480-L1526`: Preview mode validates `bootstrap.dashboard_origins.indexOf(event.origin) !== -1`. Live mode checks `event.source === window.parent`, `isAllowedHostOrigin(event.origin, bootstrap)` on `host-init`, and exact `event.origin === state.hostOrigin` on subsequent commands.
  - **Gap**: `widget.js:L396` uses `target = "*"` for pre-init `ready` and fatal `error` messages (send minimal payload on `ready`, omit `title`/`layout` until verified).
- **CSS leakage / Shadow DOM**: Runs inside a cross-origin `<iframe>` (stronger isolation than Shadow DOM — host CSS and JS cannot touch the widget DOM, and widget CSS cannot leak to the host!).
- **CSP compatibility**: `widget_security.py:L278-L299` enforces `script-src 'self'`, `base-uri 'none'`, `form-action 'self'`, `connect-src 'self' <api_origin>`, and dynamic `frame-ancestors` (deny-by-default `'none'`). Note `style-src 'self' 'unsafe-inline' https://fonts.googleapis.com` allows inline styles (needed for dynamic CSS vars or tighten later). `img-src 'self' https: data:` is broad (allows tracking pixels if LLM ever emits arbitrary external HTTPS image URLs).
- **CSRF / Origin spoofing**: `POST /v1/widget/public/{id}/sessions` validates `parent_origin` JSON body, which non-browser attackers (`curl`) can spoof easily. Defense relies on CSP `frame-ancestors` (for browsers), rate limiting (`_enforce_widget_rate_limits`), and keeping `public_widgets_enabled` / `L0_PUBLIC` document classification strict.
- **Clickjacking**: Mitigated via `frame-ancestors` on `/widget/v1/frame/{public_id}` and `/widget/v1/preview`.
- **Supply-chain / SRI**: **Missing** `integrity="sha384-..."` + `crossorigin="anonymous"` on generated `<script src=".../loader.js">` snippets (`backend/api/routes/widgets.py:L81-L125`). Requires immutable versioned filenames before enabling.

#### 7. Auth Pages (`auth_callback.py`, `login.py`, `signup.py`)
- **Open redirect**: Backend `auth.py:L255-L275` strictly checks scheme, host, port, and exact path `/auth/callback`. Frontend `start_oauth_login` (`state.py:L2104`) only checks `startswith(("https://", "http://"))` — should require `https://` in production and verify the URL host matches the configured Supabase project URL.
- **Token-in-URL / Referrer leaks**: OAuth PKCE `?code=...` sits in `window.location.search` during callback exchange; `auth_callback.py` lacks `<meta name="referrer" content="no-referrer">` and does not strip `?code=` via `history.replaceState` before redirecting/rendering errors.
- **Session fixation**: Backend uses fresh Supabase tokens on login/exchange and revokes JWT + `sid` on logout (`auth.py:L226-L236`), **but** `state.py` does not pass/verify an OAuth `state` parameter alongside PKCE, allowing login-CSRF (attacker initiates OAuth on their account and sends `?code=` URL to victim).
- **Browser autofill / credential leak**: Missing `<form>` and `autoComplete` attributes degrade password manager safety; keystroke WebSocket sync exposes plaintext passwords (**B3**).

---

## 6. File-by-File Coverage Matrix

Every file in scope was inspected completely (except `bun.lock` noted as lockfile metadata, and `frontend/.env` excluded per security policy — never read).

| # | File Path | Lines | Status | Blockers | Majors | Nits | Key Findings |
| :---: | --- | :---: | --- | :---: | :---: | :---: | --- |
| 1 | `frontend/.env.example` | 7 | Full | 0 | 0 | 0 | Placeholder values only; documents `RAG_BACKEND_URL` & `REFLEX_SECRET_KEY`. |
| 2 | `frontend/.gitignore` | 12 | Full | 0 | 0 | 0 | Ignores `.env`, `.web`, `uploaded_files/`, `.states/`, `.venv/`. |
| 3 | `frontend/README.md` | 162 | Full | 0 | 2 | 1 | Stale docs: claims `google.com/s2/favicons` & `api.microlink.io` still called (`L141`); claims `rag_backend_url` stored in `localStorage` (`L97`); `Pillow>=10` vs `>=12,<14` (`L13`). |
| 4 | `frontend/requirements.txt` | 6 | Full | 0 | 0 | 1 | Loose upper bound `<1` on `reflex` (`0.12.1.post1` installed); doc drift on `Pillow`. |
| 5 | `frontend/rxconfig.py` | 22 | Full | 0 | 2 | 0 | No explicit prod CORS/proxy config; build-time `appearance="light"`. |
| 6 | `frontend/assets/custom.css` | 1,024 | Full | 1 | 5 | 2 | `100vh` (`L117`), `resize: horizontal` (`L113`), hovercard `340px`/`z-index: 9998`, reduced-motion incomplete, table overflow, `.rag-page-safe` masking overflow. |
| 7 | `frontend/assets/favicon.svg` | 20 | Full | 0 | 0 | 0 | Valid geometric SVG; not suitable as iOS `apple-touch-icon`. |
| 8 | `frontend/reflex.lock/package.json` | 48 | Full | 0 | 1 | 0 | Heavy markdown/KaTeX/DOMPurify/lucide deps verified via `node_modules` disk sizes. |
| 9 | `frontend/reflex.lock/bun.lock` | 1,490 | Lockfile | — | — | — | Generated Bun lockfile (audited via `package.json` + `.web/node_modules`). |
| 10 | `frontend/rag_studio/__init__.py` | 1 | Full | 0 | 0 | 0 | Module docstring only. |
| 11 | `frontend/rag_studio/api_client.py` | 660 | Full | 0 | 4 | 2 | Unclosed `httpx.AsyncClient` pool; raw exception/body echoed to UI; long `130–180s` timeouts; unused `csrf_token` param; `422` list-item bug. |
| 12 | `frontend/rag_studio/export_utils.py` | 499 | Full | 0 | 6 | 2 | `wordWrap="CJK"` breaks English mid-word; Latin-1 fonts break Unicode; equal table widths; silent image drops; parser gaps; `ParagraphStyle` loop; DNS TOCTOU. |
| 13 | `frontend/rag_studio/meta.py` | 131 | Full | 0 | 2 | 1 | Relative `/favicon.svg` for `og:image`; `sync_browser_url` leaks stale query params; `eval()` meta sync. |
| 14 | `frontend/rag_studio/rag_studio.py` | 216 | Full | 0 | 1 | 2 | External Google Fonts render-blocking; SVG `apple-touch-icon`; bare default 404 route. |
| 15 | `frontend/rag_studio/state.py` | 4,599 | Full | 5 | 14 | 3 | `localStorage` tokens (**B1**); unauth `/_upload` staged files (**B2**); plaintext passwords (**B3**); blocking 50 MB `read_bytes()` (**B8**); `_typewriter_reveal` WS storm (**B9**); lockless bg refresh; `_REFRESH_LOCKS` leak; `query_mode` override; silent search 401; stale thread append race; serial cleanup; dead `handle_document_upload`. |
| 16 | `frontend/rag_studio/widget_state.py` | 1,582 | Full | 0 | 9 | 0 | Preview `setTimeout` flood on keystroke; 5-call waterfall; serial bulk classification; `persistence` default mismatch; numeric input swallow; duplicate publish save; silent sidebar errors; `busy_doc_id` clobber. |
| 17 | `frontend/rag_studio/components/__init__.py` | 1 | Full | 0 | 0 | 0 | Module docstring only. |
| 18 | `frontend/rag_studio/components/form_controls.py` | 401 | Full | 0 | 3 | 1 | `18px` info button; missing `<label>` association; color picker invalid/white-swatch UX; regex highlighter edge cases. |
| 19 | `frontend/rag_studio/components/layout.py` | 920 | Full | 1 | 8 | 1 | `100vh` (**B7**); non-semantic `div` rows/headers; `24px` buttons; `side="right"` mobile drawer menus; fixed `136px` truncate; `on_mount` race; `resize: horizontal`. |
| 20 | `frontend/rag_studio/components/ui.py` | 651 | Full | 0 | 4 | 1 | Non-keyboard `thinking_accordion` `div`; `32px` theme button; `stat_card` repeated `<h1>`; unguarded animations; `rx.html` SVG. |
| 21 | `frontend/rag_studio/pages/__init__.py` | 1 | Full | 0 | 0 | 0 | Module docstring only. |
| 22 | `frontend/rag_studio/pages/auth_callback.py` | 109 | Full | 1 | 1 | 0 | `100vh` (**B7**); missing `no-referrer` meta & `?code=` cleanup. |
| 23 | `frontend/rag_studio/pages/chat.py` | 1,527 | Full | 3 | 10 | 1 | Checkbox double-toggle (**B5**); unescaped `rx.call_script` (**B4**); `100vh` (**B7**); lazy `rel="noopener"`; hovercard 320/340px mismatch; MD table overflow; FAB overlap; keyboard-unusable dot rail; listener leak / unconditional height reset; dead commented badge. |
| 24 | `frontend/rag_studio/pages/document_detail.py` | 694 | Full | 0 | 5 | 1 | Unsandboxed `600px` PDF iframe; YouTube iframe attributes; missing `aria-label` on close; switch not disabled while busy; missing `alt`/`lazy`/CLS dims; `min_width="140px"` UUID wrap. |
| 25 | `frontend/rag_studio/pages/document_upload.py` | 775 | Full | 1 | 6 | 0 | Unauth `/_upload` preview (**B2**); unsandboxed `600px` PDF iframe; double `addEvents` on `×`; `22px` close target; `108px` tile spacing; modal clips buttons; oversize dialog missing `on_open_change` cleanup; no `accept` filter. |
| 26 | `frontend/rag_studio/pages/document_youtube.py` | 227 | Full | 0 | 3 | 0 | External YouTube thumbnail probe with no fallback; shared `upload_advanced_open`; missing `<form>` Enter submit. |
| 27 | `frontend/rag_studio/pages/documents.py` | 899 | Full | 0 | 6 | 1 | `on_open_auto_focus` race; 7-col horizontal scroll table; `320px` truncate; extra `stop_propagation` event; narrow pagination/filter crowding; dead `rx.cond(..., "solid", "solid")`. |
| 28 | `frontend/rag_studio/pages/job_detail.py` | 239 | Full | 0 | 3 | 0 | `5+4` orphan stage grid; UUID overflow (`word-break` missing); unvalidated external `preview_url` scheme. |
| 29 | `frontend/rag_studio/pages/login.py` | 229 | Full | 2 | 4 | 1 | Plaintext password WS sync (**B3**); `100vh` (**B7**); no `<form>`/`autoComplete`; fixed `theme_menu` collision; exposes `.env` variable names; `rx.html` SVGs. |
| 30 | `frontend/rag_studio/pages/settings.py` | 195 | Full | 0 | 5 | 1 | `320px` segmented control crowding; missing `aria-pressed`/wrap; `Sign out` missing loading state; no reset confirm; `default_query_mode` silently overridden by `on_chat_load`. |
| 31 | `frontend/rag_studio/pages/signup.py` | 148 | Full | 2 | 2 | 0 | Plaintext password WS sync (**B3**); `100vh` (**B7**); no `<form>`/`autoComplete`; fixed `theme_menu` collision. |
| 32 | `frontend/rag_studio/pages/widgets.py` | 1,790 | Full | 1 | 10 | 1 | `100vh` preview drawer (**B7**); unsandboxed preview iframe; `1280px` cramped `512px` editor; hidden tab scrollbar; `DOMPurify` bundle bloat; numeric input swallow; `132px` select crushing mobile doc names; icon-only device tabs; fake `378px` "Desktop" preview; stacked mobile buttons; unused `_create_dialog`/`_widget_chip`. |
| 33 | `backend/static/widget/loader.js` | 373 | Full | 0 | 6 | 2 | Same-origin `sandbox` warning; unthrottled `resize` + janky `width/height` transition; `280px` clamp overflow; `loading="eager"`; missing SRI (via `widgets.py` snippets). |
| 34 | `backend/static/widget/widget.css` | 828 | Full | 0 | 8 | 1 | Undefined `--wgt-bot-text` (`L806`); `<44px` touch targets; `.wgt-more-menu` clipping; `220px` edit box overflow; `color-mix` fallback missing; `13.5px` iOS auto-zoom; zero `prefers-reduced-motion`; missing focus rings. |
| 35 | `backend/static/widget/widget.js` | 1,553 | Full | 1 | 10 | 3 | `⋯` menu Retry duplicates user msg & skips DB rewind (**B6**); SSE multi-line `data:` bug; O(N²) full Markdown re-render per frame; Markdown gaps (tables/images/nested lists/parens); `"*"` pre-init `postMessage`; `persistence` mismatch; `isExpanded` desktop leak; `host-init` error repaint; focus trap/return missing; edit box focus/Escape; `copyWithFeedback` lies on failure. |

**Supporting Read-Only Backend Files Verified:** `backend/api/routes/widget_public.py` (`805` lines), `backend/api/routes/auth.py` (`322` lines), `backend/core/widget_security.py` (`299` lines), `backend/api/app.py` (`96` lines), `backend/api/dependencies.py` (cookie/Bearer/CSRF lines `1–82`), `backend/api/routes/widgets.py` (integration snippet builder lines `69–125`).
