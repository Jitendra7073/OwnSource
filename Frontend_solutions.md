# Frontend & Embeddable Widget Remediation Solutions (`Frontend_solutions.md`)

**Target Scope:** `frontend/` (Reflex `0.12.1.post1`, React `19.3.1`, React Router `8.5.5`, Vite `8.3.8`, Radix Themes `3.3.0`) and `backend/static/widget/` (`loader.js`, `widget.js`, `widget.css`), plus cross-layer integration contracts with `backend/` and `database/`.  
**Source Review:** `Frontend_code_review.md` (**9 unique Blockers / 18 file entries**, **140 Major file entries**, **29 Nit file entries** = **187 file entries** across 28 files with findings, out of 35 audited files).  
**Aligned Specification:** `SPEC.md` (Contracts 1–6 and Global Execution Phases 1–6).

---

## 1. Executive Summary

The RAG Studio dashboard compiles to a Client-Side Rendered (CSR) SPA (`frontend/.web/react-router.config.js`: `"ssr": false`) backed by Reflex's stateful Python ASGI WebSocket server (`/_event` on `:8001`), while the embeddable widget (`/widget/v1/frame/{public_id}` and `/widget/v1/preview`) renders server-issued minimal HTML running vanilla `widget.js` (`56.3 KB`) and `widget.css` (`16.3 KB`).

Two systemic root causes drive the production blockers and major defects:
1. **Broken Auth & Staging Trust Boundaries:** Backend `auth.py` already issues `HttpOnly` (`rag_session`) and CSRF (`rag_csrf`) cookies, yet `api_client.py` discards them, `backend/api/app.py:L79` sets `allow_credentials=False`, `state.py:L880-L892` stores Supabase JWTs and PKCE verifiers in JS-readable `rx.LocalStorage`, login/signup inputs stream plaintext passwords over WebSocket `/_event` on every keypress (`FE-B3`), and pre-submit staged uploads sit on Reflex's unauthenticated `/_upload/staged/*` static mount with no TTL sweep or logout wipe (`FE-B2`).
2. **Monolithic State & Re-render Amplification:** `AppState` (`4,599` lines, `207` public vars, `51` `@rx.var`, `0` private `_vars`) and `WidgetState` (`1,582` lines, `116` public vars, `0` private `_vars`) serialize `323` fields in `context.jsx`. `_typewriter_reveal` mutates `active_messages` every `18 ms`, amplifying WS JSON deltas across `display_messages` and `request_markers` and forcing full `ReactMarkdown` + KaTeX + Prism re-parses (`FE-B9`). Meanwhile `widget.js` duplicates user turns on `⋯` Retry without calling a backend rewind endpoint (`FE-B6`) and rebuilds the entire Markdown DOM per `requestAnimationFrame` during SSE streaming (`FE-M-WJS2`).

### Remediation Roadmap (Aligned to `SPEC.md` Global Phases 3–6)

| Global Phase | Frontend Execution Steps | Focus & Deliverables |
| --- | --- | --- |
| **Phase 3** | `FE-01` .. `FE-04` | Same-origin `HttpOnly` cookie bridge + `_private` vars + `rx.form.root` (`FE-B1`, `FE-B3`); private upload staging + Reflex `api_transformer` signed preview / `blob:` URL + `httpx` streaming (`FE-B2`, `FE-B8`); eliminate `rx.call_script` XSS (`FE-B4`), checkbox double-toggle (`FE-B5`), unsafe links, and raw error leaks. |
| **Phase 4** | `FE-05` .. `FE-07` | Widget `POST /v1/widget/sessions/current/rewind` integration (`FE-B6`), multi-line SSE `data:` `\n` join, throttled Markdown DOM streaming, dedicated widget origin + `loader.js` lazy mount + SRI + `wta_*` opaque proxy asset URLs, and iframe sandboxing (`FE-M-DD1`, `FE-M-DD2`, `FE-M-UP1`). |
| **Phase 5** | `FE-08` .. `FE-11` | Delete `_typewriter_reveal` loop (`FE-B9`), split `AppState` into domain substates, `_`-prefix 20+ internal flags, stable `rx.foreach` keys, `POST /v1/retrieve` provenance forwarding, `WidgetState` `asyncio.gather` + batch classification, drop `DOMPurify`/`rx.html`, lazy-load KaTeX, self-host WOFF2, fix `query_mode` settings override & visibility-paused polling. |
| **Phase 6** | `FE-12` .. `FE-17` | `100vh -> 100dvh` + `env(safe-area-inset-bottom)` (`FE-B7`), `md -> lg` sidebar/grid breakpoint shift, `1280px` widget editor fix, `widget.css` `--wgt-bot-fg` / `16px` mobile textarea / dynamic `.wgt-more-menu` flip / `44px` touch targets / `prefers-reduced-motion`, WCAG `<button>`/`<label>`/`aria-*` fixes, `export_utils.py` Unicode `TTFont` + `wordWrap` + table widths + image placeholders, and all 29 Nits. |

---

## 2. Cross-Layer Dependency Map

| Global Phase | Frontend Step(s) & IDs | Required Backend (`BE-*`) & Database (`DB-*`) Contracts |
| --- | --- | --- |
| **Phase 3** | `FE-01` (`FE-B1`, `FE-B3`, `FE-M-LOG1`, `FE-M-SGN1`, `FE-M-CB1`, `FE-M-ST3`) | **`BE-B-04`, `BE-M-02`, `BE-M-08`, `BE-N-02`:** Same-origin reverse proxy (or `allow_credentials=True` + exact origins in `backend/api/app.py`); `auth.py:signup()` attaches cookies on immediate session; `auth.py:_attach_session_cookies()` sets both `rag_session` (`HttpOnly`) and `rag_refresh` (`HttpOnly`, `Path=/v1/auth/refresh`); HMAC-bound `rag_csrf`; OAuth cryptographic `state` validation.<br>**`DB-B-02`, `DB-M-15`, `BE-M-03`, `BE-M-04`:** Fail-closed HTTP `503` on revocation/auth rate limit (frontend shows transient retry banner without wiping state).<br>**`DB-B-01`, `BE-B-01`:** `REFLEX_REDIS_URL` on `redis-cache` if running multi-worker Reflex BFF session store. |
| **Phase 3** | `FE-02` (`FE-B2`, `FE-B8`, `FE-M-ST10`, `FE-M-ST11`, `FE-M-UP6`) | **`BE-B-03`, `BE-B-07`, `BE-M-18`, `DB-B-05`, `DB-B-06`:** Pre-submit staged previews remain strictly inside Reflex (`client blob:` URL or Reflex `app.api` `:8001` HMAC-signed route) before upload; once submitted via streaming `httpx`, FastAPI `upload_document` runs magic-byte check and delegates deep parsing to isolated `worker`. |
| **Phase 4** | `FE-05` (`FE-B6`, `FE-M-WJS1`, `FE-M-WJS2`, `FE-M-WJS3`) | **`BE-M-11` + Proposed New Rewind Endpoint:** Backend adds `POST /v1/widget/sessions/current/rewind` (`widget_repository.rewind_session_messages` scoped to `source='widget'`); `rag_service.iter_rag_answer_chunks()` streams tokens with 160-char sliding-window DLP, `: ping\n\n` keepalives, and sanitized `error` events. |
| **Phase 4** | `FE-06` (`FE-M-LDR1`, `FE-M-LDR4..6`, `FE-M-WJS4,5,7,8,10`, `FE-M-WGT1`) | **`BE-B-02`, `BE-B-05`, `BE-M-09`, `BE-M-10`, `BE-N-04`:** `widget_public.py` strips `allowed_origins`, loads only the 1 configured font family (`font_family`), serves immutable versioned `/widget/v1/<sha12>/loader.js` for SRI `integrity="sha384-..."`, enforces HTTP `Origin == body.parent_origin`, issues `wta_*` opaque proxy asset URLs rooted at `PUBLIC_API_BASE_URL`, and constructs dynamic `img-src` CSP (`widget_security.py`). |
| **Phase 5** | `FE-08`, `FE-09`, `FE-10` (`FE-B9`, `FE-M-ST1..14`, `FE-M-WS1..9`) | **`BE-B-06`, `BE-M-17`, `BE-M-21`, `DB-M-10`:** Both `POST /v1/answers` and `POST /v1/retrieve` return `source_provenance` + `provenance_token` (`POST /v1/retrieve` wraps `{sources, source_provenance, provenance_token}` with stripped raw metadata), and `state.py` forwards both to `POST /v1/chats/{id}/messages`.<br>**Batch Endpoints (Contract 6):** Backend adds `PATCH /v1/documents/bulk-classification` (`FE-M-WS3`) and `POST /v1/chats/cleanup-empty` (`FE-M-ST5`). |

---

## 3. 100% Finding-to-Solution Coverage Matrix

Every single one of the **9 unique Blockers (18 file entries)**, **140 Major file entries**, and **29 Nit file entries** from `Frontend_code_review.md` and `SPEC.md` Section 4.3 is mapped below.

