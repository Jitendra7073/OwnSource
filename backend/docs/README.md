# RAG backend (Legacy v1 Notes)

> **Notice:** `API.md`, `ARCHITECTURE.md`, `DATA_LOADING.md`, `OPERATIONS.md`, and this file reflect the **original v1 single-user (`X-API-Key`) architecture** and flat module layout. For the current multi-tenant Supabase Auth + Embeddable Widgets architecture, routes, and operations, see **[`../README.md`](../README.md)** and **[`./WIDGETS.md`](./WIDGETS.md)**.

---

Python 3.12 FastAPI gateway, Celery workers, Redis delivery queue, PostgreSQL
with pgvector, and Cloudinary original-document storage. This is a local,
single-user service with an API key, not a multi-tenant production deployment.

## Start with Docker Compose

1. Install Docker Desktop and enable Linux containers.
2. Copy `.env.example` to `.env`. Set the database password,
   local API key, Cloudinary credentials, Google API key, and Gemini model ID.
   Keep credentials out of version control. Use URL-safe characters for the
   database password in this Compose template.
3. Start from the repository root:

```powershell
docker compose up --build -d
docker compose logs -f worker dispatcher
```

Open http://localhost:8000/docs and use **Authorize** with `RAG_API_KEY`.
PostgreSQL and Redis are reachable only on the Compose network. The API binds
to localhost. Docker installs dependencies inside Python 3.12 independently
of the broken host `venv312`.

Set `STORAGE_BACKEND=local` to test without uploading files to Cloudinary.
Cloudinary mode uploads originals as authenticated raw assets; no public
delivery link is returned. Account file-size limits still apply. Keep the
shared uploads volume: workers use these original files for parsing/retries.
Cloudinary restoration/download is not automated in this version.

## Use

1. `POST /v1/documents` uploads a file and returns document/job IDs.
2. Poll `GET /v1/jobs/{job_id}` until `succeeded` or `failed`.
3. Call `POST /v1/retrieve` to inspect retrieved chunks independently.
4. Call `POST /v1/answers` with the question and ready document IDs.

Documents are indexed once and survive API restarts. A question never reparses
documents or recomputes their vectors. The first query in an API process still
loads the local embedding model. Same-process subsequent calls reuse it.

Ingestion options: `process_images=false`, `chunk_size=1000`,
`chunk_overlap=200`. An upload of an image requires `process_images=true`.
Scanned-page OCR and tables remain enabled even when figure descriptions are off.

This version accepts supported local files via upload and YouTube video IDs.
It does not crawl arbitrary web links, expose arbitrary server file paths,
or extract audio from uploaded videos.

## Parallel work

Start with one worker on a laptop. Scale only after measuring memory:

```powershell
docker compose up -d --scale worker=2
```

Different jobs run in parallel; a job's storage, parsing, chunking, embedding,
and final database commit run in order. Each worker loads its own ML models.
More workers can make a memory-limited CPU machine slower.

## Tests

```powershell
docker compose run --rm api python -m pytest tests/test_backend.py -q
```

Database integration tests require a separately provisioned **disposable**
PostgreSQL database with pgvector. Point `DATABASE_URL` to it, run
`python -m backend.migrate`, then set `RUN_DB_TESTS=1` before running
`python -m pytest tests/test_backend_integration.py -q`.
The tests insert and remove their own rows. They are skipped by default.

See [API](API.md), [architecture](ARCHITECTURE.md),
[operations](OPERATIONS.md), and [FastAPI practices](FASTAPI_NOTES.md).
