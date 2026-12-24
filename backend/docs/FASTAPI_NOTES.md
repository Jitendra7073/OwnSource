# FastAPI practices applied here

The requested [Wikipedia introduction](https://en.wikipedia.org/wiki/FastAPI)
explains the framework's components. Implementation choices rely on the
official references below.

1. **Keep expensive work outside requests.** FastAPI BackgroundTasks is useful
   for small work after a response, but document OCR and embeddings belong in
   durable worker jobs. See [Background Tasks](https://fastapi.tiangolo.com/tutorial/background-tasks/).
2. **Async is not automatic CPU acceleration.** Blocking psycopg/model calls
   use regular `def` routes, which FastAPI runs in a thread pool. CPU ingestion
   runs in separate worker processes. See [Concurrency](https://fastapi.tiangolo.com/async/).
3. **Validate at the boundary.** Pydantic bounds question size, chunk settings,
   UUIDs and retrieval count. Response models document retrieval/answer contracts.
   See [Request bodies](https://fastapi.tiangolo.com/tutorial/body/).
4. **Use UploadFile for uploads.** Stream its spooled file to shared storage
   rather than reading the complete upload into Python memory. A reverse proxy
   must enforce the outer request-size limit. See [Request files](https://fastapi.tiangolo.com/tutorial/request-files/).
5. **Reuse resources per process.** The DB pool and embedding model are lazy and
   reused. Lifespan closes the API pool. Each extra API worker has its own RAM
   footprint. See [Deployment concepts](https://fastapi.tiangolo.com/deployment/concepts/).
6. **Separate liveness from readiness.** One checks the process; the other checks
   dependencies. Neither substitutes for end-to-end smoke tests or job monitoring.
7. **Persist job state, not just broker results.** Transactional registration
   plus an outbox-style dispatcher closes the database/broker delivery gap.
   Retries require idempotency. See [Celery tasks](https://docs.celeryq.dev/en/stable/userguide/tasks.html).
8. **Measure retrieval before tuning indexes.** pgvector offers exact and
   approximate search. Filtering and recall matter as much as raw latency.
   See [pgvector](https://github.com/pgvector/pgvector).