| Canonical ID | Sev | Phase | Step ID | Affected File(s) & Line(s) | Grouping Rationale (if grouped) |
| :--- | :---: | :---: | :---: | :--- | :--- |
| `FE-B1` | Blocker (1) | Phase 3 | `FE-01` | `frontend/rag_studio/state.py:L880-L892` | Grouped with `FE-B3`/`FE-M-LOG1`/`FE-M-SGN1`/`FE-M-CB1`/`FE-M-ST3` (unified Contract 1 auth & session architecture). |
| `FE-B2` | Blocker (2) | Phase 3 | `FE-02` | `frontend/rag_studio/state.py:L3079-L3170,L1172-L1263`; `frontend/rag_studio/pages/document_upload.py:L51,L368,L386` | Both entries share unauthenticated `/_upload/staged/*` static staging. |
| `FE-B3` | Blocker (3) | Phase 3 | `FE-01` | `frontend/rag_studio/state.py:L904-L908,L1680-L1697`; `frontend/rag_studio/pages/login.py:L164-L202`; `frontend/rag_studio/pages/signup.py:L55-L115` | All 3 entries share controlled keystroke password sync over WS. |
| `FE-B4` | Blocker (1) | Phase 3 | `FE-03` | `frontend/rag_studio/pages/chat.py:L645-L647` | Grouped with click/link XSS & double-handler DOM fixes in `FE-03`. |
| `FE-B5` | Blocker (1) | Phase 3 | `FE-03` | `frontend/rag_studio/pages/chat.py:L296-L330` | Same `chat.py` event-handling fix batch (`FE-03`). |
| `FE-B6` | Blocker (1) | Phase 4 | `FE-05` | `backend/static/widget/widget.js:L798-L807,L977` | Grouped with widget SSE & Markdown runtime (`FE-05`). |
| `FE-B7` | Blocker (7) | Phase 6 | `FE-12` | `frontend/rag_studio/components/layout.py:L811,L898,L908,L916`; `frontend/rag_studio/pages/chat.py:L1523`; `frontend/assets/custom.css:L117`; `frontend/rag_studio/pages/widgets.py:L1341`; `frontend/rag_studio/pages/login.py:L226`; `frontend/rag_studio/pages/signup.py:L145`; `frontend/rag_studio/pages/auth_callback.py:L105` | Exact same `100vh` mobile viewport clipping root cause & `100dvh` + safe-area fix across all 7 files. |
| `FE-B8` | Blocker (1) | Phase 3 | `FE-02` | `frontend/rag_studio/state.py:L3224,L3458` | Grouped with private upload staging pipeline (`FE-02`). |
| `FE-B9` | Blocker (1) | Phase 5 | `FE-08` | `frontend/rag_studio/state.py:L4262-L4301` | Grouped with `AppState` splitting & render pipeline overhaul (`FE-08`). |
| `FE-M-DOC1`, `FE-M-DOC2` | Major (2) | Phase 5 | `FE-08` | `frontend/README.md:L97,L141` | Stale architecture docs resolved alongside `localStorage`/hovercard refactor. |
| `FE-M-CFG1` | Major (1) | Phase 3 | `FE-04` | `frontend/rxconfig.py:L4-L21` | Grouped with `api_client.py` & backend transport config (`FE-04`). |
| `FE-M-CFG2` | Major (1) | Phase 5 | `FE-11` | `frontend/rxconfig.py:L12` | Theme hydration alignment with `_document.js` & fonts (`FE-11`). |
| `FE-M-CSS1`, `FE-M-CSS2`, `FE-M-CSS3`, `FE-M-CSS4`, `FE-M-CSS5` | Major (5) | Phase 6 | `FE-12` | `frontend/assets/custom.css:L99-L103,L113,L414-L433,L519-L520,L641-L645,L724-L729,L962-L967` | All CSS layout/motion/focus-ring/overflow fixes (`FE-M-CSS5` covers both `.rag-page-safe` and `outline: none !important`). |
| `FE-M-PKG1` | Major (1) | Phase 5 | `FE-11` | `frontend/reflex.lock/package.json` | Bundle trimming (`katex`, `dompurify`, syntax themes) in `FE-11` (+ `FE-10`). |
| `FE-M-API1`, `FE-M-API2`, `FE-M-API3`, `FE-M-API4` | Major (4) | Phase 3 | `FE-04` | `frontend/rag_studio/api_client.py:L58-L71,L106-L120,L173-L174,L445,L488` | All HTTP client lifecycle, error sanitization, and timeout fixes in `api_client.py`. |
| `FE-M-EXP1`, `FE-M-EXP2`, `FE-M-EXP3`, `FE-M-EXP4`, `FE-M-EXP5`, `FE-M-EXP6` | Major (6) | Phase 6 | `FE-16` | `frontend/rag_studio/export_utils.py:L27-L119,L185-L202,L248-L280,L338-L341,L362-L375,L413-L499` | Complete PDF/DOCX/MD exporter hardening in `export_utils.py`. |
| `FE-M-META1`, `FE-M-META2` | Major (2) | Phase 6 | `FE-13` | `frontend/rag_studio/meta.py:L18-L30,L58-L68` | URL query reset & OG image absolute URL fixes. |
| `FE-M-APP1` | Major (1) | Phase 5 | `FE-11` | `frontend/rag_studio/rag_studio.py:L32-L35` | Self-hosted WOFF2 font optimization (`FE-11`). |
| `FE-M-ST3` | Major (1) | Phase 3 | `FE-01` | `frontend/rag_studio/state.py:L2093-L2142` | OAuth PKCE `state` & `https://` enforcement (`FE-01`). |
| `FE-M-ST10`, `FE-M-ST11` | Major (2) | Phase 3 | `FE-02` | `frontend/rag_studio/state.py:L3101-L3106,L3207-L3272` | Upload staging validation & batch oversize recovery (`FE-02`). |
| `FE-M-ST14` | Major (1) | Phase 5 | `FE-08` | `frontend/rag_studio/state.py` (207 vars, 0 private, `L4003-L4038`) | State splitting + private `_vars` + removing `all_docs` duplication (`FE-08`). |
| `FE-M-ST1`, `FE-M-ST2`, `FE-M-ST4`, `FE-M-ST5`, `FE-M-ST6`, `FE-M-ST7`, `FE-M-ST8`, `FE-M-ST9`, `FE-M-ST12`, `FE-M-ST13` | Major (10) | Phase 5 | `FE-09` | `frontend/rag_studio/state.py:L174-L179,L1788-L1817,L1944-L1953,L2617-L2911,L3738-L3793,L4001,L4010-L4013,L4051-L4066,L4076,L4357-L4451,L4511-L4542` | All remaining `state.py` concurrency, polling, settings-override, and thread-race defects. |
| `FE-M-WS1`, `FE-M-WS2`, `FE-M-WS3`, `FE-M-WS4`, `FE-M-WS5`, `FE-M-WS6`, `FE-M-WS7`, `FE-M-WS8`, `FE-M-WS9` | Major (9) | Phase 5 | `FE-10` | `frontend/rag_studio/widget_state.py:L310,L417-L437,L504,L645-L680,L850-L883,L1037-L1044,L1158-L1168,L1294-L1360,L1374-L1435` | All `WidgetState` preview sync, waterfall, batch classification & validation fixes. |
| `FE-M-FC1`, `FE-M-FC2` | Major (2) | Phase 6 | `FE-15` | `frontend/rag_studio/components/form_controls.py:L29,L196-L315` | Touch target & accessible color picker (`FE-15`). |
| `FE-M-FC3` | Major (1) | Phase 5 | `FE-10` | `frontend/rag_studio/components/form_controls.py:L326-L390` | Replace Python regex highlighter alongside `FE-M-WGT4` (`FE-10`). |
| `FE-M-LAY1`, `FE-M-LAY2`, `FE-M-LAY3`, `FE-M-LAY4`, `FE-M-LAY6` | Major (5) | Phase 6 | `FE-15` | `frontend/rag_studio/components/layout.py:L48-L121,L137-L143,L326-L396,L408-L430` | Semantic `<button>`/`<a>`/`<form>` & 44px touch targets (`FE-15`). |
| `FE-M-LAY5`, `FE-M-LAY7`, `FE-M-LAY8` | Major (3) | Phase 6 | `FE-12` | `frontend/rag_studio/components/layout.py:L117,L223,L230,L549,L919` | Sidebar responsiveness, `md->lg` breakpoint, drawer menus & bootstrap guard (`FE-12`). |
| `FE-M-UI1`, `FE-M-UI2`, `FE-M-UI3`, `FE-M-UI4` | Major (4) | Phase 6 | `FE-15` | `frontend/rag_studio/components/ui.py:L115-L120,L181-L243,L288-L320` | Accordion keyboard/ARIA, theme button size, reduced motion, `<h1>` hierarchy (`FE-15`). |
| `FE-M-CB1` | Major (1) | Phase 3 | `FE-01` | `frontend/rag_studio/pages/auth_callback.py:L1-L109` | `no-referrer` + `?code=` URL cleanup (`FE-01`). |
| `FE-M-CH1` | Major (1) | Phase 3 | `FE-03` | `frontend/rag_studio/pages/chat.py:L92-L108` | Eager `target="_blank" rel="noopener noreferrer"` on Markdown links (`FE-03`). |
| `FE-M-CH4` | Major (1) | Phase 5 | `FE-08` | `frontend/rag_studio/pages/chat.py:L1504` | Listener leak & conditional textarea reset (`FE-08`; plus 13 `rx.foreach` keys). |
| `FE-M-CH2`, `FE-M-CH5`, `FE-M-CH6`, `FE-M-CH9`, `FE-M-CH10` | Major (5) | Phase 6 | `FE-12` | `frontend/rag_studio/pages/chat.py:L49-L56,L699-L735,L1025,L1195,L1459` | Chat layout/hovercard/table overflow/FAB overlap/dropdown bounds (`FE-12`). |
| `FE-M-CH3`, `FE-M-CH7`, `FE-M-CH8` | Major (3) | Phase 6 | `FE-15` | `frontend/rag_studio/pages/chat.py:L561,L606,L639-L660,L789-L824` | Keyboard dot-rail, `aria-pressed`, `<form>`/`aria-label` composer (`FE-15`). |
| `FE-M-DD1`, `FE-M-DD2` | Major (2) | Phase 4 | `FE-07` | `frontend/rag_studio/pages/document_detail.py:L85-L105,L282-L294` | PDF & YouTube iframe `sandbox`/`referrerpolicy` (`FE-07`). |
| `FE-M-DD3`, `FE-M-DD4` | Major (2) | Phase 6 | `FE-15` | `frontend/rag_studio/pages/document_detail.py:L534,L647` | Lightbox `aria-label` & switch busy lock (`FE-15`). |
| `FE-M-DD5` | Major (1) | Phase 5 | `FE-11` | `frontend/rag_studio/pages/document_detail.py:L270,L326-L338,L655-L664` | Lazy image loading, explicit dimensions & `alt` (`FE-11`). |
| `FE-M-UP1` | Major (1) | Phase 4 | `FE-07` | `frontend/rag_studio/pages/document_upload.py:L385-L392` | Sandboxed staged PDF preview iframe (`FE-07`). |
| `FE-M-UP2`, `FE-M-UP3`, `FE-M-UP4`, `FE-M-UP5` | Major (4) | Phase 6 | `FE-13` | `frontend/rag_studio/pages/document_upload.py:L153-L166,L222,L454` | Upload tile spacing, `×` single event & sizing, modal `90dvh` (`FE-13`). |
| `FE-M-UP6` | Major (1) | Phase 3 | `FE-02` | `frontend/rag_studio/pages/document_upload.py:L494-L545,L693-L768` | Oversize `on_open_change` cleanup + dropzone `accept` & keyboard focus (`FE-02`). |
| `FE-M-YT1` | Major (1) | Phase 5 | `FE-11` | `frontend/rag_studio/pages/document_youtube.py:L92-L100` | Guarded YouTube thumbnail probe & fallback (`FE-11`). |
| `FE-M-YT2` | Major (1) | Phase 5 | `FE-09` | `frontend/rag_studio/pages/document_youtube.py:L123-L202` | Separate `youtube_advanced_open` state var (`FE-09`). |
| `FE-M-YT3` | Major (1) | Phase 6 | `FE-15` | `frontend/rag_studio/pages/document_youtube.py:L205-L216` | Wrap YouTube submit in `<form>` (`FE-15`). |
| `FE-M-DOCS1` | Major (1) | Phase 6 | `FE-15` | `frontend/rag_studio/pages/documents.py:L102,L184` | Radix `onOpenAutoFocus` `preventDefault()` (`FE-15`). |
| `FE-M-DOCS2`, `FE-M-DOCS3`, `FE-M-DOCS4`, `FE-M-DOCS5`, `FE-M-DOCS6` | Major (5) | Phase 6 | `FE-13` | `frontend/rag_studio/pages/documents.py:L22-L30,L591,L598,L616,L789,L800-L840,L866-L892` | Mobile card view / sticky col, truncation, redundant `stop_propagation`, filter/pagination wrap (`FE-13`; plus 8 `rx.foreach` keys in `FE-08`). |
| `FE-M-JOB1`, `FE-M-JOB2` | Major (2) | Phase 6 | `FE-13` | `frontend/rag_studio/pages/job_detail.py:L39,L157-L169` | Balanced `3x3` stage grid & `word-break: break-all` (`FE-13`). |
| `FE-M-JOB3` | Major (1) | Phase 3 | `FE-03` | `frontend/rag_studio/pages/job_detail.py:L106` | `https://`/`http://` URL scheme validation (`FE-03`). |
| `FE-M-LOG1` | Major (1) | Phase 3 | `FE-01` | `frontend/rag_studio/pages/login.py:L146-L205` | `<form>` + `autoComplete` + `name` (`FE-01`). |
| `FE-M-LOG2` | Major (1) | Phase 6 | `FE-13` | `frontend/rag_studio/pages/login.py:L131-L137` | Flow/non-overlapping `theme_menu()` placement (`FE-13`). |
| `FE-M-LOG3` | Major (1) | Phase 3 | `FE-04` | `frontend/rag_studio/pages/login.py:L108-L114` | Remove `.env` variable names from public login callout (`FE-04`). |
| `FE-M-LOG4` | Major (1) | Phase 6 | `FE-15` | `frontend/rag_studio/pages/login.py:L172-L186` | Password toggle touch target & `aria-pressed` (`FE-15`). |
| `FE-M-SET1`, `FE-M-SET3`, `FE-M-SET4` | Major (3) | Phase 6 | `FE-13` | `frontend/rag_studio/pages/settings.py:L12-L28,L62-L67,L89-L95,L174-L181` | Segmented control fit, `Sign out` loading state, reset confirmation (`FE-13`). |
| `FE-M-SET2` | Major (1) | Phase 6 | `FE-15` | `frontend/rag_studio/pages/settings.py:L101-L123` | `aria-pressed` & `wrap="wrap"` on Answer depth buttons (`FE-15`). |
| `FE-M-SET5` | Major (1) | Phase 5 | `FE-09` | `frontend/rag_studio/pages/settings.py:L16`; `frontend/rag_studio/state.py:L4001,L4076` | Respect `pref_query_mode` on chat load / new chat (`FE-09`). |
| `FE-M-SGN1` | Major (1) | Phase 3 | `FE-01` | `frontend/rag_studio/pages/signup.py:L36-L120` | `<form>` + `autoComplete` + `name` (`FE-01`). |
| `FE-M-SGN2` | Major (1) | Phase 6 | `FE-13` | `frontend/rag_studio/pages/signup.py:L14-L20` | Flow/non-overlapping `theme_menu()` placement (`FE-13`). |
| `FE-M-WGT1` | Major (1) | Phase 4 | `FE-06` | `frontend/rag_studio/pages/widgets.py:L1188-L1203` | Preview iframe `sandbox` & deterministic mount handshake (`FE-06`). |
| `FE-M-WGT4` | Major (1) | Phase 5 | `FE-10` | `frontend/rag_studio/pages/widgets.py:L1000` | Drop `rx.html`/`DOMPurify` using native code renderer (`FE-10`). |
| `FE-M-WGT8` | Major (1) | Phase 6 | `FE-15` | `frontend/rag_studio/pages/widgets.py:L1256-L1259` | Device switcher tab `aria-label`s (`FE-15`). |
| `FE-M-WGT2`, `FE-M-WGT3`, `FE-M-WGT5`, `FE-M-WGT6`, `FE-M-WGT7`, `FE-M-WGT9`, `FE-M-WGT10` | Major (7) | Phase 6 | `FE-13` | `frontend/rag_studio/pages/widgets.py:L349,L454-L473,L539,L549,L598,L699,L1151-L1159,L1339-L1343,L1377-L1395,L1654,L1746-L1781` | Widget studio responsive editor layout, tab scroll indicators, numeric draft UX, doc row wrap, accurate desktop preview (`FE-13`). |
| `FE-M-LDR1`, `FE-M-LDR4`, `FE-M-LDR5`, `FE-M-LDR6` | Major (4) | Phase 4 | `FE-06` | `backend/static/widget/loader.js:L221,L224-L227,L350-L363`; `backend/api/routes/widgets.py:L81-L125` | Dedicated origin enforcement, lazy iframe loading, SPA hook & SRI (`FE-06`). |
| `FE-M-LDR2`, `FE-M-LDR3` | Major (2) | Phase 6 | `FE-14` | `backend/static/widget/loader.js:L129,L145,L151-L176,L318` | `rAF`-throttled resize, keyboard transition fix, `320px` clamp (`FE-14`). |
| `FE-M-WCS1`, `FE-M-WCS2`, `FE-M-WCS3`, `FE-M-WCS4`, `FE-M-WCS5`, `FE-M-WCS6`, `FE-M-WCS7`, `FE-M-WCS8` | Major (8) | Phase 6 | `FE-14` | `backend/static/widget/widget.css:L1-L828` (`L206,L288,L532,L567-L579,L603,L654,L729,L741,L758,L806`) | Undefined `--wgt-bot-text`, `44px` touch targets, dynamic menu flip, `220px` edit overflow, `color-mix` fallback, `16px` iOS input, reduced motion, focus rings (`FE-14`). |
| `FE-M-WJS1`, `FE-M-WJS2`, `FE-M-WJS3` | Major (3) | Phase 4 | `FE-05` | `backend/static/widget/widget.js:L199-L319,L1369-L1393` | SSE multi-line `data:` `\n`, throttled streaming DOM, Markdown completeness (`FE-05`). |
| `FE-M-WJS4`, `FE-M-WJS5`, `FE-M-WJS7`, `FE-M-WJS8`, `FE-M-WJS10` | Major (5) | Phase 4 | `FE-06` | `backend/static/widget/widget.js:L393-L404,L896,L939,L1211,L1228,L1486-L1516,L1547` | Widget `postMessage` origin security, persistence alignment, error repaint, edit box focus/keys, `font_stack` allowlist (`FE-06`). |
| `FE-M-WJS6`, `FE-M-WJS9` | Major (2) | Phase 6 | `FE-14` | `backend/static/widget/widget.js:L480-L482,L1154,L1528-L1532` | Mobile `isExpanded` guard + `aria-pressed`, close focus return & dialog focus trap (`FE-14`). |
| `FE-N-API1`, `FE-N-API2` | Nit (2) | Phase 3 | `FE-04` | `frontend/rag_studio/api_client.py:L63-L64,L129-L142` | `422` string-item guard & dead `csrf_token` cleanup (`FE-04`). |
| `FE-N-DOC1`, `FE-N-REQ1`, `FE-N-CSS1`, `FE-N-CSS2`, `FE-N-EXP1`, `FE-N-EXP2`, `FE-N-META1`, `FE-N-APP1`, `FE-N-APP2`, `FE-N-ST1`, `FE-N-ST2`, `FE-N-ST3`, `FE-N-FC1`, `FE-N-LAY1`, `FE-N-UI1`, `FE-N-CH1`, `FE-N-DD1`, `FE-N-DOCS1`, `FE-N-LOG1`, `FE-N-SET1`, `FE-N-WGT1`, `FE-N-LDR1`, `FE-N-LDR2`, `FE-N-WCS1`, `FE-N-WJS1`, `FE-N-WJS2`, `FE-N-WJS3` | Nit (27) | Phase 6 | `FE-17` | `README.md:L13`; `requirements.txt:L1,L6`; `custom.css:L202-L209,L286-L289`; `export_utils.py:L122-L162,L307-L309`; `meta.py:L33-L55`; `rag_studio.py:L10-L216,L25-L27`; `state.py:L1675,L3331-L3421,L4035-L4039`; `form_controls.py:L41-L49`; `layout.py:L864`; `ui.py:L9-L24`; `chat.py:L1372-L1386`; `document_detail.py:L14`; `documents.py:L174`; `login.py:L65`; `settings.py:L48`; `widgets.py:L148-L237,L263-L300`; `loader.js:L13,L283-L286`; `widget.css:L287-L294`; `widget.js:L461,L480,L516-L545,L954,L1336,L1379` | Remaining code-hygiene, dead-code, typography, and micro-UX Nits grouped in Phase 6 (`FE-17`). |

*(Total mapped: **9 unique Blockers / 18 file entries**, **140 Major entries**, **29 Nit entries** = **187 file entries**.)*

---

## 4. Ordered Remediation Steps (Phases 3 -> 6)

### Phase 3: Edge Security, Auth/Cookies, Staging & Input Trust Boundaries

---

### Step FE-01: [FE-B1, FE-B3, FE-M-LOG1, FE-M-SGN1, FE-M-CB1, FE-M-ST3] Same-Origin HttpOnly Cookie Auth Bridge, Private `_vars`, Uncontrolled `rx.form` & OAuth Hardening
- **Severity:** Blocker
- **Global Phase:** Phase 3
- **Original Review Reference(s):** `FE-B1`, `FE-B3`, `FE-M-LOG1`, `FE-M-SGN1`, `FE-M-CB1`, `FE-M-ST3` (`Frontend_code_review.md` Sections 1, 3, 5, 6)
- **Affected File(s) & Line(s):**
  - `frontend/rag_studio/state.py:L880-L892`, `L904-L908`, `L1265-L1299`, `L1680-L1697`, `L2031-L2142`
  - `frontend/rag_studio/pages/login.py:L146-L205`
  - `frontend/rag_studio/pages/signup.py:L36-L120`
  - `frontend/rag_studio/pages/auth_callback.py:L1-L109`
  - `frontend/rag_studio/rag_studio.py:L55-L66`
