# RAG Studio Backend

Self-contained **FastAPI + Celery + PostgreSQL (`pgvector`)** backend for RAG Studio. It handles Supabase authentication, tiered token-bucket rate limiting, durable file/YouTube ingestion, Cloudinary original storage, vector retrieval, conversational query rewriting, and persistent chat history.

For the full repository overview, see [../README.md](../README.md). For the web UI, see [../frontend/README.md](../frontend/README.md).

---

## Architecture & Folder Layout

All imports inside `backend/` are relative to `backend/` (with `PYTHONPATH=/app` inside Docker), so this folder can be deployed on its own.

| Path | Responsibility |
| --- | --- |
| `api/app.py` | FastAPI app factory (`create_app`), CORS, middleware, router registration |
| `api/dependencies.py` | `current_user`, `raw_bearer_token`, and separate `retrieve`/`answer` concurrency semaphores |
| `api/schemas.py` | Pydantic request/response contracts |
| `api/routes/` | Route handlers: `health.py`, `auth.py`, `documents.py`, `jobs.py`, `query.py`, `chats.py` |
| `core/config.py` | `load_env_file()` (`.env`) and typed `Settings.from_env()` |
| `core/auth.py` | Supabase JWT verification (`ES256`/`RS256` via cached `PyJWKClient`, optional `HS256` secret) |
| `core/rate_limiter.py` | `TokenBucketRateLimitMiddleware`, `RedisTokenBucket` (Lua), `InMemoryTokenBucket` fallback |
| `core/security.py` | `client_identifier()` IP extraction honoring `TRUST_PROXY_HEADERS` |
| `db/migrate.py` | Advisory-locked (`pg_advisory_xact_lock(7342851)`) SQL migration runner |
| `db/pool.py` | PostgreSQL connection pool |
| `db/repository.py` | Owner-scoped SQL repository for documents, jobs, chunks, and chats |
| `db/migrations/` | `001_initial.sql` (schema, `pgvector` HNSW, RLS), `002_chat_pin.sql` (`is_pinned` + index) |
| `rag_pipeline/` | `DataLoading.py`, `Indexing.py`, `Augmentation.py`, `Generation.py` |
| `services/storage.py` | Atomic local staging, Cloudinary upload/resume/delete, signed preview URLs |
| `services/models.py` | Embedding model (`all-MiniLM-L6-v2` + `embedding_lock`) and Gemini LLM factory |
| `workers/` | `celery_app.py`, `dispatcher.py` (transactional outbox), `ingestion.py` (Celery task) |
| `tests/` | `test_backend.py`, `test_data_loading.py`, `test_backend_integration.py` |
| `docs/` | Detailed internal docs (`API.md`, `ARCHITECTURE.md`, `DATA_LOADING.md`, `OPERATIONS.md`) |

---

## Services (`compose.yaml`)

The Docker stack runs on a shared non-root image (`python:3.12-slim`, CPU-only `torch`/`torchvision`, user `rag` UID `10001`):

| Service | Command | Port | Notes |
| --- | --- | --- | --- |
| `redis` | `redis-server --appendonly yes` | Internal `6379` | `redis:7-alpine`, healthcheck `redis-cli ping` |
| `migrate` | `python -m db.migrate` | — | One-shot (`restart: "no"`); applies SQL migrations before app services start |
| `api` | `uvicorn api.app:app --host 0.0.0.0 --port 8000` | `127.0.0.1:8000` | FastAPI HTTP server |
| `dispatcher` | `python -m workers.dispatcher` | — | Polls PostgreSQL every 5s, reclaims stale jobs, enqueues `rag.ingest` |
| `worker` | `celery -A workers.celery_app:celery_app worker --loglevel=INFO --concurrency=1` | — | Runs document/YouTube parsing, chunking, and CPU embedding |

Shared volumes: `uploads:/storage`, `models:/models` (`HF_HOME=/models`), `redis:/data`.

---

## Quick Start

```powershell
cd backend
Copy-Item .env.example .env
# Fill in backend/.env before starting

docker compose up --build -d api worker dispatcher
docker compose logs -f api worker dispatcher
```

Check health:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health/live
```

Stop the stack:

```powershell
docker compose down
```

---

## Environment Variables

`core/config.py:load_env_file()` loads `.env` without overriding real process environment variables.

### Credentials / secrets (never commit)

| Variable | Required | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | Yes | Supabase PostgreSQL connection string (port `5432` session pooler or direct — required for Celery advisory locks) |
| `SUPABASE_URL` | Yes | Supabase project URL (`https://<ref>.supabase.co`) used for JWKS & Auth proxy |
| `SUPABASE_ANON_KEY` | Yes | Supabase anon / publishable key |
| `SUPABASE_JWT_SECRET` | Optional | Leave blank for modern `ES256`/`RS256` JWKS projects; set only for legacy `HS256` |
| `GOOGLE_API_KEY` | Yes | Google AI Studio key for Gemini answer generation & query rewriting |
| `CLOUDINARY_URL` | If `STORAGE_BACKEND=cloudinary` | `cloudinary://API_KEY:API_SECRET@CLOUD_NAME` |

