# RAG Studio

**RAG Studio** is a multi-user Retrieval-Augmented Generation (RAG) workspace for uploading documents, importing YouTube videos, and having grounded conversations with your own private knowledge base.

Every user gets an isolated workspace powered by **Supabase Auth**, **Supabase PostgreSQL (`pgvector`)**, **Redis + Celery**, **Cloudinary**, **Google Gemini**, and a responsive **Reflex** web UI.

---

## What It Does

- **Private per-user workspaces** — Sign in with email/password, Google, or GitHub (OAuth PKCE). Documents, jobs, embeddings, and chat history are isolated by `owner_id` in both SQL and Row-Level Security (RLS) policies.
- **Document & YouTube ingestion** — Upload PDFs, Word/PowerPoint/Excel files, Markdown, CSV, JSON, HTML, plain text, or images (optional OCR + figure description), or paste a YouTube link to index its transcript.
- **Smart Answer & Source Search** — Choose between **Smart Answer** (conversational RAG with query rewriting and Gemini-generated answers) and **Source Search** (exact matching passages quoted inline).
- **Grounded, transparent UX** — Collapsed-by-default **Thought process** steps with live text shimmer, unique source-file citation cards with exact supporting passages, Chrome-style hover previews on response links, request dot rail navigation, and scroll top/bottom controls.
- **Export anywhere** — Download any conversation as **PDF**, **Word (`.docx`)**, or **Markdown (`.md`)** with wrapped tables, code blocks, headings, lists, and images.
- **Safe document lifecycle** — Pause/resume a source from chat answers, move files to **Trash** (immediately excluded from retrieval), restore anytime, or **Delete forever** to wipe embeddings and stored originals.

---

## Architecture

```mermaid
flowchart LR
    User["Browser (User)"] --> Frontend["Reflex Frontend (:3000)"]
    Frontend -->|"REST + Bearer JWT"| API["FastAPI API (:8000)"]
    API -->|"Auth & OAuth PKCE"| SupabaseAuth["Supabase Auth"]
    API -->|"Rate Limits"| Redis["Redis 7"]
    API -->|"Metadata, Vectors & Chats"| Postgres["Supabase Postgres + pgvector"]
    Dispatcher["Outbox Dispatcher"] -->|"Poll queued jobs (5s)"| Postgres
    Dispatcher -->|"Enqueue job_id"| Redis
    Redis -->|"Celery task"| Worker["Celery Worker"]
    Worker -->|"Store / resume original"| Cloudinary["Cloudinary"]
    Worker -->|"Chunks + 384-d vectors"| Postgres
    API -->|"Rewrite & answer"| Gemini["Google Gemini API"]
```

---

## Repository Structure

This repo is split into two self-contained applications:

| Directory | Stack | Purpose | Documentation |
| --- | --- | --- | --- |
| [`backend/`](./backend/README.md) | FastAPI, Celery, Redis, PostgreSQL (`pgvector`), Docling, `sentence-transformers`, Gemini, Cloudinary | API, auth proxy, rate limiting, transactional outbox, ingestion pipeline, conversational RAG | [backend/README.md](./backend/README.md) |
| [`frontend/`](./frontend/README.md) | Reflex `0.12`, Radix Themes, `httpx`, `reportlab`, `python-docx`, Pillow | Responsive multi-page web UI (Chat Studio, Knowledge Base, Upload, YouTube, Jobs, Settings) | [frontend/README.md](./frontend/README.md) |

Additional backend notes and deep-dives live in [`backend/docs/`](./backend/docs/README.md).

---

## Quick Start

### 1. Start the Backend (Docker Compose)

From `backend/`, copy the example env files and fill in your credentials (see [backend/README.md](./backend/README.md#environment-variables)):

```powershell
cd backend
Copy-Item .env.backend.example .env.backend
Copy-Item .env.secrets.example .env.secrets
# Edit .env.secrets with your Supabase, Gemini, and Cloudinary values

docker compose --env-file .env.secrets up --build -d api worker dispatcher
```

Verify the API is up:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health/live
# Expected: { "status": "alive" }
```

### 2. Start the Frontend (Reflex)

From `frontend/`, install dependencies inside a virtual environment and run the dev server:

```powershell
cd frontend
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
Copy-Item .env.example .env
# Default RAG_BACKEND_URL=http://127.0.0.1:8000

.venv\Scripts\reflex run
```

Open **http://localhost:3000** in your browser.

---

## Global Invariants

- **Strict tenant isolation** — Every authenticated request verifies a Supabase JWT (`core/auth.py`). SQL queries in `db/repository.py` always scope by `owner_id`, and `search_chunks` validates ownership, `state='ready'`, `deleted_at IS NULL`, and `retrieval_enabled=true` on every requested document before running vector search.
- **Self-contained deployment units** — `backend/` imports only relative to `backend/` (no root-level package coupling), and `frontend/` communicates strictly over HTTP with `RAG_BACKEND_URL`.
- **Secrets stay out of Git** — Sensitive keys live in `backend/.env.secrets` (and local `frontend/.env`). Only `.example` templates are committed.
- **Durable async ingestion** — Uploads return `202 Accepted` immediately; heavy parsing, OCR, chunking, and CPU embedding run out-of-process in Celery via a PostgreSQL transactional outbox (`jobs` table) and session advisory locks.
- **Protection on every request** — Tiered token-bucket rate limiting (`core/rate_limiter.py`) guards every HTTP endpoint, backed by Redis with an automatic bounded-LRU in-memory fallback.

---

## Global Side Effects

- **Database** — Supabase PostgreSQL (`pgvector`) stores `documents`, `jobs`, `chunks` (384-dim `all-MiniLM-L6-v2` embeddings), `chat_threads`, `chat_messages`, and `schema_migrations`.
- **Cache & Broker** — Redis holds Celery task queues and atomic Lua rate-limit buckets.
- **Object Storage** — Cloudinary stores uploaded originals under `rag/{owner_id}/{document_id}{ext}` (`type="authenticated"`), enabling retries/resumes without re-uploading.
- **External APIs** — Calls Supabase Auth (signup/login/refresh/OAuth PKCE/logout), Google Gemini (query rewriting & answers), YouTube oEmbed/transcripts, and Microlink/Google favicons (frontend hover link previews).

---

## System Verification

**Backend unit & HTTP contract tests** (from `backend/`):

```powershell
python -m pytest tests/test_backend.py tests/test_data_loading.py -q
```

**Frontend compile check** (from `frontend/`):

```powershell
.venv\Scripts\reflex compile --dry
```

**Real PostgreSQL / `pgvector` integration tests** (against a disposable database only):

```powershell
cd backend
python -m db.migrate
$env:RUN_DB_TESTS = "1"
python -m pytest tests/test_backend_integration.py -q
```