- **What Needs to Be Fixed:**
  1. `access_token`, `refresh_token`, and `pending_code_verifier` are stored in `rx.LocalStorage` (`state.py:L880-L892`), exposing long-lived credentials to any XSS and bypassing FastAPI's `HttpOnly` cookie session (`backend/api/routes/auth.py:L173-L199`).
  2. `login_password`, `signup_password`, and `signup_confirm_password` (`state.py:L904-L908`) are controlled public Reflex vars updated on every keypress (`on_change`), transmitting plaintext password characters over WebSocket `/_event` frames (`FE-B3`).
  3. `login.py` and `signup.py` omit HTML `<form>` semantics, `name`, and `autoComplete` attributes, breaking `Enter` submission and browser password managers (`FE-M-LOG1`, `FE-M-SGN1`).
  4. `auth_callback.py` lacks `<meta name="referrer" content="no-referrer">` and leaves the OAuth `?code=` in the URL bar/history while external fonts/assets load (`FE-M-CB1`).
  5. `start_oauth_login` / `on_oauth_callback_load` (`state.py:L2093-L2142`) issue no cryptographic `state` parameter, accept `http://` `authorize_url`, and fall back to `"google"` if `localStorage` is cleared (`FE-M-ST3`).
  6. `_ensure_authenticated` treats backend `503` (fail-closed revocation store / rate limiter) identically to `401`, wiping workspace state instead of showing a transient retry banner.
- **How to Fix It (Production-Ready Implementation):**
  1. **Move tokens & OAuth state to Reflex `_`-prefixed backend-only vars (`AuthState`, Proposed Split Substate or `state.py`):**
     ```python
     # frontend/rag_studio/state.py (or frontend/rag_studio/states/auth_state.py [Proposed New])
     from urllib.parse import urlsplit
     import secrets
     import reflex as rx

     def _parse_cookie_header(raw_cookie: str, name: str) -> str:
         for part in (raw_cookie or "").split(";"):
             k, _, v = part.strip().partition("=")
             if k == name:
                 return v.strip()
         return ""

     class AuthState(rx.State):
         # Backend-only vars (never serialized to client JS or /_event deltas!)
         _access_token: str = ""
         _refresh_token: str = ""
         _pending_code_verifier: str = ""
         _pending_oauth_provider: str = ""
         _pending_oauth_state: str = ""
         _auth_checking: bool = False

         # Public UI-safe metadata only
         user_id: str = ""
         user_email: str = ""
         user_name: str = ""
         user_avatar: str = ""
         user_provider: str = ""
         auth_loading: bool = False
         auth_error: str = ""
         auth_notice: str = ""
         auth_service_unavailable: bool = False

         async def _hydrate_from_cookies(self) -> bool:
             """Same-Origin Cookie Bridge: read HttpOnly rag_session / rag_refresh from WS/HTTP headers."""
             if self._access_token:
                 return True
             raw_cookie = getattr(self.router.headers, "cookie", "") or ""
             sess = _parse_cookie_header(raw_cookie, "rag_session")
             if sess:
                 self._access_token = sess
                 return True
             ref = _parse_cookie_header(raw_cookie, "rag_refresh")
             if ref:
                 self._refresh_token = ref
                 return await self._try_refresh_tokens()
             return False
     ```
     *Multi-tab & reload persistence:* Under Contract 1, deploy `/` + `/_event` + `/v1/*` on one origin (or `allow_credentials=True` in dev). Browser auth submits set `rag_session` (`HttpOnly`, `SameSite=Lax`) and `rag_refresh` (`HttpOnly`, `Path=/v1/auth/refresh`, `SameSite=Lax`) so every tab reload or new tab rehydrates `_access_token` cleanly from `self.router.headers.cookie` without `rx.LocalStorage`. If running multi-worker Reflex behind a BFF without cookie forwarding, set `REFLEX_REDIS_URL` (`redis-cache`) so Reflex's server session store shares `_vars` across workers.
  2. **Uncontrolled `rx.form.root` + Direct HTTPS Cookie Login/Signup (`login.py`, `signup.py`):**
     ```python
     # frontend/rag_studio/pages/login.py
     rx.form.root(
         rx.vstack(
             rx.el.label("Email", html_for="login-email", class_name="rag-field-label"),
             rx.input(
                 rx.input.slot(rx.icon("mail", size=14)),
                 id="login-email",
                 name="email",
                 type="email",
                 auto_complete="email",
                 required=True,
                 placeholder="you@company.com",
                 size="3",
                 width="100%",
             ),
             rx.el.label("Password", html_for="login-password", class_name="rag-field-label"),
             rx.input(
                 rx.input.slot(rx.icon("lock", size=14)),
                 id="login-password",
                 name="password",
                 type=rx.cond(AppState.show_auth_password, "text", "password"),
                 auto_complete="current-password",
                 required=True,
                 min_length=8,
                 placeholder="Enter your password",
                 size="3",
                 width="100%",
             ),
             rx.button("Sign in", type="submit", color_scheme="orange", size="3", width="100%", loading=AppState.auth_loading),
             spacing="3",
             width="100%",
         ),
         on_submit=AppState.submit_login_form,  # Or client-side fetch("/v1/auth/login", {credentials:"include"}) -> WS refresh
         reset_on_submit=False,
         width="100%",
     )
     ```
     *Zero-WS Password Option (Recommended):* Intercept `<form>` submit with a tiny static client script posting directly via `fetch(apiBase + "/v1/auth/login", { method: "POST", credentials: "include", headers: {"Content-Type": "application/json"}, body: JSON.stringify({email, password}) })` so FastAPI sets `rag_session`/`rag_refresh` `HttpOnly` cookies directly in the browser without the password ever crossing Reflex `/_event`, then fire a lightweight Reflex `on_cookie_session_ready` event to hydrate `AuthState` from `self.router.headers.cookie`! Apply the identical `<form>` + `auto_complete="name"` / `"email"` / `"new-password"` pattern in `signup.py`. Remove `login_password`, `signup_password`, and `signup_confirm_password` state fields completely.
  3. **OAuth PKCE `state` + Strict `https://` Origin Check (`state.py:L2093-L2142`):**
     ```python
     # start_oauth_login
     parsed_auth = urlsplit(authorize_url)
     expected_host = (urlsplit(self.supabase_url).hostname or "").lower()
     if parsed_auth.scheme != "https" or (expected_host and (parsed_auth.hostname or "").lower() != expected_host):
         self.auth_error = "Invalid OAuth provider URL."
         return
     oauth_state = secrets.token_urlsafe(32)
     self._pending_oauth_provider = provider
     self._pending_code_verifier = str(res.data.get("code_verifier") or "")
     self._pending_oauth_state = oauth_state
     # Pass state=... in authorize_url (via backend /v1/auth/oauth/{provider}/url)
     ```
     In `on_oauth_callback_load`, verify `hmac.compare_digest(params.get("state", ""), self._pending_oauth_state)` (reject with error if missing or mismatched — never fall back to `"google"`).
  4. **Callback Referrer Protection (`rag_studio.py` / `auth_callback.py`):**
     Add `{"name": "referrer", "content": "no-referrer"}` to `_CALLBACK_META` in `rag_studio.py:L60` and immediately execute `window.history.replaceState(null, "", "/auth/callback")` on mount in `auth_callback.py` before calling `oauth_exchange` so `?code=` and `?state=` never persist in browser history or leak via `Referer`.
  5. **Transient `503` Handling (`_ensure_authenticated`):**
     If `auth_me()` returns `503` (`backend_unavailable` / revocation service degraded), set `self.auth_service_unavailable = True` and show a retry banner instead of calling `_clear_session_and_workspace()`.
- **Post-Fix Effect:** Zero JWTs, refresh tokens, or PKCE verifiers exist in JS-accessible `localStorage` or `/_event` payloads; zero keystroke password frames cross WebSockets; OAuth login-CSRF and `?code=` referrer leaks are eliminated; password managers and `Enter` submit work natively.
- **Cross-Layer Dependencies:** `BE-B-04`, `BE-M-02`, `BE-M-03`, `BE-M-04`, `BE-M-08`, `BE-N-02`, `DB-B-01`, `DB-B-02`, `DB-M-15`.
- **Verified References:**
  - https://cheatsheetseries.owasp.org/cheatsheets/HTML5_Security_Cheat_Sheet.html
  - https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html
  - https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html
  - https://reflex.dev/docs/vars/base-vars/
  - https://reflex.dev/docs/library/forms/form/
  - https://reflex.dev/docs/utility-methods/router-attributes/
  - https://datatracker.ietf.org/doc/html/draft-ietf-oauth-security-topics-19
  - https://developer.mozilla.org/en-US/docs/Web/Security/Practical_implementation_guides/Referrer_policy

---

### Step FE-02: [FE-B2, FE-B8, FE-M-ST10, FE-M-ST11, FE-M-UP6] Private Server-Side Upload Staging, Reflex `api_transformer` Signed Preview & Chunked `httpx` Streaming
- **Severity:** Blocker
- **Global Phase:** Phase 3
- **Original Review Reference(s):** `FE-B2`, `FE-B8`, `FE-M-ST10`, `FE-M-ST11`, `FE-M-UP6` (`Frontend_code_review.md` Sections 1, 3, 5, 6)
- **Affected File(s) & Line(s):**
  - `frontend/rag_studio/state.py:L1172-L1263`, `L3079-L3272`, `L3423-L3480`
  - `frontend/rag_studio/pages/document_upload.py:L51`, `L368`, `L386`, `L494-L545`, `L693-L768`
  - `frontend/rag_studio/rag_studio.py:L21` (register `api_transformer`)
  - `frontend/rag_studio/api_client.py:L428-L455` (`upload_document` streaming)
- **What Needs to Be Fixed:**
  1. `stage_upload_files` (`state.py:L3089-L3150`) writes user files to `rx.get_upload_dir() / "staged"`, exposing them publicly on Reflex's unauthenticated `/_upload/staged/<uuid><ext>` static mount with zero TTL reaper and zero cleanup inside `_clear_session_and_workspace()` or `sign_out()` (`FE-B2`).
  2. `submit_staged_uploads` (`state.py:L3224`) and `confirm_oversize_upload` (`state.py:L3458`) execute blocking synchronous `disk_path.read_bytes()` / `tmp_path.read_bytes()` up to `50 MiB` on the ASGI event loop, freezing all connected users and spiking RAM (`FE-B8`).
  3. `submit_staged_uploads` (`L3248-L3249`) aborts mid-batch on the first oversize file and unlinks the staged file before confirmation (`FE-M-ST10`); `stage_upload_files` (`L3101-L3106`) buffers up to `50 MiB` before validation and silently drops duplicate `(filename, size)` entries without toast feedback (`FE-M-ST11`).
  4. `document_upload.py` oversize dialog (`L693-L768`) lacks `on_open_change` cleanup on Escape/outside click, and `rx.upload` (`L494-L545`) lacks an `accept` MIME/extension map and keyboard-accessible focus ring (`FE-M-UP6`).
- **How to Fix It (Production-Ready Implementation):**
  1. **Private Staging Directory + TTL Reaper + Logout Wipe (`FE-B2`):**
     Replace `rx.get_upload_dir() / "staged"` with a private OS temp directory (`_PRIVATE_STAGED_DIR = Path(tempfile.gettempdir()) / "rag_studio_private_staged"`) never mounted by `StaticFiles`. Add `_cleanup_stale_staged_uploads(ttl_sec=900)` alongside `_cleanup_stale_pending_uploads()`, and invoke `self._clear_all_staged_uploads()` inside both `_clear_session_and_workspace()` and `sign_out()`.
  2. **Pre-Submit Preview Host (Contract 2 — Reflex `:8001` `api_transformer` OR Client `blob:` URL):**
     - **Images / Text (`<= 512 KB`):** Generate bounded base64 data-URIs (downscaled thumbnail <= 512 KB via Pillow in `asyncio.to_thread`) or 10 KB text snippet directly into `StagedUploadFile.preview_url` — zero `/_upload` URLs needed.
     - **PDF Previews:** Register a custom route on **Reflex's own FastAPI app (`api_transformer` on `:8001`)** (never FastAPI `:8000`, which does not share Reflex's pre-submit disk) **or** use browser-local `URL.createObjectURL(file)` `blob:` URLs revoked on modal close. Implementation for Reflex `api_transformer`:
       ```python
       # frontend/rag_studio/rag_studio.py (Proposed New staged route on Reflex :8001)
       import hmac, hashlib, time
       from fastapi import FastAPI, HTTPException, Query
       from fastapi.responses import FileResponse

       staged_api = FastAPI()

       @staged_api.get("/_internal/staged-preview/{token}")
       async def preview_staged_file(token: str, exp: int = Query(...), sig: str = Query(...)):
           if int(time.time()) > exp:
               raise HTTPException(403, "Preview expired")
           expected = hmac.new(_STAGED_PREVIEW_SECRET, f"{token}:{exp}".encode(), hashlib.sha256).hexdigest()
           if not hmac.compare_digest(expected, sig):
               raise HTTPException(403, "Invalid preview signature")
           entry = _STAGED_UPLOAD_PATHS.get(token)
           if not entry or not Path(entry["path"]).is_file():
               raise HTTPException(404, "Staged file not found")
           return FileResponse(
               entry["path"],
               media_type="application/pdf",
               content_disposition_type="inline",
               headers={
                   "X-Content-Type-Options": "nosniff",
                   "Content-Security-Policy": "sandbox",
                   "Cache-Control": "private, no-store",
               },
           )

       app = rx.App(..., api_transformer=staged_api)
       ```
       Update `document_upload.py:L368,L386` to bind `src=item.preview_url` directly instead of `rx.get_upload_url(item.preview_url)`.
  3. **Chunked File Streaming (`FE-B8`, `FE-M-ST11`):**
     In `stage_upload_files`, stream `rx.UploadFile` in `64 KiB` chunks straight to `disk_path` via `asyncio.to_thread` while enforcing `raw_limit_bytes` instead of `await file.read(raw_limit_bytes + 1)` into RAM. Show a toast `"Skipped duplicate file(s) already in tray"` if `skipped_dups > 0`.
     In `api_client.py:upload_document(...)`, accept `file_path: Path` and stream via standard file object in `httpx` (or async 64 KiB chunk generator executed off-loop):
     ```python
     # frontend/rag_studio/api_client.py
     async def upload_document_path(
         self, *, filename: str, file_path: Path, content_type: str,
         process_images: bool, chunk_size: int, chunk_overlap: int, oversize_mode: str = "reject",
     ) -> ApiResult:
         def _open_and_send():
             return file_path.open("rb")
         fh = await asyncio.to_thread(_open_and_send)
         try:
             files = {"file": (filename, fh, content_type or "application/octet-stream")}
             data = {
                 "process_images": str(process_images).lower(),
                 "chunk_size": str(chunk_size),
                 "chunk_overlap": str(chunk_overlap),
                 "oversize_mode": oversize_mode,
             }
             return await self._request("POST", "/v1/documents", files=files, data=data, timeout=180.0)
         finally:
             await asyncio.to_thread(fh.close)
     ```
     *Note:* For pure non-blocking async file reads in `httpx`, wrap chunk reads in `asyncio.to_thread` via an `async def _chunk_gen()` or `aiofiles` so the event loop never stalls on slow network disks.
  4. **Batch Oversize Continuation & Dialog Cleanup (`FE-M-ST10`, `FE-M-UP6`):**
     - Upload all normal-sized files in `staged_uploads` first; queue oversize files into `oversize_queue` and keep the staged copy alive until `confirm_oversize_upload` succeeds or `cancel_oversize_upload` fires.
     - Add `on_open_change=AppState.handle_oversize_dialog_open_change` on the oversize `rx.dialog.root` (`document_upload.py:L766`) calling `cancel_oversize_upload()` when dismissed via Escape/backdrop.
     - Add `accept={mime: [ext...]}` dictionary and `tab_index="0"` + `:focus-visible` ring to `rx.upload(...)` (`document_upload.py:L494-L545`).
