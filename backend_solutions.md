# Backend, AI Pipeline & Infrastructure Remediation Solutions

**Target Scope:** `backend/` (63 audited files across `api/`, `core/`, `services/`, `rag_pipeline/`, `workers/`, `Dockerfile`, `compose.yaml`, `.env.example`, `.dockerignore`, `requirements*.txt`, `scripts/prewarm_models.py`) + `.github/workflows/ci.yml`  
**Findings Covered:** **10 Blockers** (`BE-B-01`–`BE-B-10`), **29 Majors** (`BE-M-01`–`BE-M-29`), **12 Nits** (`BE-N-01`–`BE-N-12`), plus all **4 unnumbered table/section notes** (`query.py`, `celery_app.py`, `pdf_split.py`, `prewarm_models.py`) = **100% coverage**  
**Aligned Specification:** `SPEC.md` (Global Phases 1–6 & Cross-Layer Contracts 1–6)

---

## 1. Executive Summary

This plan sequences all 51 Backend findings and 4 unnumbered review notes across **20 ordered implementation steps** aligned to the **6 Global Execution Phases** shared with `database_solutions.md` (`DB-*`) and `Frontend_solutions.md` (`FE-*`).

### Core Architectural Invariants Enforced
1. **Least-Privilege Infrastructure & Parser Isolation (`BE-B-01`, `BE-B-03`, `BE-B-07`):** Untrusted document parsing (`pypdf`, `Pillow`, `docling`, `unstructured`, streaming `zipfile.ZipFile.open()`) executes exclusively in unprivileged `worker` with zero LLM keys, zero JWT/HMAC secrets, a scoped Postgres role (`rag_worker`), and a queue-restricted `redis-broker` ACL.
2. **Coherent Cookie + CSRF + Pure ASGI Edge (`BE-B-04`, `BE-M-01`–`BE-M-08`):** `auth.py` issues `HttpOnly` `rag_session` and `Path=/v1/auth/refresh`-scoped `rag_refresh` cookies alongside HMAC-bound `rag_csrf` double-submit tokens on `/login`, `/signup`, `/refresh`, and `/oauth/{provider}/exchange`. `BaseHTTPMiddleware` is replaced by Pure ASGI middleware to prevent SSE buffering and `contextvars` loss.
3. **Scoped Crypto Tokens & Zero-Leak Widget Runtime (`BE-B-02`, `BE-B-05`, `BE-M-09`–`BE-M-13`):** Studio URLs use v2 resource-bound HMACs (`kind`, `document_id`, `asset_id`, `owner_id`, `exp`), `private_download_url`, and `CSP: sandbox`. Public widgets proxy images through CSPRNG `wta_*` opaque tokens on `PUBLIC_API_BASE_URL`, verify HTTP `Origin == body.parent_origin`, stream progressive SSE via a 160-char sliding-window DLP holdback buffer, and support `POST /v1/widget/sessions/current/rewind` for `Retry`/`Edit`.
4. **Server-Authoritative Provenance & Unified LLM Controls (`BE-B-06`, `BE-B-09`, `BE-M-19`–`BE-M-22`):** Both `/v1/answers` and `/v1/retrieve` emit server-computed `source_provenance` + HMAC `provenance_token` while stripping raw internal chunk `metadata`. All Gemini text and Vision calls flow through `services.models.llm_by_name()` under `GENERATION_KILL_SWITCH` and `ALLOWED_LLM_MODELS`.
5. **Cross-Process Cache & Worker Liveness (`BE-B-08`, `BE-B-10`, `BE-M-24`, `BE-M-25`):** `fetch_cache` and `widget_cache` connect to `redis-cache` across `api`, `dispatcher`, `worker`, and `enricher` with Pub/Sub invalidation; `dispatcher.py` commits DB claims before `celery_app.send_task()`, isolates external storage cleanup, and `backend/tests/` + Redis CI are restored.

---

## 2. Cross-Layer Dependency Map

| Global Phase | Backend Step(s) | Database Dependencies (`database_solutions.md`) | Frontend Dependencies (`Frontend_solutions.md`) |
|---|---|---|---|
| **Phase 1** (Infra, Redis Split, Roles, CI) | `BE-01`, `BE-02`, `BE-03` | `DB-B-01` (Redis split/ACLs), `DB-B-03` (5 Postgres roles + `016`), `DB-B-09` (`migrate.py`), `DB-M-01` (`pool.py`), `DB-M-18` (audit scripts) | `REFLEX_REDIS_URL` separated onto `redis-cache` if multi-worker Reflex is enabled (`FE-B1`). |
| **Phase 2** (ACID, Workers, Cache Coherence) | `BE-04`, `BE-05`, `BE-06`, `BE-07` | `DB-B-04` (lock order + claim-before-enqueue), `DB-B-05` (`statement_timeout` + 500-row batch `INSERT` under RLS), `DB-B-06` (`deletion_jobs` outbox + `ON DELETE RESTRICT`), `DB-B-07` (single-writer enrichment), `DB-B-08` (cleanup liveness), `DB-B-10` (cache coherence), `DB-M-13`, `DB-M-14` | Live widget revoke/disable and asset enrichment state changes propagate across API replicas immediately. |
| **Phase 3** (Edge Security, Auth/Cookies, Parsers) | `BE-08`, `BE-09`, `BE-10`, `BE-11`, `BE-12` | `DB-B-02` (`revoked_sessions` table fallback), `DB-M-15` (rate-limit pools), `DB-M-16` (`audit_logger`) | `FE-B1` (`AuthState` `_vars` / cookie bridge, no `localStorage`), `FE-B2` (private upload staging), `FE-B3` (`rx.form` submit), `FE-B8` (chunked `httpx` upload stream), `FE-M-API1`..`FE-M-API4` (503 handling). |
| **Phase 4** (Tokens, Widget Proxy, Rewind, SSE) | `BE-13`, `BE-14`, `BE-15`, `BE-16` | `DB-M-04` (`document_assets` RLS/CHECK), `DB-M-05` (immutable `widget_releases` rollback), `DB-N-13` (1-query reauth) | `FE-B6` (`widget.js` `Retry`/`Edit` calling `POST /v1/widget/sessions/current/rewind`), `FE-M-WJS1`/`WJS2` (multi-line SSE `data:`, throttled Markdown), `FE-M-LDR1`/`LDR6` (dedicated origin, SRI versioned URL), `FE-M-WGT*` (font/CSP preview alignment). |
| **Phase 5** (Provenance, Cost/DLP, Batch APIs) | `BE-17`, `BE-18`, `BE-19` | `DB-M-06` (retrieval query plan), `DB-M-09` (paginated queries), `DB-M-10` (authoritative provenance) | `FE-M-ST5` (`POST /v1/chats/cleanup-empty`), `FE-M-WS3` (`PATCH /v1/documents/bulk-classification`), `state.py` reading `provenance_token` from `/v1/answers` & `/v1/retrieve`. |
| **Phase 6** (Probes, Retention, Nits) | `BE-20` | `DB-M-11` (TTL sweepers), `DB-M-12` (GDPR deletion), `DB-M-17` (`/health/ready` probe) | `FE-B7` (`100dvh`), accessibility, and export hardening. |

---

## 3. 100% Finding-to-Solution Coverage Matrix

| Canonical ID | Step | Global Phase | Affected File(s) & Line(s) | Grouping / Mapping Rationale |
|---|---|---|---|---|
| `BE-B-01` | `BE-01` | Phase 1 | `backend/compose.yaml:1-17,63-163` | Grouped with `BE-M-26` (container/volume/secret/Redis topology). |
| `BE-B-02` | `BE-13` | Phase 4 | `backend/core/security.py:37-54`; `backend/services/storage.py:164-184,215-220`; `backend/api/routes/documents.py:548-639`; `backend/db/repository.py:1299-1311`; `backend/api/routes/widget_public.py:552-783` | Grouped with `BE-M-09`, `BE-M-29` (asset URL signing, proxy, CSP sandbox, MIME allowlist). |
| `BE-B-03` | `BE-12` | Phase 3 | `backend/api/routes/documents.py:113`; `backend/core/ingestion_guard.py:156-304` | Grouped with `BE-B-07`, `BE-M-18`, `BE-N-06` (upload boundary & pre-parse guard). |
| `BE-B-04` | `BE-11` | Phase 3 | `backend/api/app.py:76-83`; `backend/api/routes/auth.py:48-73,145-233,305-322`; `backend/api/dependencies.py:52-68` | Grouped with `BE-M-08`, `BE-N-02`, `BE-N-03` (coherent cookie/CORS/auth flow). |
| `BE-B-05` | `BE-14` | Phase 4 | `backend/api/routes/widget_public.py:454-478`; `backend/core/widget_security.py:153-160,191-225,228-269` | Grouped with `BE-M-10`, `BE-M-28`, `BE-N-04`, `BE-N-11` (widget origin/CSP/static/authz). |
| `BE-B-06` | `BE-17` | Phase 5 | `backend/api/schemas.py:130-174`; `backend/api/routes/chats.py:42-81,113-150`; `backend/api/routes/query.py:13-48`; `backend/core/policy.py:276-351`; `backend/db/repository.py:981-1075`; `backend/services/rag_service.py:1073-1081` | Grouped with `BE-M-21` (all provenance integrity & error-turn retention). |
| `BE-B-07` | `BE-12` | Phase 3 | `backend/core/ingestion_guard.py:196-205`; `backend/services/asset_extractor.py:512` | Grouped with `BE-B-03`, `BE-M-18` (worker-side streaming ZIP bomb guard). |
| `BE-B-08` | `BE-03` | Phase 1 | `.github/workflows/ci.yml:69,125`; `backend/tests/` `(Proposed New)` | Grouped with `BE-M-27` (CI test restoration, Redis service, supply-chain pins). |
| `BE-B-09` | `BE-18` | Phase 5 | `backend/services/asset_describer.py:203-221`; `backend/services/asset_enrichment.py:147`; `backend/api/routes/query.py:13-30` | Grouped with `BE-M-19`, `BE-M-20`, `BE-M-22`, `BE-N-05` (LLM factory, kill-switch, DLP, prompt guards). |
| `BE-B-10` | `BE-04` | Phase 2 | `backend/api/app.py:24-27`; `backend/workers/dispatcher.py:100-135`; `backend/workers/bulk_deletion_worker.py:485,526`; `backend/services/asset_enrichment.py:290`; `backend/services/widget_cache.py:18-76`; `backend/services/fetch_cache.py:155-204` | Dedicated cross-process Redis cache coherence step. |
| `BE-M-01` | `BE-08` | Phase 3 | `backend/api/app.py:69-96` | Grouped with `BE-M-02` (Pure ASGI gateway middleware stack & exception handlers). |
| `BE-M-02` | `BE-08` | Phase 3 | `backend/core/rate_limiter.py:353-406`; `backend/api/app.py:82` | Grouped with `BE-M-01` (Pure ASGI rewrite + `X-RateLimit-Policy` exposure). |
| `BE-M-03` | `BE-09` | Phase 3 | `backend/core/rate_limiter.py:79-88,221,234-246,302,375`; `backend/api/routes/widget_public.py:111-169,454-518`; `backend/core/security.py:12-34` | Grouped with `BE-M-04`, `BE-M-05` (auth/revocation/JWT/rate-limit hardening). |
| `BE-M-04` | `BE-09` | Phase 3 | `backend/core/session_store.py:45,80,98-135` | Grouped with `BE-M-03`, `BE-M-05` (fail-closed revocation & DB fallback). |
| `BE-M-05` | `BE-09` | Phase 3 | `backend/core/auth.py:28-29,46-70` | Grouped with `BE-M-03`, `BE-M-04` (JWKS timeout, alg pinning, `aud`/`iss`/`iat`). |
| `BE-M-06` | `BE-10` | Phase 3 | `backend/api/app.py:60-68`; `backend/core/audit.py:19-45,114-118`; `backend/core/output_guard.py:152-160` | Dedicated structured security audit logging step. |
| `BE-M-07` | `BE-02` | Phase 1 | `backend/core/config.py:15,21-43,57-68,167-172,209` | Grouped with `BE-N-10` (prod startup validation & env templates). |
| `BE-M-08` | `BE-11` | Phase 3 | `backend/api/routes/auth.py:75-106,145-172,208-233,250-322` | Grouped with `BE-B-04` (OAuth `state`, redirect validation, pooled `httpx`, anti-enumeration). |
| `BE-M-09` | `BE-13` | Phase 4 | `backend/services/asset_service.py:138-152`; `backend/api/routes/widget_public.py:392-397,622-629,710-721` | Grouped with `BE-B-02`, `BE-M-29` (public widget privacy & opaque proxy). |
| `BE-M-10` | `BE-14` | Phase 4 | `backend/api/routes/widget_public.py:214-244,324-355`; `backend/core/widget_security.py:282-298` | Grouped with `BE-B-05` (preview check, single-font diet, dynamic `img-src` CSP). |
| `BE-M-11` | `BE-15` | Phase 4 | `backend/api/routes/widget_public.py:599-650`; `backend/services/rag_service.py:1100-1268` | Grouped with `BE-M-12`, `BE-M-13` (widget session runtime: rewind, SSE, idempotency, reauth). |
| `BE-M-12` | `BE-15` | Phase 4 | `backend/api/routes/widget_public.py:579,681-705`; `backend/api/routes/documents.py:233-244` | Grouped with `BE-M-11`, `BE-M-13` (strict `Idempotency-Key` validation & replay claims). |
| `BE-M-13` | `BE-15` | Phase 4 | `backend/api/routes/widget_public.py:488-493,588-600` | Grouped with `BE-M-11`, `BE-M-12` (1-query `_reauthorize_live` & `client_identifier`). |
| `BE-M-14` | `BE-16` | Phase 4 | `backend/api/routes/documents.py:40-52`; `backend/services/storage.py:97-110`; `backend/services/asset_enrichment.py:76-78` | Dedicated outbound HTTP SSRF & response-size cap step. |
| `BE-M-15` | `BE-06` | Phase 2 | `backend/api/routes/documents.py:490-544`; `backend/services/asset_enrichment.py:296-318` | Grouped with `BE-M-24` (`GET /assets` thread removal + `GET /transcript` pagination). |
| `BE-M-16` | `BE-07` | Phase 2 | `backend/api/routes/documents.py:466`; `backend/services/storage.py:324-334`; `backend/workers/deletion_worker.py:70` | Grouped with `BE-M-23`, `BE-N-09` (strict `is_relative_to(storage_dir)` containment). |
| `BE-M-17` | `BE-19` | Phase 5 | `backend/api/routes/documents.py:378-390,441-481,795-802`; `backend/api/routes/jobs.py:16-34`; `backend/api/routes/query.py:13-30`; `backend/db/repository.py:260-278` | Dedicated DTO response scrubbing + Frontend batch endpoints (`Contract 6`). |
| `BE-M-18` | `BE-12` | Phase 3 | `backend/core/ingestion_guard.py:156-380`; `backend/workers/ingestion.py:356-475,524-546` | Grouped with `BE-B-03`, `BE-B-07` (fail-closed parser libs, NUL/PDF/OOXML/EPUB checks, quarantine cleanup). |
| `BE-M-19` | `BE-18` | Phase 5 | `backend/core/output_guard.py:25-46,152-182` | Grouped with `BE-B-09`, `BE-M-20`, `BE-M-22` (expanded DLP detectors + audit context). |
| `BE-M-20` | `BE-18` | Phase 5 | `backend/services/glossary_extractor.py:251,328-334`; `backend/rag_pipeline/Augmentation.py:11-25` | Grouped with `BE-B-09`, `BE-M-19`, `BE-M-22` (`<document_text>` escaping + prompt hardening). |
| `BE-M-21` | `BE-17` | Phase 5 | `backend/services/rag_service.py:993,1005,1190,1199` | Grouped with `BE-B-06` (real provenance on visual asset fallbacks). |
| `BE-M-22` | `BE-18` | Phase 5 | `backend/services/rag_service.py:576-655,860-905`; `backend/services/models.py:42-48`; `backend/rag_pipeline/Augmentation.py:28-33` | Grouped with `BE-B-09`, `BE-M-19`, `BE-M-20` (single retry owner + token/query caps). |
| `BE-M-23` | `BE-07` | Phase 2 | `backend/rag_pipeline/DataLoading.py:83,279,510`; `backend/rag_pipeline/Indexing.py:38,88,101`; `backend/services/asset_extractor.py:535,575`; `backend/services/pdf_split.py:1-151`; `backend/scripts/prewarm_models.py:1-80`; `backend/workers/ingestion.py:84,280,638-648,750-756` | Grouped with `BE-M-16`, `BE-N-09` (worker I/O caps, lock/outbox safety, pinned HF SHAs, PDF split memory). |
| `BE-M-24` | `BE-06` | Phase 2 | `backend/services/asset_enrichment.py:155-260`; `backend/workers/enrichment.py:29,61-89`; `backend/workers/celery_app.py:16-28` | Grouped with `BE-M-15` (enrichment single-writer lock, heartbeat, jitter backoff, per-queue timeouts). |
| `BE-M-25` | `BE-05` | Phase 2 | `backend/workers/dispatcher.py:12-135`; `backend/workers/bulk_deletion_worker.py:64-97,618` | Dedicated dispatcher/bulk-deletion decoupling & `attempts`/`57014` step. |
| `BE-M-26` | `BE-01` | Phase 1 | `backend/Dockerfile:1,15,19`; `backend/compose.yaml:19-34,65-70,88,128`; `backend/workers/celery_app.py:1-28`; `backend/scripts/prewarm_models.py:1-80` | Grouped with `BE-B-01` (container hardening, Redis auth/TLS, uvicorn flags, dispatcher healthcheck). |
| `BE-M-27` | `BE-03` | Phase 1 | `backend/requirements.txt:1-29`; `.github/workflows/ci.yml:22-35,52,79-81,146,169-171` | Grouped with `BE-B-08` (hashed dependencies, SHA-pinned actions, `ruff S`, `pip-audit`, `trivy`/`gitleaks`). |
| `BE-M-28` | `BE-14` | Phase 4 | `backend/api/routes/widgets.py:210-217,228-300,452-478,491-636`; `backend/api/routes/documents.py:657-726`; `backend/core/policy.py:109-120` | Grouped with `BE-B-05`, `BE-M-10` (widget authz, audit events, `draft_config` guard, `Literal` classification). |
| `BE-M-29` | `BE-13` | Phase 4 | `backend/services/storage.py:200-210`; `backend/api/routes/documents.py:593,632-639` | Grouped with `BE-B-02`, `BE-M-09` (`private_download_url` TTL, `mime_type` allowlist, `CSP: sandbox`). |
| `BE-N-01` | `BE-20` | Phase 6 | `backend/api/dependencies.py:28-44` | Grouped with `BE-N-07`, `BE-N-08`, `BE-N-12` (API & pipeline hygiene). |
| `BE-N-02` | `BE-11` | Phase 3 | `backend/api/app.py:46-52,80` | Grouped with `BE-B-04` (CORS `PUT` method + dynamic dev port). |
| `BE-N-03` | `BE-11` | Phase 3 | `backend/api/routes/widgets.py:131-169`; `backend/api/routes/auth.py:132-141` | Grouped with `BE-B-04`, `BE-M-08` (slim widget mutation payload, omit `session_id` on `/me`). |
| `BE-N-04` | `BE-14` | Phase 4 | `backend/api/routes/widget_public.py:77-84,222-223` | Grouped with `BE-B-05`, `BE-M-10` (cached immutable widget static bytes & ETag + SRI). |
| `BE-N-05` | `BE-18` | Phase 5 | `backend/api/routes/widget_public.py:727`; `backend/services/rag_service.py:1036,1235` | Grouped with `BE-B-09`, `BE-M-19`, `BE-M-22` (dedupe DLP check & gate `sanitize_public_sources`). |
| `BE-N-06` | `BE-12` | Phase 3 | `backend/api/schemas.py:21-23`; `backend/api/routes/documents.py:61,179-180` | Grouped with `BE-B-03` (mutually exclusive delete filters, `Literal` `oversize_mode`, drop unused fields, `extra="forbid"`). |
| `BE-N-07` | `BE-20` | Phase 6 | `backend/services/asset_extractor.py:335`; `backend/rag_pipeline/Augmentation.py:10`; `backend/rag_pipeline/DataLoading.py:460` | Grouped with `BE-N-01`, `BE-N-08`, `BE-N-12` (dead vars + structured logger). |
| `BE-N-08` | `BE-20` | Phase 6 | `backend/services/reranker.py:14-47,83`; `backend/services/models.py:7` | Grouped with `BE-N-01`, `BE-N-07`, `BE-N-12` (reranker cooldown + lock hygiene). |
| `BE-N-09` | `BE-07` | Phase 2 | `backend/workers/ingestion.py:153,186,474,700,782,796` | Grouped with `BE-M-16`, `BE-M-23` (named asset row structures + `_safe_unlink`). |
| `BE-N-10` | `BE-02` | Phase 1 | `backend/.env.example:1-131`; `backend/.dockerignore:1-13` | Grouped with `BE-M-07` (env & dockerignore completeness). |
| `BE-N-11` | `BE-14` (`+BE-07`) | Phase 4 (`+Phase 2`) | `backend/api/routes/widget_public.py:379`; `backend/workers/deletion_worker.py:113-137` | Iframe HTTP 404/403 status in `BE-14`; `replay_tombstones_after_restore` cache/storage cleanup in `BE-07`. |
| `BE-N-12` | `BE-20` | Phase 6 | `backend/services/bm25_search.py:18`; `backend/rag_pipeline/Indexing.py:38,147`; `backend/core/widget_config.py:165` | Grouped with `BE-N-01`, `BE-N-07`, `BE-N-08` (Unicode BM25, markdown detection, YouTube cap, `extra="forbid"`). |
| *Note: `query.py`* | `BE-17`, `BE-18`, `BE-19` | Phase 5 | `backend/api/routes/query.py:13-30` | Kill-switch (`BE-18`), provenance token (`BE-17`), metadata stripping (`BE-19`). |
| *Note: `celery_app.py`* | `BE-01`, `BE-06` | Phases 1–2 | `backend/workers/celery_app.py:1-28` | Broker auth/TLS/timeouts (`BE-01`) + per-queue task time limits (`BE-06`). |
| *Note: `pdf_split.py`* | `BE-07` | Phase 2 | `backend/services/pdf_split.py:1-151` | Bound `PdfWriter` memory spikes inside 4g `worker`. |
| *Note: `prewarm_models.py`* | `BE-01`, `BE-07` | Phases 1–2 | `backend/scripts/prewarm_models.py:1-80` | Prewarm/mount `:ro` in `Dockerfile`/`compose.yaml` (`BE-01`) + share pinned HF SHAs at runtime (`BE-07`). |

