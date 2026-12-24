# API contract

All `/v1` endpoints and `/health/ready` require `X-API-Key`.
`/health/live` is public. Swagger UI and OpenAPI are intended for localhost use.

| Method | Route | Purpose |
|---|---|---|
| GET | `/health/live` | Process is responding |
| GET | `/health/ready` | Database schema and Redis are reachable |
| POST | `/v1/documents` | Multipart upload; returns 202 after local staging and DB commit |
| POST | `/v1/documents/youtube` | JSON video ID; returns 202 |
| GET | `/v1/documents?limit=20&offset=0` | Paginated document inventory |
| GET | `/v1/documents/{id}` | Document readiness and chunk count |
| GET | `/v1/jobs/{id}` | State, stage, progress, attempts, heartbeat and failure category |
| POST | `/v1/jobs/{id}/retry` | Requeue a terminal failed job |
| POST | `/v1/retrieve` | Retrieve without generation |
| POST | `/v1/answers` | Retrieve and answer with the central prompt |

## Upload example (PowerShell)

```powershell
curl.exe -X POST http://localhost:8000/v1/documents -H "X-API-Key: YOUR_LOCAL_KEY" -F "file=@data/System-Design-Alex-Xu-Vol-1.pdf" -F "process_images=false" -F "chunk_size=1000" -F "chunk_overlap=200"
```

Response: `document_id`, `job_id`, `status_url`.
Cloudinary upload/parsing happen later, so 202 does not mean successful ingestion.

## YouTube request

```json
{"video_id":"Gfr50f6ZBvo","process_images":false,"chunk_size":1000,"chunk_overlap":200}
```

## Retrieval or answer request

```json
{
  "question": "How does the token bucket rate limiter work?",
  "document_ids": ["REPLACE-WITH-RETURNED-UUID"],
  "k": 4
}
```

`document_ids` is required, 1–50 items; `k` is 1–12. Question length is
1–4,000 characters after rejecting blank input. Responses include source
chunks and cosine distance (smaller is closer, not a calibrated confidence).
References in the generated answer are model output, not independently verified.

Errors: 401 invalid key; 404 missing record; 409 documents not ready or invalid
retry; 413 oversized upload; 415 unsupported extension; 422 invalid input;
429 per-process query capacity exhausted; 502 model generation failed;
503 storage/database/queue readiness problems. Unexpected service failures can
still produce 500; worker logs contain diagnostics.

## Job progress

`queued -> running -> succeeded`, or `running -> queued` on retryable failure,
then `failed` after three attempts. Manual retry resets the attempt budget.

Stages: storing (5%), parsing/transcript (10%), chunking (35%), embedding
(40–90%, based on batches), complete (100%). These are **stage weights, not
elapsed-time percentages**. Parsing a large PDF can remain at 10% for minutes.
Use `heartbeat_at` and worker logs to distinguish work from a stale worker.

There are no public endpoints exposing arbitrary prompts or raw arbitrary
embedding batches. The existing functions remain separate internally; durable
work is exposed through document jobs rather than fragile HTTP chains.