- **Post-Fix Effect:** Unauthenticated `/_upload/staged/*` exposure is completely eliminated; 50 MiB uploads consume <1 MB buffer RAM and zero event-loop stalls; dismissed oversize uploads never leak temp files.
- **Cross-Layer Dependencies:** `BE-B-03`, `BE-B-07`, `BE-M-18`, `DB-B-05`, `DB-B-06`.
- **Verified References:**
  - https://reflex.dev/docs/api-routes/overview/
  - https://docs.python.org/3/library/asyncio-task.html#asyncio.to_thread
  - https://www.python-httpx.org/quickstart/
  - https://developer.mozilla.org/en-US/docs/Web/API/URL/createObjectURL_static

---

### Step FE-03: [FE-B4, FE-B5, FE-M-CH1, FE-M-JOB3] Eliminate `rx.call_script` XSS, Double-Toggle Checkbox & Unsafe Link Navigation
- **Severity:** Blocker
- **Global Phase:** Phase 3
- **Original Review Reference(s):** `FE-B4`, `FE-B5`, `FE-M-CH1`, `FE-M-JOB3` (`Frontend_code_review.md` Sections 1, 3, 5, 6)
- **Affected File(s) & Line(s):**
  - `frontend/rag_studio/pages/chat.py:L92-L108`, `L296-L330`, `L645-L647`, `L1025`
  - `frontend/rag_studio/pages/job_detail.py:L106`
- **What Needs to Be Fixed:**
  1. `chat.py:L645-L647` builds an unescaped JS string `"document.getElementById('rag-msg-" + marker.msg_id + "')?.scrollIntoView(...)"` passed to `rx.call_script` (`eval`/`new Function`), creating a DOM XSS sink (`FE-B4`).
  2. `_source_picker_row` (`chat.py:L296-L330`) attaches `AppState.toggle_doc_selection(doc.id)` to both `rx.checkbox(on_change=...)` and parent `rx.hstack(on_click=...)`, firing twice on direct checkbox clicks (`FE-B5`).
  3. Markdown `<a>` elements (`chat.py:L92-L108,L1025`) only receive `target="_blank" rel="noopener noreferrer"` lazily on `pointerover`/`click`—middle-click, right-click open, and keyboard `Enter` before pointer hover lack `rel="noopener noreferrer"` (`FE-M-CH1`).
  4. `job_detail.py:L106` passes `AppState.preview_url` directly to `rx.link(href=...)` without checking `https://` / `http://` / `/` (`FE-M-JOB3`).
- **How to Fix It (Production-Ready Implementation):**
  1. **Zero-`eval` Dot Rail Scroll (`FE-B4`):**
     Replace `on_click=rx.call_script(...)` on `_request_dot_item` (`chat.py:L645-L647`) with a semantic `<button>` carrying `data-target-msg-id`:
     ```python
     rx.el.button(
         rx.box(class_name=rx.cond(marker.is_latest, "rag-nav-dot-latest", "rag-nav-dot")),
         type="button",
         aria_label=f"Jump to message {marker.index} of {marker.total}",
         custom_attrs={"data-target-msg-id": marker.msg_id},
         class_name="rag-nav-dot-btn",
     )
     ```
     And handle clicks in the static delegated script using `CSS.escape` / `getElementById`:
     ```js
     var dotBtn = e.target && e.target.closest ? e.target.closest('[data-target-msg-id]') : null;
     if (dotBtn) {
       var targetId = dotBtn.getAttribute('data-target-msg-id') || '';
       if (targetId) {
         var msgEl = document.getElementById('rag-msg-' + targetId);
         if (msgEl) msgEl.scrollIntoView({ behavior: 'smooth', block: 'start' });
       }
     }
     ```
  2. **Single-Toggle Source Picker Row (`FE-B5`):**
     Wrap the row in `rx.el.label` (no `on_click` on the container; `rx.checkbox` handles both label clicks and direct checkbox clicks once):
     ```python
     def _source_picker_row(doc: DocumentItem) -> rx.Component:
         selected = AppState.selected_doc_ids.contains(doc.id)
         return rx.el.label(
             rx.hstack(
                 rx.checkbox(
                     checked=selected,
                     on_change=lambda _v: AppState.toggle_doc_selection(doc.id),
                     color_scheme="orange",
                 ),
                 # ... icon & text ...
                 width="100%", padding_x="12px", padding_y="9px", align="center", spacing="3",
             ),
             class_name=rx.cond(selected, "rag-source-row rag-source-row-selected", "rag-source-row"),
             style={"display": "block", "width": "100%", "cursor": "pointer"},
         )
     ```
  3. **Eager Safe Markdown Links (`FE-M-CH1`):**
     Pass `component_map` to `rx.markdown` in `chat.py:L1025` (verified supported in Reflex `0.12`):
     ```python
     rx.markdown(
         msg.content,
         class_name="rag-markdown",
         component_map={
             "a": lambda text, **props: rx.link(
                 text,
                 href=props.get("href", "#"),
                 is_external=True,  # Renders target="_blank" rel="noopener noreferrer" immediately in DOM
                 **{k: v for k, v in props.items() if k not in {"href", "target", "rel"}},
             )
         },
     )
     ```
  4. **Safe `preview_url` Scheme Guard (`FE-M-JOB3`):**
     Add an `@rx.var` `safe_preview_url` returning `self.preview_url` only when `self.preview_url.startswith(("https://", "http://", "/"))` (else `""`) and bind `job_detail.py:L106` and `document_detail.py` links to `safe_preview_url`.
- **Post-Fix Effect:** Zero `eval()`/`new Function()` interpolation on untrusted IDs; source checkboxes toggle reliably on every click; external Markdown links include `noopener noreferrer` before pointer events; `javascript:` preview links are blocked.
- **Cross-Layer Dependencies:** None.
- **Verified References:**
  - https://cheatsheetseries.owasp.org/cheatsheets/HTML5_Security_Cheat_Sheet.html

---

### Step FE-04: [FE-M-API1, FE-M-API2, FE-M-API3, FE-M-API4, FE-M-CFG1, FE-M-LOG3, FE-N-API1, FE-N-API2] Harden `api_client.py` Error/Pool Lifecycle, `rxconfig.py` Origin Config & Login `.env` Redaction
- **Severity:** Major
- **Global Phase:** Phase 3
- **Original Review Reference(s):** `FE-M-API1`, `FE-M-API2`, `FE-M-API3`, `FE-M-API4`, `FE-M-CFG1`, `FE-M-LOG3`, `FE-N-API1`, `FE-N-API2` (`Frontend_code_review.md` Sections 3, 5, 6)
- **Affected File(s) & Line(s):**
  - `frontend/rag_studio/api_client.py:L58-L71`, `L106-L142`, `L173-L174`, `L445`, `L488`
  - `frontend/rxconfig.py:L4-L21`
  - `frontend/rag_studio/pages/login.py:L108-L114`
- **What Needs to Be Fixed:**
  1. `_LOOP_CLIENTS` (`api_client.py:L106-L120`) never calls `await client.aclose()` on shutdown (`FE-M-API1`).
  2. `except Exception as exc` (`L173-L174`) and `response.text[:240]` (`L58-L71`) leak internal hostnames, TLS exceptions, or upstream 502 HTML bodies to browser error banners (`FE-M-API2`, `FE-M-API3`).
  3. `180s` upload and `130s` ask timeouts (`L445, L488`) block non-background handlers if not run outside state locks (`FE-M-API4`).
  4. `_friendly_error` (`L63-L64`) calls `item.get("msg", item)` assuming dict list items (`FE-N-API1`), and unused `csrf_token` param (`L129-L142`) is dead code (`FE-N-API2`).
  5. `rxconfig.py` omits explicit `cors_allowed_origins` / same-origin proxy configuration notes (`FE-M-CFG1`).
  6. `login.py:L108-L114` exposes backend `.env` variable names (`SUPABASE_URL`, `SUPABASE_ANON_KEY`, `DATABASE_URL`) to unauthenticated visitors (`FE-M-LOG3`).
- **How to Fix It (Production-Ready Implementation):**
  1. **Sanitized Errors & `422` Guard (`api_client.py:L58-L71, L173-L174`):**
     ```python
     import logging
     logger = logging.getLogger(__name__)

     def _friendly_error(response: httpx.Response) -> str:
         detail = ""
         try:
             body = response.json()
             if isinstance(body, dict):
                 raw = body.get("detail", "")
                 if isinstance(raw, list):
                     detail = "; ".join(
                         str(item.get("msg", item) if isinstance(item, dict) else item)
                         for item in raw
                     )
                 elif isinstance(raw, dict):
                     detail = str(raw.get("message") or raw.get("code") or "")
                 else:
                     detail = str(raw)
         except Exception:
             detail = ""  # Never echo raw HTML 502/traceback bodies to UI
     ```
     In `_request`: log `logger.warning("Backend request failed method=%s path=%s exc=%r", method, path, exc)` server-side and return `"Unexpected network error while contacting the service."` (`FE-M-API2`, `FE-M-API3`). Wire `csrf_token` cleanly into cookie-forwarding BFF mode or remove dead parameter (`FE-N-API2`).
  2. **Explicit Pool Shutdown & Background Lock Discipline (`FE-M-API1`, `FE-M-API4`):**
     Add `async def close_loop_clients() -> None` hooked to Reflex's FastAPI lifespan shutdown (`api_transformer` lifespan or `atexit`) closing every client in `_LOOP_CLIENTS`. Move all slow `ask`/`retrieve`/`upload_document` calls (`timeout=130-180s`) into `@rx.event(background=True)` handlers so network I/O occurs *outside* `async with self:` state locks.
  3. **Production CORS / Same-Origin Config (`rxconfig.py`) & Redacted Auth Notice (`login.py`):**
     Configure `cors_allowed_origins` in `rxconfig.py` from `FRONTEND_BASE_URL` env (never wildcard `"*"` with credentials). Replace `login.py:L108-L114` callout text with `"Sign-in is temporarily unavailable. Please contact your workspace administrator."` (`FE-M-LOG3`).
- **Post-Fix Effect:** No upstream HTML/Python stack traces or `.env` keys leak to browsers; HTTP sockets close cleanly on worker recycle; long LLM calls no longer freeze UI clicks on the same session.
- **Cross-Layer Dependencies:** `BE-B-04`, `BE-M-02`, `BE-N-02`.
- **Verified References:**
  - https://www.python-httpx.org/quickstart/
  - https://reflex.dev/docs/events/background-events/

---

### Phase 4: Widget Security, Rewind Contract, Asset Proxy, SRI/Font Diet & True SSE

---

### Step FE-05: [FE-B6, FE-M-WJS1, FE-M-WJS2, FE-M-WJS3] Widget Rewind (`Retry` & `Edit`), Multi-Line SSE `\n` Parsing, Throttled Streaming DOM & Markdown Completeness
- **Severity:** Blocker
- **Global Phase:** Phase 4
- **Original Review Reference(s):** `FE-B6`, `FE-M-WJS1`, `FE-M-WJS2`, `FE-M-WJS3` (`Frontend_code_review.md` Sections 1, 3, 6)
- **Affected File(s) & Line(s):**
  - `backend/static/widget/widget.js:L199-L319`, `L798-L807`, `L970-L980`, `L1364-L1435`
- **What Needs to Be Fixed:**
  1. `⋯` menu `Retry` (`widget.js:L798-L807`) slices `state.messages.slice(0, msgIdx)`—leaving the original user message in the array—and calls `submitMessage(q)`, duplicating the user bubble in UI and diverging from Postgres (`FE-B6`). Additionally, inline user `Edit & re-run` (`L977`) only slices `state.messages` locally without rewinding Postgres!
  2. `readSseStream` (`L1393`) joins consecutive `data:` lines via `dataLine += line.slice(5).trim()`, corrupting multi-line SSE payloads per MDN SSE specification (`FE-M-WJS1`).
  3. `flushActiveBubble` (`L1369-L1381`) wipes `activeBubble.textContent = ""` and rebuilds the entire Markdown DOM on every `requestAnimationFrame` (`O(N²)` work, breaking text selection and spamming `aria-live="polite"`, `FE-M-WJS2`).
  4. `appendInline` / `renderMarkdown` (`L199-L319`) drop Markdown tables, images (`![alt](url)`), horizontal rules (`---`), `h5`/`h6`, nested lists, multi-line blockquotes, `***bold italic***`, and URLs with balanced parentheses (`FE-M-WJS3`).
- **How to Fix It (Production-Ready Implementation):**
  1. **Server-Synchronized Rewind on Retry & Edit (`FE-B6`):**
     ```js
     // backend/static/widget/widget.js
     function rewindOnServer(fromOrdinal, includeOrdinal) {
       if (!state.sessionToken) return Promise.resolve();
       return fetch(apiBase + "/v1/widget/sessions/current/rewind", {
         method: "POST",
         headers: {
           "Content-Type": "application/json",
           "X-Widget-Session": state.sessionToken,
         },
         body: JSON.stringify({
           from_ordinal: Number(fromOrdinal || 0),
           include_ordinal: Boolean(includeOrdinal),
         }),
       }).then(function (resp) {
         if (resp.status === 401) { clearToken(); throw new Error("Session expired."); }
         if (!resp.ok) throw new Error("Could not rewind conversation.");
         return resp.json();
       });
     }

     // Inside ⋯ Retry click handler (replacing L798-L807):
     var userIdx = -1;
     for (var j = msgIdx - 1; j >= 0; j--) {
       if (state.messages[j].role === "user") { userIdx = j; break; }
     }
     if (userIdx === -1 || isPreview) { renderMessages(); return; }
     var q = state.messages[userIdx].content;
     var userOrd = state.messages[userIdx].ordinal;
     state.messages = state.messages.slice(0, userIdx);
     rewindOnServer(userOrd, true)
       .then(function () { submitMessage(q); })
       .catch(function (err) {
         state.errorBanner = err.message || "Could not retry message.";
         renderMessages();
       });
     ```
     Apply the identical `rewindOnServer(targetOrdinal, true)` call in `editBtn` save (`L977`) before calling `submitMessage(nextText)`, and hydrate returned `ordinal` values on `done`.
  2. **MDN-Compliant Multi-Line SSE & Throttled Streaming DOM (`FE-M-WJS1`, `FE-M-WJS2`):**
     ```js
     // Inside readSseStream -> processBlock(block)
     var eventName = "message";
     var dataLines = [];
     var lines = block.split("\n");
     for (var i = 0; i < lines.length; i++) {
       var line = lines[i].replace(/\r$/, "");
       if (!line || line.charAt(0) === ":") continue; // Ignore SSE comments / keepalive pings
       if (line.indexOf("event:") === 0) {
         eventName = line.slice(6).trim();
       } else if (line.indexOf("data:") === 0) {
         var val = line.slice(5);
         if (val.charAt(0) === " ") val = val.slice(1);
         dataLines.push(val);
       }
     }
     var dataStr = dataLines.join("\n");
     ```
     Throttle `flushActiveBubble` to `>= 100ms` during `token` streaming (suspending `messagesEl.setAttribute("aria-busy", "true")` and `aria-live="off"` until `done`), then run one final `renderMarkdown(activeBubble, botMsg.content)` and restore `aria-live="polite"` + `aria-busy="false"` on `done`.
  3. **Hardened Safe-DOM Markdown Parser (`FE-M-WJS3`):**
     Add table parsing (`| col |`), `---` `<hr>`, `#{1,6}`, indented `ul`/`ol` sub-lists, consecutive `>` blockquote grouping, `![alt](https://...)` via `safeUrl` (rendered only when `show_images !== false`), `***bold italic***`, and balanced-paren link matcher `\[([^\]]+)\]\(((?:[^()\s]+|\([^()\s]*\))+)\)`. Keep `createElement` + `textContent` exclusively (zero `innerHTML`).
- **Post-Fix Effect:** Retrying or editing a message never duplicates bubbles or desyncs Postgres history; multi-line SSE payloads parse accurately; streaming CPU overhead drops dramatically and screen readers announce clean completed turns.
- **Cross-Layer Dependencies:** `BE-M-11` + Proposed New `POST /v1/widget/sessions/current/rewind` (Contract 3).
- **Verified References:**
  - https://developer.mozilla.org/en-US/docs/Web/API/Server-sent_events/Using_server-sent_events