---

## 4. Ordered Remediation Steps (Phase 1 -> Phase 6)

### Phase 1: Infrastructure, Redis Split, Secrets, Config & CI Baseline

---

### Step BE-01: [BE-B-01, BE-M-26] Isolate Container Secrets, Split Redis Broker & Cache, Harden `Dockerfile`, `compose.yaml` & `celery_app.py`
- **Severity:** Blocker
- **Global Phase:** Phase 1
- **Original Review Reference(s):** `BE-B-01`, `BE-M-26`; unnumbered notes on `backend/workers/celery_app.py` and `backend/scripts/prewarm_models.py` (`backend_code_review.md` Sections 1, 5.3, 6)
- **Affected File(s) & Line(s):**
  - `backend/compose.yaml:1-163`
  - `backend/Dockerfile:1-19`
  - `backend/workers/celery_app.py:1-28`
  - `backend/scripts/prewarm_models.py:1-80`
- **What Needs to Be Fixed:**
  1. `compose.yaml` uses shared `env_file: .env`, exposing `DATABASE_URL` (superuser), `CLOUDINARY_URL`, `WIDGET_HMAC_SECRET`, `REDIS_URL`, `SUPABASE_ANON_KEY`, and `HF_TOKEN` to untrusted `worker` and `dispatcher`; `/storage` and `/models` are RW across all containers.
  2. One unauthenticated, plaintext `redis:7-alpine` DB `/0` (`512mb`, `noeviction`) shares Celery queues with caches and rate limits, letting compromised `worker` enqueue `rag.enrich_assets` onto `enrich`.
  3. Base images lack `@sha256:` digests; `Dockerfile:15` runs `chown -R rag:rag /app` (allowing code overwrite); `CMD` omits `--limit-concurrency`, `--timeout-keep-alive`, `--limit-max-requests`, `--proxy-headers`; `dispatcher` healthcheck `os.kill(1, 0)` misses deadlocks; workers omit `--max-tasks-per-child`, `read_only: true`, `tmpfs`, and `logging`.
  4. `celery_app.py` applies a 4h global `visibility_timeout=15000` / `task_time_limit=14400` to lightweight `enricher` tasks and omits broker TLS/socket timeouts.
- **How to Fix It (Production-Ready Implementation):**
  1. **Harden `backend/Dockerfile`** (digest-pin base image, read-only `/app`, prewarmed `/models` optional build arg, bounded `uvicorn` flags):
     ```dockerfile
     FROM python:3.12-slim@sha256:<VERIFIED_DEBIAN_SLIM_DIGEST>
     WORKDIR /app
     ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HF_HOME=/models UNSTRUCTURED_DISABLE_NOTICE=1
     RUN apt-get update && apt-get install -y --no-install-recommends \
         libglib2.0-0 libgomp1 libmagic1 poppler-utils tesseract-ocr libgl1 \
         && rm -rf /var/lib/apt/lists/*
     COPY requirements.lock /app/requirements.lock
     RUN pip install --no-cache-dir --require-hashes -r requirements.lock
     RUN python -c "import spacy.cli; spacy.cli.download('en_core_web_sm')"
     COPY . /app
     ENV PYTHONPATH=/app
     RUN useradd --uid 10001 --create-home rag \
         && mkdir -p /storage /models /run/secrets \
         && chown -R root:rag /app && chmod -R u=rX,g=rX,o= /app \
         && chown -R rag:rag /storage /models
     USER rag
     HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
       CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=3)" || exit 1
     CMD ["uvicorn", "api.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--limit-concurrency", "128", "--timeout-keep-alive", "15", "--limit-max-requests", "5000", "--proxy-headers", "--timeout-graceful-shutdown", "30"]
     ```
  2. **Split Redis & Secrets in `backend/compose.yaml` (`Contract 4`)**:
     - Define **`redis-broker`** (`noeviction`, `--appendonly yes`, `--aclfile /etc/redis/users.acl`) on internal `broker-net`, and **`redis-cache`** (`allkeys-lru`, `--save ""` / `--appendonly no`) on internal `cache-net`.
     - Redis ACL file (`backend/redis/users.acl` *(Proposed New)*) restricts `worker_ingest` to default Celery keys only (`~celery* ~_kombu.binding.celery* -@admin -@dangerous ~enrich*` denied), `enricher` to `enrich`, and `api`/`dispatcher` to scoped prefixes.
     - Replace shared `env_file: .env` with Docker Compose `secrets:` mounted at `/run/secrets/<name>` (`uid: "10001"`, `mode: "0400"`) so `worker` receives ONLY `db_url_worker`, `redis_broker_url_worker`, and `cloudinary_upload_url` (or upload-only preset), never `GOOGLE_API_KEY`, `SUPABASE_JWT_SECRET`, `SUPABASE_ANON_KEY`, `WIDGET_HMAC_SECRET`, `HF_TOKEN`, or `redis-cache` credentials.
     - Mount `models:/models:ro` on `api`, `worker`, `enricher`, `dispatcher` (populated by a one-shot `prewarm` init service running `python scripts/prewarm_models.py`).
     - Isolate staging directories (`uploads_staging:/storage/staging` vs `uploads_assets:/storage/assets`) or pass short-lived single-object URLs.
     - Add `read_only: true`, `tmpfs: [/tmp:rw,noexec,nosuid,size=512m]`, `logging` (`json-file`, `max-size: "20m"`, `max-file: "5"`), and `--max-tasks-per-child=25` on `worker`/`enricher`.
     - Replace `dispatcher` healthcheck with a heartbeat file check written at the end of every loop iteration (`Path("/tmp/dispatcher.heartbeat").touch()` -> verify age `< 30s`).
  3. **Harden `backend/workers/celery_app.py`**:
     ```python
     broker_url = get_settings().redis_url
     broker_opts: dict = {"visibility_timeout": 1800, "socket_timeout": 5.0, "socket_connect_timeout": 2.0}
     celery_app.conf.update(
         task_serializer="json",
         accept_content=["json"],
         task_ignore_result=True,
         task_acks_late=True,
         task_reject_on_worker_lost=True,
         worker_prefetch_multiplier=1,
         worker_max_tasks_per_child=25,
         broker_connection_retry_on_startup=True,
         broker_transport_options=broker_opts,
         broker_use_ssl={"ssl_cert_reqs": "required"} if broker_url.startswith("rediss://") else None,
         task_routes={
             "rag.enrich_assets": {"queue": "enrich"},
             "rag.cleanup_deletion": {"queue": "cleanup"},  # (Proposed New)
         },
     )
     ```
     Apply per-task limits (`@celery_app.task(name="rag.ingest", soft_time_limit=14000, time_limit=14400)` vs `@celery_app.task(name="rag.enrich_assets", soft_time_limit=600, time_limit=660)`).
- **Post-Fix Effect:** Compromising `worker` cannot read `GOOGLE_API_KEY`, `WIDGET_HMAC_SECRET`, `SUPABASE_*`, `HF_TOKEN`, other tenants' Postgres rows, or `enrich` tasks; `/app` and `/models` are immutable at runtime; Redis cache churn cannot starve Celery broker delivery.
- **Cross-Layer Dependencies:** `DB-B-01`, `DB-B-03`, `DB-M-01`, `DB-M-12`.
- **Verified References:**
  - https://docs.docker.com/reference/compose-file/secrets/
  - https://redis.io/docs/latest/operate/oss_and_stack/management/security/acl/
  - https://docs.celeryq.dev/en/stable/userguide/configuration.html#worker-max-tasks-per-child
  - https://www.uvicorn.org/settings/

---

### Step BE-02: [BE-M-07, BE-N-10] Fail-Fast Production Config Validation, Docker Secrets Loader & Env Hygiene
- **Severity:** Major
- **Global Phase:** Phase 1
- **Original Review Reference(s):** `BE-M-07`, `BE-N-10` (`backend_code_review.md` Sections 1, 4, 6)
- **Affected File(s) & Line(s):**
  - `backend/core/config.py:15,21-68,167-248` (`_load_env_file`, `_resolve_widget_hmac_secret`, `Settings`)
  - `backend/.env.example:1-131`
  - `backend/.dockerignore:1-13`