### Operational settings

| Variable | Default / Example | Purpose |
| --- | --- | --- |
| `FRONTEND_BASE_URL` | `http://localhost:3000` | Allowed OAuth callback origin |
| `OAUTH_ENABLED_PROVIDERS` | `google,github` | Enabled Supabase OAuth providers |
| `STORAGE_BACKEND` | `cloudinary` | `cloudinary` or `local` |
| `GEMINI_MODEL` | `gemini-2.5-flash` | Gemini model ID (required at runtime by `services/models.py:llm()`) |
| `MAX_UPLOAD_BYTES` | `104857600` (100 MiB) | Maximum upload size |
| `DB_POOL_MIN_SIZE` / `DB_POOL_MAX_SIZE` | `1` / `6` | PostgreSQL pool bounds |
| `RETRIEVE_CONCURRENCY` / `ANSWER_CONCURRENCY` | `4` / `2` | Separate per-route non-blocking semaphore caps |
| `MAX_RETRIEVAL_DISTANCE` | `0.85` | Cosine distance cutoff applied in `/v1/answers` |
| `CHAT_HISTORY_TURNS` | `8` | Recent turns fetched for conversational rewriting & context |
| `TRUST_PROXY_HEADERS` | `false` | Trust `X-Forwarded-For` for rate-limit IP keying |
| `RATE_LIMIT_ENABLED` | `true` | Toggle global token-bucket middleware |
| `RATE_LIMIT_BACKEND` | `redis` (code default `memory`) | `redis` (atomic Lua) or `memory` (bounded LRU fallback) |
| `RATE_LIMIT_DEFAULT_CAPACITY` / `REFILL_PER_SEC` | `60` / `1.0` | General API tier |
| `RATE_LIMIT_EXPENSIVE_CAPACITY` / `REFILL_PER_SEC` | `15` / `0.25` | Uploads, retries, `/v1/retrieve`, `/v1/answers` |
| `RATE_LIMIT_AUTH_CAPACITY` / `REFILL_PER_SEC` | `12` / `0.2` | Auth endpoints (brute-force protection) |
| `RATE_LIMIT_HEALTH_CAPACITY` / `REFILL_PER_SEC` | `120` / `2.0` | Health probes |
| `RATE_LIMIT_MAX_BUCKETS` / `BUCKET_TTL_SEC` | `10000` / `600` | Bounds for in-memory fallback bucket map |

Compose/runtime variables: `REDIS_URL` (`redis://redis:6379/0`), `RAG_STORAGE_DIR` (`/storage`), `PYTHONPATH` (`/app`), `HF_HOME` (`/models`).

---

## HTTP API Interface

Every route passes through `TokenBucketRateLimitMiddleware`. Protected endpoints require `Authorization: Bearer <supabase_access_token>`.

### Health & Auth

| Method | Path | Auth | Tier | Purpose |
| --- | --- | --- | --- | --- |
| `GET` | `/health/live` | None | `health` | Liveness probe (`{"status":"alive"}`) |
| `GET` | `/health/ready` | Bearer | `health` | Checks DB (`schema_migrations`) and Redis `ping()` |
| `GET` | `/v1/auth/config` | None | `default` | Supabase config status, URL, enabled OAuth providers, callback URL |
| `GET` | `/v1/auth/me` | Bearer | `default` | Current authenticated user identity & claims |
| `POST` | `/v1/auth/signup` | None | `auth` | Proxy signup to Supabase Auth (`201`) |
| `POST` | `/v1/auth/login` | None | `auth` | Email/password sign-in |
| `POST` | `/v1/auth/refresh` | None | `auth` | Rotate refresh token and issue new session |
| `POST` | `/v1/auth/logout` | Bearer | `auth` | Revoke local Supabase session |
| `GET` | `/v1/auth/oauth/{provider}/url` | None | `auth` | Build PKCE `S256` OAuth URL (`google` or `github`) |
| `POST` | `/v1/auth/oauth/{provider}/exchange` | None | `auth` | Exchange PKCE `auth_code` + `code_verifier` for session |

### Documents & Jobs

