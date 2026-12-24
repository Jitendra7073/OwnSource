# Architecture and data ownership

```mermaid
flowchart LR
    Client --> API[FastAPI gateway]
    API --> PG[(PostgreSQL: documents, jobs, vectors)]
    API --> Disk[Shared original-file volume]
    PG --> Dispatcher
    Dispatcher --> Redis[(Redis delivery queue)]
    Redis --> Worker[Celery ingestion workers]
    Disk --> Worker
    Worker --> Cloudinary[Cloudinary authenticated raw originals]
    Worker --> PG
    API --> Gemini[Gemini answer generation]
```

## Boundaries

- `backend/api.py`: HTTP validation, API-key checks, bounded query concurrency.
- `backend/schemas.py`: Pydantic request/response contracts.
- `backend/storage.py`: bounded staged writes and Cloudinary uploads.
- `backend/repository.py`: database transactions and filtered cosine retrieval.
- `backend/dispatcher.py`: durable job delivery and stale-job recovery.
- `backend/worker.py`: ordered ingestion, heartbeat, retries and atomic publication.
- `backend/models.py`: per-process cached embedding/chat models.
- `backend/migrate.py`, `backend/migrations/`: versioned database initialization.
- `rag_pipeline/`: existing document loading, chunking, embedding configuration,
  central prompt, and answer generation. CLI FAISS support remains intact.

These are independently runnable services with shared application code and a
shared database. This is a pragmatic service-oriented starting point, not fully
independent microservices with separate databases and release schedules.

## Data contracts

`documents`: UUID, source/name, ingestion options, storage reference, readiness.
`jobs`: UUID, document UUID, state/stage, progress, attempts and timestamps.
`chunks`: document UUID + ordinal, extracted content, source metadata,
384-dimensional normalized MiniLM vector and embedding model ID.

Redis messages contain a job UUID only. Source content is not copied into
messages. PostgreSQL owns job state; Redis is transport, not the source of truth.
No pickle deserialization is used for indexes.

## Reliability

Document and job registration commit in one transaction. The dispatcher polls
queued rows and marks dispatch after publishing. Publish/commit failures may
produce duplicate deliveries; session advisory locks prevent simultaneous
execution of a job, and final publication checks the current attempt under a
row lock. Replacing chunks and setting document readiness commit together.

Workers send heartbeats every 20 seconds. Jobs stale for five minutes are
requeued, with a three-attempt limit. Exceptions retry after 30 seconds.
Queued messages are republished after 60 seconds if no worker claims them.
Celery acknowledges after processing and requeues worker-loss deliveries.
This is **at-least-once** processing, not exactly-once delivery.

Transient Cloudinary/Redis outages do not delete job records. Cloudinary upload
uses a deterministic asset name so a retried upload overwrites the same original.
Storage and database are not a distributed transaction: abandoned uploads can
leave local files or cloud assets requiring reconciliation.

## Why pgvector

For this application's size, PostgreSQL combines metadata, transactions, and
vectors without a separate vector service. The schema includes HNSW, but
document-filtered searches use exact cosine ranking over selected chunks to
avoid approximate filtering recall surprises. Benchmark before changing this.
Large corpora may benefit from approximate search, partitioning, or a dedicated
vector engine; none is universally faster without workload measurements.

Cloudinary satisfies the requested original storage integration. Object storage
such as S3-compatible storage is another reasonable document-only deployment
choice; this version does not implement or benchmark it.

## Failure boundaries

Compose still has one PostgreSQL instance, Redis instance, host, and shared disk.
Cloudinary and Gemini are external dependencies. Horizontal workers alone do
not remove these single points of failure. Production needs replicated/managed
PostgreSQL, broker failover, redundant API/worker hosts, shared durable object
storage with restore support, backups and tested failover procedures.
