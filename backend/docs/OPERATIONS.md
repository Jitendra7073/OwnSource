# Operations and limits

## Inspect

```powershell
docker compose --env-file .env.backend ps
docker compose --env-file .env.backend logs --tail 100 api worker dispatcher
```

Poll job state before asking questions. Readiness checks database and broker;
it does not prove Cloudinary credentials, worker capacity or Gemini quota.
The first worker ingestion downloads parser/OCR models into the models volume.

## Recovery

- Redis unavailable: API can register uploads in PostgreSQL; dispatcher retries.
- Worker dies: heartbeat recovery requeues its job; unfinished extraction is
  repeated, since intermediate parsing checkpoints are not implemented.
- Bad document or provider outage: after three failures inspect logs, correct
  the problem, then POST the job retry endpoint.
- Database unavailable: API storage/query operations fail. Keep the database
  volume and restore service; do not remove volumes to fix transient outages.
- Cloudinary unavailable: ingestion retries; local originals remain in uploads.
- Gemini quota exhausted: existing ingestion/retrieval still work; answers fail
  with 502. Configure quota/billing or a supported model and retry.

No automated deletion API or cleanup task is included. Originals are retained
for retries. Before manually removing staging files or Cloudinary assets,
reconcile their document IDs against PostgreSQL and active jobs. An API crash
between file creation and DB registration can leave an orphan.

## Resource controls

- 100 MiB default per-file staging limit, adjustable with MAX_UPLOAD_BYTES.
  Starlette parses multipart requests before endpoint execution. Put a proxy
  body-size limit in front before allowing remote clients; this endpoint limit
  alone does not bound the multipart spool at the network boundary.
- One ingestion task per worker by default; model RAM is duplicated per process.
- Two simultaneous query handlers per API process; excess returns 429.
- Embedding calls are serialized within an API process to avoid shared-model
  contention. Query concurrency is not a distributed rate limit.
- Worker soft/hard task deadlines: 14,000 / 14,400 seconds. Redis visibility
  timeout: 15,000 seconds. Large documents may need measured adjustments.
- Chunk vectors are computed in batches of 32. Completed batch results are
  currently held in memory until publication; extremely large corpora need
  staging/checkpointed batches and explicit page/chunk limits.
- The exact original-file/model cache volumes must survive restarts. Cloudinary
  is an additional original copy, not an automatic replacement for that volume.

## Before production

Add user authentication and ownership filters, TLS, proxy upload limits,
request metrics/tracing, query and job admission limits, quotas, DB backups,
model/version pinning, trusted document parsing isolation, retention/deletion,
object-storage restore, and failure-injection/load tests. Do not expose this
single-user localhost configuration as a multi-user service.

## Verification scope

The Docker image explicitly targets Python 3.12. The host workspace has no
Docker executable and its Python 3.12 virtual environment points to a missing
interpreter. Host-only API tests, when run, use Python 3.15 and do not establish
Python 3.12 integration compatibility. Run Compose and real database/worker/
Cloudinary/Gemini smoke tests before treating this as deployment-ready.