| Method | Path | Auth | Tier | Purpose |
| --- | --- | --- | --- | --- |
| `POST` | `/v1/documents` | Bearer | `expensive` | Upload file (`202`); stages locally & queues ingestion job |
| `POST` | `/v1/documents/youtube` | Bearer | `expensive` | Queue YouTube video (`202`) with oEmbed title |
| `GET` | `/v1/documents` | Bearer | `default` | List documents (`limit`, `offset`, `include_deleted`, `only_deleted`) |
| `GET` | `/v1/documents/{document_id}` | Bearer | `default` | Fetch document status & metadata |
| `GET` | `/v1/documents/{document_id}/preview-url` | Bearer | `default` | Signed Cloudinary URL (`900s`), YouTube embed URL, or local URL |
| `GET` | `/v1/documents/{document_id}/transcript` | Bearer | `default` | Ordered chunks and joined transcript |
| `GET` | `/v1/documents/{document_id}/file` | Bearer | `default` | Stream locally staged original file |
| `PATCH` | `/v1/documents/{document_id}/retrieval` | Bearer | `default` | Enable/disable `retrieval_enabled` for active document |
| `DELETE` | `/v1/documents/{document_id}` | Bearer | `default` | Soft delete to Trash (`retrieval_enabled=false`, fails queued jobs) |
| `POST` | `/v1/documents/{document_id}/restore` | Bearer | `default` | Restore from Trash (re-enables retrieval if `state='ready'`) |
| `DELETE` | `/v1/documents/{document_id}/permanent` | Bearer | `default` | Hard delete chunks, jobs, document (needs Trash unless `?force=true`) + storage purge |
| `GET` | `/v1/jobs/{job_id}` | Bearer | `default` | Fetch job state, stage, progress, and error |
| `POST` | `/v1/jobs/{job_id}/retry` | Bearer | `expensive` | Re-queue failed job (`202`, resets `attempts=0`) |

### RAG Query & Chats

| Method | Path | Auth | Tier | Purpose |
| --- | --- | --- | --- | --- |
| `POST` | `/v1/retrieve` | Bearer | `expensive` | Top-`k` vector search (`apply_cutoff=False`), gated by `retrieve` semaphore |
| `POST` | `/v1/answers` | Bearer | `expensive` | Conversational RAG (rewrite + intent routing + cutoff `0.85` + Gemini), gated by `answer` semaphore |
| `GET` | `/v1/chats` | Bearer | `default` | List threads (`is_pinned DESC, updated_at DESC`) |
| `POST` | `/v1/chats` | Bearer | `default` | Create thread (`201`) |
| `GET` | `/v1/chats/{thread_id}` | Bearer | `default` | Fetch thread metadata + ordered messages |
| `PATCH` | `/v1/chats/{thread_id}` | Bearer | `default` | Update `title` and/or `is_pinned` |
| `POST` | `/v1/chats/{thread_id}/duplicate` | Bearer | `default` | Clone thread & messages (`is_pinned=false`, `201`) |
| `DELETE` | `/v1/chats/{thread_id}` | Bearer | `default` | Permanently delete thread & cascaded messages |
| `POST` | `/v1/chats/{thread_id}/messages` | Bearer | `default` | Append message with monotonic `ordinal` and optional `auto_title` (`201`) |
| `PATCH` | `/v1/chats/{thread_id}/messages/{message_id}` | Bearer | `default` | Update `content`, `feedback`, `error`, or `sources` |
| `POST` | `/v1/chats/{thread_id}/rewind` | Bearer | `default` | Delete messages from `from_ordinal` (`>=` or `>`) |

---

## Database Schema & Migrations

Extension: `vector` (`pgvector`). Migrations run under `pg_advisory_xact_lock(7342851)` via `db/migrate.py`.

| Table | Key Columns & Constraints | RLS (`authenticated`) |
| --- | --- | --- |
| `schema_migrations` | `name text PK` | Not enabled (internal migration tracker) |
| `documents` | `id`, `owner_id`, `source_type` (`file`\|`youtube`), `state` (`pending`\|`ready`\|`failed`), `cloud_public_id`, `chunk_count`, `retrieval_enabled`, `deleted_at` | Owner policy |
| `jobs` | `id`, `document_id` FK (cascade), `state` (`queued`\|`running`\|`succeeded`\|`failed`), `stage`, `progress` (`0..100`), `attempts`, `heartbeat_at`, `dispatched_at`, `available_at` | Via `documents.owner_id` |
| `chunks` | `PK(document_id, ordinal)`, `content`, `metadata jsonb`, `embedding vector(384)`, HNSW index (`vector_cosine_ops`) | Via `documents.owner_id` |
| `chat_threads` | `id`, `owner_id`, `title`, `is_pinned`, `created_at`, `updated_at` | Owner policy |
| `chat_messages` | `id`, `thread_id` FK (cascade), `UNIQUE(thread_id, ordinal)`, `role`, `content`, `mode`, `error`, `feedback`, `sources jsonb` | Via `chat_threads.owner_id` |