---

### Step FE-06: [FE-M-LDR1, FE-M-LDR4, FE-M-LDR5, FE-M-LDR6, FE-M-WJS4, FE-M-WJS5, FE-M-WJS7, FE-M-WJS8, FE-M-WJS10, FE-M-WGT1] Widget Origin/Sandbox Isolation, `wta_*` Opaque Asset Proxy Compatibility, Font Diet, Immutable SRI & Preview Hardening
- **Severity:** Major
- **Global Phase:** Phase 4
- **Original Review Reference(s):** `FE-M-LDR1`, `FE-M-LDR4`, `FE-M-LDR5`, `FE-M-LDR6`, `FE-M-WJS4`, `FE-M-WJS5`, `FE-M-WJS7`, `FE-M-WJS8`, `FE-M-WJS10`, `FE-M-WGT1` (`Frontend_code_review.md` Sections 3, 5, 6)
- **Affected File(s) & Line(s):**
  - `backend/static/widget/loader.js:L221`, `L224-L227`, `L350-L363`
  - `backend/static/widget/widget.js:L393-L404`, `L896`, `L939`, `L1211`, `L1228`, `L1486-L1516`, `L1547`
  - `frontend/rag_studio/pages/widgets.py:L1188-L1203`
- **What Needs to Be Fixed:**
  1. `loader.js:L224-L227` uses `sandbox="allow-scripts allow-same-origin ..."`, which loses sandbox isolation if deployed on the same origin as the host page (`FE-M-LDR1`).
  2. `loader.js:L221` sets `iframe.loading = "eager"`, downloading CSS/JS/fonts on every host page load even when closed (`FE-M-LDR4`); `initFromScripts` (`L350-L363`) lacks SPA dynamic mount hook / `MutationObserver` & error callback (`FE-M-LDR5`); embed snippets lack SRI `integrity="sha384-..."` (`FE-M-LDR6`).
  3. `widget.js` sends `title`/`layout` with `target="*"` on `ready` before origin verification (`L393-L404`, `FE-M-WJS4`), falls back to `"memory"` persistence instead of `"local"` (`L1211,L1547`, `FE-M-WJS5`), omits `renderMessages()` after failed `host-init` (`L1501-L1516`, `FE-M-WJS7`), sends client-asserted `parent_origin` (`FE-M-WJS8`), omits edit textarea focus/Enter/Escape (`L896,L939`), and applies unallowlisted `font_stack` in preview (`L1486-L1494`, `FE-M-WJS10`).
  4. `widgets.py:L1188-L1203` omits `sandbox` on `#rag-widget-preview-frame` (`FE-M-WGT1`).
- **How to Fix It (Production-Ready Implementation):**
  1. **Dedicated Origin Guard, Lazy Mount & SRI (`loader.js`, Contract 3):**
     - Refuse mounting if `widgetOrigin === window.location.origin` unless `data-allow-same-origin-dev="true"` (`FE-M-LDR1`).
     - Set `iframe.loading = "lazy"` (or mount on `requestIdleCallback` / `data-lazy="true"` interaction trigger, `FE-M-LDR4`).
     - Expose `window.RagStudioWidget.init()` + optional `MutationObserver` watching `script[data-widget-id]` additions (`FE-M-LDR5`).
     - Once backend serves immutable `/widget/v1/<sha12>/loader.js`, `widgets.py` emits `integrity="sha384-..." crossorigin="anonymous"` (`FE-M-LDR6`).
  2. **Minimal Pre-Init `postMessage`, Persistence Alignment, Asset Proxy & Font Allowlist (`widget.js`):**
     - Strip `title` and `layout` from `ready` (`target="*"`) or wait until `host-init` validates `event.origin` before sending full `state` (`FE-M-WJS4`).
     - Align `persistence` default to `"local"` across `widget.js`, `loader.js`, and `widget_state.py:L310` (`FE-M-WJS5`).
     - Call `renderMessages()` when `host-init` rejects `event.origin` (`FE-M-WJS7`).
     - Allowlist `font_stack` against the 4 known presets in `widget.js` (`FE-M-WJS10`), and render `wta_*` opaque proxy URLs from `apiBase` cleanly via `safeUrl` (Contract 3).
     - Focus `edTa` on open, bind `Enter` (without Shift) to save and `Escape` to cancel (`FE-M-WJS10`).
  3. **Preview Iframe Sandbox (`widgets.py:L1188-L1203`):**
     Add `sandbox="allow-scripts allow-same-origin"` (since preview runs on backend `:8001` distinct from dashboard `:3000`) and `referrerpolicy="strict-origin-when-cross-origin"` (`FE-M-WGT1`).
- **Post-Fix Effect:** Same-origin sandbox escape is blocked; host LCP is preserved; script supply chain is verifiable with SRI; widget preview and edit flows behave deterministically.
- **Cross-Layer Dependencies:** `BE-B-02`, `BE-B-05`, `BE-M-09`, `BE-M-10`, `BE-N-04` (Contract 3).
- **Verified References:**
  - https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/iframe
  - https://developer.mozilla.org/en-US/docs/Web/API/Window/postMessage
  - https://developer.mozilla.org/en-US/docs/Web/Security/Defenses/Subresource_Integrity
  - https://developer.mozilla.org/en-US/docs/Web/HTTP/Guides/CSP

---

### Step FE-07: [FE-M-DD1, FE-M-DD2, FE-M-UP1] Sandbox Document & YouTube Preview Iframes
- **Severity:** Major
- **Global Phase:** Phase 4
- **Original Review Reference(s):** `FE-M-DD1`, `FE-M-DD2`, `FE-M-UP1` (`Frontend_code_review.md` Sections 3, 6)
- **Affected File(s) & Line(s):**
  - `frontend/rag_studio/pages/document_detail.py:L85-L105`, `L282-L294`
  - `frontend/rag_studio/pages/document_upload.py:L385-L392`
- **What Needs to Be Fixed:**
  PDF preview iframes (`document_detail.py:L282-L294`, `document_upload.py:L385-L392`) and YouTube embed iframe (`document_detail.py:L85-L105`) lack `sandbox` and `referrer_policy` attributes and use a fixed `600px` height that overflows short viewports.
- **How to Fix It (Production-Ready Implementation):**
  - On PDF `rx.el.iframe`: add `sandbox="allow-same-origin"` (for signed same-origin/PDF viewer rendering without scripts; or omit `allow-same-origin` when using `blob:` / sandboxed viewer) and `style={"border": "none", "borderRadius": "12px", "height": "min(600px, 65dvh)"}`.
  - On YouTube `rx.el.iframe`: add `sandbox="allow-scripts allow-same-origin allow-presentation allow-popups"` and `referrer_policy="strict-origin-when-cross-origin"`.
- **Post-Fix Effect:** Embedded previews respect strict iframe capability limits and fit cleanly inside mobile/laptop viewports.
- **Cross-Layer Dependencies:** `BE-B-02` (`Content-Security-Policy: sandbox` on backend `/file` responses).
- **Verified References:**
  - https://developer.mozilla.org/en-US/docs/Web/HTML/Reference/Elements/iframe
  - https://developer.mozilla.org/en-US/docs/Web/Security/Practical_implementation_guides/Referrer_policy


---

### Phase 5: RAG Provenance, State Splitting, Background Polling & Render Performance

---

### Step FE-08: [FE-B9, FE-M-ST14, FE-M-CH4, FE-M-DOC1, FE-M-DOC2] Remove 18 ms `_typewriter_reveal`, Split `AppState` into Domain Substates, Add Private `_vars` & Stable `rx.foreach` Keys
- **Severity:** Blocker
- **Global Phase:** Phase 5
- **Original Review Reference(s):** `FE-B9`, `FE-M-ST14`, `FE-M-CH4`, `FE-M-DOC1`, `FE-M-DOC2` (`Frontend_code_review.md` Sections 1, 2, 3, 6)
- **Affected File(s) & Line(s):**
  - `frontend/rag_studio/state.py:L1-L4599` (`L174-L179`, `L880-L1263`, `L1503`, `L1571`, `L4003-L4038`, `L4262-L4301`, `L4380-L4396`)
  - `frontend/rag_studio/api_client.py` (`retrieve()` envelope)
  - `frontend/rag_studio/pages/chat.py:L1-L1527` (`L1504` + 13 `rx.foreach` blocks)
  - `frontend/rag_studio/pages/documents.py` (8 `rx.foreach` blocks)
  - `frontend/README.md:L97,L141`
- **What Needs to Be Fixed:**
  1. `_typewriter_reveal` (`state.py:L4262-L4301`) clones the entire `active_messages` list every `18 ms` (~110 frames), causing `display_messages` (`L1503`) and `request_markers` (`L1571`) to recompute and send 3 full copies over `/_event`, while triggering full `ReactMarkdown` + KaTeX + Prism re-renders per tick (`FE-B9`).
  2. `AppState` (`4,599` lines, `207` public vars, `51` `@rx.var`, `0` private `_vars`) causes `12.1 KB` schema overhead on `/login`, lock contention across unrelated tabs, and duplicates `all_docs` into both `chat_source_options` and `documents` (`state.py:L4003-L4038`, `FE-M-ST14`).
  3. All `rx.foreach` blocks (`13` in `chat.py`, `8` in `documents.py`) compile to index keys (`key: index_...`), tearing down/remounting DOM rows when threads/messages/docs change.
  4. `_ENTER_SEND_SCRIPT` (`chat.py:L1504`) registers 6 permanent global capture listeners and unconditionally resets compact textarea height to `32px` even when `send_chat_message` fails validation (`FE-M-CH4`).
  5. `POST /v1/retrieve` (`Source Search`) must parse `{sources, source_provenance, provenance_token}` and forward `source_provenance` + `provenance_token` on `append_chat_message` (`state.py:L4380-L4396`, Contract 5).
  6. `frontend/README.md:L97,L141` falsely documents `rag_backend_url` in `localStorage` and external `google.com/s2/favicons` / `api.microlink.io` fetches (`FE-M-DOC1`, `FE-M-DOC2`).
- **How to Fix It (Production-Ready Implementation):**
  1. **Eliminate Server `_typewriter_reveal` Loop (`FE-B9`):**
     Delete the `0.018s` Python sleep loop over `active_messages`. Render the completed answer in a single state update (or animate reveal purely client-side on `.rag-msg-typing` via a lightweight CSS/DOM reveal hook, or stream real tokens from Backend `M-11` into an isolated `streaming_msg_id` + `streaming_buffer` var throttled at `>= 100 ms` without mutating `active_messages` until `done`).
  2. **Split `AppState` into Domain Substates + Private `_vars` (`FE-M-ST14`):**
     Decompose `state.py` into `frontend/rag_studio/states/` (`auth.py` `AuthState`, `documents.py` `DocumentsState`, `upload.py` `UploadState`, `job.py` `JobState`, `chat.py` `ChatState`, `settings.py` `SettingsState`) sharing `AuthState` (or passing `_access_token` cleanly without holding unrelated locks). Prefix all internal counters/flags (`_poll_generation`, `_bulk_poll_generation`, `_docs_search_generation`, `_sidebar_bootstrap_inflight`, `_skip_typing_flag`, `_bulk_reported_terminal_ids`, `_bulk_refreshed_cleanup_ids`, `_bulk_confirm_idempotency_key`, `_oversize_token`, `_active_selection_token`, `_trash_selection_token`, `_access_token`, `_refresh_token`, `_pending_code_verifier`, `_oauth_state`) with `_`. Stop duplicating `all_docs` into `documents` on `on_chat_load`.
  3. **Stable `rx.foreach` Keys & Provenance Forwarding (`Contract 5`):**
     Provide explicit `key=lambda item: item.id` (or `key=item.id` wrapper `rx.box(..., key=item.id)`) on every `rx.foreach` in `chat.py` (`13` lists) and `documents.py` (`8` lists).
     Update `api_client.py:retrieve()` and `ChatState._run_rag_turn` (`state.py:L4380-L4396`) to extract `raw_sources = res.data.get("sources") or []`, `source_provenance = res.data.get("source_provenance") or []`, and `provenance_token = str(res.data.get("provenance_token") or "")`, forwarding both `source_provenance` and `provenance_token` in `append_chat_message()`.
  4. **Composer Script Hygiene & README Sync (`FE-M-CH4`, `FE-M-DOC1`, `FE-M-DOC2`):**
     Scope `_ENTER_SEND_SCRIPT` Enter interception strictly to `#rag-chat-composer textarea.rag-native-textarea`, reset height only when `textarea.value.trim()` is non-empty **and** `#rag-send-btn` actually submits (`selected_doc_ids` check / server reset), and update `frontend/README.md:L97,L141` to reflect zero-egress hovercards and `HttpOnly` cookie auth.
- **Post-Fix Effect:** Chat turn WebSocket traffic drops >95%; page state schemas shrink per route; React preserves DOM identity across list updates; `Source Search` turns carry signed `provenance_token`s.
- **Cross-Layer Dependencies:** `BE-B-06`, `BE-M-11`, `BE-M-17`, `BE-M-21`, `DB-M-10`.
- **Verified References:**
  - https://reflex.dev/docs/vars/base-vars/
  - https://reflex.dev/docs/state-structure/overview/
  - https://react.dev/learn/rendering-lists

---

### Step FE-09: [FE-M-ST1, FE-M-ST2, FE-M-ST4, FE-M-ST5, FE-M-ST6, FE-M-ST7, FE-M-ST8, FE-M-ST9, FE-M-ST12, FE-M-ST13, FE-M-SET5, FE-M-YT2] Fix State Races, Lockless Polling Refresh, Visibility Pausing, Batch Endpoints & Settings Override
- **Severity:** Major
- **Global Phase:** Phase 5
- **Original Review Reference(s):** `FE-M-ST1`, `FE-M-ST2`, `FE-M-ST4`, `FE-M-ST5`, `FE-M-ST6`, `FE-M-ST7`, `FE-M-ST8`, `FE-M-ST9`, `FE-M-ST12`, `FE-M-ST13`, `FE-M-SET5`, `FE-M-YT2` (`Frontend_code_review.md` Sections 3, 6)
- **Affected File(s) & Line(s):**
  - `frontend/rag_studio/state.py:L174-L179`, `L1664`, `L1788-L1817`, `L1944-L1953`, `L2617-L2911`, `L3738-L3793`, `L4001`, `L4010-L4013`, `L4051-L4066`, `L4076`, `L4357-L4451`, `L4511-L4542`
  - `frontend/rag_studio/pages/document_youtube.py:L123-L202`
  - `frontend/rag_studio/pages/settings.py:L16`
- **What Needs to Be Fixed:**
  1. `_REFRESH_LOCKS` (`state.py:L174-L179`) leaks lock entries indefinitely (`FE-M-ST1`).
  2. `debounced_docs_search` (`L1788-L1817`) bypasses `_call_authed` and silently drops 401s (`FE-M-ST2`).
  3. `poll_bulk_operations_loop` (`L2644`), `poll_docs_loop` (`L2843`), and `poll_job_loop` (`L3752`) call `auth_refresh` directly without `_get_refresh_lock` (racing rotating refresh tokens!), never pause on `document.visibilityState === "hidden"`, and lack idle backoff (`FE-M-ST4`).
  4. `_cleanup_unused_empty_threads` (`L4051-L4066`) issues serial `DELETE` requests (`FE-M-ST5`).
  5. `on_chat_load` (`L4001`) and `new_chat` (`L4076`) hardcode `self.query_mode = "answers"`, overriding `Settings` `default_query_mode` / `pref_query_mode` (`FE-M-ST6`, `FE-M-SET5`).
  6. `send_chat_message` (`L4451`) shows stale `"Context Scope"` instead of `"Sources"` (`FE-M-ST7`).
  7. `copy_message_text` (`L1944-L1953`) spawns a background server task sleeping `1.8s` per click (`FE-M-ST8`).
  8. `toggle_document_retrieval` (`L2889-L2911`) omits `is_selected` and fails to sync `chat_source_options` (`FE-M-ST9`).
  9. `_run_rag_turn` (`L4357-L4443`) lacks an active `thread_id` / generation guard, appending stale answers into newly switched threads (`FE-M-ST12`).
  10. `regenerate_answer` (`L4511-L4542`) races double-clicks before `rewinding_message_id` locks, and `on_chat_load` (`L4010-L4013`) omits `skip_typing_flag = True` (`FE-M-ST13`).
  11. `document_youtube.py:L123-L202` shares `upload_advanced_open` with `/documents/upload` (`FE-M-YT2`).