- **What Needs to Be Fixed:**
  1. `config.py` silently generates an ephemeral `_EPHEMERAL_WIDGET_HMAC_SECRET` when `WIDGET_HMAC_SECRET` is unset, breaking preview/selection HMACs and IP hashes across restarts/replicas.
  2. `rate_limit_backend` defaults to `"memory"`; `allowed_llm_models` defaults to `()` (allowing any model); `storage_backend` is not `.strip().lower()`-normalized; `_load_env_file` lacks inline `#` comment stripping and quote-escape handling; zero startup validation enforces `ENVIRONMENT=production` invariants (`https://`, `rediss://`, `sslmode=verify-full`, secret entropy >= 32 bytes).
  3. `.env.example` omits `REDIS_URL` (and new split `REDIS_CACHE_URL`, `ENVIRONMENT`, `ALLOWED_HOSTS`, `TRUSTED_PROXY_HOPS`); `.dockerignore` omits `*.log`, `*.md`, `.vscode/`, `.idea/`.
- **How to Fix It (Production-Ready Implementation):**
  1. **Secret-file helper & strict `.env` parsing in `backend/core/config.py`**:
     - Add `_read_env_or_secret(env_name: str, default: str = "") -> str` checking `<ENV_NAME>_FILE` or `/run/secrets/<env_name_lower>` before `os.getenv(...)` (for Docker Compose `secrets:` from `BE-01`).
     - Replace naive `_load_env_file` quote stripping with safe inline comment handling (only strip `# ...` outside quotes) and multiline-safe parsing.
     - Normalize `storage_backend=os.getenv("STORAGE_BACKEND", "cloudinary").strip().lower()`.
     - Add `environment: str`, `redis_cache_url: str`, `allowed_hosts: tuple[str, ...]`, `trusted_proxy_hops: int` (`ge=1`), `supabase_jwt_allowed_algs: tuple[str, ...]`.
     - Add `validate_production_config(settings: Settings)` called at API/worker startup (`app.py` lifespan + worker entrypoints):
       - When `settings.environment == "production"`:
         - Raise `RuntimeError` if `len(os.getenv("WIDGET_HMAC_SECRET", "").strip()) < 32` (never allow ephemeral secret in prod).
         - Raise `RuntimeError` if `not settings.allowed_llm_models` or `settings.rate_limit_backend != "redis"`.
         - Raise `RuntimeError` if `supabase_url` / `frontend_base_url` / `public_api_base_url` / `public_widget_base_url` do not start with `https://`, if `redis_url` / `redis_cache_url` do not start with `rediss://`, or if `database_url` lacks `sslmode=verify-full` (or `sslmode=require` minimum when CA pinned).
  2. **Update `backend/.env.example` and `backend/.dockerignore`**:
     - Add `ENVIRONMENT=development`, `REDIS_URL=redis://localhost:6379/0`, `REDIS_CACHE_URL=redis://localhost:6379/1`, `ALLOWED_HOSTS=localhost,127.0.0.1`, `TRUSTED_PROXY_HOPS=1`, `SUPABASE_JWT_ALLOWED_ALGS=ES256,RS256` to `.env.example`, and set `AUTO_GLOSSARY_USE_LLM=false` default for keyless `worker` deployments.
     - Add `*.log`, `*.md`, `.vscode/`, `.idea/` to `.dockerignore`.
- **Post-Fix Effect:** Misconfigured production containers fail fast at boot before serving traffic or generating inconsistent HMAC tokens; local dev remains ergonomic under `ENVIRONMENT=development`.
- **Cross-Layer Dependencies:** `DB-M-01`, `DB-M-17`, `BE-01`.
- **Verified References:**
  - https://docs.docker.com/reference/compose-file/secrets/
  - https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html

---

### Step BE-03: [BE-B-08, BE-M-27] Restore `backend/tests/`, Add Live Redis CI Service & Enforce Hashed Supply-Chain Controls
- **Severity:** Blocker
- **Global Phase:** Phase 1
- **Original Review Reference(s):** `BE-B-08`, `BE-M-27` (`backend_code_review.md` Sections 1, 6)
- **Affected File(s) & Line(s):**
  - `.github/workflows/ci.yml:1-172`
  - `backend/requirements.txt:1-29` -> `backend/requirements.lock` *(Proposed New)*
  - `backend/requirements-dev.txt:1-3`
  - `backend/tests/` *(Proposed New)*: restore all 12 CI test suites (`test_backend.py`, `test_data_loading.py`, `test_widgets.py`, `test_security_fixes.py`, `test_pdf_split.py`, `test_p0_security.py`, `test_p1_security.py`, `test_p2_reliability.py`, `test_worker_recovery.py`, `test_ingestion_progress.py`, `test_general_retrieval.py`, `test_backend_integration.py`)
- **What Needs to Be Fixed:**
  1. `backend/tests/` does not exist in the repository checkout while `ci.yml:69,125` runs pytest against 12 files.
  2. `ci.yml` lacks a Redis service container and forces `RATE_LIMIT_BACKEND: memory`, leaving `RedisTokenBucket` Lua, `SessionRevocationStore`, `FetchCache`, `WidgetConfigCache`, and Celery routing untested.
  3. `requirements.txt` uses unpinned `>=` ranges and broad `unstructured[all-docs]`; `pip-audit` has `continue-on-error: true`; GitHub Actions are tag-pinned (`@v4`/`@v5`); `ruff` checks only `E9,F63,F7,F82`; no `hadolint`, `trivy`, or secret-history scan runs.
- **How to Fix It (Production-Ready Implementation):**
  1. **Restore & expand `backend/tests/`** *(Proposed New)* covering:
     - Every security invariant (`B-01`..`B-10`, `M-01`..`M-29`), including v2 HMAC cross-resource rejection (`asset` vs `/file`), streaming ZIP bomb spoofed `ZipInfo.file_size`, HTTP `Origin != body.parent_origin` rejection, `allow_localhost_dev` explicit-rule restriction, `ProvenanceToken` tampering, Vision `GENERATION_KILL_SWITCH`, and Redis Lua/revocation/cache invalidation integration tests.
  2. **Harden `.github/workflows/ci.yml`**:
     - Pin every action (`actions/checkout`, `actions/setup-python`, `actions/setup-node`) to its full 40-char commit SHA with version comment (`# v4.x.x`).
     - Add a digest-pinned `redis` service container (`redis:7-alpine@sha256:...` with `--requirepass ci_redis_pass` and `--health-cmd "redis-cli -a ci_redis_pass ping"`) to both `backend` and `db-integration` jobs, setting `RATE_LIMIT_BACKEND: redis`, `REDIS_URL: redis://:ci_redis_pass@127.0.0.1:6379/0`, `REDIS_CACHE_URL: redis://:ci_redis_pass@127.0.0.1:6379/1`.
     - Expand Ruff to `ruff check --select E,F,S --ignore S101 .` (with `S101` permitted in `tests/`).
     - Generate `backend/requirements.lock` via `pip-compile --generate-hashes requirements.txt -o requirements.lock` (narrowing `unstructured` extras to exact supported formats: `pdf`, `docx`, `pptx`, `xlsx`, `md`, `html`, `odt`, `epub`, `msg`) and enforce blocking `pip-audit -r requirements.lock` (remove `continue-on-error: true`).
     - Add `hadolint` on `backend/Dockerfile`, `trivy fs --exit-code 1 --severity HIGH,CRITICAL .`, and `gitleaks` secret scan.
- **Post-Fix Effect:** CI executes real Redis/Postgres integration suites and blocks vulnerable dependencies, insecure Dockerfile instructions, and security regressions before merge.
- **Cross-Layer Dependencies:** `DB-B-08`, `DB-M-18`.
- **Verified References:**
  - https://docs.github.com/en/actions/security-for-github-actions/security-guides/security-hardening-for-github-actions
  - https://docs.astral.sh/ruff/rules/
  - https://pypi.org/project/pip-tools/
  - https://pypi.org/project/pip-audit/

---

### Phase 2: Core ACID, Workers & Cross-Process Cache Coherence

---

### Step BE-04: [BE-B-10] Wire Distributed `fetch_cache` Across All Workers & Upgrade `widget_cache` to Redis + Pub/Sub
- **Severity:** Blocker
- **Global Phase:** Phase 2
- **Original Review Reference(s):** `BE-B-10` (`backend_code_review.md` Sections 1, 5.2, 5.3)
- **Affected File(s) & Line(s):**
  - `backend/api/app.py:24-27`
  - `backend/services/fetch_cache.py:155-204,253-270`
  - `backend/services/widget_cache.py:1-76`
  - `backend/workers/dispatcher.py:100-135`
  - `backend/workers/celery_app.py:1-28` (`worker_process_init` signal)
  - `backend/workers/enrichment.py:1-91`
  - `backend/workers/bulk_deletion_worker.py:485,526`
  - `backend/services/asset_enrichment.py:290`
- **What Needs to Be Fixed:**
  1. `api/app.py:24-27` only configures Redis on `fetch_cache` when `rate_limit_backend == "redis"` or `fetch_cache_backend == "redis"`. `dispatcher`, `worker`, and `enricher` never call `fetch_cache.configure_redis()`, so their `invalidate_*` calls only increment local memory counters while `api`'s Redis L2 stays stale.
  2. `widget_cache` (`services/widget_cache.py`) is a process-local 512-entry LRU dict: revoking/disabling a widget or deleting an origin on API replica A leaves replica B serving stale config for up to `30s`, and random `wgt_*` misses thrash live entries.
- **How to Fix It (Production-Ready Implementation):**
  1. **Shared cache initialization helper `configure_process_caches()`** *(Proposed New in `services/fetch_cache.py`)*:
     - Configure `fetch_cache` against `settings.redis_cache_url` (or `settings.redis_url` fallback) whenever `fetch_cache_enabled` and `fetch_cache_backend in {"auto", "redis"}` and a Redis URL is present — independent of `rate_limit_backend`.
     - Call `configure_process_caches()` in `api/app.py:lifespan`, `workers/dispatcher.py:main()`, and Celery's `@worker_process_init.connect` in `workers/celery_app.py` (which covers both `worker` and `enricher` after fork!).
     - Also clamp `ttl_sec = min(ttl_sec, _MIN_VERSION_TTL_SEC)` (`DB-N-11`) and pipeline version+data lookup where feasible.
  2. **Redis-backed `WidgetConfigCache` (`backend/services/widget_cache.py`)**:
     - Store live widget snapshots in `redis-cache` under `rag:wc:{public_id}` (`TTL = widget_config_cache_ttl_sec`, `30s`) and negative misses in a **separate** bounded keyspace `rag:wc_miss:{public_id}` (`TTL = 10s`) so `wgt_*` scan floods never evict valid widget configs.
     - Keep a short-TTL (`3s`) process-local L1 cache paired with a Redis Pub/Sub listener thread on channel `rag:wc:inv`. `widget_cache.invalidate(public_id)` deletes `rag:wc:{public_id}`, clears local L1, and executes `PUBLISH rag:wc:inv <public_id>` so all API replicas evict L1 immediately.
- **Post-Fix Effect:** Trash, purge, ingestion publish, and asset enrichment immediately invalidate `api` Redis L2 caches; widget disable/revoke/origin deletion takes effect across all API replicas in milliseconds.
- **Cross-Layer Dependencies:** `DB-B-01`, `DB-B-10`, `DB-N-11`, `BE-01`.
- **Verified References:**
  - https://redis.io/docs/latest/operate/oss_and_stack/management/security/acl/
  - https://docs.celeryq.dev/en/stable/userguide/configuration.html

---

### Step BE-05: [BE-M-25] Decouple `dispatcher.py` Locks from `send_task()`, Split Cleanup Queue, and Fix Bulk Attempt Accounting
- **Severity:** Major
- **Global Phase:** Phase 2
- **Original Review Reference(s):** `BE-M-25` (`backend_code_review.md` Sections 1, 5.3)
- **Affected File(s) & Line(s):**
  - `backend/workers/dispatcher.py:12-135`
  - `backend/workers/bulk_deletion_worker.py:31-40,64-97,500-545,606-625`
  - `backend/workers/deletion_worker.py:16-111`
  - `backend/compose.yaml` (dedicated `cleanup` worker or loop)
- **What Needs to Be Fixed:**
  1. `dispatcher.py` executes `celery_app.send_task()` (`lines 51, 87`) inside open `FOR UPDATE SKIP LOCKED` DB transactions, causing partial-dispatch duplicate floods and lock contention (`DB-B-04`).
  2. `dispatcher.py:main()` runs `run_bulk_worker_tick()` and `process_due_deletion_jobs()` sequentially in the same loop as `dispatch_once()`, so slow Cloudinary `destroy()` HTTP calls stall document ingestion dispatch.
  3. `bulk_deletion_worker.py:_reclaim_stale_operations()` checks `attempts >= max_attempts` (`line 67`) while neither `_claim_next_operation()` nor `_reclaim_stale_operations()` increments `attempts` (infinite OOM crash loop, `DB-B-08`). `57014` (`statement_timeout`) is listed in `_TRANSIENT_SQLSTATES`, causing oversized 200-doc batches to retry forever until failing instead of bisecting (`DB-B-05`).
  4. `deletion_worker.py` skips `state='in_progress' AND attempts >= 8` forever (`DB-B-08`).
- **How to Fix It (Production-Ready Implementation):**
  1. **Claim-before-enqueue in `backend/workers/dispatcher.py`**:
     - Lock/update `documents` BEFORE `jobs` (`DB-B-04`), limit stale recovery (`LIMIT 50`), update `dispatched_at=now()`, **commit the transaction**, and *then* loop over the collected `job_ids` / `doc_ids` to call `celery_app.send_task(...)`. If `send_task` raises transiently, `dispatched_at` ages out after 60s and is safely redelivered.
     - Touch `/tmp/dispatcher.heartbeat` each iteration (`BE-01`).
  2. **Isolate cleanup from dispatch**:
     - Remove synchronous `process_due_deletion_jobs()` and heavy `run_bulk_worker_tick()` Cloudinary HTTP work from `dispatcher.py`; instead have `dispatcher.py` enqueue lightweight `rag.cleanup_deletion` tasks onto the `cleanup` Celery queue (consumed by a dedicated `cleanup` worker or low-priority thread pool).
  3. **Fix `bulk_deletion_worker.py` & `deletion_worker.py`**:
     - Increment `attempts = attempts + 1` in `_reclaim_stale_operations()` (marking `'failed'` when `attempts + 1 >= max_attempts`) and remove `57014` from `_TRANSIENT_SQLSTATES` so timeout hits `_isolate_batch_items()` / sub-batch chunk deletion (`SET LOCAL statement_timeout = '60000'`).
     - In `deletion_worker.py`, mark stale `in_progress` rows with `attempts >= MAX_DELETION_ATTEMPTS` as `'failed', last_error='stale_claim_exhausted'`.
- **Post-Fix Effect:** Ingestion dispatch remains sub-second even under 10,000-document bulk purges; OOM poison-pill ops terminate deterministically instead of looping forever.
- **Cross-Layer Dependencies:** `DB-B-04`, `DB-B-05`, `DB-B-08`, `DB-M-14`, `BE-01`.
- **Verified References:**
  - https://docs.celeryq.dev/en/stable/userguide/configuration.html#task-acks-late

---