Key partial/unique indexes: `one_active_job_per_document` (prevents duplicate queued/running jobs), `dispatchable_jobs`, `documents_owner_active_created_at`, `documents_owner_trash_created_at`, `chunks_embedding_hnsw`, and `chat_threads_owner_pinned_updated`.

---

## Ingestion Pipeline & Supported Formats

- **Plain text (`utf-8-sig`)**: `.txt`, `.log`, `.json`, `.jsonl`, `.yaml`, `.yml`, `.xml`
- **Structured docs (Docling + RapidOCR + tables)**: `.pdf`, `.docx`, `.pptx`, `.xlsx`, `.html`, `.htm`, `.xhtml`, `.md`, `.markdown`, `.csv`, `.adoc`, `.asciidoc`, `.epub`, `.odt`, `.ods`, `.odp`, `.eml`, `.msg`, `.vtt`
- **Images (require `process_images=true`; multi-page TIFF via Pillow)**: `.png`, `.jpg`, `.jpeg`, `.tif`, `.tiff`, `.bmp`, `.webp`
- **YouTube**: 11-char video ID via `youtube-transcript-api`

Stages tracked on `jobs`: `storing` (5%) → `parsing`/`transcript` (10%) → `chunking` (35%, `chunk_size` 200–2000 default 1000, `chunk_overlap` 0–500 default 200) → `embedding` (40–90%, CPU `sentence-transformers/all-MiniLM-L6-v2` batches of 32) → `complete` (100%, atomic swap inside a transaction).

Large PDFs can remain at `parsing` while OCR and layout extraction run. Heartbeats
use the same database session that holds the worker's advisory lock. Recovery
requires both a heartbeat older than five minutes and an available advisory lock;
a slow worker that still owns its lock is left running. The existing Celery hard
time limit still bounds a hung worker. Database connections are checked before
pool checkout and use TCP keepalives to detect broken connections.

After changing worker/recovery code, rebuild all three services from this directory:

```powershell
docker compose up -d --build api worker dispatcher
```

Retry previously failed uploads after restarting. If a staged source was already
removed on terminal failure, upload the file again. This fix does not restore
deleted input files or eliminate the CPU time required for OCR.

---

## Invariants

- **Owner scoping everywhere** — `verify_supabase_token` extracts `sub` as `UUID`; `db/repository.py` filters every query by `owner_id`. `search_chunks` rejects unowned, unready, trashed, or retrieval-disabled documents.
- **Transactional outbox & idempotency** — `register_document` inserts `documents` + `jobs` atomically; `dispatcher.py` uses `FOR UPDATE OF j SKIP LOCKED` and reclaims jobs whose `heartbeat_at` is older than 5 minutes only after acquiring the worker's advisory lock (`failed` at `attempts >= 3`, else `queued`).
- **Session advisory lock** — `ingestion.py` acquires `pg_try_advisory_lock(hashtextextended(job_id, 0))` and runs a 20s heartbeat daemon thread; completion locks the job row, checks matching `attempts` and `deleted_at IS NULL`, then swaps chunks atomically.
- **Cloudinary resume** — Once `cloud_public_id` is recorded under `rag/{owner_id}/{document_id}{ext}`, retries restore the file via a 300s signed download URL without requiring re-upload.
- **Rate limits & concurrency** — Every HTTP call hits `TokenBucketRateLimitMiddleware`; `/v1/retrieve` and `/v1/answers` use separate `BoundedSemaphore`s (`4` and `2`), and query embedding is serialized under `embedding_lock`.

---

## Side Effects

- Mutates PostgreSQL tables (`documents`, `jobs`, `chunks`, `chat_threads`, `chat_messages`, `schema_migrations`).
- Writes staged files under `RAG_STORAGE_DIR` (`.part` → final atomic rename) and deletes on permanent purge.
- Calls Cloudinary (`upload`, signed URLs, best-effort `destroy`), Supabase Auth endpoints, Google Gemini (`timeout=90`, `max_retries=2`), and YouTube transcript/oEmbed endpoints.
- Uses Redis for Celery queueing and atomic Lua rate-limit token buckets (falls back to bounded-LRU in-memory buckets if Redis errors).

---

## Verification

Run unit & HTTP contract tests locally (requires `requirements-dev.txt`):

```powershell
python -m pytest tests/test_backend.py tests/test_data_loading.py -q
```

Or run them inside the built `api` image:

```powershell
docker compose run --rm api python -m pytest tests/test_backend.py tests/test_data_loading.py -q
```

Run PostgreSQL/`pgvector` integration tests (against a **disposable** migrated DB only):

```powershell
python -m db.migrate
$env:RUN_DB_TESTS = "1"
python -m pytest tests/test_backend_integration.py -q
```