- **How to Fix It (Production-Ready Implementation):**
  - **`FE-M-ST1`:** Replace `_REFRESH_LOCKS` dict with a bounded `OrderedDict` / LRU (`max_entries=1024`) evicting unlocked oldest keys and removing the session key on `sign_out()`.
  - **`FE-M-ST2` & `FE-M-ST4`:** Route `debounced_docs_search` and all 3 background pollers through `_try_refresh_tokens()` (which acquires `_get_refresh_lock`); track client `page_visible: bool = True` via `visibilitychange` listener and pause polling while `hidden`, adding exponential backoff + jitter up to `15s` for long-queued ops.
  - **`FE-M-ST5`:** Call Contract 6 batch endpoint `POST /v1/chats/cleanup-empty` with `{"thread_ids": empty_ids}` (or `asyncio.gather` bounded semaphore `4`).
  - **`FE-M-ST6` & `FE-M-SET5`:** Set `self.query_mode = self.default_query_mode or "answers"` after `_sync_prefs_from_storage()` in `on_chat_load` and `new_chat`.
  - **`FE-M-ST7` & `FE-M-ST8`:** Update error message to `"Select at least one ready, enabled document in Sources."`; replace `copy_message_text` server sleep with client-side clipboard + `data-copy-btn` 1800ms JS icon swap.
  - **`FE-M-ST9`:** Preserve `is_selected=d.is_selected` and update `chat_source_options` inside `toggle_document_retrieval`.
  - **`FE-M-ST12` & `FE-M-ST13`:** Increment `_chat_turn_generation` on `new_chat` / `select_thread` / `on_chat_load`; verify `self.active_thread_id == thread_id and self._chat_turn_generation == gen` before appending to `active_messages`. Set `if self.rewinding_message_id: return` immediately on `regenerate_answer`.
  - **`FE-M-YT2`:** Add dedicated `youtube_advanced_open: bool = False` in `document_youtube.py`.
- **Post-Fix Effect:** Rotating refresh tokens never race across background pollers; thread switches never cross-contaminate answers; `Settings` response mode works end-to-end; empty-thread cleanup uses 1 batch call.
- **Cross-Layer Dependencies:** `POST /v1/chats/cleanup-empty` (Contract 6).
- **Verified References:**
  - https://developer.mozilla.org/en-US/docs/Web/API/Document/visibilityState
  - https://reflex.dev/docs/events/background-events/

---

### Step FE-10: [FE-M-WS1, FE-M-WS2, FE-M-WS3, FE-M-WS4, FE-M-WS5, FE-M-WS6, FE-M-WS7, FE-M-WS8, FE-M-WS9, FE-M-FC3, FE-M-WGT4] Optimize `WidgetState` Waterfalls, Batch Classification, Handshake Preview Sync & Drop `DOMPurify` Bundle Bloat
- **Severity:** Major
- **Global Phase:** Phase 5
- **Original Review Reference(s):** `FE-M-WS1`, `FE-M-WS2`, `FE-M-WS3`, `FE-M-WS4`, `FE-M-WS5`, `FE-M-WS6`, `FE-M-WS7`, `FE-M-WS8`, `FE-M-WS9`, `FE-M-FC3`, `FE-M-WGT4` (`Frontend_code_review.md` Sections 2, 3, 6)
- **Affected File(s) & Line(s):**
  - `frontend/rag_studio/widget_state.py:L310`, `L417-L437`, `L504`, `L645-L680`, `L850-L883`, `L1037-L1044`, `L1158-L1168`, `L1294-L1360`, `L1374-L1435`
  - `frontend/rag_studio/components/form_controls.py:L326-L390`
  - `frontend/rag_studio/pages/widgets.py:L1000`
- **What Needs to Be Fixed:**
  1. `_preview_sync_script` (`widget_state.py:L417-L437`) fires `send()` + `300ms` + `900ms` `setTimeout`s on every keystroke (`FE-M-WS1`).
  2. `on_widget_detail_load` (`L645-L680`) runs 5 sequential HTTP calls (`FE-M-WS2`).
  3. `bulk_set_selected_classification` (`L1311-L1360`) sends serial `PATCH` requests per document (`FE-M-WS3`).
  4. `persistence` class default (`"memory"`, `L310`) conflicts with `_apply_widget_detail` fallback (`"local"`, `L504`, `FE-M-WS4`).
  5. `set_int_field` (`L1158-L1168`) swallows `ValueError` on empty input, snapping text back on backspace (`FE-M-WS5`).
  6. `publish_current` (`L1374-L1435`) duplicates `save_draft` payload and re-fetches `_load_selected` (`FE-M-WS6`).
  7. `set_field_and_preview` (`L1037-L1044`) skips enum/URL validation (`FE-M-WS7`); `load_sidebar_widgets` (`L850-L883`) silently hides API errors (`FE-M-WS8`); `busy_doc_id` single string allows concurrent row clicks to clear another row's spinner (`L1294-L1308`, `FE-M-WS9`).
  8. `highlight_code_vscode` (`form_controls.py:L326-L390`) uses fragile Python regexes (`FE-M-FC3`), and `rx.html(WidgetState.embed_highlighted_html)` (`widgets.py:L1000`) pulls `DOMPurify` (`1.57 MB`) into the client bundle (`FE-M-WGT4`).
- **How to Fix It (Production-Ready Implementation):**
  - **`FE-M-WS1`:** Use `.debounce(250)` on Appearance text inputs and have preview iframe send `{source: "rag-studio-preview", type: "preview-ready"}` once loaded so the parent sends config deterministically without blind `300ms`/`900ms` timers.
  - **`FE-M-WS2`:** Parallelize `_fetch_widgets_list`, `list_documents`, `get_widget`, `list_widget_versions`, and `get_widget_analytics` with `asyncio.gather`.
  - **`FE-M-WS3`:** Call Contract 6 batch endpoint `PATCH /v1/documents/bulk-classification` (`{"document_ids": ..., "classification": ..., "public_approved": ...}`).
  - **`FE-M-WS4`..`FE-M-WS9`:** Default `persistence: str = "local"`; store raw numeric input drafts or clamp on `on_blur`; reuse `_build_update_payload()` in `publish_current` and apply `publish_widget` response directly without extra `_load_selected`; validate `launcher_icon`/`theme`/`persistence`/`https://` `avatar_url` in `set_field_and_preview`; track `sidebar_widgets_error`; replace `busy_doc_id: str` with `busy_doc_ids: list[str]`.
  - **`FE-M-FC3` & `FE-M-WGT4`:** Replace `rx.html(embed_highlighted_html)` with `rx.code_block(code, language=lang, show_line_numbers=True)` (uses already-bundled `PrismAsyncLight`) or structured Reflex span components—eliminating `dompurify` (`1.57 MB`) from `widgets.jsx`.
- **Post-Fix Effect:** `/widgets/[id]` load latency drops ~3–4x; bulk classification runs in 1 request; `DOMPurify` leaves the bundle.
- **Cross-Layer Dependencies:** `PATCH /v1/documents/bulk-classification` (Contract 6).
- **Verified References:**
  - https://reflex.dev/docs/events/event-actions/

---

### Step FE-11: [FE-M-PKG1, FE-M-APP1, FE-M-CFG2, FE-M-DD5, FE-M-YT1] Self-Host WOFF2 Fonts, Lazy-Load KaTeX, Guard YouTube Thumbnail Probes & Prevent Image CLS
- **Severity:** Major
- **Global Phase:** Phase 5
- **Original Review Reference(s):** `FE-M-PKG1`, `FE-M-APP1`, `FE-M-CFG2`, `FE-M-DD5`, `FE-M-YT1` (`Frontend_code_review.md` Sections 2, 3, 6)
- **Affected File(s) & Line(s):**
  - `frontend/reflex.lock/package.json`
  - `frontend/rag_studio/rag_studio.py:L32-L35`
  - `frontend/rxconfig.py:L12`
  - `frontend/rag_studio/pages/document_detail.py:L270`, `L326-L338`, `L655-L664`
  - `frontend/rag_studio/pages/document_youtube.py:L92-L100`
- **What Needs to Be Fixed:**
  1. `rag_studio.py:L32-L35` loads 5 weights of `Plus Jakarta Sans` from `fonts.googleapis.com` externally (`FE-M-APP1`).
  2. `katex` (`3.87 MB`) loads unconditionally on `chat.jsx` even when answers contain no math (`FE-M-PKG1`).
  3. `rxconfig.py:L12` hardcodes `appearance="light"` at build time (`FE-M-CFG2`).
  4. `document_detail.py` `rx.image` elements omit `loading="lazy"`, explicit `width`/`height` (CLS), and `alt` fallback on `L270` (`FE-M-DD5`).
  5. `document_youtube.py:L92-L100` fires external thumbnail requests on every 11-char string with no `on_error` fallback (`FE-M-YT1`).
- **How to Fix It (Production-Ready Implementation):**
  - **`FE-M-APP1` & `FE-M-PKG1`:** Self-host subsetted Latin variable `PlusJakartaSans-Variable.woff2` in `frontend/assets/fonts/` with `@font-face { font-display: swap; }` in `custom.css` and `<link rel="preload" as="font" type="font/woff2" crossorigin>` in `rag_studio.py` (removing `fonts.googleapis.com`). Render plain `rx.markdown` without KaTeX plugin unless message contains `$` / `$$` (or lazy-load `katex.min.css` dynamically).
  - **`FE-M-CFG2`:** Sync `rx.theme(appearance="inherit")` / `_document.js` class initialization so system/saved theme never flashes on hydration.
  - **`FE-M-DD5` & `FE-M-YT1`:** Add `loading="lazy"`, `width="100%"`, `height="120px"` (and explicit aspect-ratio container), plus `alt=rx.cond(asset.title != "", asset.title, "Document visual")` on `document_detail.py` images. On `document_youtube.py`, debounce thumbnail probe (`350 ms`) and add `on_error` handler swapping to a local fallback placeholder card.
- **Post-Fix Effect:** Zero third-party font DNS lookups/IP leakage on studio pages; lighter chat JS/CSS payload; zero image layout shift (CLS).
- **Cross-Layer Dependencies:** None (pairs with `widget_public.py` font diet in `BE-M-10`).
- **Verified References:**
  - https://web.dev/learn/performance/optimize-web-fonts

---

### Phase 6: Responsiveness (`100dvh`), Accessibility, Widget Polish, Exports & Nits

---

### Step FE-12: [FE-B7, FE-M-CSS1, FE-M-CSS2, FE-M-CSS3, FE-M-CSS4, FE-M-CSS5, FE-M-LAY5, FE-M-LAY7, FE-M-LAY8, FE-M-CH2, FE-M-CH5, FE-M-CH6, FE-M-CH9, FE-M-CH10] App-Wide `100dvh` + Safe Area Insets, `md -> lg` Breakpoint Shift, Chat & CSS Layout Fixes
- **Severity:** Blocker
- **Global Phase:** Phase 6
- **Original Review Reference(s):** `FE-B7`, `FE-M-CSS1`, `FE-M-CSS2`, `FE-M-CSS3`, `FE-M-CSS4`, `FE-M-CSS5`, `FE-M-LAY5`, `FE-M-LAY7`, `FE-M-LAY8`, `FE-M-CH2`, `FE-M-CH5`, `FE-M-CH6`, `FE-M-CH9`, `FE-M-CH10` (`Frontend_code_review.md` Sections 1, 3, 4, 6)
- **Affected File(s) & Line(s):**
  - `frontend/rag_studio/components/layout.py:L117`, `L223`, `L230`, `L549`, `L811`, `L898`, `L908`, `L916`, `L919`
  - `frontend/rag_studio/pages/chat.py:L49-L56`, `L699-L735`, `L1025`, `L1195`, `L1459`, `L1523`
  - `frontend/assets/custom.css:L99-L103`, `L113`, `L117`, `L414-L433`, `L519-L520`, `L641-L645`, `L724-L729`, `L962-L967`
  - `frontend/rag_studio/pages/widgets.py:L1341`
  - `frontend/rag_studio/pages/login.py:L226`
  - `frontend/rag_studio/pages/signup.py:L145`
  - `frontend/rag_studio/pages/auth_callback.py:L105`
- **What Needs to Be Fixed:**
  1. `100vh` (`FE-B7`) clips chat composers, mobile drawers, and widget drawers behind iOS/Android dynamic toolbars and soft keyboards across 7 files (10 occurrences).
  2. Desktop sidebar (`layout.py:L843`) activates at `md` (`768px`), leaving only `504px` for main content (`FE-M-LAY8`), while `on_mount=AppState.load_sidebar_data` (`L919`) races page `on_load`; `side="right"` menus clip in the `276px` mobile drawer (`L117,L549`, `FE-M-LAY5`); profile name/email hardcodes `max_width="136px"` (`L223,L230`, `FE-M-LAY7`).
  3. `custom.css` has touch-unusable `resize: horizontal` (`L113`, `FE-M-CSS1`), hovercard `340px` / `z-index: 9998` mismatching `chat.py` `cw=320` (`L49-L56`, `FE-M-CSS2`, `FE-M-CH2`), incomplete `prefers-reduced-motion` (`L962-L967`, `FE-M-CSS3`), overflowing `.rag-markdown table` (`L414-L433`, `FE-M-CSS4`, `FE-M-CH5`), `.rag-page-safe` `overflow-x: hidden` masking overflows (`L724-L729`), and `outline: none !important` removing high-contrast focus rings (`L99-L103,L641-L645`, `FE-M-CSS5`).
  4. `chat.py` scroll FABs overlap mobile bubbles (`L699-L735`, `FE-M-CH6`), short-height `hero_welcome` clips starters (`L1459`, `FE-M-CH9`), and action dropdown `min_width="210px"` (`L1195`) needs viewport clamping (`FE-M-CH10`).