### Step BE-06: [BE-M-15, BE-M-24] Remove `GET /assets` Daemon Threads, Paginate `/transcript`, and Harden `enricher` Locking & Retries
- **Severity:** Major
- **Global Phase:** Phase 2
- **Original Review Reference(s):** `BE-M-15`, `BE-M-24`; unnumbered note on `backend/workers/celery_app.py` (`backend_code_review.md` Sections 1, 3.3, 5.2, 5.3)
- **Affected File(s) & Line(s):**
  - `backend/api/routes/documents.py:490-544` (`get_document_transcript`, `get_document_assets`)
  - `backend/services/asset_enrichment.py:81-318` (`enrich_document_assets`, `schedule_asset_enrichment`)
  - `backend/workers/enrichment.py:24-91` (`enrich_assets`)
  - `backend/workers/celery_app.py:16-28`
- **What Needs to Be Fixed:**
  1. `GET /v1/documents/{document_id}/assets` (`documents.py:528`) spawns unbounded daemon threads inside `api` (`schedule_asset_enrichment`), racing concurrently with `enricher` (`DB-B-07`), duplicating Gemini Vision billing, and getting killed abruptly on API SIGTERM.
  2. `GET /v1/documents/{document_id}/transcript` (`documents.py:490-513`) loads and joins up to 20,000 chunks into one JSON payload with zero pagination (`api` OOM risk).
  3. `enrich_document_assets` updates/inserts `chunks` without locking `documents` or checking `deleted_at`/`lifecycle_state` (TOCTOU race) and omits `documents.chunk_count` updates (`DB-M-13`). DLP-flagged images remain stored/downloadable in `document_assets` and Cloudinary. `enrichment.py` marks partial failures `'ready'`, runs no heartbeat thread, and uses fixed `60s` retry delays.
- **How to Fix It (Production-Ready Implementation):**
  1. **Remove API daemon enrichment & add explicit trigger (`documents.py` + `asset_enrichment.py`)**:
     - Remove `schedule_asset_enrichment()` call from `GET /v1/documents/{document_id}/assets` (make `GET` strictly read-only!).
     - Add `POST /v1/documents/{document_id}/assets/enrich` *(Proposed New, `dependencies=protected`)* that atomically transitions `asset_enrichment_state` from `'none'|'failed'` to `'pending'` (`asset_enrichment_attempts=0, asset_enrichment_available_at=now()`) for `dispatcher` -> `enricher`.
  2. **Paginate `GET /v1/documents/{document_id}/transcript`**:
     - Add `limit: Annotated[int, Query(ge=1, le=500)] = 200` and `offset: Annotated[int, Query(ge=0, le=20000)] = 0` + `include_transcript: Annotated[bool, Query()] = False` (passing `limit`/`offset` to `repository.get_document_chunks(...)` and returning `total_chunks`, `has_more`).
  3. **Harden `enrich_document_assets` & `workers/enrichment.py`**:
     - Inside `enrich_document_assets`: acquire `pg_try_advisory_lock(hashtextextended(f"enrich:{document_id}", 0))` when called directly, and inside each asset DB write transaction execute `SELECT deleted_at, lifecycle_state FROM documents WHERE id=%s AND owner_id=%s FOR UPDATE` first — aborting if trashed/quarantined — and update `documents.chunk_count = (SELECT COUNT(*) FROM chunks WHERE document_id=%s)` (`DB-M-13`).
     - When `screen_extracted_text()` flags an enriched asset (`asset_enrichment.py:155`), set `is_retrievable=false, storage_status='quarantined'` (or delete from `document_assets` + enqueue `deletion_jobs` cleanup for Cloudinary).
     - In `workers/enrichment.py`: spawn a `heartbeat` daemon thread (matching `ingestion.py` 20s `asset_enrichment_heartbeat_at=now()` updates), transition partial failures to `'partial'` (or keep retryable `'pending'` if `attempts < 3`, `'failed'` at 3, never `'ready'` with unenriched failures), and compute retry delay via `compute_backoff_seconds(attempts, base_sec=30.0, cap_sec=600.0, jitter=True)`.
- **Post-Fix Effect:** Zero concurrent double-billing races between `api` and `enricher`, bounded API memory on large transcripts, and crash-recoverable Vision enrichment.
- **Cross-Layer Dependencies:** `DB-B-07`, `DB-M-09`, `DB-M-13`, `BE-01`.
- **Verified References:**
  - https://docs.celeryq.dev/en/stable/userguide/configuration.html#task-acks-late

---

### Step BE-07: [BE-M-16, BE-M-23, BE-N-09, BE-N-11 (partial)] Harden Worker Storage Containment, Outbox Tombstones, Pinned Models & PDF Split Memory
- **Severity:** Major
- **Global Phase:** Phase 2
- **Original Review Reference(s):** `BE-M-16`, `BE-M-23`, `BE-N-09`, `BE-N-11` (`replay_tombstones_after_restore`); unnumbered notes on `backend/services/pdf_split.py` and `backend/scripts/prewarm_models.py` (`backend_code_review.md` Sections 1, 5.1, 5.2, 5.3)
- **Affected File(s) & Line(s):**
  - `backend/services/storage.py:324-334` (`delete_original`)
  - `backend/api/routes/documents.py:466` (`get_document_preview_url`)
  - `backend/workers/deletion_worker.py:70,113-137` (`replay_tombstones_after_restore`)
  - `backend/workers/ingestion.py:84,153,186,280,451-546,638-648,700,750-756,782,796`
  - `backend/rag_pipeline/DataLoading.py:83,279,312,510`
  - `backend/rag_pipeline/Indexing.py:88,101`
  - `backend/services/asset_extractor.py:535,575`
  - `backend/services/pdf_split.py:22-151`
  - `backend/scripts/prewarm_models.py:18-45`
- **What Needs to Be Fixed:**
  1. `documents.py:466`, `storage.py:329`, and `ingestion.py:280` probe or unlink `Path(source_ref)` without checking `resolve().is_relative_to(settings.storage_dir.resolve())` (`BE-M-16`, `BE-M-23`).
  2. `ingestion.py` continues running after `heartbeat()` closes `guard` (`line 84`), runs `delete_asset_storage()` inside the DB `FOR UPDATE` txn (`line 754`), leaves uploaded Cloudinary objects orphaned on quarantine/terminal failure (`DB-B-06`), and calls `AUTO_GLOSSARY_USE_LLM=true` inside keyless `worker` (`line 640`).
  3. `DataLoading.py` reads unbounded text (`line 510`), leaks `mkstemp` on PyMuPDF error (`line 279`), and creates a new `DocumentConverter` per PDF (`line 312`). `asset_extractor.py` reads unbounded HTML/EML (`lines 535, 575`). `DataLoading.py` and `Indexing.py` download HuggingFace models with no pinned `revision=` SHA from `prewarm_models.py`.
  4. `pdf_split.py` re-serializes full `PdfWriter` byte buffers in RAM repeatedly (`unnumbered note`), risking 4g OOM spikes.
  5. `ingestion.py` uses brittle tuple indices (`row_t[16]`, `row_t[18]`, `r[22]`, `r[23]`) and mixes `.unlink()` with `_safe_unlink()` (`BE-N-09`); `replay_tombstones_after_restore()` skips `fetch_cache.clear()` and storage cleanup (`BE-N-11`).
- **How to Fix It (Production-Ready Implementation):**
  1. **Shared path containment helper `resolve_safe_storage_path(raw_path: str | Path) -> Path | None`** *(Proposed New in `services/storage.py`)*:
     - Resolve `root = get_settings().storage_dir.resolve()` and `cand = Path(raw_path).resolve()`; return `cand` only if `cand.is_relative_to(root)`, else return `None` / raise `IngestionPolicyError`. Enforce in `documents.py:466`, `storage.py:delete_original`, and `ingestion.py:280`.
  2. **Shared HF model revision pins (`backend/core/model_pins.py`, *Proposed New*)**:
     - Centralize `PINNED_MODELS` SHAs from `prewarm_models.py` and pass `revision=...` into `HuggingFaceEmbeddings(..., model_kwargs={"revision": ...})`, `AutoTokenizer.from_pretrained(..., revision=...)`, `CrossEncoder(..., revision=...)`, and `SmolVLM` loader.
  3. **Harden `ingestion.py`, `DataLoading.py`, `asset_extractor.py`, `pdf_split.py`**:
     - Pass a `stop_event: Event` from `heartbeat()` into `run_ingestion()` and check `if stop_event.is_set(): raise RuntimeError("Worker advisory lock lost")` before chunking, embedding, and publishing.
     - Track `uploaded_manifest` (`cloud_public_id`, `storage_parts`, `uploaded_asset_keys`) during ingestion; on quarantine, mid-run trash, or terminal failure, insert a `deletion_jobs` tombstone row in a dedicated short DB txn (`DB-B-06`), and move `delete_asset_storage()` *after* the DB txn commits.
     - Publish chunks in **500-row batched multi-row `INSERT` / `executemany`** inside a txn with `SET LOCAL statement_timeout = '120000'` (never `COPY FROM`, which Postgres forbids on `FORCE ROW LEVEL SECURITY` tables, `DB-B-05`).
     - In `ingestion.py`: replace `asset_rows` tuples with a `@dataclass AssetInsertRow` (`BE-N-09`), use `_safe_unlink()` everywhere, and force `use_llm = settings.auto_glossary_use_llm and bool(os.getenv("GOOGLE_API_KEY", "").strip())`.
     - In `DataLoading.py` & `asset_extractor.py`: enforce `max_raw_split_bytes` stat check before `read_text()`/`read_bytes()`, clean `mkstemp` in `try/except/unlink`, and cache `DocumentConverter` per `(do_ocr, extract_assets)` config (`lru_cache(maxsize=2)`).
     - In `pdf_split.py`: call `writer.close()` / `del buf` after measuring each probe, stream directly to temp file for final write, and reuse `PdfReader` page subsets cleanly to cap peak RSS.
     - In `deletion_worker.py:replay_tombstones_after_restore()`: call `fetch_cache.invalidate_namespace(...)` / `fetch_cache.clear()` and run `process_due_deletion_jobs(limit=100)` (or preserve external keys in `deletion_jobs` for cleanup).
- **Post-Fix Effect:** Path traversal via tampered DB `source_ref` is impossible; failed/quarantined uploads never leak Cloudinary storage; HuggingFace runtime downloads match audited commit SHAs; `ingestion.py` stops cleanly on lock loss.
- **Cross-Layer Dependencies:** `DB-B-05`, `DB-B-06`, `DB-M-14`, `BE-01`.
- **Verified References:**
  - https://pymupdf.readthedocs.io/en/latest/how-to-open-a-file.html
  - https://pypdf.readthedocs.io/en/stable/user/security.html

---

### Phase 3: Edge Security, Auth/Cookies, Middleware & Trust Boundaries

---

### Step BE-08: [BE-M-01, BE-M-02] Pure ASGI Middleware Stack (Rate Limiter, Body Size, TrustedHost, Security Headers, `request_id`, Error Scrubbers)
- **Severity:** Major
- **Global Phase:** Phase 3
- **Original Review Reference(s):** `BE-M-01`, `BE-M-02` (`backend_code_review.md` Sections 1, 2)
- **Affected File(s) & Line(s):**
  - `backend/api/app.py:69-96`
  - `backend/core/rate_limiter.py:353-406` (`TokenBucketRateLimitMiddleware`)
  - `backend/core/middleware.py` *(Proposed New)*