- **How to Fix It (Production-Ready Implementation):**
  1. **Dynamic Viewport & Safe Areas (`FE-B7`):**
     Define `.rag-full-vh { height: 100vh; height: 100dvh; }` and `.rag-min-vh { min-height: 100vh; min-height: 100dvh; }` in `custom.css` and apply across `layout.py:L811,L898,L908,L916`, `chat.py:L1523`, `widgets.py:L1341` (`calc(100dvh - 36px)`), `login.py:L226`, `signup.py:L145`, and `auth_callback.py:L105`. Add `padding-bottom: max(12px, env(safe-area-inset-bottom))` to the mobile chat composer and mobile drawer footer.
  2. **CSS Layout, Motion & Focus Hardening (`FE-M-CSS1`..`FE-M-CSS5`, `FE-M-CH2`, `FE-M-CH5`):**
     - Remove `resize: horizontal` (`FE-M-CSS1`); use clean fixed/breakpoint width (`264px` on `lg`, or `display=["none", "none", "none", "flex"]` shifting desktop sidebar to `lg` `1024px+` [`FE-M-LAY8`]).
     - Define CSS z-index tokens (`--z-fab: 15; --z-drawer: 50; --z-modal: 60; --z-hovercard: 70;`) and match hovercard width `320px` in both `custom.css:L520` and `chat.py:L51` (`FE-M-CSS2`, `FE-M-CH2`).
     - Expand `@media (prefers-reduced-motion: reduce)` (`custom.css:L962`) to disable `.rag-thinking-text-shimmer`, `.rag-step-rotate`, `.rag-thinking-dot`, `.rag-msg-enter`, `.rag-live-dot`, and `.rag-typing-cursor` (`FE-M-CSS3`).
     - Make `.rag-markdown table` horizontally scrollable (`display: block; overflow-x: auto; max-width: 100%;`) (`FE-M-CSS4`, `FE-M-CH5`).
     - Remove blanket `overflow-x: hidden` from `.rag-page-safe` and add `:focus-visible { outline: 2px solid var(--orange-9); outline-offset: 2px; }` on inner inputs/dropdowns (`FE-M-CSS5`).
  3. **Sidebar & Chat Bounds (`FE-M-LAY5`, `FE-M-LAY7`, `FE-M-LAY8`, `FE-M-CH6`, `FE-M-CH9`, `FE-M-CH10`):**
     - Change drawer dropdown `side="right"` to `side="bottom", align="end"`; replace fixed `max_width="136px"` with `flex="1"; min_width="0"`; remove redundant `on_mount=AppState.load_sidebar_data` race (page `on_load` orchestrates bootstrap once).
     - Reserve right padding (`padding_right=["52px", "52px", "44px"]`) or hide scroll FABs on narrow screens when near composer (`FE-M-CH6`), allow `hero_welcome` vertical scrolling on short screens (`FE-M-CH9`), and add `max_width="calc(100vw - 24px)"` + `collision_padding=12` on dropdowns (`FE-M-CH10`).
- **Post-Fix Effect:** Zero mobile composer/drawer clipping behind browser bars or keyboards; tablets (`768px`) no longer crush into `504px`; tables scroll cleanly; reduced-motion users experience zero involuntary animations.
- **Cross-Layer Dependencies:** None.
- **Verified References:**
  - https://developer.mozilla.org/en-US/docs/Web/CSS/Reference/Values/length
  - https://developer.mozilla.org/en-US/docs/Web/CSS/Reference/Values/env
  - https://developer.mozilla.org/en-US/docs/Web/CSS/Reference/At-rules/@media/prefers-reduced-motion

---

### Step FE-13: [FE-M-DOCS2, FE-M-DOCS3, FE-M-DOCS4, FE-M-DOCS5, FE-M-DOCS6, FE-M-UP2, FE-M-UP3, FE-M-UP4, FE-M-UP5, FE-M-JOB1, FE-M-JOB2, FE-M-WGT2, FE-M-WGT3, FE-M-WGT5, FE-M-WGT6, FE-M-WGT7, FE-M-WGT9, FE-M-WGT10, FE-M-SET1, FE-M-SET3, FE-M-SET4, FE-M-LOG2, FE-M-SGN2, FE-M-META1, FE-M-META2] Page-Level Responsiveness, Table Mobile Layout & Widget Studio UX
- **Severity:** Major
- **Global Phase:** Phase 6
- **Original Review Reference(s):** `FE-M-DOCS2`, `FE-M-DOCS3`, `FE-M-DOCS4`, `FE-M-DOCS5`, `FE-M-DOCS6`, `FE-M-UP2`, `FE-M-UP3`, `FE-M-UP4`, `FE-M-UP5`, `FE-M-JOB1`, `FE-M-JOB2`, `FE-M-WGT2`, `FE-M-WGT3`, `FE-M-WGT5`, `FE-M-WGT6`, `FE-M-WGT7`, `FE-M-WGT9`, `FE-M-WGT10`, `FE-M-SET1`, `FE-M-SET3`, `FE-M-SET4`, `FE-M-LOG2`, `FE-M-SGN2`, `FE-M-META1`, `FE-M-META2` (`Frontend_code_review.md` Sections 3, 4, 6)
- **Affected File(s) & Line(s):**
  - `frontend/rag_studio/pages/documents.py:L22-L30`, `L591`, `L598`, `L616`, `L789`, `L800-L840`, `L866-L892`
  - `frontend/rag_studio/pages/document_upload.py:L153-L166`, `L222`, `L454`
  - `frontend/rag_studio/pages/job_detail.py:L39`, `L157-L169`
  - `frontend/rag_studio/pages/widgets.py:L349`, `L454-L473`, `L539`, `L549`, `L598`, `L699`, `L1151-L1159`, `L1339-L1343`, `L1377-L1395`, `L1654`, `L1746-L1781`
  - `frontend/rag_studio/pages/settings.py:L12-L28`, `L62-L67`, `L89-L95`, `L174-L181`
  - `frontend/rag_studio/pages/login.py:L131-L137`; `frontend/rag_studio/pages/signup.py:L14-L20`
  - `frontend/rag_studio/meta.py:L18-L30`, `L58-L68`
- **What Needs to Be Fixed:**
  All page-specific responsive overflows, broken mobile grids, UX dead-ends, and stale URL/meta tags documented in Sections 3 & 4.
- **How to Fix It (Production-Ready Implementation):**
  - **`documents.py` (`FE-M-DOCS2`..`FE-M-DOCS6`):** Render responsive mobile card list on `< md` (`display=["flex", "flex", "none"]`) and sticky first column on desktop table; replace fixed `max_width="320px"` with `max_width="clamp(160px, 28vw, 440px)"`; remove redundant `on_click=rx.stop_propagation` on checkbox cell (wrap in non-row-click cell); wrap `segmented_control` in scrollable `rag-tabs-scroll` and add `wrap="wrap"` on pagination footer; test `TriStateCheckbox` dark contrast + `Space` toggle.
  - **`document_upload.py` (`FE-M-UP2`..`FE-M-UP5`):** Replace `[remove_staged_upload, rx.stop_propagation]` (`L165`) with a single `on_click=AppState.remove_staged_upload(item.id)` and move `open_upload_preview` onto a dedicated sibling click overlay `<button>` inside the tile (preventing sibling overlap completely!); use CSS grid `repeat(auto-fill, minmax(96px, 1fr))` instead of fixed `108px`; give `×` button a `32px` hit target inside padding; set `max_height="90dvh"; overflow_y="auto"` on preview `rx.dialog.content`.
  - **`job_detail.py` (`FE-M-JOB1`, `FE-M-JOB2`):** Change 9-item stage grid to `columns=rx.breakpoints(initial="2", sm="3", lg="3")` (clean `3×3` grid with zero orphan row) and add `word_break="break-all"; min_width="0"` on `_detail_row` values.
  - **`widgets.py` (`FE-M-WGT2,3,5,6,7,9,10`):** Shift 3-col form grids to `columns=rx.breakpoints(initial="1", sm="2", xl="3")` so `1280px` (`512px` editor pane) renders 2 comfortable columns instead of crushed `150px` inputs; add edge fade gradient + scroll buttons on `.rag-tabs-scroll`; allow intermediate empty draft string in numeric inputs; add `wrap="wrap"` on `_doc_row`; add `title=w.name` on `_widget_list_card`; label/scale `"Desktop"` preview accurately (`transform: scale(...)` of a `1024px` stage or label `"Compact Desktop"`); wrap status buttons with `flex="1"` cleanly.
  - **`settings.py`, `login.py`, `signup.py`, `meta.py` (`FE-M-SET1,3,4`, `FE-M-LOG2`, `FE-M-SGN2`, `FE-M-META1,2`):** Add `max_width="100%"` on `settings.py` segmented control, `loading=AppState.signing_out` / `disabled=AppState.signing_out` on `Sign out`, confirmation dialog/undo toast on `Reset to default`; move `theme_menu()` on `login.py`/`signup.py` into normal flex top bar (removing `position="fixed"` collision on landscape phones); use absolute `https://` PNG for `og:image`/`twitter:image` (`meta.py:L18-L30`) and clear stale `?doc=` query when `sync_browser_url("/chat")` runs (`meta.py:L58-L68`).
- **Post-Fix Effect:** Every route adapts cleanly from `320px` mobile and `<=768px` landscape phones up to `2560px` ultrawide monitors.
- **Cross-Layer Dependencies:** None.
- **Verified References:**
  - https://developer.mozilla.org/en-US/docs/Web/CSS/Reference/Values/length

---

### Step FE-14: [FE-M-WCS1, FE-M-WCS2, FE-M-WCS3, FE-M-WCS4, FE-M-WCS5, FE-M-WCS6, FE-M-WCS7, FE-M-WCS8, FE-M-LDR2, FE-M-LDR3, FE-M-WJS6, FE-M-WJS9] Widget CSS Variables, `16px` iOS Input, Touch Targets, Dynamic Popover Flip, Reduced Motion & Dialog Focus Trap
- **Severity:** Major
- **Global Phase:** Phase 6
- **Original Review Reference(s):** `FE-M-WCS1`, `FE-M-WCS2`, `FE-M-WCS3`, `FE-M-WCS4`, `FE-M-WCS5`, `FE-M-WCS6`, `FE-M-WCS7`, `FE-M-WCS8`, `FE-M-LDR2`, `FE-M-LDR3`, `FE-M-WJS6`, `FE-M-WJS9` (`Frontend_code_review.md` Sections 3, 4, 6)
- **Affected File(s) & Line(s):**
  - `backend/static/widget/widget.css:L1-L828` (`L206,L288,L532,L567-L579,L603,L654,L729,L741,L758,L806`)
  - `backend/static/widget/loader.js:L129`, `L145`, `L151-L176`, `L318`
  - `backend/static/widget/widget.js:L480-L482`, `L1154`, `L1528-L1532`
- **What Needs to Be Fixed:**
  1. `widget.css:L806` references undefined `var(--wgt-bot-text)` (`--wgt-bot-fg` is defined at `L19`, `FE-M-WCS1`).
  2. Touch buttons (`.wgt-icon-btn` `30px`, `.wgt-act-btn` `24px`, `.wgt-send-btn` `32px`) are `< 44px` (`FE-M-WCS2`); `.wgt-more-menu` clips top/right on short panels (`FE-M-WCS3`); `.wgt-edit-box { min-width: 220px; }` overflows `300px` panels (`FE-M-WCS4`); `color-mix()` lacks fallback (`FE-M-WCS5`); `.wgt-textarea` `13.5px` triggers iOS Safari auto-zoom (`FE-M-WCS6`); zero `prefers-reduced-motion` rules (`FE-M-WCS7`); missing `:focus-visible` outlines (`FE-M-WCS8`).
  3. `loader.js` runs unthrottled `resize` + janky `width/height` transitions (`FE-M-LDR2`) and clamps `Math.max(280, finalW)` overflowing `320px` when `mobile_fullscreen=false` (`FE-M-LDR3`).
  4. `widget.js` toggles `isExpanded` on mobile without `aria-pressed` (`FE-M-WJS6`), fails to return focus to `.wgt-launcher` on close, and lacks a mobile fullscreen dialog focus trap (`FE-M-WJS9`).
- **How to Fix It (Production-Ready Implementation):**
  - **`widget.css`:**
    ```css
    /* FE-M-WCS1: Fix undefined CSS variable */
    .wgt-asset-caption { color: var(--wgt-bot-fg); }
    /* FE-M-WCS4: Prevent edit box overflow */
    .wgt-edit-box { min-width: 0; width: 100%; max-width: 100%; }
    /* FE-M-WCS5: Fallback before color-mix */
    .wgt-menu-badge { background: rgba(249, 115, 22, 0.14); background: color-mix(in srgb, var(--wgt-primary) 15%, transparent); }
    /* FE-M-WCS6: Prevent iOS Safari zoom on touch/mobile */
    @media (max-width: 640px), (pointer: coarse) {
      .wgt-textarea, .wgt-edit-ta { font-size: 16px; }
      .wgt-icon-btn, .wgt-act-btn, .wgt-send-btn { min-width: 44px; min-height: 44px; } /* FE-M-WCS2 */
    }
    /* FE-M-WCS8: Visible focus outlines */
    .wgt-starter-btn:focus-visible, .wgt-act-btn:focus-visible,
    .wgt-cite-toggle:focus-visible, .wgt-retry-btn:focus-visible,
    .wgt-send-btn:focus-visible, .wgt-menu-item:focus-visible {
      outline: 2px solid var(--wgt-primary); outline-offset: 2px;
    }
    /* FE-M-WCS7: Reduced motion */
    @media (prefers-reduced-motion: reduce) {
      .wgt-panel, .wgt-msg, .wgt-typing span { animation: none !important; transition: none !important; }
    }
    ```
  - **`widget.js` & `loader.js`:**
    - Measure `moreWrap.getBoundingClientRect()` vs `messagesEl.getBoundingClientRect()` and toggle `.is-flip-down` / `.is-flip-right` on `.wgt-more-menu` (`FE-M-WCS3`).
    - Guard `expandBtn` with `if (state.isMobileFull) return;`, set `aria-pressed` (`FE-M-WJS6`), return focus to `.wgt-launcher` on `setOpen(false)` when previously open, and trap `Tab`/`Shift+Tab` inside `.wgt-panel` when `isMobileFull` is true (`FE-M-WJS9`).
    - Throttle `loader.js` `resize` via `requestAnimationFrame` (`FE-M-LDR2`) and clamp `width` to `Math.min(vw, Math.max(260, finalW))` (`FE-M-LDR3`).
- **Post-Fix Effect:** Embedded widget passes mobile iOS input zoom prevention, WCAG 2.2 touch targets, reduced-motion, and focus management across all host pages.
- **Cross-Layer Dependencies:** None.
- **Verified References:**
  - https://css-tricks.com/16px-or-larger-text-prevents-ios-form-zoom/
  - https://www.w3.org/WAI/WCAG22/Understanding/target-size-minimum.html
  - https://developer.mozilla.org/en-US/docs/Web/CSS/Reference/At-rules/@media/prefers-reduced-motion

---

### Step FE-15: [FE-M-FC1, FE-M-FC2, FE-M-LAY1, FE-M-LAY2, FE-M-LAY3, FE-M-LAY4, FE-M-LAY6, FE-M-UI1, FE-M-UI2, FE-M-UI3, FE-M-UI4, FE-M-CH3, FE-M-CH7, FE-M-CH8, FE-M-DD3, FE-M-DD4, FE-M-DOCS1, FE-M-LOG4, FE-M-SET2, FE-M-WGT8, FE-M-YT3] Semantic HTML (`<button>`, `<label>`, `<form>`), WCAG 2.2 Touch Targets, ARIA States & Radix Focus Management
- **Severity:** Major
- **Global Phase:** Phase 6
- **Original Review Reference(s):** `FE-M-FC1`, `FE-M-FC2`, `FE-M-LAY1`, `FE-M-LAY2`, `FE-M-LAY3`, `FE-M-LAY4`, `FE-M-LAY6`, `FE-M-UI1`, `FE-M-UI2`, `FE-M-UI3`, `FE-M-UI4`, `FE-M-CH3`, `FE-M-CH7`, `FE-M-CH8`, `FE-M-DD3`, `FE-M-DD4`, `FE-M-DOCS1`, `FE-M-LOG4`, `FE-M-SET2`, `FE-M-WGT8`, `FE-M-YT3` (`Frontend_code_review.md` Sections 3, 6)
- **Affected File(s) & Line(s):**
  - `frontend/rag_studio/components/form_controls.py:L29,L196-L315`
  - `frontend/rag_studio/components/layout.py:L48-L121,L137-L143,L326-L396,L408-L430`
  - `frontend/rag_studio/components/ui.py:L115-L120,L181-L243,L288-L320`
  - `frontend/rag_studio/pages/chat.py:L561,L606,L639-L660,L789-L824`
  - `frontend/rag_studio/pages/document_detail.py:L534,L647`
  - `frontend/rag_studio/pages/documents.py:L102,L184`
  - `frontend/rag_studio/pages/login.py:L172-L186`
  - `frontend/rag_studio/pages/settings.py:L101-L123`
  - `frontend/rag_studio/pages/widgets.py:L1256-L1259`
  - `frontend/rag_studio/pages/document_youtube.py:L205-L216`
- **What Needs to Be Fixed:**
  Interactive `div`s blocking keyboard access, missing ARIA states (`aria-expanded`, `aria-pressed`, `aria-label`), sub-44px coarse pointer targets, repeated `<h1>` inside KPI `stat_card`s, missing `<form>` wrappers on rename/chat/YouTube, and Radix `onOpenAutoFocus` racing without `event.preventDefault()`.
- **How to Fix It (Production-Ready Implementation):**
  - **Semantic Elements (`FE-M-LAY1,2,3,6`, `FE-M-UI1`, `FE-M-CH3,8`, `FE-M-YT3`):** Convert `_thread_row` and `_sidebar_widget_row` to `<a href=...>` (`rx.link`); convert `_sidebar_section_header` and `thinking_accordion` triggers to `<button type="button" aria-expanded={...}>`; wrap `_rename_chat_dialog`, chat composers (`aria-label="Message input"`), and `document_youtube.py` submit in `rx.form.root(on_submit=...)`.
  - **Touch Targets & ARIA (`FE-M-FC1,2`, `FE-M-LAY4`, `FE-M-UI2,3,4`, `FE-M-CH7`, `FE-M-DD3,4`, `FE-M-LOG4`, `FE-M-SET2`, `FE-M-WGT8`):** Expand coarse-pointer hit areas (`>= 44x44px` via transparent `::after` pseudo-element or padding on `info_popover`, `_sidebar_icon_action`, `theme_menu`, password toggle, and chat action buttons); add `aria-pressed` on feedback, depth, password-visibility, and swatch buttons; add `aria-label` on `document_detail.py:L647` close button and `widgets.py:L1256-L1259` device tabs; disable `document_detail.py:L534` switch when `busy_doc_id == doc.id`; change `stat_card` (`ui.py:L293`) `rx.heading` to `as_="p"` so only the page header uses `<h1>`; guard `rag-step-rotate` (`FE-M-UI3`) via `prefers-reduced-motion`.
  - **Radix Focus Fix (`FE-M-DOCS1`):** Replace `on_open_auto_focus=rx.call_script(...)` on `documents.py:L102,L184` with an inline client `EventSpec` calling `event.preventDefault()` before focusing `#single-purge-cancel-btn` / `#bulk-confirm-cancel-btn` (or move `Cancel` as the first focusable DOM node inside `alert_dialog.content` with `flex_direction="row-reverse"` so Radix focuses `Cancel` natively with zero JS race!).
- **Post-Fix Effect:** Full keyboard navigability, screen-reader clarity, WCAG 2.2 AA/AAA touch target compliance, and deterministic `Cancel`-first focus on destructive dialogs.
- **Cross-Layer Dependencies:** None.
- **Verified References:**
  - https://www.w3.org/WAI/WCAG22/Understanding/target-size-minimum.html
  - https://www.radix-ui.com/primitives

---

### Step FE-16: [FE-M-EXP1, FE-M-EXP2, FE-M-EXP3, FE-M-EXP4, FE-M-EXP5, FE-M-EXP6] Harden PDF/DOCX/Markdown Document Exports (`export_utils.py`)
- **Severity:** Major
- **Global Phase:** Phase 6
- **Original Review Reference(s):** `FE-M-EXP1`, `FE-M-EXP2`, `FE-M-EXP3`, `FE-M-EXP4`, `FE-M-EXP5`, `FE-M-EXP6` (`Frontend_code_review.md` Sections 3, 5, 6)
- **Affected File(s) & Line(s):**
  - `frontend/rag_studio/export_utils.py:L27-L119`, `L185-L202`, `L248-L280`, `L338-L341`, `L362-L375`, `L413-L499`
- **What Needs to Be Fixed:**
  1. `body_style` sets `wordWrap="CJK"`, wrapping English words mid-syllable (`FE-M-EXP1`).
  2. ReportLab `Helvetica`/`Courier` (Latin-1) turns Unicode/math/emoji into `■` (`FE-M-EXP2`).
  3. PDF tables divide width equally (`content_width / col_count`), crushing/overflowing wide columns (`FE-M-EXP3`).
  4. `_fetch_image_bytes` returns `None` when `ALLOW_EXPORT_REMOTE_IMAGES=false`, silently dropping images (`FE-M-EXP4`).
  5. `_parse_blocks` drops nested lists, multi-line blockquotes, HRs, inline links, HTML entities, and swallows rest of message on unclosed ```` ``` ```` (`FE-M-EXP5`).
  6. Control chars (`< 0x20`) can crash ReportLab `Paragraph` XML parser (`FE-M-EXP6`).
- **How to Fix It (Production-Ready Implementation):**
  - **`FE-M-EXP1` & `FE-M-EXP2`:** Bundle Noto Sans / DejaVu Sans (`Regular` + `Bold` + `Italic` + `Mono`) `.ttf` files under `frontend/rag_studio/assets_fonts/`, register once via `pdfmetrics.registerFont(TTFont(...))` and `registerFontFamily(...)`, and remove `wordWrap="CJK"` from `body_style` (set dynamically only if CJK codepoints are detected in the block).
  - **`FE-M-EXP3`:** Compute proportional PDF `colWidths` from each column's max string length clamped to `[14 * mm, content_width * 0.55]` and normalized to `content_width`.
  - **`FE-M-EXP4`:** When `_fetch_image_bytes` returns `None`, emit `Paragraph(f"[Image omitted: {xml_escape(alt or url)}]", source_style)` in PDF and an italic placeholder paragraph in DOCX.
  - **`FE-M-EXP5` & `FE-M-EXP6`:** Strip ASCII control characters (`re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)`), decode HTML entities, close unclosed fenced code blocks gracefully at EOF, and add `blockquote`, `hr`, indented nested list items, and inline `[label](url)` link rendering in `_parse_blocks` / `_inline_to_reportlab` / `_add_inline_runs`.
- **Post-Fix Effect:** Exported PDFs and Word documents preserve Unicode text, English word boundaries, readable tables, link URLs, and clear image placeholders without ReportLab crashes.
- **Cross-Layer Dependencies:** None.
- **Verified References:**
  - https://docs.python.org/3/library/asyncio-task.html#asyncio.to_thread

---

### Step FE-17: [FE-N-DOC1, FE-N-REQ1, FE-N-CSS1, FE-N-CSS2, FE-N-META1, FE-N-APP1, FE-N-APP2, FE-N-ST1, FE-N-ST2, FE-N-ST3, FE-N-FC1, FE-N-LAY1, FE-N-UI1, FE-N-CH1, FE-N-DD1, FE-N-DOCS1, FE-N-LOG1, FE-N-SET1, FE-N-WGT1, FE-N-LDR1, FE-N-LDR2, FE-N-WCS1, FE-N-WJS1, FE-N-WJS2, FE-N-WJS3] Cleanup Nits, Dead Code Removal, Metadata & UX Polish
- **Severity:** Nit
- **Global Phase:** Phase 6
- **Original Review Reference(s):** `FE-N-DOC1`, `FE-N-REQ1`, `FE-N-CSS1`, `FE-N-CSS2`, `FE-N-META1`, `FE-N-APP1`, `FE-N-APP2`, `FE-N-ST1`, `FE-N-ST2`, `FE-N-ST3`, `FE-N-FC1`, `FE-N-LAY1`, `FE-N-UI1`, `FE-N-CH1`, `FE-N-DD1`, `FE-N-DOCS1`, `FE-N-LOG1`, `FE-N-SET1`, `FE-N-WGT1`, `FE-N-LDR1`, `FE-N-LDR2`, `FE-N-WCS1`, `FE-N-WJS1`, `FE-N-WJS2`, `FE-N-WJS3` (`Frontend_code_review.md` Sections 1, 3, 6)
- **Affected File(s) & Line(s):**
  - `frontend/README.md:L13`; `frontend/requirements.txt:L1,L6`
  - `frontend/assets/custom.css:L202-L209,L286-L289`
  - `frontend/rag_studio/meta.py:L33-L55`
  - `frontend/rag_studio/rag_studio.py:L10-L216,L25-L27`
  - `frontend/rag_studio/state.py:L1675,L3331-L3421,L4035-L4039`
  - `frontend/rag_studio/components/form_controls.py:L41-L49`
  - `frontend/rag_studio/components/layout.py:L864`
  - `frontend/rag_studio/components/ui.py:L9-L24`
  - `frontend/rag_studio/pages/chat.py:L1372-L1386`
  - `frontend/rag_studio/pages/document_detail.py:L14`
  - `frontend/rag_studio/pages/documents.py:L174`
  - `frontend/rag_studio/pages/login.py:L65`
  - `frontend/rag_studio/pages/settings.py:L48`
  - `frontend/rag_studio/pages/widgets.py:L148-L237,L263-L300`
  - `backend/static/widget/loader.js:L13,L283-L286`
  - `backend/static/widget/widget.css:L287-L294`
  - `backend/static/widget/widget.js:L461,L480,L516-L545,L954,L1336,L1379`
  - `frontend/rag_studio/export_utils.py:L122-L162,L307-L309` *(also resolves `FE-N-EXP1` hoisted `ParagraphStyle` & `FE-N-EXP2` pinned DNS/transport alongside `FE-16`)*
- **What Needs to Be Fixed:**
  All 27 remaining Nit entries (plus `FE-N-EXP1`, `FE-N-EXP2`, and `FE-N-API1`, `FE-N-API2` already mapped in `FE-04`): dead code, redundant CSS/ternaries, non-semantic `<label>`/`rx.html` SVG wrappers, clipboard error lying, un-cleared timers, missing 404 route, and version/README drift.
- **How to Fix It (Production-Ready Implementation):**
  1. **Docs & Deps (`FE-N-DOC1`, `FE-N-REQ1`):** Sync `README.md:L13` to `Pillow>=12,<14` and pin `reflex==0.12.1.post1` cleanly in `requirements.txt`.
  2. **Dead Code Removal (`FE-N-ST1`, `FE-N-ST2`, `FE-N-CH1`, `FE-N-DOCS1`, `FE-N-WGT1`):** Delete unused `handle_document_upload` (`state.py:L3331-L3421`), `set_backend_url`/`backend_url` (`state.py:L1675`), commented badge (`chat.py:L1372-L1386`), dead ternary `rx.cond(is_perm, "solid", "solid")` (`documents.py:L174`), and unused `_create_dialog`/`_widget_chip` (`widgets.py:L148-L237,L263-L300`).
  3. **Meta, App, CSS & Export Nits (`FE-N-CSS1`, `FE-N-CSS2`, `FE-N-META1`, `FE-N-APP1`, `FE-N-APP2`, `FE-N-EXP1`, `FE-N-EXP2`, `FE-N-WCS1`):** Replace hardcoded hexes (`custom.css:L286-L289`) with `--gray-12`/`--gray-11`; wrap shimmer `color: transparent` in `@supports (-webkit-background-clip: text)`; guard `sync_browser_meta` route check (`meta.py:L33-L55`); add `180x180` PNG `apple-touch-icon` and custom `404` page (`rag_studio.py`); hoist `list_item_style` out of loop (`export_utils.py:L307-L309`) and use pinned-IP `httpx` check (`export_utils.py:L122-L162`); remove redundant `word-wrap: break-word` (`widget.css:L287`).
  4. **Component & Page Micro-UX (`FE-N-ST3`, `FE-N-FC1`, `FE-N-LAY1`, `FE-N-UI1`, `FE-N-DD1`, `FE-N-LOG1`, `FE-N-SET1`):** Toast warning on invalid `?doc=` (`state.py:L4035`); render `field_label` as `rx.el.label` (`form_controls.py:L41`); remove invisible `resize: horizontal` grip (`layout.py:L864`); render static SVGs via `<img>`/`rx.el.svg` (`ui.py:L9`, `login.py:L65`); add `word_break="break-all"` & `min_width=["0", "140px"]` in `_meta_row` (`document_detail.py:L14`); capitalize `user_provider` (`settings.py:L48`).
  5. **Widget JS Hygiene (`FE-N-LDR1`, `FE-N-LDR2`, `FE-N-WJS1`, `FE-N-WJS2`, `FE-N-WJS3`):** Clear all timers & signal iframe before `destroyInstance` (`loader.js:L283`); avoid exposing `_mount` unnecessarily (`loader.js:L13`); fix `copyWithFeedback` `.catch()` to show failure state instead of "Copied" (`widget.js:L533`); track and clear `setTimeout` handles on close (`widget.js:L461,480,525,1336`); unify `lastFailedPrompt` retry button with `⋯` menu retry (`widget.js:L954,L1379`).
- **Post-Fix Effect:** Clean, dead-code-free frontend and widget codebase with accurate docs, accessible labels, and reliable micro-interactions.
- **Cross-Layer Dependencies:** None.
- **Verified References:**
  - https://reflex.dev/docs/library/forms/form/low/
  - https://developer.mozilla.org/en-US/docs/Web/API/Window/postMessage

*(Note: `FE-N-EXP1` and `FE-N-EXP2` are listed in Section 3 under `FE-17` and explicitly executed in `FE-17` alongside `FE-16` export hardening.)*

---

## 5. Verification & Rollout Checklist

Run the following verification checks in staging after implementing Phases 3–6 (all checks are read-only against the target repo):

1. **Reflex Compilation & Bundle Inspection:**
   ```powershell
   cd "d:\Learning sources\RAG System\frontend"
   .venv\Scripts\reflex compile --dry
   .venv\Scripts\reflex compile
   ```
   - Verify `.web/app_components/rag_studio/pages/widgets.jsx` no longer imports `dompurify`.
   - Verify `.web/utils/context.jsx` no longer contains `access_token`, `refresh_token`, `pending_code_verifier`, `login_password`, `signup_password`, or internal `_`-prefixed vars.
2. **Browser DevTools Security Verification (`FE-B1`..`FE-B5`, `FE-M-CB1`):**
   - Inspect `Application -> Local Storage` after login: **zero** auth tokens or PKCE verifiers present.
   - Inspect `Application -> Cookies`: `rag_session` (`HttpOnly`) and `rag_refresh` (`HttpOnly`, `Path=/v1/auth/refresh`) present; reload page and open second tab to confirm session persists cleanly via cookie bridge.
   - Inspect `Network -> WS /_event` frames while typing in `/login` and `/signup`: **zero** password keystrokes transmitted.
   - Upload a PDF in `/documents/upload`, open DevTools Network: confirm preview loads from `blob:` or `:8001/_internal/staged-preview/...` (never `/_upload/staged/...`), returns `403` if tampered/expired, and deletes on logout or oversize dialog Escape.
3. **Widget E2E & Cross-Origin Verification (`FE-B6`, `FE-M-LDR*`, `FE-M-WJS*`, `FE-M-WCS*`):**
   - Host test page on distinct origin (`http://localhost:4173`) embedding `loader.js` with `integrity="sha384-..." crossorigin="anonymous"`.
   - Verify `widget_public.py` loads **only 1** Google Font matching `font_family` (and 0 for `system`).
   - Send prompt -> click `⋯` -> `Retry`, and `Edit & re-run`: verify `POST /v1/widget/sessions/current/rewind` fires once, no duplicate user bubbles appear, and page reload reflects rewound Postgres history.
   - Test on iOS Safari (`320–390px`) / Chrome DevTools Mobile: `100dvh` keeps composer visible with keyboard open, `16px` textarea prevents zoom, and touch targets meet `44×44px` on coarse pointers.
4. **Export Verification (`FE-M-EXP1`..`FE-M-EXP6`):**
   - Export a thread containing English prose, Unicode/emoji (`€`, `→`, `✓`, CJK), 6-column Markdown tables, unclosed code fences, and remote image syntax (`ALLOW_EXPORT_REMOTE_IMAGES=false`) to PDF, DOCX, and MD; verify clean word wrapping, glyphs, proportional columns, and `[Image omitted: ...]` placeholders.