- **What Needs to Be Fixed:**
  1. `TokenBucketRateLimitMiddleware` subclasses `BaseHTTPMiddleware`, causing streaming/disconnect task-group caveats and breaking `contextvars` propagation; `CORSMiddleware.expose_headers` omits `X-RateLimit-Policy`.
  2. `app.py` lacks global body-size caps (500 MiB JSON OOM risk), `TrustedHostMiddleware`, HTTP security headers (`HSTS`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY` on non-widget routes, `Referrer-Policy`, `Cache-Control: no-store` on `/v1/auth/*` and `/v1/widget/sessions/*`), `request_id` correlation context, and custom 422/500 exception handlers (default FastAPI 422 reflects raw `input` passwords/tokens).
- **How to Fix It (Production-Ready Implementation):**
  1. **Rewrite `TokenBucketRateLimitMiddleware` as Pure ASGI (`backend/core/rate_limiter.py`)**:
     ```python
     class TokenBucketRateLimitMiddleware:
         def __init__(self, app, limiter: RateLimiterBackend | None = None) -> None:
             self.app = app
             self._limiter = limiter

         async def __call__(self, scope, receive, send) -> None:
             if scope["type"] != "http":
                 await self.app(scope, receive, send)
                 return
             method = scope.get("method", "GET").upper()
             if method == "OPTIONS":
                 await self.app(scope, receive, send)
                 return
             # Extract headers/client/path from scope, run limiter.consume in asyncio.to_thread,
             # short-circuit 429/503 JSONResponse if denied, else wrap `send` on `http.response.start`
             # to append X-RateLimit-* + X-RateLimit-Policy headers without buffering streaming bodies!
     ```
  2. **Add Pure ASGI Gateway Middlewares (`backend/core/middleware.py`, *Proposed New*) & Wire in `app.py`**:
     - `RequestContextAndSecurityHeadersMiddleware`: binds a UUID4 `request_id` into a `contextvars.ContextVar` (read by `core/audit.py`), injects `X-Request-ID`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`, `Strict-Transport-Security: max-age=31536000; includeSubDomains` (when HTTPS), `X-Frame-Options: DENY` (skipping `/widget/v1/` which uses dynamic CSP `frame-ancestors`), and `Cache-Control: no-store` on `/v1/auth/*` and `/v1/widget/sessions/*`.
     - `RequestSizeLimitMiddleware`: inspects `Content-Length` and wraps `receive` to abort with HTTP `413` if JSON/general payloads exceed `1 MiB` (allowing `settings.max_raw_split_bytes + 2 MiB` strictly on `POST /v1/documents`).
     - Register `TrustedHostMiddleware(allowed_hosts=list(settings.allowed_hosts))` when `environment == "production"` or `allowed_hosts` is configured.
     - Register `@application.exception_handler(RequestValidationError)` (stripping `input` values from `errors()`) and `@application.exception_handler(Exception)` (returning `{"detail": "Internal server error", "request_id": get_request_id()}`).
     - Add `"X-RateLimit-Policy"` to `CORSMiddleware.expose_headers`.
- **Post-Fix Effect:** SSE streams pass through unbuffered with full disconnect/context propagation; oversized payloads, Host-header spoofing, and 422 password reflections are blocked at the ASGI edge.
- **Cross-Layer Dependencies:** `FE-M-API1` (expects sanitized 422/500 payloads), `BE-10` (receives `request_id`).
- **Verified References:**
  - https://www.starlette.io/middleware/
  - https://fastapi.tiangolo.com/advanced/middleware/
  - https://fastapi.tiangolo.com/tutorial/handling-errors/

---

### Step BE-09: [BE-M-03, BE-M-04, BE-M-05] Fail-Closed Auth Rate Limits, Durable Session Revocation & Strict JWT/JWKS Verification
- **Severity:** Major
- **Global Phase:** Phase 3
- **Original Review Reference(s):** `BE-M-03`, `BE-M-04`, `BE-M-05` (`backend_code_review.md` Sections 1, 4)
- **Affected File(s) & Line(s):**
  - `backend/core/rate_limiter.py:79-88,188-255,302` (`_FAIL_CLOSED_TIERS`, `RedisTokenBucket`, `_EXPENSIVE_PATHS`)
  - `backend/core/security.py:12-34` (`client_identifier`)
  - `backend/core/session_store.py:45,80,98-135` (`SessionRevocationStore`)
  - `backend/core/auth.py:28-70` (`_jwk_client`, `verify_supabase_token`)
  - `backend/api/routes/auth.py:208-233` (`login`, `refresh_session`)
- **What Needs to Be Fixed:**
  1. `"auth"` is missing from `_FAIL_CLOSED_TIERS` (multi-replica Redis outage multiplies brute-force allowance by N); Lua uses client `time.time()` instead of Redis `TIME`; `RedisTokenBucket` pool lacks `max_connections`; `_EXPENSIVE_PATHS` lacks `.rstrip("/")`; `trusted_proxy_hops` is not wired from `Settings`; `/login` lacks per-account throttling; `POST /sessions` has no per-IP cap when `expensive=False`.
  2. `SessionRevocationStore.are_any_revoked()` returns `False` (fail-open) on Redis outage, and its 50k LRU cap can evict unexpired revocations.
  3. `PyJWKClient` uses default 30s timeout and refetches JWKS on unknown `kid`; allowed algorithms (`ES256`/`RS256` vs `HS256`) are not pinned; `options["require"]` omits `"iat"`.
- **How to Fix It (Production-Ready Implementation):**
  1. **Harden `backend/core/rate_limiter.py` & `widget_public.py`**:
     - Add `"auth"` to `_FAIL_CLOSED_TIERS`.
     - Update `_REDIS_TOKEN_BUCKET_LUA` to read `local t = redis.call('TIME'); local now = tonumber(t[1]) + tonumber(t[2]) / 1000000.0` (removing client clock skew).
     - Use a shared Redis `ConnectionPool(..., max_connections=64)` from `redis-cache` (`BE-01`), normalize `path = path.rstrip("/") or "/"` in `select_rule()`, and wire `trusted_proxy_hops=settings.trusted_proxy_hops` into all `client_identifier(...)` calls.
     - Add a per-account login bucket `auth:acct:{hmac_sha256(email, widget_hmac_secret)[:24]}` (`capacity=6, refill=0.05/s`) in `auth.py:login()`, and add a per-IP bucket `wgt:sess:ip:{ip_key}` (`capacity=10, refill=0.2/s`) in `widget_public.py:_enforce_widget_rate_limits(expensive=False)`.
  2. **Fail-closed `SessionRevocationStore` (`backend/core/session_store.py`, `Contract 1` + `DB-B-02`)**:
     - Store revocations in `redis-broker` (or dedicated persistent Redis) **and** write through to Postgres `revoked_sessions` table (`Migration 016`).
     - In `are_any_revoked()`: if Redis is unavailable/circuit-broken, query `revoked_sessions` in Postgres; if **both** Redis and DB fail when `rate_limit_backend == "redis"`, raise `HTTPException(503, "Session validation service temporarily unavailable")` (never fail-open).
  3. **Harden `backend/core/auth.py`**:
     - Pin `allowed_algs = set(settings.supabase_jwt_allowed_algs)` (default `{"ES256", "RS256"}`; reject `HS256` unless explicitly enabled).
     - Initialize `PyJWKClient(jwks_url, cache_keys=True, lifespan=3600, timeout=5.0)` and add a bounded 60s negative cache for unknown `kid`s (preventing attacker-induced JWKS refetch floods).
     - Require `options={"require": ["exp", "iat", "sub", "aud", "iss"]}` with `audience="authenticated"` and `issuer=f"{settings.supabase_url}/auth/v1"`.
- **Post-Fix Effect:** Brute-force login and widget session floods cannot bypass rate limits across replicas; logged-out JWTs cannot replay during Redis outages; random `kid` JWT floods cannot DoS JWKS endpoints.
- **Cross-Layer Dependencies:** `DB-B-02`, `DB-M-15`, `FE-M-API1` (Frontend treats `503` as transient service banner, not `401` wipe).
- **Verified References:**
  - https://redis.io/docs/latest/commands/time/
  - https://supabase.com/docs/guides/auth/jwts
  - https://pyjwt.readthedocs.io/en/stable/usage.html

---

### Step BE-10: [BE-M-06] Configure Structured `rag.security.audit` JSON Logging & Expand Event/Key Coverage
- **Severity:** Major
- **Global Phase:** Phase 3
- **Original Review Reference(s):** `BE-M-06` (`backend_code_review.md` Sections 1, 2, 4)
- **Affected File(s) & Line(s):**
  - `backend/api/app.py:60-68` (`_configure_logging`)
  - `backend/core/audit.py:19-118` (`_BANNED_KEYS`, `emit_audit_event`)
  - `backend/core/output_guard.py:152-160` (`validate_output_text`)
  - `backend/api/routes/auth.py`, `documents.py`, `chats.py`, `jobs.py`, `widgets.py`
- **What Needs to Be Fixed:**
  1. `app.py:_configure_logging()` configures `services.rag_service` only — `rag.security.audit` has no handler, dropping INFO audit events (`DB-M-16`).
  2. `_BANNED_KEYS` omits `email`, `ip`, `ip_address`, `user_agent`, `code_verifier`, `auth_code`, `csrf`, `x-csrf-token`, `x-widget-session`, `cloudinary_url`, `database_url`, `redis_url`, `sig`, and `source_ref`; `emit_audit_event` swallows errors silently (`except Exception: pass`) and omits `request_id`.
  3. High-risk mutations (`signup`, `auth_login_succeeded`, `refresh`, `upload`, `youtube`, `retrieval_toggle`, `soft_delete`, `restore`, `job_retry`, `chat_delete`, `widget_*`, `origin_*`) emit zero audit events.
- **How to Fix It (Production-Ready Implementation):**
  1. **Configure `rag.security.audit` in `app.py:_configure_logging()`** (and worker entrypoints): attach a `StreamHandler(sys.stdout)` at `INFO` with `%(message)s` formatter and `propagate = False` so clean single-line JSON reaches container logs.
  2. **Harden `backend/core/audit.py`**:
     - Expand `_BANNED_KEYS` with `"email"`, `"ip"`, `"ip_address"`, `"user_agent"`, `"code_verifier"`, `"auth_code"`, `"csrf"`, `"x-csrf-token"`, `"x-widget-session"`, `"cloudinary_url"`, `"database_url"`, `"redis_url"`, `"sig"`, `"source_ref"`, `"provenance_token"`.
     - Auto-populate `request_id = request_id or get_request_id()` from the `contextvars` helper (`BE-08`).
     - Log a throttled `stderr` warning + increment a process counter on `audit_logger.info(...)` exceptions instead of silent `pass`.
  3. **Emit audit events across mutations**:
     - `auth.py`: `auth_signup`, `auth_login_succeeded`, `auth_refresh`, `auth_oauth_exchange`.
     - `documents.py` & `jobs.py`: `document_upload_accepted`, `document_youtube_accepted`, `document_retrieval_toggled`, `document_trashed`, `document_restored`, `job_retried`.
     - `chats.py`: `chat_thread_deleted`.
     - `widgets.py`: `widget_created`, `widget_updated`, `widget_enabled`, `widget_disabled`, `widget_deleted`, `widget_origin_added`, `widget_origin_updated`, `widget_origin_deleted`.
     - `output_guard.py`: accept optional `audit_context: dict | None = None` (`tenant_id`, `principal_hash`, `resource_id`) and forward it on `output_dlp_blocked`.
- **Post-Fix Effect:** Complete, secret-free, request-correlated audit trail emitted to container stdout for SIEM ingestion across all auth, document, DLP, and widget lifecycle events.
- **Cross-Layer Dependencies:** `DB-M-16`, `BE-08`.
- **Verified References:**
  - https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html

---

### Step BE-11: [BE-B-04, BE-M-08, BE-N-02, BE-N-03] Coherent Cookie + Signed CSRF + CORS Model & OAuth/Auth Route Hardening
- **Severity:** Blocker
- **Global Phase:** Phase 3
- **Original Review Reference(s):** `BE-B-04`, `BE-M-08`, `BE-N-02`, `BE-N-03` (`backend_code_review.md` Sections 1, 3.1, 3.5)
- **Affected File(s) & Line(s):**
  - `backend/api/app.py:41-58,76-83` (`_allowed_cors_origins`, `CORSMiddleware`)
  - `backend/api/routes/auth.py:48-322`
  - `backend/api/dependencies.py:52-68` (`_extract_token_and_check_csrf`)
  - `backend/core/session_store.py:21-38` (`generate_csrf_token`, `verify_csrf_token`)
  - `backend/api/routes/widgets.py:131-169` (`_format_widget`)
- **What Needs to Be Fixed:**
  1. `CORSMiddleware` sets `allow_credentials=False` while `auth.py` attaches `rag_session`/`rag_csrf` cookies AND still leaks raw `access_token`/`refresh_token` in JSON; `signup()` omits cookies; `/refresh` never updates or uses an `HttpOnly` refresh cookie (`SPEC.md Contract 1`).
  2. `CORSMiddleware.allow_methods` omits `PUT` (`BE-N-02`), and localhost CORS fallback hardcodes `:3000`/`:8000`.
  3. OAuth PKCE omits `state` and fails to reject non-empty `cb_parts.query`/`fragment`; `_proxy_post` opens a new sync `httpx.Client` per request; `_supabase_error` leaks account existence; `/refresh` skips `revocation_store`.
  4. `_format_widget` repeats heavy `draft_config_resolved` & snippets on every mutation (`BE-N-03`); `/v1/auth/me` exposes `session_id` unnecessarily (`BE-N-03`).
- **How to Fix It (Production-Ready Implementation):**
  1. **CORS (`backend/api/app.py`, `Contract 1`, `BE-N-02`)**:
     - Set `allow_credentials=True` with explicit exact origins from `_allowed_cors_origins()` (never `"*"`, preserving dynamic port/scheme on loopback dev hosts).
     - Set `allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]`.
  2. **Auth Cookies, Signed CSRF & Dual-Mode Transport (`backend/api/routes/auth.py`, `core/session_store.py`, `api/dependencies.py`)**:
     - Update `_attach_session_cookies(response, payload)` to issue:
       - `rag_session`: `httponly=True`, `secure=is_https`, `samesite="lax"`, `max_age=expires_in`, `path="/"`
       - `rag_refresh`: `httponly=True`, `secure=is_https`, `samesite="lax"`, `max_age=2592000` (30d), `path="/v1/auth/refresh"` *(only sent to the refresh endpoint!)*
       - `rag_csrf`: HMAC-signed token bound to `session_id` + `settings.widget_hmac_secret` (`generate_signed_csrf(session_id, secret)`), `httponly=False`, `secure=is_https`, `samesite="lax"`, `path="/"`.
     - Update `_clear_session_cookies(response)` to delete all three cookies using matching `path=` attributes (`"/"` and `"/v1/auth/refresh"`).
     - Call `_attach_session_cookies(response, formatted)` inside `signup()` when `data.get("access_token")` is present.
     - On `POST /v1/auth/refresh`: accept `refresh_token` from `rag_refresh` cookie if body omits it (making `AuthRefreshRequest.refresh_token: str | None = None`), check `revocation_store.are_any_revoked([refresh_token, f"sid:{sid}"])` before refreshing, and require CSRF header when cookie-authenticated.
     - When `request.headers.get("x-auth-transport", "").lower() == "cookie"` (or browser `Origin` present without `X-Auth-Client: bff`), omit `access_token` and `refresh_token` from JSON response body (`return {"user": ..., "expires_in": ..., "expires_at": ..., "csrf_token": ...}`), keeping tokens out of browser JS while still supporting Reflex BFF/CLI callers.
  3. **OAuth `state`, Redirect Validation, Pooled `httpx` & Anti-Enumeration (`auth.py`)**:
     - Add `state` parameter in `oauth_authorize_url` (HMAC-signed `(provider, redirect_to, nonce, exp)` or stored in `redis-cache` with 600s TTL) and validate `body.state` in `AuthOAuthExchangeRequest` (`BE-M-08`, `FE-M-ST3`).
     - Reject `cb_parts.query or cb_parts.fragment` in `oauth_authorize_url` (`HTTP 400`).
     - Replace per-request `httpx.Client` with a lifespan-managed shared `httpx.Client(timeout=20.0, limits=httpx.Limits(max_connections=50))` closed cleanly on shutdown.
     - Normalize signup/login errors (e.g., generic `"Invalid email or password"` on `400`/`401` login; neutral confirmation response on duplicate email signup when confirmation is enabled) to eliminate user enumeration.
  4. **Response Slimming (`BE-N-03`)**:
     - Remove `"session_id"` from `GET /v1/auth/me`.
     - Add `include_integration: bool = False` option (or return `integration` only on `GET /v1/widgets/{id}/integration` and `GET /v1/widgets/{id}`) and omit duplicate `draft_config_resolved` from widget write mutations (`POST`, `PATCH`, `enable`, `disable`, `revoke`) once Frontend reads `GET /integration` or `draft_config` directly.
- **Post-Fix Effect:** Browser sessions persist across reloads via `HttpOnly` `rag_session` + `rag_refresh` without exposing credentials to XSS; OAuth PKCE enforces CSRF `state`; user enumeration is closed.
- **Cross-Layer Dependencies:** `FE-B1`, `FE-B3`, `FE-M-LOG1`, `FE-M-SGN1`, `FE-M-CB1`, `FE-M-CFG1`, `DB-B-02`.
- **Verified References:**
  - https://fastapi.tiangolo.com/tutorial/cors/
  - https://cheatsheetseries.owasp.org/cheatsheets/Cross_Site_Request_Forgery_Prevention_Cheat_Sheet.html
  - https://developer.mozilla.org/en-US/docs/Web/HTTP/Headers/Set-Cookie

---

### Step BE-12: [BE-B-03, BE-B-07, BE-M-18, BE-N-06] Isolate Parsers Into `worker`, Enforce Streaming ZIP Bomb Guard & Harden Upload Schemas
- **Severity:** Blocker
- **Global Phase:** Phase 3
- **Original Review Reference(s):** `BE-B-03`, `BE-B-07`, `BE-M-18`, `BE-N-06` (`backend_code_review.md` Sections 1, 3.3, 4)
- **Affected File(s) & Line(s):**
  - `backend/api/routes/documents.py:55-205` (`upload_document`, `youtube_document`, `list_documents`)
  - `backend/api/schemas.py:10-25` (`IngestionOptions`, `YouTubeRequest`)
  - `backend/core/ingestion_guard.py:156-380`
  - `backend/services/asset_extractor.py:505-525` (`_extract_zip_media`)
  - `backend/workers/ingestion.py:280-290,451-546`
- **What Needs to Be Fixed:**
  1. `documents.py:113` calls `validate_file_before_parse(path)` inside privileged `api`, running `pypdf.PdfReader`, `PIL.Image.open().verify()`, and `zipfile.ZipFile` on untrusted uploads (`BE-B-03`). Also `UploadTooLarge` leaves `.part` / final path ambiguously handled and filename validation accepts `"."`, `".."`, control chars, or stemless `".pdf"`.
  2. `check_zip_expansion_bomb` (`ingestion_guard.py:196`) sums untrusted `info.file_size` headers, and `_extract_zip_media` (`asset_extractor.py:512`) calls unbounded `zf.read(info)` into RAM (`BE-B-07`).
  3. `ingestion_guard.py` fails open if `pypdf`/`Pillow` raises `ModuleNotFoundError`, checks only the first 8 KiB for NUL bytes, lacks `Image.MAX_IMAGE_PIXELS`, misses PDF `/JS`/`/OpenAction`/`/Launch`/`/EmbeddedFile`, OOXML `TargetMode="External"` XXE/SSRF `.rels`, `.epub` structure, Luhn credit cards, and `hf_`/`sb_secret_` secrets (`BE-M-18`).
  4. `list_documents` allows `include_deleted=true&only_deleted=true`; `YouTubeRequest` keeps unused `process_images`; `oversize_mode` is `str` instead of `Literal["reject","split","rag_only"]`; zero schemas set `ConfigDict(extra="forbid")` (`BE-N-06`).
- **How to Fix It (Production-Ready Implementation):**
  1. **Split API vs Worker Validation (`Contract 2`, `BE-B-03`)**:
     - Rename/split in `core/ingestion_guard.py`:
       - `validate_upload_preflight_in_api(path)` *(Proposed New)*: runs **only** `validate_file_signature(path)` (16-byte raw header sniffing) and non-UTF-16 NUL check across a 64 KiB read. Zero `pypdf`, `Pillow`, or `zipfile` imports!
       - `validate_file_before_parse(path)` (called inside `workers/ingestion.py`): runs `validate_file_signature`, streaming `check_zip_expansion_bomb`, fail-closed `check_pdf_limits`, fail-closed `check_image_limits`, and `check_text_encoding`.
     - In `documents.py:upload_document()`: validate filename (`name` non-empty, not in `{".", ".."}`, stem non-empty, control chars stripped), call `validate_upload_preflight_in_api(path)`, and on `UploadTooLarge` unlink both `.part` and `path` cleanly.
  2. **Streaming ZIP Decompression Guard (`BE-B-07`, `core/ingestion_guard.py` + `services/asset_extractor.py`)**:
     ```python
     # Never trust info.file_size; measure actual decompressed bytes via 64 KiB streaming reads!
     total_actual = 0
     with zipfile.ZipFile(path, "r") as zf:
         for info in zf.infolist():
             if stat.S_ISLNK(info.external_attr >> 16):
                 raise IngestionPolicyError("Archive symbolic links are not allowed.", code="UNSAFE_ARCHIVE_PATH")
             entry_actual = 0
             with zf.open(info, "r") as member:
                 while chunk := member.read(65_536):
                     entry_actual += len(chunk)
                     total_actual += len(chunk)
                     if total_actual > max_expanded_bytes or (total_actual / compressed_size) > max_ratio:
                         raise IngestionPolicyError("Archive expanded content exceeds safety ceiling.", code="ARCHIVE_LIMIT_EXCEEDED")
     ```
     Apply the exact same bounded chunked `zf.open(info)` helper in `asset_extractor.py:_extract_zip_media()` with per-member `max_asset_bytes` cap before appending to RAM.
  3. **Harden `ingestion_guard.py` (`BE-M-18`)**:
     - Remove silent `except ModuleNotFoundError: return` in `check_pdf_limits` and `check_image_limits` (raise `IngestionPolicyError(..., code="PARSER_DEPENDENCY_MISSING", http_status=503)` in worker).
     - Set `Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS` before `Image.open(path)`.
     - Scan raw PDF bytes/objects for `/JS`, `/JavaScript`, `/OpenAction`, `/Launch`, `/EmbeddedFile` (quarantine or reject active content); inspect OOXML `*.rels` XML for `TargetMode="External"` (reject external template/XXE targets); require `mimetype` + `META-INF/container.xml` for `.epub`; scan full 64 KiB text sample for `\x00`.
     - Add Luhn-valid credit cards + expanded secrets (`BE-18`) to `screen_extracted_text`.
  4. **Upload & List Schema Tightening (`BE-N-06`, `schemas.py`, `documents.py`)**:
     - Add `model_config = ConfigDict(extra="forbid")` across request schemas in `api/schemas.py`, `documents.py`, `widgets.py`, `widget_public.py`.
     - Change `oversize_mode: Annotated[Literal["reject", "split", "rag_only"], Form()] = "reject"`, validate `not (include_deleted and only_deleted)` (HTTP `422`), cap `offset <= 50_000`, and remove unused `process_images` on `YouTubeRequest` (or deprecate/ignore cleanly).
- **Post-Fix Effect:** Malicious PDFs, TIFFs, and spoofed-header ZIP bombs never execute inside `api` and are stopped deterministically inside `worker` without OOM crashes.
- **Cross-Layer Dependencies:** `FE-B2`, `FE-B8`, `BE-01`, `BE-07`.
- **Verified References:**
  - https://docs.python.org/3/library/zipfile.html
  - https://pypdf.readthedocs.io/en/stable/modules/PdfReader.html
  - https://pillow.readthedocs.io/en/stable/reference/Image.html#PIL.Image.open
  - https://docs.pydantic.dev/latest/concepts/config/

### Phase 4: Token Scoping, Widget Security, Asset Proxy, Rewind & True SSE

---

### Step BE-13: [BE-B-02, BE-M-09, BE-M-29] Upgrade to v2 Resource-Scoped HMACs, `private_download_url`, `CSP: sandbox` & Opaque Widget Asset Proxy
- **Severity:** Blocker
- **Global Phase:** Phase 4
- **Original Review Reference(s):** `BE-B-02`, `BE-M-09`, `BE-M-29` (`backend_code_review.md` Sections 1, 3.3, 3.6, 4, 5.2)
- **Affected File(s) & Line(s):**
  - `backend/core/security.py:37-54` (`sign_preview_token`, `verify_preview_token`)
  - `backend/services/storage.py:164-220` (`store_asset_bytes`, `sign_asset_url`)
  - `backend/services/asset_service.py:110-156` (`sign_asset_row`)
  - `backend/api/routes/documents.py:548-639` (`stream_document_asset`, `stream_local_document_file`)
  - `backend/api/routes/widget_public.py:392-397,552-783`
  - `backend/db/repository.py:1299-1311` (`get_document_asset`)
- **What Needs to Be Fixed:**
  1. `sign_preview_token` signs only `preview:{document_id}:{owner_id}:{exp}` — omitting `kind` (`"file"` vs `"asset"`) and `asset_id`. Any leaked asset token unlocks `GET /v1/documents/{id}/file` (entire original file) and every other asset of that document (`BE-B-02`).
  2. `store_asset_bytes` silently writes local files when Cloudinary upload fails (`BE-B-02`, `DB-M-14`). `get_document_asset` omits `is_retrievable=true` and `L0_PUBLIC`+`public_approved=true` filtering (`BE-B-02`).
  3. Public widget responses leak `document_id`, `asset_id`, `document_name`, and `allowed_origins` (`BE-M-09`).
  4. `cloudinary_url(..., sign_url=True, expires_at=...)` returns CDN-cached URLs without native TTL expiration; `stream_document_asset` trusts DB `mime_type` without allowlist; inline responses omit `Content-Security-Policy: sandbox` (`BE-M-29`).
- **How to Fix It (Production-Ready Implementation):**
  1. **v2 Resource-Scoped HMAC Tokens (`backend/core/security.py`, `Contract 3`)**:
     ```python
     def sign_resource_token(
         *,
         kind: Literal["file", "asset"],
         document_id: UUID,
         owner_id: UUID,
         asset_id: UUID | str = "-",
         channel: Literal["studio", "widget_public"] = "studio",
         secret: str,
         ttl_sec: int = 300,
     ) -> tuple[str, int]:
         if not secret:
             raise ValueError("Signing secret must be non-empty")
         exp = int(time.time()) + max(60, min(3600, int(ttl_sec)))
         payload = f"v2:{kind}:{channel}:{document_id}:{asset_id}:{owner_id}:{exp}".encode("utf-8")
         sig = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
         return sig, exp
     ```
     Update `stream_document_asset` to verify `kind="asset", asset_id=asset_id` (and accept `rag_session` cookie or Bearer JWT or v2 `(uid, exp, sig)`), and update `stream_local_document_file` to verify `kind="file", asset_id="-"`.
  2. **Strict Storage & MIME/Sandbox Headers (`services/storage.py`, `documents.py`)**:
     - Remove local disk fallback inside `store_asset_bytes()` when `settings.storage_backend == "cloudinary"` (raise on upload failure so `storage_status='failed'` is recorded cleanly).
     - Switch `sign_asset_url()` for `cloudinary` assets to `cloudinary.utils.private_download_url(storage_key, ext, resource_type="image", type="authenticated", expires_at=expires_at, attachment=...)` so TTL `expires_at` is strictly enforced (`BE-M-29`).
     - Restrict `stream_document_asset` `media_type` to `_ALLOWED_ASSET_MIMES = {"image/png", "image/jpeg", "image/webp"}` (defaulting to `"application/octet-stream"` + `attachment` if invalid), and add `"Content-Security-Policy": "sandbox"` on both `stream_document_asset` and `stream_local_document_file` inline responses.
     - Update `repository.get_document_asset(..., require_retrievable=True, public_only=...)` to enforce `a.is_retrievable = true` and, when `public_only=True`, `d.classification = 'L0_PUBLIC' AND d.public_approved = true AND d.deleted_at IS NULL AND d.lifecycle_state = 'active'`.
  3. **Opaque Widget Asset Proxy (`widget_public.py`, `asset_service.py`, `Contract 3`)**:
     - For `public_channel=True`, `asset_service.sign_asset_row(..., public_channel=True, public_id=..., session_id=...)` strips `document_id`, `asset_id`, and `document_name`, mints a CSPRNG token `wta_{secrets.token_urlsafe(24)}` stored in `redis-cache` (`SETEX rag:wasset:{token} 300 json(session_id, widget_id, document_id, asset_id)`), and emits URLs rooted at `settings.public_api_base_url`:
       `f"{api_base}/v1/widget/public/{public_id}/assets/{token}"` (plus `?download=true`).
     - Add **`GET /v1/widget/public/{public_id}/assets/{asset_token}`** *(Proposed New)* in `widget_public.py`: validates `public_widgets_enabled`, resolves `rag:wasset:{asset_token}` from `redis-cache`, verifies the referenced widget/session is live and `get_document_asset(..., require_retrievable=True, public_only=True)` returns the row, streams bytes from Cloudinary/local with `max_asset_bytes` cap, and returns `Content-Security-Policy: sandbox`, `X-Content-Type-Options: nosniff`, and allowlisted `Content-Type`.
     - Strip `allowed_origins` from `frame/{public_id}` `bootstrap_payload`, and sanitize public `sources` titles (`Document 1`, `Source Chunk`) so internal filenames/IDs never leak (`BE-M-09`).
- **Post-Fix Effect:** Anonymous widget visitors cannot enumerate `owner_id`, `document_id`, `asset_id`, `document_name`, or `allowed_origins`, and cannot pivot an asset URL into `/file` or unapproved assets.
- **Cross-Layer Dependencies:** `DB-M-04`, `FE-M-WJS` (`widget.js` image rendering).
- **Verified References:**
  - https://cloudinary.com/documentation/media_access_control_and_authentication#providing_time_limited_access_to_private_media_assets
  - https://cheatsheetseries.owasp.org/cheatsheets/Content_Security_Policy_Cheat_Sheet.html

---

### Step BE-14: [BE-B-05, BE-M-10, BE-M-28, BE-N-04, BE-N-11 (iframe)] Enforce Widget HTTP `Origin`, Fix `allow_localhost_dev`, Tighten CSP/Font Diet, Versioned SRI & Policy Authz
- **Severity:** Blocker
- **Global Phase:** Phase 4
- **Original Review Reference(s):** `BE-B-05`, `BE-M-10`, `BE-M-28`, `BE-N-04`, `BE-N-11` (`widget_public.py:379`) (`backend_code_review.md` Sections 1, 3.5, 3.6, 4)
- **Affected File(s) & Line(s):**
  - `backend/api/routes/widget_public.py:77-84,222-263,272-478`
  - `backend/core/widget_security.py:153-160,191-299`
  - `backend/api/routes/widgets.py:100-130,200-217,228-636`
  - `backend/api/routes/documents.py:657-726` (`ClassificationUpdateRequest`, `update_classification`)
  - `backend/core/policy.py:109-120` (`Principal.personal_user`)
- **What Needs to Be Fixed:**
  1. `POST /v1/widget/public/{public_id}/sessions` trusts JSON `body.parent_origin` with zero check against the HTTP `Origin` header (`BE-B-05`).
  2. `is_origin_allowed()` returns `True` for every localhost scheme/port when `allow_localhost_dev=True`, ignoring explicit dev rules; `build_frame_ancestors_csp()` omits `https://localhost:*`, `https://127.0.0.1:*`, `http://[::1]:*`; `normalize_origin_rule` has a dead `pass` allowing plain `http://` production origins (`BE-B-05`).
  3. `serve_preview_iframe` uses `"localhost" in settings.frontend_base_url` (`https://notlocalhost.evil.com` matches); `_render_frame_html` loads 4 Google Fonts unconditionally; `build_widget_iframe_csp` permits `img-src https: data:` and `style-src 'unsafe-inline'` (`BE-M-10`).
  4. `_load_static_file()` reads and SHA-256 hashes JS/CSS on every request (`BE-N-04`); `loader.js` URL lacks immutable versioned SRI (`Contract 3`); disabled/missing widget iframe returns HTTP `200` (`BE-N-11`).
  5. `enable_widget` skips `authorize()`; `list_widgets` crashes 500 on non-dict `draft_config`; `ClassificationUpdateRequest.classification` is `str`; `personal_user()` hardcodes `role="admin"` enabling unreviewed `L0_PUBLIC` self-approval (`BE-M-28`).
- **How to Fix It (Production-Ready Implementation):**
  1. **HTTP `Origin` Enforcement & `widget_security.py` Fixes (`Contract 3`, `BE-B-05`)**:
     - In `create_visitor_session`: read `http_origin = request.headers.get("origin")`. If missing or `normalize_exact_origin(http_origin) != parent_origin`, reject with `HTTP 403 ("Origin header missing or does not match parent_origin")`. (Also document that non-browser script bots forging `Origin` require optional CAPTCHA/signed server-side widget init tokens when enabled.)
     - In `normalize_origin_rule`: reject plain `http://` unless `is_dev` is `True` (`ValueError("Production widget origins must use https://")`).
     - In `is_origin_allowed`: if `is_localhost_origin(normalized)`: return `False` if `not allow_localhost_dev`; if `any(r.get("is_dev") and r.get("is_enabled", True) for r in origin_rules)`, require matching one of those explicit dev rules instead of auto-returning `True` for all localhost ports!
     - In `build_frame_ancestors_csp`: when `allow_localhost_dev=True` (and no explicit dev rules narrow it), add `http://localhost:* https://localhost:* http://127.0.0.1:* https://127.0.0.1:* http://[::1]:* https://[::1]:*`.
  2. **Preview Host Check, Single-Font Diet, Dynamic `img-src` & Immutable Versioned SRI (`Contract 3`, `BE-M-10`, `BE-N-04`, `BE-N-11`)**:
     - In `serve_preview_iframe`: parse `fe_host = (urlsplit(settings.frontend_base_url).hostname or "").lower()` (never substring `"localhost" in ...`).
     - In `_render_frame_html`: map `font_family` to its single Google Fonts CSS query (`inter`, `plus_jakarta_sans`, `dm_sans`, `roboto`) and omit `<link>` tags entirely for `system`, `georgia`, and `mono`.
     - In `build_widget_iframe_csp(..., api_origin, extra_img_origins)`: build `img-src` dynamically as `'self'` + normalized `settings.public_api_base_url` (for `wta_*` opaque proxy URLs) + exact `https://host[:port]` origins extracted from validated `appearance.avatar_url` and `appearance.logo_url` (removing `https:` and `data:`), and avoid inline `style=""` attributes in `widget.js` so `style-src 'self'` can be enforced.
     - Cache `_load_static_file()` bytes, ETag, and SRI digest (`sha384-<base64>`) via `@lru_cache` (or `mtime`-keyed cache); add versioned immutable routes **`GET /widget/v1/{version_hash}/loader.js`**, `widget.js`, `widget.css` *(Proposed New)* with `Cache-Control: public, max-age=31536000, immutable`, and emit `integrity="sha384-..." crossorigin="anonymous"` in `widgets.py:_build_integration_payload()`.
     - Change unavailable `serve_widget_iframe` HTTP status from `200` to `404` (if missing) / `403` (if disabled/revoked) (`BE-N-11`).
  3. **Widget & Classification Authz (`BE-M-28`)**:
     - Enforce `authorize(principal, "widget:publish", ...)` in `enable_widget`, `disable_widget`, `revoke_widget`, `delete_widget`, and origin mutations; guard `isinstance(r.get("draft_config"), dict)` in `list_widgets`.
     - Type `ClassificationUpdateRequest.classification: Literal["L0_PUBLIC", "L1_INTERNAL", "L2_CONFIDENTIAL"]` and enforce an explicit secondary confirmation / organization publisher-vs-owner separation check before setting `public_approved=True` (in multi-user orgs, disallow `owner_id == principal_id` self-approval when org mode is active; in personal workspace require explicit `confirm_public_exposure: bool = True` + clean DLP screening status `'passed'`).
- **Post-Fix Effect:** Origin spoofing in browsers is blocked; localhost dev mode respects explicit port allowlists; iframe CSP eliminates wildcard `img-src https: data:` and 4-font bloat; widget embeds get SRI protection.
- **Cross-Layer Dependencies:** `FE-M-LDR1`, `FE-M-LDR6`, `FE-M-WGT*`, `DB-M-05`.
- **Verified References:**
  - https://cheatsheetseries.owasp.org/cheatsheets/Content_Security_Policy_Cheat_Sheet.html
  - https://developer.mozilla.org/en-US/docs/Web/Security/Subresource_Integrity

---

### Step BE-15: [BE-M-11, BE-M-12, BE-M-13] Add `POST /v1/widget/sessions/current/rewind`, Progressive Sliding-Window DLP SSE & Consolidated Live Reauth
- **Severity:** Major
- **Global Phase:** Phase 4
- **Original Review Reference(s):** `BE-M-11`, `BE-M-12`, `BE-M-13` (`backend_code_review.md` Sections 1, 3.3, 3.6, 5.2)
- **Affected File(s) & Line(s):**
  - `backend/api/routes/widget_public.py:488-493,552-786`
  - `backend/api/routes/documents.py:233-244` (`bulk_delete_documents` `Idempotency-Key`)
  - `backend/services/rag_service.py:1100-1268` (`iter_rag_answer_chunks`)
  - `backend/db/widget_repository.py` (1-query reauth + `rewind_session_messages`)
- **What Needs to Be Fixed:**
  1. Widget `Retry`/`Edit` (`FE-B6`) has no server rewind endpoint, causing duplicated user messages on retry and reload divergence.
  2. `iter_rag_answer_chunks()` buffers the entire Gemini response before emitting a single `token` event (proxy idle timeouts, zero client disconnect cancellation), and `_stream()` has no `except Exception` fallback (`BE-M-11`).
  3. `Idempotency-Key` silently truncates at 128 chars on widget messages and lacks length/charset validation on `bulk-delete`; widget replay skips `show_images`, `active_release_id`, and `security_epoch` checks (`BE-M-12`).
  4. `_reauthorize_live` runs `resolve_valid_session` + `get_active_widget_document_ids` 3 extra times per turn (`10+` queries/message), and `create_visitor_session` hardcodes `fwd_parts[-1]` (`BE-M-13`).
- **How to Fix It (Production-Ready Implementation):**
  1. **Add Widget Rewind Endpoint (`Contract 3`, `FE-B6`)**:
     - Add `WidgetRewindRequest(BaseModel)` with `model_config = ConfigDict(extra="forbid")`, `from_ordinal: int = Field(ge=0, le=10000)`, `include_ordinal: bool = False`.
     - Add **`POST /v1/widget/sessions/current/rewind`** *(Proposed New)* in `widget_public.py`: validates `_require_valid_session(x_widget_session)`, rate-limits under `widget_public`, calls `widget_repository.rewind_session_messages(thread_id=bundle["thread_id"], from_ordinal=body.from_ordinal, include_ordinal=body.include_ordinal)` scoped strictly to `source='widget'`, and returns `{"status": "rewound", "deleted_count": count, "next_ordinal": next_ord}`.
  2. **Progressive Sliding-Window DLP SSE Streaming (`Contract 3`, `BE-M-11`)**:
     - In `rag_service.iter_rag_answer_chunks()`:
       - Emit `progress` / SSE `: ping\n\n` keepalive every `10s` during retrieval and LLM latency.
       - Stream tokens from `model_obj.stream(prompt)` into a `buffer: str` with a **160-character trailing holdback window**:
         - If `"-----BEGIN"` appears anywhere in `buffer`, abort stream immediately with `error` (`SAFE_BLOCK_MESSAGE`).
         - Whenever `len(buffer) > 160` and the prefix `safe_head = buffer[:-160]` ends on whitespace/punctuation (or max `240` chars), run `validate_output_text(safe_head, public_channel=public_channel)` — if blocked, abort immediately without flushing; otherwise flush `safe_head` as a `token` event (`buffer = buffer[-160:]`).
       - At stream end, validate the full accumulated `full_answer` before yielding `done` (if blocked, emit `error` so client discards partial stream).
       - Accept an `is_disconnected: Callable[[], bool]` callback (`anyio.from_thread.run(request.is_disconnected)` or cancellation event) checked between chunks so client disconnect cancels generation immediately.
     - Wrap `send_visitor_message._stream()` in `except Exception:` (logging server-side and yielding `_sse_event("error", {"detail": "The assistant encountered an error. Please retry."})`).
  3. **Consolidated Reauth & Strict `Idempotency-Key` (`BE-M-12`, `BE-M-13`)**:
     - Validate `Idempotency-Key` on both `widget_public.py` and `documents.py` with `^[A-Za-z0-9_.:-]{8,128}$` (HTTP `422` if > 128 chars or invalid chars — never silently truncate!).
     - Include `active_release_id`, `security_epoch`, and `show_images` in `idem_hash` (`request_payload_hash(...)`) so config/release changes never replay stale media or permissions.
     - Replace `fwd_parts[-1]` in `create_visitor_session` with `client_identifier(..., trusted_proxy_hops=settings.trusted_proxy_hops)`.
     - Replace `_reauthorize_live` double-call pattern with a single 1-query DB check (`widget_repository.check_session_and_docs_live(token_hash, widget_id, initial_release_id, initial_epoch, initial_doc_ids)` *(Proposed New)*).
- **Post-Fix Effect:** True incremental SSE streaming without leaking secrets/PII; widget `Retry` and `Edit` stay consistent with Postgres; 60%+ reduction in DB round trips per visitor turn.
- **Cross-Layer Dependencies:** `FE-B6`, `FE-M-WJS1`, `FE-M-WJS2`, `DB-N-13`.
- **Verified References:**
  - https://fastapi.tiangolo.com/advanced/custom-response/
  - https://developer.mozilla.org/en-US/docs/Web/API/Server-sent_events

---

### Step BE-16: [BE-M-14] Harden Outbound HTTP (`oEmbed`, `restore_original_to_local`, `_download_asset_bytes`) Against SSRF & Unbounded Downloads
- **Severity:** Major
- **Global Phase:** Phase 4
- **Original Review Reference(s):** `BE-M-14` (`backend_code_review.md` Sections 1, 3.3, 5.2)
- **Affected File(s) & Line(s):**
  - `backend/api/routes/documents.py:40-52` (`_fetch_youtube_title`)
  - `backend/services/storage.py:97-110` (`restore_original_to_local`)
  - `backend/services/asset_enrichment.py:76-78` (`_download_asset_bytes`)
- **What Needs to Be Fixed:**
  1. `_fetch_youtube_title` uses blocking stdlib `urllib.request.urlopen` which follows HTTP redirects automatically and reads unbounded response bytes into `json.loads`.
  2. `restore_original_to_local` (`urllib.request.urlopen`) and `asset_enrichment._download_asset_bytes` (`httpx.get`) follow redirects and read unbounded bytes into disk/RAM.
- **How to Fix It (Production-Ready Implementation):**
  1. **Shared bounded outbound helper (`safe_stream_get_bytes` / `safe_stream_to_file`)** using `httpx.Client(follow_redirects=False, timeout=...)`:
     - Validate URL scheme (`https://` only) and allowed hostnames (`{"www.youtube.com"}` for oEmbed; `{ "api.cloudinary.com", "res.cloudinary.com" }` for Cloudinary restores/asset downloads).
     - Stream response via `client.stream("GET", url)` and abort immediately if `Content-Length` or cumulative read bytes exceed the cap (`64 KiB` for oEmbed JSON; `settings.max_asset_bytes` for assets; `settings.max_raw_split_bytes` for original file restores).
- **Post-Fix Effect:** Redirect-based SSRF and memory/disk exhaustion via tampered or compromised remote endpoints are blocked.
- **Cross-Layer Dependencies:** None.
- **Verified References:**
  - https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html

---

### Phase 5: RAG Provenance, Cost/DLP, Batch Endpoints & Query Hygiene

---

### Step BE-17: [BE-B-06, BE-M-21] Enforce Server-Authoritative `source_provenance` (`provenance_token`), `memory_only` Propagation & Error-Turn Retention
- **Severity:** Blocker
- **Global Phase:** Phase 5
- **Original Review Reference(s):** `BE-B-06`, `BE-M-21`; unnumbered note on `backend/api/routes/query.py:13-30` (`backend_code_review.md` Sections 1, 3.2, 3.4, 5.2; `SPEC.md Contract 5`)
- **Affected File(s) & Line(s):**
  - `backend/api/schemas.py:130-198` (`ChatMessageCreate`, `ChatMessageUpdate`, `SourceChunk`, `AnswerResponse`)
  - `backend/api/routes/chats.py:42-81,113-150` (`get_thread`, `append_message`, `update_message`)
  - `backend/api/routes/query.py:13-48` (`retrieve_endpoint`, `answer_endpoint`)
  - `backend/core/security.py` (`sign_provenance_token`, `verify_provenance_token` *(Proposed New)*)
  - `backend/core/policy.py:276-351` (`is_message_provenance_authorized`)
  - `backend/db/repository.py:981-1075` (`append_chat_message`, `update_chat_message`)
  - `backend/services/rag_service.py:993,1005,1073-1081,1190,1199`
- **What Needs to Be Fixed:**
  1. `ChatMessageCreate` and `ChatMessageUpdate` accept unbounded `list[dict]` for `sources`, `assets`, and `source_provenance` (megabyte JSONB DoS).
  2. `append_chat_message` sets `provenance_verified=bool(prov)` straight from caller input; `update_chat_message` mutates `content`/`sources` while leaving old `source_provenance` and `provenance_verified=true` intact; `get_thread` uses `strict_missing=False` and skips checks when `prov_doc_ids` is empty (`BE-B-06`).
  3. `rag_service.py` emits `source_provenance=[]` for `intent="memory_only"` (retaining revoked-doc summaries forever) and stamps `[{"kind": "no_source"}]` on visual-asset fallback (`BE-M-21`).
  4. `POST /v1/retrieve` needs `source_provenance` + `provenance_token` parity with `/v1/answers` (`Contract 5`), and assistant error turns (`content == ""`, `error != ""`) must survive `strict_missing=True` filtering (`Contract 5`).
- **How to Fix It (Production-Ready Implementation):**
  1. **Strict Pydantic Payload Models (`backend/api/schemas.py`)**:
     - Replace `list[dict]` with bounded `SourceChunkRef` / `AssetRef` / `ProvenanceRef` models (`ConfigDict(extra="forbid")`, string max lengths, `max_length=50` on list fields).
     - Add `provenance_token: str = Field(default="", max_length=2048)` to `ChatMessageCreate`, `AnswerResponse`, and new `RetrieveResponse` (`{sources: list[SourceChunk], source_provenance: list[ProvenanceRef], provenance_token: str}`) *(Contract 5)*.
  2. **HMAC-Signed `provenance_token` (`backend/core/security.py`, `query.py`, `chats.py`, `repository.py`)**:
     - `sign_provenance_token(owner_id, thread_id, content_sha256, source_provenance, secret, ttl_sec=300)` signs a compact JWT/HMAC payload (`k="prov_v1"`).
     - Both `POST /v1/answers` and `POST /v1/retrieve` compute `source_provenance` server-side and return `provenance_token`.
     - `POST /v1/chats/{thread_id}/messages` verifies `body.provenance_token` against `(user.user_id, thread_id, sha256(body.content), ...)` — setting `provenance_verified=True` and persisting the token's `source_provenance` **only** on valid verification; otherwise storing `source_provenance=[]`, `provenance_verified=False`.
     - `PATCH /v1/chats/{thread_id}/messages/{message_id}` clears `source_provenance=[]`, `provenance_verified=False` whenever `content` or `sources` is updated.
  3. **Propagate `memory_only` & Visual Provenance + Preserve Error Turns (`rag_service.py`, `policy.py`, `chats.py`)**:
     - For `intent="memory_only"` turns, compute `source_provenance` as the merged set of prior turns' `source_provenance` entries in `recent_messages` (fetching `authorized_doc_versions` for those IDs).
     - In visual-asset fallbacks (`rag_service.py:993, 1005, 1190, 1199`), build `source_provenance` from the matched `fallback_assets` document IDs + versions (`build_source_provenance_from_assets(fallback_assets)`) instead of `[{"kind": "no_source"}]`.
     - In `core/policy.py:is_message_provenance_authorized()` (`L291-L297`): if `role == "assistant"` and `(message.get("error") or "").strip()` and `message.get("mode") in {"answers", "retrieve"}` and `not (message.get("content") or "").strip()`, return `True` so assistant error turns survive `strict_missing=True`!
     - In `chats.py:get_thread()`: always run `filter_authorized_history(messages, auth_versions, strict_missing=True)` (after backfilling legacy rows).
- **Post-Fix Effect:** Clients cannot stuff arbitrary JSONB or forge `provenance_verified=true`; revoking a document hides both direct answers, visual fallbacks, and follow-up `memory_only` summaries while preserving assistant error bubbles.
- **Cross-Layer Dependencies:** `DB-M-10`, `FE` (`api_client.py` & `state.py` forwarding `provenance_token` from `/v1/answers` & `/v1/retrieve` to `append_message`).
- **Verified References:**
  - https://docs.pydantic.dev/latest/concepts/models/#extra-data

---

### Step BE-18: [BE-B-09, BE-M-19, BE-M-20, BE-M-22, BE-N-05] Route Vision Through `llm_by_name()`, Enforce Kill-Switch, Consolidate Retries, Escape `<document_text>` & Expand DLP
- **Severity:** Blocker
- **Global Phase:** Phase 5
- **Original Review Reference(s):** `BE-B-09`, `BE-M-19`, `BE-M-20`, `BE-M-22`, `BE-N-05`; unnumbered `/v1/retrieve` kill-switch note (`backend_code_review.md` Sections 1, 3.4, 4, 5.1, 5.2)
- **Affected File(s) & Line(s):**
  - `backend/services/asset_describer.py:203-221` (`_describe_with_gemini`)
  - `backend/services/models.py:30-55` (`llm_by_name`)
  - `backend/api/routes/query.py:13-30` (`retrieve_endpoint`)
  - `backend/rag_pipeline/Augmentation.py:11-36` (`_DELIMITER_TAG_RE`, `create_llm`)
  - `backend/services/glossary_extractor.py:251,328-334`
  - `backend/services/rag_service.py:576-655,860-905,1036,1235`
  - `backend/core/output_guard.py:25-46,152-182`
  - `backend/api/routes/widget_public.py:727`
- **What Needs to Be Fixed:**
  1. `_describe_with_gemini()` instantiates `ChatGoogleGenerativeAI(...)` directly with no `timeout` and bypasses `services.models.llm_by_name()`, so `GENERATION_KILL_SWITCH` and `ALLOWED_LLM_MODELS` do not stop Vision spend (`BE-B-09`). `retrieve_endpoint` also runs LLM query rewriting without checking `GENERATION_KILL_SWITCH`.
  2. `models.llm_by_name()` sets `max_retries=2` (3 attempts) inside `_invoke_llm_with_resilience()` (3 attempts) = up to 9 HTTP calls per model holding semaphores for minutes; `create_llm()` uses `max_output_tokens=4096` even for tiny JSON query rewrites; `retrieve_chunks` runs up to 4 embeds/searches + 80-item CrossEncoder (`BE-M-22`).
  3. `glossary_extractor.py` wraps untrusted text in `<document_text>`, omitted from `_DELIMITER_TAG_RE` (`BE-M-20`).
  4. `output_guard.py` misses `hf_`, `sb_secret_`, `sbp_`, GCP `"private_key"`, `SG.`, short DB passwords, and base64-encoded secrets, skips Studio PII redaction, and omits `tenant_id`/`principal_hash`/`resource_id`/`request_id` on `output_dlp_blocked` (`BE-M-19`).
  5. `widget_public.py:727` runs `validate_output_text()` twice on non-streaming responses; `iter_rag_answer_chunks` runs `sanitize_public_sources()` even when `public_channel=False` (`BE-N-05`).
- **How to Fix It (Production-Ready Implementation):**
  1. **Unified LLM Factory (`services/models.py`, `Augmentation.py`, `asset_describer.py`, `query.py`)**:
     - Parameterize `create_llm(model, *, max_output_tokens: int = 4096)` and `llm_by_name(model_name: str, *, max_output_tokens: int = 4096, timeout: int = 60, max_retries: int = 0)`.
     - Set `max_retries=0` on `ChatGoogleGenerativeAI` so `_invoke_llm_with_resilience` (max 2 retries + 1 fallback) is the sole retry owner (`BE-M-22`), and pass `max_output_tokens=256` for query rewrite / `1500` for Vision / `2048` for widget answers.
     - Route `_describe_with_gemini()` through `services.models.llm_by_name(model_name, max_output_tokens=1500, timeout=60, max_retries=0)` (`BE-B-09`).
     - In `query.py:retrieve_endpoint` / `rag_service.load_and_prepare_context`: if `get_settings().generation_kill_switch`, skip LLM query rewrite cleanly (fall back to deterministic normalized `body.question`).
  2. **Prompt Delimiter & Output DLP Hardening (`Augmentation.py`, `output_guard.py`, `widget_public.py`)**:
     - Expand `_DELIMITER_TAG_RE` in `Augmentation.py` to include `document_text` and `instructions`, and neutralize leading role lines (`(?im)^(system|assistant|developer)\s*:`).
     - Expand `_SECRET_PATTERNS` in `output_guard.py` (`hf_[A-Za-z0-9]{20,}`, `sb_secret_[A-Za-z0-9_\-]{16,}`, `sbp_[0-9a-f]{32,}`, `SG\.[A-Za-z0-9_\-]{16,}\.[A-Za-z0-9_\-]{16,}`, `-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----` / `"private_key"\s*:`, URL passwords `>= 8` chars, and base64-decoded inspection on `>= 40`-char base64 strings).
     - Pass `audit_context` (`tenant_id`, `principal_hash`, `resource_id`) into `validate_output_text(..., audit_context=...)`; add configurable `STUDIO_REDACT_PII` setting; remove duplicate `validate_output_text()` call in `widget_public.py:727` (`run_rag_answer` already runs it) and gate `sanitize_public_sources()` behind `if public_channel` (`BE-N-05`).
- **Post-Fix Effect:** `GENERATION_KILL_SWITCH` and `ALLOWED_LLM_MODELS` govern 100% of Gemini calls; retry storms are capped at <= 3 HTTP calls; `<document_text>` injection and modern token leaks are blocked.
- **Cross-Layer Dependencies:** `DB-M-06` (retrieval query count reduction).
- **Verified References:**
  - https://python.langchain.com/docs/integrations/chat/google_generative_ai/

---

### Step BE-19: [BE-M-17] Strip Internal DB/Storage/Chunk Fields Across API Responses & Add Frontend Batch Endpoints
- **Severity:** Major
- **Global Phase:** Phase 5
- **Original Review Reference(s):** `BE-M-17`; unnumbered `query.py` metadata leak note (`backend_code_review.md` Sections 1, 3.3, 3.4; `SPEC.md Contracts 5, 6`)
- **Affected File(s) & Line(s):**
  - `backend/api/routes/documents.py:378-390,441-481,643-746,795-802`
  - `backend/api/routes/jobs.py:16-34`
  - `backend/api/routes/query.py:13-30`
  - `backend/api/routes/chats.py` (`POST /v1/chats/cleanup-empty` *(Proposed New)*)
  - `backend/db/repository.py:260-278`
- **What Needs to Be Fixed:**
  1. `/v1/documents/{id}`, `/preview-url`, `/retrieval`, `/classification`, `/restore`, `/permanent`, and `/v1/jobs/{id}` expose raw `source_ref` server filesystem paths, `owner_id`, `tenant_id`, `cloud_public_id`, `storage_parts`, raw `storage_cleanup` counters, and `jobs.*` DB columns (`BE-M-17`).
  2. `POST /v1/retrieve` returns raw chunk `metadata` (`text_as_html` and internal extraction keys) (`Contract 5`).
  3. Frontend performs serial `PATCH` loops for bulk document classification (`FE-M-WS3`) and serial `DELETE` loops for empty chat threads (`FE-M-ST5`) (`Contract 6`).
- **How to Fix It (Production-Ready Implementation):**
  1. **Explicit Response DTO Serializers (`documents.py`, `jobs.py`, `query.py`)**:
     - Add `_serialize_document(row)` omitting `source_ref`, `owner_id`, `tenant_id`, `cloud_public_id`, and `storage_parts` (exposing safe `storage_mode` and `part_count` only); omit `cloud_public_id` from `/preview-url` and `/v1/jobs/{id}`; return only `{"status": ..., "document_id": ..., "deletion_job_id": ..., "deleted_chunks": ...}` on `/permanent` (dropping `**storage_cleanup`).
     - In `query.py:retrieve_endpoint` (`Contract 5`), project `SourceChunk.metadata` through `_sanitize_studio_chunk_metadata()` retaining only safe display keys (`source`, `page`, `pages`, `section`, `subsection`, `start`, `end`, `content_type`, `asset_id`, `asset_type`, `title`, `part`, `page_range`).
  2. **Add Frontend Batch Endpoints (`Contract 6`)**:
     - **`PATCH /v1/documents/bulk-classification`** *(Proposed New in `documents.py`)*: accepts `BulkClassificationRequest(document_ids: list[UUID] (1..200), classification: Literal[...], public_approved: bool = False, confirm_public_exposure: bool = False)` (`ConfigDict(extra="forbid")`), evaluates `authorize()` + DLP screening status, updates in one deterministic `ORDER BY id ASC` SQL transaction, invalidates `fetch_cache`, and emits one audit event.
     - **`POST /v1/chats/cleanup-empty`** *(Proposed New in `chats.py`)*: accepts optional `exclude_thread_id: UUID | None = None`, deletes owner's `source='studio'` threads having zero rows in `chat_messages` (older than 30s grace window) in a single SQL statement, and invalidates `("chats", user.user_id)`.
- **Post-Fix Effect:** Internal server paths, Cloudinary keys, and raw DB columns never leave the API; Frontend eliminates N-round-trip serial loops on bulk classification and thread cleanup.
- **Cross-Layer Dependencies:** `FE-M-WS3`, `FE-M-ST5`, `DB-M-06`.
- **Verified References:**
  - https://docs.pydantic.dev/latest/concepts/config/

---

### Phase 6: Readiness Probe & Remaining Hygiene Nits

---

### Step BE-20: [BE-N-01, BE-N-07, BE-N-08, BE-N-12] Unauthenticated `/health/ready` Probe & Remaining Backend Hygiene Nits
- **Severity:** Nit
- **Global Phase:** Phase 6
- **Original Review Reference(s):** `BE-N-01`, `BE-N-07`, `BE-N-08`, `BE-N-12` (`backend_code_review.md` Sections 1, 3.4, 5.1, 5.2; `SPEC.md Contract 6`)
- **Affected File(s) & Line(s):**
  - `backend/api/routes/health.py:15-49`
  - `backend/api/dependencies.py:28-44`
  - `backend/services/asset_extractor.py:335`
  - `backend/rag_pipeline/Augmentation.py:10`
  - `backend/rag_pipeline/DataLoading.py:460`
  - `backend/services/reranker.py:14-47,83`
  - `backend/services/models.py:7`
  - `backend/services/bm25_search.py:18`
  - `backend/rag_pipeline/Indexing.py:38,147`
  - `backend/core/widget_config.py:165`
- **What Needs to Be Fixed:**
  1. `/health/ready` requires Bearer JWT (`401` to LB/Kubernetes probes), spawns a 4th Redis client, and checks only `SELECT 1 FROM schema_migrations LIMIT 1` (`Contract 6`, `DB-M-17`).
  2. `dependencies.py:28-44` lazy-initializes semaphores without a `threading.Lock` and does not clear them on `clear_settings_cache()` (`BE-N-01`).
  3. Dead `before = 0` (`asset_extractor.py:335`), dead `_JSON_BLOCK_RE` (`Augmentation.py:10`), and raw exception `print()` (`DataLoading.py:460`) (`BE-N-07`).
  4. `_reranker_unavailable` latches permanently after one transient error (`reranker.py:14-47`) (`BE-N-08`).
  5. BM25 tokenizer covers Latin/Devanagari only (`bm25_search.py:18`); any text containing `#` routes through `partition_md` (`Indexing.py:147`); `YouTubeTranscriptApi().fetch()` has no timeout or length cap (`Indexing.py:38`); `WidgetConfig` lacks `extra="forbid"` (`widget_config.py:165`) (`BE-N-12`).
- **How to Fix It (Production-Ready Implementation):**
  1. **Unauthenticated `/health/ready` (`backend/api/routes/health.py`, `Contract 6`)**:
     - Remove `dependencies=protected` from `/health/ready`, reuse the shared `redis-broker` pool instead of a 4th `Redis.from_url`, verify expected migration count/sync (`schema_migrations`), and return minimal `{"status": "ready"}` or HTTP `503 {"status": "unavailable"}` (no internal topology strings).
  2. **Hygiene Fixes (`BE-N-01`, `BE-N-07`, `BE-N-08`, `BE-N-12`)**:
     - Guard `_get_*_slots()` in `dependencies.py` with a module `Lock` and register `reset_concurrency_slots()` alongside `clear_settings_cache()`.
     - Remove `before = 0` and `_JSON_BLOCK_RE`; replace `print(...)` in `DataLoading.py` with `logger.warning("Docling single-pass failed (%s); falling back to Unstructured", type(exc).__name__)`.
     - Replace boolean `_reranker_unavailable` with `_reranker_retry_after: float` (`60s` cooldown) and keep CPU locks documented.
     - In `bm25_search.py`, broaden `_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)` (preserving Unicode word tokens across scripts); in `Indexing.py:147`, trigger `partition_md` only when `fmt in {".md", ".markdown"}` or `re.search(r"(?m)^#{1,6}\s+\S", text)` (not any `#` like `Issue #12`); wrap `YouTubeTranscriptApi().fetch()` with a `15s` timeout + `500_000`-char ceiling; add `model_config = ConfigDict(extra="forbid")` to `AppearanceConfig`, `LayoutConfig`, `BehaviorConfig`, and `WidgetConfig`.
- **Post-Fix Effect:** Load balancers/Kubernetes can probe `/health/ready`; transient reranker or YouTube hiccups recover cleanly; Markdown routing avoids false positives on `#` symbols.
- **Cross-Layer Dependencies:** `DB-M-17`, `BE-02`.
- **Verified References:**
  - https://fastapi.tiangolo.com/tutorial/handling-errors/
  - https://docs.pydantic.dev/latest/concepts/config/

---

## 5. Verification & Rollout Checklist

Run the following verification gates in staging/CI after implementing Steps `BE-01`–`BE-20` (after Phase 1 DB migrations `016`/`017` are applied):

1. **Git Hygiene & Supply Chain:**
   - `pip-audit -r backend/requirements.lock` exits `0` with zero HIGH/CRITICAL CVEs.
   - `ruff check --select E,F,S --ignore S101 backend` exits `0`.
   - `hadolint backend/Dockerfile` and `trivy fs --exit-code 1 --severity HIGH,CRITICAL .` pass cleanly.
2. **Compose & Trust-Boundary Verification (`BE-01`, `BE-02`, `BE-07`):**
   - `docker compose config` confirms `worker` and `dispatcher` mount zero `GOOGLE_API_KEY`, `SUPABASE_JWT_SECRET`, `WIDGET_HMAC_SECRET`, or `postgres` owner DSNs; `/models` is `:ro` on all runtime services; `redis-broker` ACL rejects `worker_ingest` writes to `enrich`.
   - Booting with `ENVIRONMENT=production` and blank `WIDGET_HMAC_SECRET` or empty `ALLOWED_LLM_MODELS` fails fast at startup (`exit != 0`).
3. **CI & Automated Regression Suite (`BE-03`–`BE-20`):**
   - Full `pytest` suite (`backend/tests/`) passes against live `postgres` (`pgvector`) and `redis` service containers with `RATE_LIMIT_BACKEND=redis`:
     - Cross-resource v2 HMAC replay (`asset` sig on `/file`) returns `403`.
     - Spoofed `ZipInfo.file_size` ZIP bomb aborts mid-stream without OOM (`422 ARCHIVE_LIMIT_EXCEEDED`).
     - `POST /v1/widget/public/{id}/sessions` with mismatched/missing `Origin` header returns `403`.
     - `POST /v1/widget/sessions/current/rewind` deletes target ordinal+ without duplicating user bubbles.
     - `POST /v1/chats/{id}/messages` with forged `source_provenance` (no valid `provenance_token`) records `provenance_verified=false`, while valid tokens from `/v1/answers` and `/v1/retrieve` verify `true`.
     - `GENERATION_KILL_SWITCH=true` blocks `_describe_with_gemini()`, `/v1/answers`, and LLM query rewriting on `/v1/retrieve`.
     - Multi-replica `widget_cache.invalidate()` and worker `fetch_cache.invalidate_namespace()` propagate immediately via Redis.
4. **Live Smoke Checks:**
   - `GET /health/live` -> `200 {"status": "alive"}` (unauthenticated).
   - `GET /health/ready` -> `200 {"status": "ready"}` (unauthenticated, verified DB + migrations + `redis-broker`).
   - Browser auth flow verifies `rag_session` (`HttpOnly`, `Path=/`), `rag_refresh` (`HttpOnly`, `Path=/v1/auth/refresh`), and `rag_csrf` cookies work end-to-end with zero tokens in `localStorage`.
