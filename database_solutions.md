# Database, SQL, ACID & Redis Remediation Solutions (`database_solutions.md`)

**Repository:** `d:\Learning sources\RAG System`  
**Scope:** PostgreSQL / Supabase migrations (`001`–`015` + proposed `016`–`018`), `backend/db/`, `backend/workers/`, `backend/core/`, `backend/services/`, `backend/api/`, `backend/compose.yaml`, and `backend/.env.example`.  
**Coverage:** **100%** of all **42** findings from `database_code_review.md` — **10 Blockers (`DB-B-01`–`DB-B-10`)**, **18 Majors (`DB-M-01`–`DB-M-18`)**, **14 Nits (`DB-N-01`–`DB-N-14`)** — aligned to the Unified Cross-Layer Contracts and Global Phases 1–6 in `SPEC.md`.

---

## 1. Executive Summary

This remediation plan eliminates all production-stopping defects across Redis architecture, PostgreSQL least-privilege role separation, Row-Level Security (RLS), lock ordering, transaction timeouts, Cloudinary orphan cleanup, migration safety, dual-writer asset enrichment, and cross-worker cache coherence.

### Core Architectural Invariants Established
1. **Isolated Redis Topology (`DB-B-01`, `DB-B-02`, `DB-M-12`, `DB-M-15`):** Separate durable **Broker Redis** (`noeviction`, AOF enabled, Redis 7 ACLs isolating `worker` from `enrich`) from ephemeral **Cache/Rate-Limit Redis** (`allkeys-lru`, AOF disabled so plaintext transcripts/signed URLs never persist to disk). Back `SessionRevocationStore` with a durable PostgreSQL `revoked_sessions` fallback and fail closed (`503`) on unavailability.
2. **Least-Privilege PostgreSQL Roles & Forced RLS (`DB-B-03`, `DB-M-01`, `DB-M-04`, `DB-M-18`):** Replace the shared `postgres` superuser credential with five dedicated roles (`rag_migrator`, `rag_api`, `rag_dispatcher`, `rag_worker`, `rag_enricher`), enforce `FORCE ROW LEVEL SECURITY`, revoke all `anon`/`PUBLIC` privileges on all 19 tables, wrap `auth.uid()` in `(SELECT auth.uid())`, and enforce Session Mode (`5432`) for workers/migrations vs `prepare_threshold=None` guards if Transaction Mode (`6543`) is used.
3. **Global Lock Ordering, Claim-Before-Enqueue & RLS-Safe Batching (`DB-B-04`–`DB-B-08`, `DB-M-02`, `DB-M-03`, `DB-M-13`, `DB-M-14`):** Lock strictly in `widgets -> documents (ORDER BY id ASC) -> jobs -> chunks/document_assets -> deletion_jobs -> bulk_operations -> bulk_operation_items` order. Commit `dispatched_at` before calling `celery_app.send_task()`. Because PostgreSQL forbids `COPY FROM` on RLS-enabled tables, use **500-row batched multi-row `INSERT`s** with `SET LOCAL statement_timeout = '120000'` in `ingestion.py`, isolate `57014` bulk batches, and journal failed Cloudinary uploads to `deletion_jobs` (`ON DELETE RESTRICT`).
4. **Header-Driven Migration Runner & Concurrent Indexing (`DB-B-09`, `DB-M-07`, `DB-M-08`, `DB-N-08`):** Support `-- transactional: false` in `migrate.py` for zero-downtime `CREATE/DROP INDEX CONCURRENTLY` alongside SHA-256 checksum drift checks and `lock_timeout = '3s'`.
5. **Cross-Worker Cache Coherence, Query Hygiene & Retention (`DB-B-10`, `DB-M-05`, `DB-M-06`, `DB-M-09`–`DB-M-11`, `DB-M-16`, `DB-M-17`):** Wire `fetch_cache` Redis invalidation into every worker, back `widget_cache` with Redis + Pub/Sub invalidation, rewrite `search_chunks` 3-way `OR` into an indexed `UNION`, enforce server-authoritative `provenance_token` verification, and add bounded TTL sweepers + GDPR deletion.

---

## 2. Cross-Layer Dependency Map

| Global Phase | Database Step(s) | Linked Backend (`BE-*`) & Frontend (`FE-*`) Counterparts | Shared Contract |
|---|---|---|---|
| **Phase 1** | `DB-01`–`DB-07` | `BE-B-01`, `BE-M-26`, `BE-M-27`, `FE-M-CFG2` | **Contract 4 (Infra/Redis/Roles/Migrations):** `compose.yaml` Redis split + Compose secrets, 5 Postgres roles, `016` & `017` migrations, `pool.py` limits, expanded `verify_security_grants.sql` + CI checks. |
| **Phase 2** | `DB-08`–`DB-15` | `BE-B-03`, `BE-B-10`, `BE-M-15`, `BE-M-23`, `BE-M-24`, `BE-M-25`, `FE-M-API1` | **Contracts 1, 2, 4, 5, 6 (ACID/Workers/Cache):** `revoked_sessions` fallback (`503` retryable banner in FE), `dispatcher.py` claim-before-enqueue, `ingestion.py` tombstones + 500-row batching, cleanup worker split, single-writer `asset_enrichment.py`, cross-worker `fetch_cache` + `widget_cache` Pub/Sub. |
| **Phase 3** | `DB-16`–`DB-17` | `BE-M-03`, `BE-M-04`, `BE-M-07`, `BE-M-26`, `FE-B1`, `FE-B3` | **Contract 1 (Edge Rate-Limiting & Audit):** Shared Redis pools, `"auth"` fail-closed rate limit tier, `rag.security.audit` INFO logging handler in `app.py` and workers. |
| **Phase 4** | `DB-18` | `BE-B-02`, `BE-B-05`, `BE-M-09`, `BE-M-10`, `FE-M-WGT*` | **Contract 3 (Widget Release Immutability):** `rollback_widget_version()` reads `widget_releases` (`config`, `system_instructions`, `approved_documents`) with `FOR SHARE` on linked `documents`; `revoke_widget()` bumps `security_epoch`. |
| **Phase 5** | `DB-19`–`DB-21` | `BE-B-06`, `BE-M-17`, `BE-M-21`, `FE-M-CH*`, `FE-M-DOCS*` | **Contracts 5 & 6 (Search, Pagination & Provenance):** `search_chunks` `UNION` + `::tsquery` guard, cursor pagination on `get_document_chunks`/`get_chat_thread_with_messages`, HMAC-verified `provenance_token` on chat persistence. |
| **Phase 6** | `DB-22`–`DB-29` | `BE-B-08`, `BE-M-28`, `BE-N-*`, `FE-N-*` | **Contract 6 (Retention, GDPR, Probes & Hygiene):** Bounded TTL sweepers, GDPR user-deletion pipeline, unauthenticated `/health/ready`, strict `WIDGET_HMAC_SECRET`, and `DB-N-01`–`DB-N-14` schema/query polish. |

---

## 3. 100% Finding-to-Solution Coverage Matrix (42 / 42 Findings Mapped)

| Canonical ID | Severity | Step ID | Global Phase | Affected File(s) & Line(s) | Grouping Rationale (if grouped) |
|---|---|---|---|---|---|
| `DB-B-01` | Blocker | `DB-02` | Phase 1 | `backend/compose.yaml:20-31,77,113,147`; `backend/core/config.py:72,150`; `backend/workers/celery_app.py:7-10`; `backend/core/rate_limiter.py:188-221`; `backend/core/session_store.py:101`; `backend/services/fetch_cache.py:213-216`; `backend/.env.example` | Combined with `DB-N-13` (`.env.example` Redis docs) |
| `DB-B-02` | Blocker | `DB-08` | Phase 2 | `backend/core/session_store.py:42-150`; `backend/core/auth.py:102-104`; `backend/api/routes/auth.py:239-247` | Standalone (`revoked_sessions` + fail-closed `503`) |
| `DB-B-03` | Blocker | `DB-03` | Phase 1 | `backend/.env.example:11`; `backend/compose.yaml:1-155`; `backend/db/migrations/001_initial.sql:93-128`; `003_widgets.sql:124-159`; `011_document_assets.sql:54-73` | Standalone (5-role least-privilege provisioning) |
| `DB-B-04` | Blocker | `DB-09` | Phase 2 | `backend/workers/dispatcher.py:12-51,55-94`; `backend/workers/ingestion.py:739-745`; `backend/db/repository.py:357-383,494-516` | Grouped with `DB-M-03` (identical AB/BA lock-order root cause) |
| `DB-B-05` | Blocker | `DB-10` | Phase 2 | `backend/db/pool.py:21`; `backend/workers/ingestion.py:762-781`; `backend/workers/bulk_deletion_worker.py:31-40,213-225,361` | Standalone (timeout & batch isolation) |
| `DB-B-06` | Blocker | `DB-11` | Phase 2 | `backend/workers/ingestion.py:118-165,369-375,416-419,556-573,748-754`; `backend/db/migrations/006_classification_and_provenance.sql:44` | Standalone (rollback tombstones + `ON DELETE RESTRICT`) |
| `DB-B-07` | Blocker | `DB-12` | Phase 2 | `backend/api/routes/documents.py:528`; `backend/services/asset_enrichment.py:81-291,317`; `backend/workers/enrichment.py:25-91`; `backend/db/bulk_repository.py:330-377,452-505` | Grouped with `DB-M-13` (state/counter consistency races) |
| `DB-B-08` | Blocker | `DB-13` | Phase 2 | `backend/workers/deletion_worker.py:24-39,70`; `backend/workers/bulk_deletion_worker.py:64-97,572,611-618`; `backend/workers/dispatcher.py:124-131`; `backend/services/storage.py:130-169` | Grouped with `DB-M-14` (worker liveness & cleanup isolation) |
| `DB-B-09` | Blocker | `DB-01` | Phase 1 | `backend/db/migrate.py:11-25`; `001:57-58`; `005:74-91`; `010:6-22`; `014:7-26` | Standalone (migration runner & locking safety) |
| `DB-B-10` | Blocker | `DB-14` | Phase 2 | `backend/workers/dispatcher.py:1-135`; `backend/workers/enrichment.py:1-91`; `backend/workers/ingestion.py:1-796`; `backend/workers/bulk_deletion_worker.py:485,526`; `backend/services/asset_enrichment.py:290`; `backend/services/widget_cache.py:1-76` | Standalone (cross-worker & cross-replica cache coherence) |
| `DB-M-01` | Major | `DB-06` | Phase 1 | `backend/db/pool.py:13-53`; `backend/core/config.py:178-179`; `backend/.env.example:11,55-56`; `backend/compose.yaml:92,129` | Grouped with `DB-N-12` (pool configuration & lifecycle) |
| `DB-M-02` | Major | `DB-15` | Phase 2 | `backend/db/repository.py:385-406` | Standalone (`restore_document` quarantine guard) |
| `DB-M-03` | Major | `DB-09` | Phase 2 | `backend/db/repository.py:494-516` | Grouped with `DB-B-04` (same AB/BA lock order fix) |
| `DB-M-04` | Major | `DB-04` | Phase 1 | `011_document_assets.sql:31,54-73`; `001_initial.sql:93-128`; `003_widgets.sql:124-159`; `005_tenants_and_memberships.sql`; `backend/db/migrate.py:13` | Standalone (Migration `016` RLS & grant hardening) |
| `DB-M-05` | Major | `DB-18` | Phase 4 | `backend/db/widget_repository.py:221-296,314-406,427-443` | Standalone (widget release immutability & `FOR SHARE`) |
| `DB-M-06` | Major | `DB-19` | Phase 5 | `backend/db/pool.py:25-39`; `backend/db/repository.py:572-686`; `backend/services/rag_service.py:630-660` | Standalone (pgvector check, `UNION` FTS, RTT reduction) |
| `DB-M-07` | Major | `DB-05` | Phase 1 | `001_initial.sql:43-46`; `backend/db/repository.py:123,187,228,782-783,1224`; `backend/services/asset_enrichment.py:201` | Grouped with `DB-M-08` (Migration `017` concurrent indexes) |
| `DB-M-08` | Major | `DB-05` | Phase 1 | `backend/db/repository.py:782-783,1224`; `backend/services/asset_enrichment.py:201`; `011_document_assets.sql` | Grouped with `DB-M-07` (Migration `017` concurrent indexes) |
| `DB-M-09` | Major | `DB-20` | Phase 5 | `backend/db/repository.py:280-290,906-959`; `backend/workers/dispatcher.py:14-18,58-62`; `backend/workers/deletion_worker.py:121-130` | Standalone (query bounds & batching) |
| `DB-M-10` | Major | `DB-21` | Phase 5 | `backend/api/routes/chats.py:125`; `backend/db/repository.py:981-1038,1041-1082` | Standalone (server-authoritative provenance) |
| `DB-M-11` | Major | `DB-22` | Phase 6 | `backend/db/repository.py:1109-1160`; `backend/db/widget_repository.py:659-700,812-826`; `008:4-17`; `012:5-60` | Standalone (TTL retention sweepers) |
| `DB-M-12` | Major | `DB-23` | Phase 6 | `001`–`015`; `backend/services/fetch_cache.py:213-216`; `backend/api/routes/documents.py:482,508,540`; `backend/api/routes/chats.py:78` | Standalone (GDPR deletion + plaintext cache exposure) |
| `DB-M-13` | Major | `DB-12` | Phase 2 | `backend/services/asset_enrichment.py:204-258`; `backend/db/bulk_repository.py:330-377,452-505` | Grouped with `DB-B-07` (atomic `chunk_count` & bulk retry guard) |
| `DB-M-14` | Major | `DB-13` | Phase 2 | `backend/workers/dispatcher.py:124-131`; `backend/workers/bulk_deletion_worker.py:611-618`; `backend/workers/deletion_worker.py:70`; `backend/api/routes/documents.py:772-773`; `backend/services/storage.py:130-169` | Grouped with `DB-B-08` (cleanup isolation & storage verification) |
| `DB-M-15` | Major | `DB-16` | Phase 3 | `backend/core/rate_limiter.py:79,188,221,295`; `backend/api/app.py:24-27,31-35`; `backend/api/routes/health.py:15-21` | Standalone (rate limiter fail-closed `auth` & shared pools) |
| `DB-M-16` | Major | `DB-17` | Phase 3 | `013_cleanup_unused_schema.sql:12`; `backend/core/audit.py:19,115`; `backend/api/app.py:62-64`; `backend/api/routes/widgets.py` | Standalone (audit logger handler & delete widget event) |
| `DB-M-17` | Major | `DB-24` | Phase 6 | `backend/core/config.py:15,57-68`; `backend/api/routes/health.py:38-45` | Standalone (HMAC secret fail-fast & `/health/ready`) |
| `DB-M-18` | Major | `DB-07` | Phase 1 | `backend/db/verify_security_grants.sql:25-84`; `backend/db/run_migrations_and_audit.py:22-33,72-81` | Standalone (audit script completeness) |
| `DB-N-01` | Nit | `DB-25` | Phase 6 | `backend/db/repository.py:14-31`; `backend/db/widget_repository.py:675,816` | Grouped (`DB-N-01`–`DB-N-05`, `DB-N-13`: query/write efficiency) |
| `DB-N-02` | Nit | `DB-25` | Phase 6 | `backend/db/repository.py:842-854,906-941` | Grouped with `DB-N-01` (query shape optimization) |
| `DB-N-03` | Nit | `DB-25` | Phase 6 | `backend/db/repository.py:258-266`; `backend/db/widget_repository.py:80-91,140-149,152-218,477-495` | Grouped with `DB-N-01` (explicit columns & analytics CTEs) |
| `DB-N-04` | Nit | `DB-25` | Phase 6 | `backend/db/widget_repository.py:94-137,152-218` | Grouped with `DB-N-01` (set-based `unnest` & archived guard) |
| `DB-N-05` | Nit | `DB-25` | Phase 6 | `backend/db/repository.py:292-406`; `backend/workers/bulk_deletion_worker.py:213-225` | Grouped with `DB-N-01` (eliminate redundant chunk `policy_version` writes) |
| `DB-N-06` | Nit | `DB-26` | Phase 6 | `001:48-86`, `003:73-121`, `005:94-95`, `011:4-47`, `015:5-15` | Grouped (`DB-N-06`–`DB-N-10`: schema constraints, FKs & indexes) |
| `DB-N-07` | Nit | `DB-26` | Phase 6 | `003:59-70`, `007:4-25`, `012:41-54`; `backend/db/widget_repository.py:457-461`; `backend/db/bulk_repository.py:440` | Grouped with `DB-N-06` (schema redundancy & `document_name` snapshot) |
| `DB-N-08` | Nit | `DB-26` | Phase 6 | `006_classification_and_provenance.sql:56`; `backend/workers/deletion_worker.py:26-39` | Grouped with `DB-N-06` (partial index refinement) |
| `DB-N-09` | Nit | `DB-26` | Phase 6 | `001:52`, `004:5-8`, `006:24`; `backend/core/config.py:189`; `backend/workers/ingestion.py:369-375` | Grouped with `DB-N-06` (index/column modeling & `EMBEDDING_DIM` check) |
| `DB-N-10` | Nit | `DB-26` | Phase 6 | `001_initial.sql:4`; `014_multilingual_fts_and_trgm.sql:5` | Grouped with `DB-N-06` (extension schema isolation) |
| `DB-N-11` | Nit | `DB-27` | Phase 6 | `backend/services/fetch_cache.py:40,253,399-400,447` | Standalone (`FetchCache` RTTs, lock on `close()`, clamping, empty scope) |
| `DB-N-12` | Nit | `DB-06` | Phase 1 | `backend/db/pool.py:25-53` | Grouped with `DB-M-01` (pool lifetimes, warning log, post-fork hook) |
| `DB-N-13` | Nit | `DB-28` | Phase 6 | `backend/.env.example`; `backend/api/routes/widget_public.py:199,588,594,603` | Standalone (`.env.example` `REDIS_*` docs + `_reauthorize_live` consolidation) |
| `DB-N-14` | Nit | `DB-29` | Phase 6 | `backend/db/repository.py:445,1109-1141,1282-1296`; `backend/workers/bulk_deletion_worker.py:526-539` | Standalone (import hygiene, idempotency failed state, asset limit, attempt cap) |

---

## 4. Ordered Remediation Steps (Phase 1 -> Phase 6)

### Phase 1: Infrastructure, Redis Split, Postgres Roles & Migration Runner

---

### Step DB-01: [DB-B-09] Upgrade Migration Runner for Per-File Transactions, `CONCURRENTLY`, SHA-256 Drift Detection, and `lock_timeout`

- **Severity:** Blocker
- **Global Phase:** Phase 1
- **Original Review Reference(s):** `DB-B-09` (`database_code_review.md` Sections 1 & 3)
- **Affected File(s) & Line(s):** `backend/db/migrate.py:11-25` (plus historical evidence in `backend/db/migrations/001_initial.sql:57-58`, `005_tenants_and_memberships.sql:74-91`, `010_chunks_fts_index.sql:6-22`, `014_multilingual_fts_and_trgm.sql:7-26`)
- **What Needs to Be Fixed:** `migrate.py` executes every unapplied `.sql` migration inside a single implicit transaction (`with psycopg.connect(...) as connection:`), tracks only `(name text PRIMARY KEY)` with zero checksums, sets no `lock_timeout` or `statement_timeout`, and uses `pg_advisory_xact_lock(7342851)` (which breaks if switching to `autocommit=True` for `CREATE INDEX CONCURRENTLY`). As a result, zero-downtime concurrent index builds (`017_concurrent_indexes.sql`) fail, an `ACCESS EXCLUSIVE` lock wait queues every live query behind it, and edited migrations cause silent schema drift.
- **How to Fix It (Production-Ready Implementation):**
  1. Reject PgBouncer transaction pooler port `6543` at startup (`urlsplit(dsn).port == 6543`) because session-level advisory locks and `CONCURRENTLY` require a direct or Session-Mode (`5432`) connection.
  2. Acquire a **session-level** advisory lock (`SELECT pg_advisory_lock(7342851)`) with `autocommit=True` and release it in `try ... finally: conn.execute("SELECT pg_advisory_unlock(7342851)")`.
  3. Expand `schema_migrations` (`checksum_sha256 text`, `applied_at timestamptz NOT NULL DEFAULT now()`, `transactional boolean NOT NULL DEFAULT true`) and verify SHA-256 digests on every already-applied file before executing new files (backfilling `NULL` legacy checksums once on upgrade).
  4. Parse the first 5 lines of each `.sql` file for `-- transactional: false`:
     - When `true` (default): run inside `with conn.transaction():` after `SET LOCAL lock_timeout = '3000'; SET LOCAL statement_timeout = '120000';`, then record `(name, checksum_sha256, transactional)` in the same transaction.
     - When `false`: execute each statement outside any transaction block (`autocommit=True`) with session `SET lock_timeout = '5000'; SET statement_timeout = '0';`, then record the applied row.

  ```python
  # backend/db/migrate.py
  from hashlib import sha256
  from pathlib import Path
  from urllib.parse import urlsplit
  import psycopg
  from core.config import get_settings

  _MIGRATION_LOCK_ID = 7342851

  def _is_non_transactional(sql_text: str) -> bool:
      head = "\n".join(sql_text.splitlines()[:5]).lower()
      return "-- transactional: false" in head

  def main() -> None:
      dsn = get_settings().database_url
      if urlsplit(dsn).port == 6543:
          raise RuntimeError("Migrations cannot run via PgBouncer transaction pooler (port 6543); use port 5432.")
      with psycopg.connect(dsn, autocommit=True, connect_timeout=10) as conn:
          conn.execute("SELECT pg_advisory_lock(%s)", (_MIGRATION_LOCK_ID,))
          try:
              conn.execute(
                  "CREATE TABLE IF NOT EXISTS schema_migrations ("
                  "name text PRIMARY KEY, checksum_sha256 text, "
                  "applied_at timestamptz NOT NULL DEFAULT now(), "
                  "transactional boolean NOT NULL DEFAULT true)"
              )
              conn.execute("ALTER TABLE schema_migrations ADD COLUMN IF NOT EXISTS checksum_sha256 text")
              conn.execute("ALTER TABLE schema_migrations ADD COLUMN IF NOT EXISTS applied_at timestamptz NOT NULL DEFAULT now()")
              conn.execute("ALTER TABLE schema_migrations ADD COLUMN IF NOT EXISTS transactional boolean NOT NULL DEFAULT true")

              applied = {
                  row[0]: row[1]
                  for row in conn.execute("SELECT name, checksum_sha256 FROM schema_migrations").fetchall()
              }
              for path in sorted(Path(__file__).with_name("migrations").glob("*.sql")):
                  sql_text = path.read_text(encoding="utf-8")
                  digest = sha256(sql_text.encode("utf-8")).hexdigest()
                  if path.name in applied:
                      stored = applied[path.name]
                      if stored is None:
                          conn.execute(
                              "UPDATE schema_migrations SET checksum_sha256=%s WHERE name=%s",
                              (digest, path.name),
                          )
                      elif stored != digest:
                          raise RuntimeError(f"Checksum drift detected for applied migration {path.name}")
                      continue
                  non_tx = _is_non_transactional(sql_text)
                  if non_tx:
                      conn.execute("SET lock_timeout = '5000'")
                      conn.execute("SET statement_timeout = '0'")
                      for stmt in [s.strip() for s in sql_text.split(";\n") if s.strip()]:
                          conn.execute(stmt)
                      conn.execute(
                          "INSERT INTO schema_migrations (name, checksum_sha256, transactional) VALUES (%s, %s, false)",
                          (path.name, digest),
                      )
                  else:
                      with conn.transaction():
                          conn.execute("SET LOCAL lock_timeout = '3000'")
                          conn.execute("SET LOCAL statement_timeout = '120000'")
                          conn.execute(sql_text)
                          conn.execute(
                              "INSERT INTO schema_migrations (name, checksum_sha256, transactional) VALUES (%s, %s, true)",
                              (path.name, digest),
                          )
                  print(f"Applied {path.name} (transactional={not non_tx})", flush=True)
          finally:
              conn.execute("SELECT pg_advisory_unlock(%s)", (_MIGRATION_LOCK_ID,))
  ```

- **Post-Fix Effect:** Enables zero-downtime `CREATE INDEX CONCURRENTLY` (`017_concurrent_indexes.sql`), blocks live lock queue pileups via `lock_timeout`, and aborts startup immediately on migration tampering or drift.
- **Cross-Layer Dependencies:** Prerequisite for `DB-04`, `DB-05`, `BE-M-27`, and `DB-24` (`/health/ready` checksum verification).
- **Verified References:**
  - https://www.postgresql.org/docs/current/sql-createindex.html#SQL-CREATEINDEX-CONCURRENTLY
  - https://www.postgresql.org/docs/current/runtime-config-client.html#GUC-STATEMENT-TIMEOUT
  - https://www.postgresql.org/docs/current/functions-admin.html#FUNCTIONS-ADVISORY-LOCKS

---

### Step DB-02: [DB-B-01] Split Redis into Isolated Broker (`noeviction`) and Cache/Rate-Limit (`allkeys-lru`) Instances with ACLs and TLS

- **Severity:** Blocker
- **Global Phase:** Phase 1
- **Original Review Reference(s):** `DB-B-01` (`database_code_review.md` Sections 1 & 7)
- **Affected File(s) & Line(s):** `backend/compose.yaml:20-31,77,113,147`; `backend/core/config.py:72,150`; `backend/workers/celery_app.py:7-10`; `backend/core/rate_limiter.py:188-221`; `backend/core/session_store.py:101`; `backend/services/fetch_cache.py:213-216`
- **What Needs to Be Fixed:** A single unauthenticated, unencrypted Redis 7 container (`--maxmemory 512mb --maxmemory-policy noeviction`, `mem_limit: 640m`) shares DB `/0` across Celery queues (`celery`, `enrich`), unbounded IP rate-limit buckets (`rag:rl:*`), session revocations (`rag:revoked:*`), and 512 KiB `fetch_cache` entries (`rag:fc:*`). Under load or IP spray, `rag:rl:*` and `rag:fc:*` fill 512 MB, freezing Celery dispatch (`OOM`), tripping 503 rate-limiter breakers, and failing open on revocations. Zero ACLs also allow a compromised parser `worker` (which has `GOOGLE_API_KEY=""`) to `LPUSH enrich` arbitrary tasks into `enricher` or read plaintext cached transcripts.
- **How to Fix It (Production-Ready Implementation):**
  1. Split Redis in `backend/compose.yaml` into two isolated services:
     - `redis-broker`: `--appendonly yes --maxmemory 256mb --maxmemory-policy noeviction --aclfile /etc/redis/broker.acl` (`mem_limit: 512m` for AOF COW headroom). Hosts Celery queues (`celery`, `enrich`, `_kombu.*`) and `rag:revoked:*`.
     - `redis-cache`: `--appendonly no --save "" --maxmemory 256mb --maxmemory-policy allkeys-lru --aclfile /etc/redis/cache.acl` (`mem_limit: 384m`). RAM-only (no plaintext transcripts/signed URLs written to disk AOF), hosting `rag:rl:*`, `rag:fc:*`, `rag:wc:*`, `rag:wc_miss:*`, and `rag:wasset:*` (and `REFLEX_REDIS_URL` if Reflex uses Redis).
  2. Configure Redis 7 ACLs (`backend/redis/broker.acl` **(Proposed New)**):
     - `api_user`: `+ping +setex +get +exists +mget +del +lpush +llen +rpop +publish ~rag:revoked:* ~celery ~enrich ~_kombu.*`
     - `dispatcher_user`: `+ping +lpush +llen +publish ~celery ~enrich ~_kombu.*`
     - `worker_user` (untrusted parser): **strictly** limited to `celery` queue (`~celery ~unacked* ~_kombu.* -~enrich* -@dangerous -flushall -config`), blocking lateral task injection into `enrich`.
     - `enricher_user`: `~enrich ~unacked* ~_kombu.* -~celery -@dangerous`.
  3. Add `redis_cache_url: str` (`REDIS_CACHE_URL`, defaulting to `redis_url` in single-node test dev only when `APP_ENV != "production"`) to `backend/core/config.py:Settings` and wire `rate_limiter.py` and `fetch_cache.py` to `settings.redis_cache_url`, while `celery_app.py` and `session_store.py` use `settings.redis_url` (`rediss://` TLS enforced in production).

  ```yaml
  # backend/compose.yaml (excerpt)
  services:
    redis-broker:
      image: redis:7-alpine
      command: [redis-server, --appendonly, "yes", --maxmemory, "256mb", --maxmemory-policy, "noeviction", --aclfile, "/etc/redis/broker.acl"]
      mem_limit: 512m
      volumes:
        - redis_broker:/data
        - ./redis/broker.acl:/etc/redis/broker.acl:ro
    redis-cache:
      image: redis:7-alpine
      command: [redis-server, --appendonly, "no", --save, "", --maxmemory, "256mb", --maxmemory-policy, "allkeys-lru", --aclfile, "/etc/redis/cache.acl"]
      mem_limit: 384m
      volumes:
        - ./redis/cache.acl:/etc/redis/cache.acl:ro
  ```

- **Post-Fix Effect:** Ephemeral caches and IP bursts can never OOM-stall Celery or evict revocations; compromised `worker` cannot enqueue LLM tasks to `enricher` or read plaintext cached chats; plaintext transcripts are never persisted to Redis AOF on disk.
- **Cross-Layer Dependencies:** Aligns with `BE-B-01`, `BE-M-26`, `DB-08`, `DB-14`, `DB-23`, and `FE-M-CFG2` (`REFLEX_REDIS_URL` isolation).
- **Verified References:**
  - https://redis.io/docs/latest/develop/security/acl/
  - https://redis.io/docs/latest/develop/reference/eviction/
  - https://redis.io/docs/latest/operate/oss/management/security/tls/
  - https://docs.celeryq.dev/en/stable/userguide/security.html

---

### Step DB-03: [DB-B-03] Provision Least-Privilege PostgreSQL Roles and Per-Service Credentials

- **Severity:** Blocker
- **Global Phase:** Phase 1
- **Original Review Reference(s):** `DB-B-03` (`database_code_review.md` Sections 1 & 6)
- **Affected File(s) & Line(s):** `backend/.env.example:11`; `backend/compose.yaml:1-155`; `backend/db/migrations/001_initial.sql:93-128`; `003_widgets.sql:124-159`; `011_document_assets.sql:54-73`
- **What Needs to Be Fixed:** Every container (`migrate`, `api`, `dispatcher`, `worker`, `enricher`) inherits the single privileged `postgres` owner/superuser `DATABASE_URL` via `env_file: .env`. Even though `compose.yaml` strips `GOOGLE_API_KEY` from `worker`, an RCE in the PDF/ZIP parser `worker` gives full SQL access to read/exfiltrate all tenants' `chat_messages`, `widgets`, `widget_sessions`, and alter RLS or drop tables.
- **How to Fix It (Production-Ready Implementation):**
  1. Provision five dedicated non-superuser roles (`NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS NOREPLICATION`) in Postgres/Supabase (idempotent SQL bootstrap script / `016` role grants, with passwords supplied via Docker Compose `secrets:` `/run/secrets/db_*_url` **(Proposed New)** or per-service environment variables):
     - `rag_migrator`: Owns application schema/tables; used **only** by `migrate`.
     - `rag_api`: `SELECT, INSERT, UPDATE, DELETE` on active application tables (`REVOKE INSERT, UPDATE, DELETE ON widget_releases FROM rag_api`; `REVOKE ALL ON schema_migrations` except `SELECT` for `/health/ready`).
     - `rag_dispatcher`: `SELECT, UPDATE` **only** on `jobs`, `documents` (`id, state, deleted_at, lifecycle_state, asset_enrichment_*`), `bulk_operations`, `bulk_operation_items`, `deletion_jobs`. Zero grants on `chunks`, `chat_threads`, `chat_messages`, `widgets`, `widget_sessions`.
     - `rag_worker`: `SELECT, UPDATE` on `jobs`, `documents` (ingestion columns only); `SELECT, INSERT, DELETE` on `chunks`, `document_assets`; `INSERT` on `deletion_jobs`. **Zero grants** on `chat_threads`, `chat_messages`, `widgets`, `widget_sessions`, `widget_releases`, `idempotency_keys`, `revoked_sessions`.
     - `rag_enricher`: `SELECT, UPDATE` on `documents` (enrichment/chunk_count columns), `document_assets`, `chunks` (for asset chunks). Zero grants on `chat_*`, `widget*`, `idempotency_keys`.
  2. Update `backend/compose.yaml` so `api`, `dispatcher`, `worker`, `enricher`, and `migrate` each mount only their own `DATABASE_URL` secret/variable and `migrate` runs under `rag_migrator` before downgrading runtime containers.
  3. Add startup check in `db/pool.py` warning/failing in `APP_ENV=production` if `current_user IN ('postgres', 'supabase_admin')` or `rolsuper = true`.

  ```sql
  -- Provisioned out-of-band / bootstrap script (passwords injected via secrets, never hardcoded in migrations)
  REVOKE ALL ON SCHEMA public FROM PUBLIC;
  GRANT USAGE ON SCHEMA public TO rag_api, rag_dispatcher, rag_worker, rag_enricher;

  GRANT SELECT, INSERT, UPDATE, DELETE ON
      tenants, tenant_memberships, documents, jobs, chunks, document_assets,
      chat_threads, chat_messages, widgets, widget_config_versions, widget_documents,
      widget_origins, widget_sessions, deletion_jobs, idempotency_keys,
      bulk_operations, bulk_operation_items, revoked_sessions
      TO rag_api;
  GRANT SELECT, INSERT ON widget_releases TO rag_api;
  GRANT SELECT ON schema_migrations TO rag_api;

  GRANT SELECT, UPDATE ON jobs, documents, bulk_operations, bulk_operation_items, deletion_jobs TO rag_dispatcher;
  GRANT SELECT, UPDATE ON jobs, documents TO rag_worker;
  GRANT SELECT, INSERT, DELETE ON chunks, document_assets TO rag_worker;
  GRANT INSERT ON deletion_jobs TO rag_worker;

  GRANT SELECT, UPDATE ON documents, document_assets, chunks TO rag_enricher;
  GRANT INSERT, DELETE ON chunks TO rag_enricher;
  ```

- **Post-Fix Effect:** Confines untrusted parser `worker` strictly to ingestion tables (`jobs`, `documents`, `chunks`, `document_assets`, `deletion_jobs` insert), eliminating cross-surface chat/widget/session/DDL compromise.
- **Cross-Layer Dependencies:** Paired with `BE-B-01`, `DB-04` (`016` migration RLS), and `DB-07` (audit script).
- **Verified References:**
  - https://www.postgresql.org/docs/current/ddl-rowsecurity.html
  - https://docs.docker.com/reference/compose-file/secrets/

---

### Step DB-04: [DB-M-04] Harden Row-Level Security (`FORCE RLS`, `REVOKE anon`, Cached `(SELECT auth.uid())`, `document_assets` Fix & `016` Schema Foundations)

- **Severity:** Major
- **Global Phase:** Phase 1
- **Original Review Reference(s):** `DB-M-04` (`database_code_review.md` Sections 1, 2, 6)
- **Affected File(s) & Line(s):** `backend/db/migrations/011_document_assets.sql:31,54-73`; `001_initial.sql:93-128`; `003_widgets.sql:124-159`; `005_tenants_and_memberships.sql`; `backend/db/migrations/016_security_roles_rls_and_fks.sql` **(Proposed New)**
- **What Needs to Be Fixed:** `document_assets` omits `REVOKE ALL FROM anon`, lacks a `CHECK` on `classification`, and its `WITH CHECK (owner_id = auth.uid())` omits document ownership and `tenant_id` validation (allowing authenticated PostgREST users to attach assets to another user's `document_id`). Migrations `001`, `003`, and `011` invoke `auth.uid()` per row instead of `(SELECT auth.uid())`, omit `REVOKE ALL FROM anon` (`001`, `003`, `005`, `011`, `schema_migrations`), omit `tenant_id` membership checks in policies, and **zero** tables set `FORCE ROW LEVEL SECURITY`. Additionally, Phase 2 requires `revoked_sessions` (`DB-B-02`), `deletion_jobs.tenant_id ON DELETE RESTRICT` (`DB-B-06`), and `bulk_operation_items.document_name` (`DB-N-07`).
- **How to Fix It (Production-Ready Implementation):**
  Create `backend/db/migrations/016_security_roles_rls_and_fks.sql` **(Proposed New)** (transactional):
  1. Create `revoked_sessions` table (`digest text PRIMARY KEY`, `expires_at timestamptz NOT NULL`, `created_at timestamptz NOT NULL DEFAULT now()`).
  2. Add `bulk_operation_items.document_name text NOT NULL DEFAULT ''`.
  3. Replace `deletion_jobs_tenant_id_fkey` (`ON DELETE CASCADE`) with `ON DELETE RESTRICT` so tenants cannot be purged while external Cloudinary cleanup manifests remain pending.
  4. Add `CHECK (classification IN ('L0_PUBLIC','L1_INTERNAL','L2_CONFIDENTIAL','L3_RESTRICTED','L4_REGULATED','UNCLASSIFIED'))` on `document_assets` (`NOT VALID` -> `VALIDATE CONSTRAINT`).
  5. Revoke all privileges on all 19+ tables (including `schema_migrations` and `revoked_sessions`) from `anon` and `PUBLIC` if roles exist.
  6. Enable **and `FORCE ROW LEVEL SECURITY`** on all application tables, rewrite `001`/`003`/`011` policies to use `(SELECT auth.uid())` + active `tenant_memberships` checks, and fix `document_assets_owner_policy` `WITH CHECK` to require `EXISTS (SELECT 1 FROM documents d WHERE d.id = document_assets.document_id AND d.owner_id = (SELECT auth.uid()) AND d.tenant_id = document_assets.tenant_id)`. Also add `TO rag_api` / `rag_worker` / `rag_dispatcher` / `rag_enricher` policy clauses or `current_setting('app.user_id', true)` scoping so `FORCE ROW LEVEL SECURITY` works seamlessly with non-`BYPASSRLS` backend roles (`DB-03`).

  ```sql
  -- backend/db/migrations/016_security_roles_rls_and_fks.sql (Proposed New)
  -- 1. Durable session revocation fallback (B-02)
  CREATE TABLE IF NOT EXISTS revoked_sessions (
      digest text PRIMARY KEY,
      expires_at timestamptz NOT NULL,
      created_at timestamptz NOT NULL DEFAULT now()
  );

  -- 2. Preserve deleted document name in bulk history (N-07)
  ALTER TABLE bulk_operation_items
      ADD COLUMN IF NOT EXISTS document_name text NOT NULL DEFAULT '';

  -- 3. Prevent tenant delete from destroying pending Cloudinary tombstones (B-06)
  ALTER TABLE deletion_jobs DROP CONSTRAINT IF EXISTS deletion_jobs_tenant_id_fkey;
  ALTER TABLE deletion_jobs
      ADD CONSTRAINT deletion_jobs_tenant_id_fkey
      FOREIGN KEY (tenant_id) REFERENCES tenants(id) ON DELETE RESTRICT;

  -- 4. Fix document_assets classification constraint (M-04)
  ALTER TABLE document_assets
      ADD CONSTRAINT document_assets_classification_chk
      CHECK (classification IN ('L0_PUBLIC','L1_INTERNAL','L2_CONFIDENTIAL','L3_RESTRICTED','L4_REGULATED','UNCLASSIFIED')) NOT VALID;
  ALTER TABLE document_assets VALIDATE CONSTRAINT document_assets_classification_chk;

  -- 5. Lock down anon/PUBLIC, FORCE RLS, and optimize auth.uid() via (SELECT auth.uid())
  DO $$
  DECLARE tbl text;
  BEGIN
      FOREACH tbl IN ARRAY ARRAY[
          'schema_migrations','revoked_sessions','tenants','tenant_memberships',
          'documents','jobs','chunks','document_assets','chat_threads','chat_messages',
          'widgets','widget_config_versions','widget_releases','widget_documents',
          'widget_origins','widget_sessions','deletion_jobs','idempotency_keys',
          'bulk_operations','bulk_operation_items'
      ] LOOP
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
              EXECUTE format('REVOKE ALL ON TABLE %I FROM anon', tbl);
          END IF;
          EXECUTE format('REVOKE ALL ON TABLE %I FROM PUBLIC', tbl);
          EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', tbl);
          EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', tbl);
      END LOOP;

      IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
          DROP POLICY IF EXISTS document_assets_owner_policy ON document_assets;
          CREATE POLICY document_assets_owner_policy ON document_assets
              FOR ALL TO authenticated
              USING (
                  owner_id = (SELECT auth.uid())
                  AND EXISTS (
                      SELECT 1 FROM documents d
                      WHERE d.id = document_assets.document_id
                        AND d.owner_id = (SELECT auth.uid())
                        AND d.tenant_id = document_assets.tenant_id
                  )
              )
              WITH CHECK (
                  owner_id = (SELECT auth.uid())
                  AND EXISTS (
                      SELECT 1 FROM documents d
                      WHERE d.id = document_assets.document_id
                        AND d.owner_id = (SELECT auth.uid())
                        AND d.tenant_id = document_assets.tenant_id
                  )
              );

          DROP POLICY IF EXISTS documents_owner_policy ON documents;
          CREATE POLICY documents_owner_policy ON documents
              FOR ALL TO authenticated
              USING (owner_id = (SELECT auth.uid()) AND tenant_id = (SELECT auth.uid()))
              WITH CHECK (owner_id = (SELECT auth.uid()) AND tenant_id = (SELECT auth.uid()));
          -- Repeat (SELECT auth.uid()) + tenant_id rewrite for jobs, chunks, chat_threads,
          -- chat_messages, widgets, widget_config_versions, widget_origins, widget_sessions.
      END IF;
  END $$;
  ```

- **Post-Fix Effect:** Blocks `anon` PostgREST access across all 20 tables, prevents cross-user asset injection, activates `InitPlan` once-per-statement `auth.uid()` evaluation, and ensures table owners cannot bypass RLS.
- **Cross-Layer Dependencies:** Requires `DB-01` (`migrate.py`), enables `DB-03` (`FORCE RLS` + role isolation), `DB-08` (`revoked_sessions`), `DB-11` (`ON DELETE RESTRICT`), and `DB-07` (audit script).
- **Verified References:**
  - https://supabase.com/docs/guides/database/postgres/row-level-security-performance
  - https://www.postgresql.org/docs/current/ddl-rowsecurity.html
  - https://www.postgresql.org/docs/current/sql-createpolicy.html

---

### Step DB-05: [DB-M-07, DB-M-08] Create Missing Hot-Path, Trigram, and Partial JSONB Indexes Concurrently (`017_concurrent_indexes.sql`)

- **Severity:** Major
- **Global Phase:** Phase 1
- **Original Review Reference(s):** `DB-M-07`, `DB-M-08` (`database_code_review.md` Sections 1 & 4)
- **Affected File(s) & Line(s):** `backend/db/migrations/001_initial.sql:43-46`; `011_document_assets.sql`; `backend/db/repository.py:123,187,228,782-783,1224`; `backend/services/asset_enrichment.py:201`; `backend/db/migrations/017_concurrent_indexes.sql` **(Proposed New)**
- **What Needs to Be Fixed:**
  1. `list_documents` and `list_documents_with_meta` run `LEFT JOIN LATERAL (... FROM jobs WHERE document_id=d.id ORDER BY created_at DESC LIMIT 1)` with no `(document_id, created_at DESC)` index (`DB-M-07`).
  2. Document search uses leading-wildcard `d.name ILIKE '%...%' OR d.id::text ILIKE '%...%'` with no `pg_trgm` index on `documents.name` (`DB-M-07`).
  3. `get_ambient_chunks` scans `c.metadata->>'content_type' = 'glossary'` (`DB-M-08`); `asset_enrichment.py` scans `metadata->>'asset_id'` (`DB-M-08`); `get_assets_for_pages` unnests `a.occurrences` without a GIN index (`DB-M-08`).
- **How to Fix It (Production-Ready Implementation):**
  Create `backend/db/migrations/017_concurrent_indexes.sql` **(Proposed New)** with `-- transactional: false` header:

  ```sql
  -- transactional: false
  -- Migration 017 (Proposed New): Zero-downtime concurrent indexes for listing, search, JSONB, and queues.

  CREATE INDEX CONCURRENTLY IF NOT EXISTS jobs_document_created_idx
      ON jobs (document_id, created_at DESC);

  CREATE INDEX CONCURRENTLY IF NOT EXISTS documents_name_trgm_idx
      ON documents USING gin (name gin_trgm_ops);

  CREATE INDEX CONCURRENTLY IF NOT EXISTS chunks_doc_glossary_idx
      ON chunks (document_id, ordinal)
      WHERE metadata->>'content_type' = 'glossary';

  CREATE INDEX CONCURRENTLY IF NOT EXISTS chunks_doc_asset_id_idx
      ON chunks (document_id, (metadata->>'asset_id'))
      WHERE metadata->>'asset_id' IS NOT NULL;

  CREATE INDEX CONCURRENTLY IF NOT EXISTS document_assets_occurrences_gin_idx
      ON document_assets USING gin (occurrences jsonb_path_ops);

  CREATE INDEX CONCURRENTLY IF NOT EXISTS widgets_owner_updated_at_idx
      ON widgets (owner_id, updated_at DESC);

  CREATE INDEX CONCURRENTLY IF NOT EXISTS widget_sessions_expires_at_idx
      ON widget_sessions (expires_at);

  CREATE INDEX CONCURRENTLY IF NOT EXISTS revoked_sessions_expires_at_idx
      ON revoked_sessions (expires_at);
  ```

  In `backend/db/repository.py:123` (`build_document_filter_sql`), detect valid UUID strings via `UUID(clean_search)` and emit exact `d.id = %s` instead of `d.id::text ILIKE %s` so primary key lookups remain sargable.

- **Post-Fix Effect:** Eliminates per-document `jobs` full scans, accelerates document search and asset/glossary lookups from O(N chunks) to index scans, and prepares expiry indexes for Phase 6 sweepers without blocking live writes.
- **Cross-Layer Dependencies:** Requires `DB-01` (`-- transactional: false` in `migrate.py`); speeds up `DB-12`, `DB-19`, and `DB-22`.
- **Verified References:**
  - https://www.postgresql.org/docs/current/sql-createindex.html#SQL-CREATEINDEX-CONCURRENTLY
  - https://www.postgresql.org/docs/current/pgtrgm.html

---

### Step DB-06: [DB-M-01, DB-N-12] Harden Connection Pool, Port `5432`/`6543` Guards, TLS Verification, and Budget Sizing

- **Severity:** Major (includes Nit `DB-N-12`)
- **Global Phase:** Phase 1
- **Original Review Reference(s):** `DB-M-01`, `DB-N-12` (`database_code_review.md` Sections 1, 5, 6)
- **Affected File(s) & Line(s):** `backend/db/pool.py:13-53`; `backend/core/config.py:178-179`; `backend/.env.example:11,55-56`; `backend/compose.yaml:92,129`
- **What Needs to Be Fixed:** Total peak DB connections per replica hit 27 (47 at 2× replicas), threatening Supabase Free/Micro (`max_connections=60`). `pool.py` lacks `idle_in_transaction_session_timeout`, `max_lifetime`, `max_idle`, `prepare_threshold=None` guard for port `6543`, and post-fork safety if Celery `--concurrency > 1`. `_configure_connection` silently swallows errors, and `.env.example:11` specifies `sslmode=require` (no server certificate verification).
- **How to Fix It (Production-Ready Implementation):**
  1. In `backend/db/pool.py`:
     - Add `-c idle_in_transaction_session_timeout=30000` to `CONNECTION_KWARGS["options"]`.
     - Detect Transaction Pooler port `6543` via `urlsplit(settings.database_url).port`: allow `prepare_threshold=None` ONLY for `api` (with `SET LOCAL` per retrieval query), and **raise `RuntimeError`** if `SERVICE_ROLE in ("worker", "enricher", "dispatcher", "migrate")` is pointed at port `6543` (since `pg_try_advisory_lock` requires session mode `5432`).
     - Pass `max_lifetime=1800.0`, `max_idle=300.0` to `ConnectionPool(...)`.
     - Log `logger.warning(...)` once in `_configure_connection` when `SET hnsw.iterative_scan` fails (`pgvector < 0.8.0`).
     - Register Celery `worker_process_init` / `worker_process_shutdown` signals in `workers/celery_app.py` to clear/close `pool` across forks.
  2. Resize `DB_POOL_MAX_SIZE` per Compose service (`api: 8`, `dispatcher: 2`, `worker: 2`, `enricher: 2`) -> **16 total connections per replica** (down from 27).
  3. Update `backend/.env.example:11` to `sslmode=verify-full` (plus optional `PGSSLROOTCERT` path) and add startup check in `config.py` rejecting `sslmode=disable`/`allow`/`prefer`/`require` when `APP_ENV=production`.

- **Post-Fix Effect:** Prevents `53300 too_many_connections` on Supabase Micro, closes stalled idle-in-tx transactions within 30s, prevents MITM DB downgrade via `sslmode=verify-full`, and surfaces pgvector version mismatches in logs.
- **Cross-Layer Dependencies:** Paired with `DB-03`, `DB-01`, `DB-19`, and `BE-M-26`.
- **Verified References:**
  - https://www.psycopg.org/psycopg3/docs/advanced/pool.html
  - https://supabase.com/docs/guides/database/connecting-to-postgres
  - https://supabase.com/docs/guides/platform/ssl-enforcement
  - https://www.postgresql.org/docs/current/runtime-config-client.html#GUC-STATEMENT-TIMEOUT

---

### Step DB-07: [DB-M-18] Expand `verify_security_grants.sql` and `run_migrations_and_audit.py` to Audit All Tables, `FORCE RLS`, and Cross-Tenant Joins

- **Severity:** Major
- **Global Phase:** Phase 1
- **Original Review Reference(s):** `DB-M-18` (`database_code_review.md` Sections 1 & 3)
- **Affected File(s) & Line(s):** `backend/db/verify_security_grants.sql:25-84`; `backend/db/run_migrations_and_audit.py:22-33,72-81`
- **What Needs to Be Fixed:** `verify_security_grants.sql` omits `schema_migrations` and `revoked_sessions`, reads `pg_tables.rowsecurity` instead of `pg_class.relforcerowsecurity`, ignores `SECURITY DEFINER` (`pg_proc.prosecdef`), omits `pg_trgm` extension verification, and checks cross-tenant integrity only on `widget_documents`. `run_migrations_and_audit.py` uses fragile `sql_text.split(";")` and flags `anon` grants on only 5 of 20 tables.
- **How to Fix It (Production-Ready Implementation):**
  1. Update `backend/db/verify_security_grants.sql` to:
     - Query `pg_class.relrowsecurity` AND `pg_class.relforcerowsecurity` for **all** `public` tables (`relkind = 'r'`).
     - Flag **any** `anon` or `PUBLIC` grant on any `public` table or sequence.
     - Inspect `pg_proc` for `prosecdef = true` functions in `public` without pinned `search_path`.
     - Verify `vector` (`>= 0.8.0` warning/check) and `pg_trgm` in `pg_extension`.
     - Run all 5 cross-tenant/cross-owner joins (`chunks`, `jobs`, `document_assets`, `widget_documents`, `widget_releases`).
  2. Replace `_split_sql_statements` + positional `titles` indexing in `backend/db/run_migrations_and_audit.py` with named `(title, sql, validator_fn)` check tuples and fail non-zero on **any** `anon`/`PUBLIC` grant, missing `relrowsecurity` or `relforcerowsecurity`, or non-zero cross-tenant rows.

- **Post-Fix Effect:** Automated CI and pre-deploy audits catch RLS regressions, stray `anon` grants, `SECURITY DEFINER` exposure, and tenant drift across every table before launch.
- **Cross-Layer Dependencies:** Paired with `DB-03`, `DB-04`, and `BE-M-27` (CI audit job).
- **Verified References:**
  - https://www.postgresql.org/docs/current/ddl-rowsecurity.html

---

### Phase 2: Core ACID, Lock Ordering, Workers & Cache Coherence

---

### Step DB-08: [DB-B-02] Make `SessionRevocationStore` Durable Across Replicas and Fail Closed on Unavailability

- **Severity:** Blocker
- **Global Phase:** Phase 2
- **Original Review Reference(s):** `DB-B-02` (`database_code_review.md` Sections 1 & 7)
- **Affected File(s) & Line(s):** `backend/core/session_store.py:42-150`; `backend/core/auth.py:102-104`; `backend/api/routes/auth.py:239-247`
- **What Needs to Be Fixed:** `SessionRevocationStore.are_any_revoked()` returns `False` (fail-open) whenever Redis is unreachable or its 30s circuit breaker trips, allowing logged-out JWTs to be replayed across API replicas until natural `exp`. Additionally, the `50_000`-entry local LRU fallback can evict valid revocations early under load.
- **How to Fix It (Production-Ready Implementation):**
  1. Write every revocation (`revoke()`) to **both** `redis-broker` (`SETEX rag:revoked:{digest}`) **and** PostgreSQL `revoked_sessions` (`INSERT INTO revoked_sessions (digest, expires_at) VALUES (%s, to_timestamp(%s)) ON CONFLICT (digest) DO UPDATE SET expires_at = GREATEST(revoked_sessions.expires_at, EXCLUDED.expires_at)`).
  2. In `are_any_revoked(identifiers)`:
     - Check local positive cache first.
     - Query `redis-broker` (`EXISTS` / `MGET`).
     - If Redis is unavailable or circuit-broken, query PostgreSQL `SELECT 1 FROM revoked_sessions WHERE digest = ANY(%s) AND expires_at > now() LIMIT 1`.
     - If **both** Redis and PostgreSQL fail (or `strict_fail_closed=True` and Redis is unreachable without DB fallback), **raise `RevocationStoreUnavailable`** -> mapped in `core/auth.py` to **HTTP `503 Service Unavailable`** with `Retry-After: 5` (never `return False`).
  3. Also check `revocation_store.are_any_revoked()` inside `auth.py:refresh_session()` (`DB` + `BE-M-08` Contract 1).

  ```python
  # backend/core/session_store.py (are_any_revoked excerpt)
  class RevocationStoreUnavailable(RuntimeError):
      pass

  # Inside SessionRevocationStore.are_any_revoked:
  if self._redis_available():
      try:
          keys = [f"rag:revoked:{d}" for d in digests]
          vals = [self._redis.exists(keys[0])] if len(keys) == 1 else self._redis.mget(keys)
          if any(v is not None and v != 0 for v in vals):
              return True
          return False
      except Exception:
          self._trip_redis("Redis revocation lookup failed; falling back to PostgreSQL")

  try:
      with pool().connection() as conn:
          row = conn.execute(
              "SELECT 1 FROM revoked_sessions WHERE digest = ANY(%s) AND expires_at > now() LIMIT 1",
              (digests,),
          ).fetchone()
          return bool(row)
  except Exception as exc:
      raise RevocationStoreUnavailable("Both Redis and DB revocation checks failed") from exc
  ```

- **Post-Fix Effect:** Logged-out tokens remain revoked across replicas even during Redis restarts or outages; total revocation infrastructure outage fails closed (`503`) rather than accepting revoked JWTs.
- **Cross-Layer Dependencies:** Depends on `DB-02` (`redis-broker`) and `DB-04` (`revoked_sessions` table). Aligns with `BE-M-03`, `BE-M-08`, and `FE` `AuthState` Contract 1 (`503` retry banner, never clearing workspace on `503`).
- **Verified References:**
  - https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html
  - https://cheatsheetseries.owasp.org/cheatsheets/JSON_Web_Token_for_Java_Cheat_Sheet.html

---

### Step DB-09: [DB-B-04, DB-M-03] Fix `dispatcher.py` Claim-Before-Enqueue and Enforce Global Lock Order Across `dispatcher.py` and `retry_job()`

- **Severity:** Blocker (`DB-B-04`) + Major (`DB-M-03`)
- **Global Phase:** Phase 2
- **Original Review Reference(s):** `DB-B-04`, `DB-M-03` (`database_code_review.md` Sections 1, 4, 5)
- **Affected File(s) & Line(s):** `backend/workers/dispatcher.py:12-51,55-94`; `backend/workers/ingestion.py:739-745`; `backend/db/repository.py:357-383,494-516`
- **What Needs to Be Fixed:**
  1. `dispatcher.py` holds `FOR UPDATE SKIP LOCKED` DB row locks while making up to 20 synchronous Redis `celery_app.send_task()` calls (`L51, L87`). If the 15th call times out, the DB transaction rolls back `dispatched_at`, causing duplicate task floods on the next pass.
  2. `dispatcher.py` locks `jobs` before updating `documents` (`L14-L38`), and `repository.py:retry_job()` (`L494-L516`) locks `jobs` (`FOR UPDATE OF j`) before updating `documents`—the exact opposite of `ingestion.py` and `soft_delete_document()` (`documents` -> `jobs`), triggering `40P01` AB/BA deadlocks.
  3. `retry_job()` also omits `AND d.lifecycle_state != 'quarantined'`, letting users re-queue DLP-quarantined documents.
- **How to Fix It (Production-Ready Implementation):**
  1. **Claim-Before-Enqueue in `dispatcher.py`:**
     - **Pass 1 (Stale Recovery):** Recover stale `jobs` in a short txn (`LIMIT 50`, checking `pg_try_advisory_xact_lock`), collecting affected `document_id`s; commit; then in a second txn lock `documents` (`ORDER BY id ASC FOR UPDATE`) before syncing `state='failed'` (`WHERE state='pending' AND NOT EXISTS (active job)`).
     - **Pass 2 (Claim):** Inside a short txn, claim up to 20 due `jobs` (`FOR UPDATE OF j SKIP LOCKED`), immediately `UPDATE jobs SET dispatched_at=now()`, and **COMMIT** before calling `celery_app.send_task()`.
     - **Pass 3 (Enqueue Outside DB Lock):** Loop over committed `job_ids` and call `celery_app.send_task(...)` inside per-item `try/except`; if broker publish fails, reset `dispatched_at = NULL` in a short cleanup query (or let 60s lease expire). Apply the identical claim-then-enqueue split to `dispatch_enrichment_once()`.
  2. **Fix `repository.py:retry_job()`:** Lock `documents` first (`SELECT id, deleted_at, lifecycle_state FROM documents WHERE id = (SELECT document_id FROM jobs WHERE id=%s) AND owner_id=%s FOR UPDATE`), verify `deleted_at IS NULL AND lifecycle_state != 'quarantined'`, then lock and update `jobs`, then update `documents`.

  ```python
  # backend/workers/dispatcher.py (claim-before-enqueue pattern)
  with pool().connection() as conn:
      rows = conn.execute(
          "SELECT j.id FROM jobs j JOIN documents d ON d.id = j.document_id "
          "WHERE j.state='queued' AND j.available_at<=now() AND d.deleted_at IS NULL "
          "AND (j.dispatched_at IS NULL OR j.dispatched_at<now()-interval '60 seconds') "
          "ORDER BY j.created_at LIMIT 20 FOR UPDATE OF j SKIP LOCKED"
      ).fetchall()
      job_ids = [r["id"] for r in rows]
      if job_ids:
          conn.execute("UPDATE jobs SET dispatched_at=now() WHERE id=ANY(%s)", (job_ids,))
  # Transaction committed and row locks released BEFORE Redis network I/O
  for jid in job_ids:
      try:
          celery_app.send_task("rag.ingest", args=[str(jid)], retry=False, expires=120)
      except Exception:
          logger.exception("Failed to enqueue job %s; clearing dispatched_at", jid)
          with pool().connection() as conn:
              conn.execute("UPDATE jobs SET dispatched_at=NULL WHERE id=%s", (jid,))
  ```

- **Post-Fix Effect:** Eliminates Redis network I/O inside Postgres row locks, eliminates `40P01` AB/BA deadlocks between `dispatcher`/`retry_job` and `ingestion`/`soft_delete_document`, and prevents quarantined documents from being re-queued.
- **Cross-Layer Dependencies:** Paired with `DB-02`, `DB-14`, `DB-20`, and `BE-M-25`.
- **Verified References:**
  - https://www.postgresql.org/docs/current/explicit-locking.html
  - https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html

---

### Step DB-10: [DB-B-05] Fix `statement_timeout` Kills in Ingestion Publishing and Bulk Deletion (`57014` Isolation)

- **Severity:** Blocker
- **Global Phase:** Phase 2
- **Original Review Reference(s):** `DB-B-05` (`database_code_review.md` Sections 1 & 5)
- **Affected File(s) & Line(s):** `backend/db/pool.py:21`; `backend/workers/ingestion.py:762-781`; `backend/workers/bulk_deletion_worker.py:31-40,213-225,361`
- **What Needs to Be Fixed:** Global `statement_timeout=15000` (15s) terminates large ingestion chunk inserts (updating HNSW + 2 stored `tsvector` GINs + `gin_trgm_ops`) and 200-doc bulk delete/soft-delete batches. Worse, `bulk_deletion_worker.py` classifies `57014` (`query_canceled` / `statement_timeout`) in `_TRANSIENT_SQLSTATES`, causing it to retry the exact same oversized 200-doc batch 5 times until the entire `bulk_operation` fails. Note: PostgreSQL forbids `COPY FROM` on RLS-enabled tables (`https://www.postgresql.org/docs/current/sql-copy.html`), so `ingestion.py` cannot use `COPY FROM` once `FORCE RLS` (`DB-04`) is active.
- **How to Fix It (Production-Ready Implementation):**
  1. **Ingestion (`backend/workers/ingestion.py:739-781`):** Inside the publish transaction, set `connection.execute("SET LOCAL statement_timeout = '120000'")` and insert `chunks` in **multi-row batches of 500 rows** (using `INSERT INTO chunks (...) VALUES (...), (...)` or `psycopg` pipelined `executemany` in slices of 500) so atomic publication succeeds without tripping 15s timeout or violating RLS `COPY FROM` rules.
  2. **Bulk Deletion (`backend/workers/bulk_deletion_worker.py:31-40`):**
     - **Remove `"57014"` from `_TRANSIENT_SQLSTATES`.**
     - Set `SET LOCAL statement_timeout = '60000'` inside `_process_soft_delete_items` and `_process_permanent_delete_items`.
     - Delete `chunks` in bounded sub-batches (`DELETE FROM chunks WHERE ctid = ANY(ARRAY(SELECT ctid FROM chunks WHERE document_id = ANY(%s) LIMIT 2000))`) inside the loop, and stop rewriting `chunks.policy_version` on soft-delete (`DB-N-05` / Contract 2).
     - On `57014` (or batch failure), catch `psycopg.errors.QueryCanceled` and bisect / fall back to `_isolate_batch_items()` (1 document per short txn) instead of retrying the same 200-doc batch.

- **Post-Fix Effect:** Large documents publish atomically within RLS rules without 15s timeout aborts, and oversized bulk delete batches split cleanly down to single-document transactions instead of failing the whole bulk job.
- **Cross-Layer Dependencies:** Respects `DB-04` (`FORCE RLS` vs `COPY FROM` constraint) and `DB-25` (`DB-N-05` eliminating `chunks.policy_version` bulk rewrites). Aligns with `BE-M-23` and Contract 2.
- **Verified References:**
  - https://www.postgresql.org/docs/current/sql-copy.html
  - https://www.postgresql.org/docs/current/ddl-rowsecurity.html
  - https://www.postgresql.org/docs/current/runtime-config-client.html#GUC-STATEMENT-TIMEOUT

---

### Step DB-11: [DB-B-06] Journal Cloudinary Uploads to `deletion_jobs` on Ingestion Failure and Move Storage Deletes Out of Transactions

- **Severity:** Blocker
- **Global Phase:** Phase 2
- **Original Review Reference(s):** `DB-B-06` (`database_code_review.md` Sections 1 & 5)
- **Affected File(s) & Line(s):** `backend/workers/ingestion.py:118-165,369-375,416-419,556-573,748-754`; `backend/db/migrations/006_classification_and_provenance.sql:44`
- **What Needs to Be Fixed:** When ingestion fails, times out (`57014`), or gets quarantined/trashed mid-run after uploading `cloud_public_id`, `storage_parts`, or `uploaded_asset_keys`, those Cloudinary objects are never deleted or recorded in `deletion_jobs`—leaking storage permanently. Furthermore, `ingestion.py:748-754` invokes synchronous Cloudinary HTTP `delete_asset_storage()` while holding `FOR UPDATE` row locks on both `documents` and `jobs`. (`deletion_jobs.tenant_id ON DELETE CASCADE` is already fixed to `ON DELETE RESTRICT` in Migration `016` / `DB-04`.)
- **How to Fix It (Production-Ready Implementation):**
  1. Maintain an explicit `uploaded_manifest = {"cloud_public_id": None, "storage_parts": [], "asset_keys": []}` in `run_ingestion()` populated immediately as `store_original()` and `store_asset_bytes()` succeed.
  2. Attach `uploaded_manifest` to the document/exception context; on terminal ingestion failure (`attempts >= 3` or policy/upload error), quarantine, or mid-run trash (`ingestion.py:748-754`), insert a `deletion_jobs` row (`state='pending'`) inside the same status-update DB transaction (zero HTTP calls inside DB locks!), and remove `delete_asset_storage()` from inside `ingestion.py:748-754`'s transaction.
  3. Update `documents` (`cloud_public_id=NULL, storage_parts='[]'::jsonb`) when enqueuing cleanup so retries cannot double-reference deleted objects.

- **Post-Fix Effect:** Zero orphaned Cloudinary files after failed/quarantined/trashed ingestions; zero external HTTP calls inside DB `FOR UPDATE` transactions.
- **Cross-Layer Dependencies:** Depends on `DB-04` (`ON DELETE RESTRICT` on `deletion_jobs.tenant_id`) and `DB-13` (`deletion_worker` cleanup execution). Aligns with `BE-M-23` and Contract 2.
- **Verified References:**
  - https://www.postgresql.org/docs/current/explicit-locking.html

---

### Step DB-12: [DB-B-07, DB-M-13] Enforce Single-Writer Enrichment Locking, Atomic `chunk_count` Updates, and Bulk Retry Guards

- **Severity:** Blocker (`DB-B-07`) + Major (`DB-M-13`)
- **Global Phase:** Phase 2
- **Original Review Reference(s):** `DB-B-07`, `DB-M-13` (`database_code_review.md` Sections 1, 4, 5)
- **Affected File(s) & Line(s):** `backend/api/routes/documents.py:528`; `backend/services/asset_enrichment.py:81-291,317`; `backend/workers/enrichment.py:25-91`; `backend/db/bulk_repository.py:330-377,452-505`
- **What Needs to Be Fixed:**
  1. `GET /{document_id}/assets` spawns `schedule_asset_enrichment()` without an advisory lock or `asset_enrichment_state='running'` claim, racing with Celery `enricher` (`DB-B-07`), causing double Gemini Vision billing, `UniqueViolation` on `chunks(document_id, ordinal)`, and mutations on trashed docs.
  2. `asset_enrichment.py` inserts/deletes visual chunks without updating `documents.chunk_count` (`DB-M-13`).
  3. `bulk_repository.py:retry_failed_bulk_operation()` does not guard against `state='processing'` (double-claim/counter race), and `create_bulk_operation()` `all_matching` mode skips post-`INSERT` `confirmed_count` verification (`DB-M-13`).
- **How to Fix It (Production-Ready Implementation):**
  1. Remove `schedule_asset_enrichment()` daemon thread spawning from `GET /v1/documents/{document_id}/assets` (`documents.py:528`); enqueue/re-trigger durable `asset_enrichment_state='pending'` (via explicit `POST /{id}/assets/enrich` or when `asset_enrichment_state='none'`).
  2. Inside `asset_enrichment.py:enrich_document_assets()`, acquire a session advisory lock (`pg_try_advisory_lock(hashtextextended('enrich:' || doc_id, 0))`) AND atomically claim `UPDATE documents SET asset_enrichment_state='running', asset_enrichment_attempts=asset_enrichment_attempts+1, asset_enrichment_heartbeat_at=now() WHERE id=%s AND owner_id=%s AND deleted_at IS NULL AND lifecycle_state='active' AND asset_enrichment_state IN ('none','pending') RETURNING ...`. Add a heartbeat thread in `workers/enrichment.py`.
  3. Inside `asset_enrichment.py`'s per-asset chunk write transaction: lock `SELECT id FROM documents WHERE id=%s AND deleted_at IS NULL AND lifecycle_state='active' FOR UPDATE` before `MAX(ordinal)+1`, perform the `INSERT`/`DELETE` on `chunks`, and atomically update `UPDATE documents SET chunk_count = (SELECT COUNT(*) FROM chunks WHERE document_id=%s) WHERE id=%s`.
  4. In `bulk_repository.py:retry_failed_bulk_operation()`: add `AND state IN ('completed_with_errors', 'failed')` to the `FOR UPDATE` / rejection check (raising `BulkOperationError("OPERATION_ACTIVE", ..., 409)` if `state == 'processing'`). In `create_bulk_operation()` `all_matching` mode, check `if confirmed_count is not None and total_count != int(confirmed_count): connection.rollback(); raise BulkOperationError("SELECTION_CHANGED", ..., 409)` right after `snap_res`.

- **Post-Fix Effect:** Eliminates duplicate Gemini Vision billing and PK collisions, keeps `documents.chunk_count` consistent, prevents trashed docs from being enriched, and eliminates concurrent bulk retry/selection races.
- **Cross-Layer Dependencies:** Aligns with `BE-M-15`, `BE-M-24`, `BE-M-25`, and Contracts 5 & 6 (`409` on retrying active bulk ops).
- **Verified References:**
  - https://www.postgresql.org/docs/current/explicit-locking.html#ADVISORY-LOCKS

---

### Step DB-13: [DB-B-08, DB-M-14] Fix Deletion & Bulk Operation Liveness, Isolate Cleanup Worker from `dispatcher.py`, and Fix Storage Cleanup Verification

- **Severity:** Blocker (`DB-B-08`) + Major (`DB-M-14`)
- **Global Phase:** Phase 2
- **Original Review Reference(s):** `DB-B-08`, `DB-M-14` (`database_code_review.md` Sections 1, 5, 7)
- **Affected File(s) & Line(s):** `backend/workers/deletion_worker.py:24-39,70`; `backend/workers/bulk_deletion_worker.py:64-97,572,611-618`; `backend/workers/dispatcher.py:124-131`; `backend/api/routes/documents.py:772-773`; `backend/services/storage.py:130-169`
- **What Needs to Be Fixed:**
  1. `deletion_worker.py` stale recovery filters `AND attempts < 8`, stranding crashed `in_progress` rows at `attempts = 8` permanently and locking `bulk_operations` in `'pending_cleanup'`.
  2. `bulk_deletion_worker.py` never increments `attempts` in `_claim_next_operation()` or `_reclaim_stale_operations()`, causing an infinite 2-minute OOM/crash loop for poison-pill ops.
  3. `dispatcher.py` runs up to 25 synchronous Cloudinary HTTP `destroy()` calls inline, starving ingestion/enrichment dispatch.
  4. `deletion_worker.py` marks `cleanup_ok=True` when `STORAGE_BACKEND=local` even if `local_deleted=False`, and `storage.py:store_asset_bytes()` silently falls back to local container disk if Cloudinary upload fails.
- **How to Fix It (Production-Ready Implementation):**
  1. In `deletion_worker.py:26-33`:
     ```sql
     UPDATE deletion_jobs
     SET state = 'failed',
         last_error = CASE WHEN attempts >= %s THEN 'stale_claim_exhausted' ELSE 'stale_claim_recovered' END,
         available_at = now(),
         updated_at = now()
     WHERE state = 'in_progress' AND updated_at < now() - interval '5 minutes';
     ```
     And verify `local_deleted` when `settings.storage_backend == "local"` (`cleanup_ok = bool(res.get("local_deleted"))` when local files were referenced).
  2. In `bulk_deletion_worker.py:_reclaim_stale_operations()`:
     ```sql
     UPDATE bulk_operations
     SET attempts = attempts + 1,
         state = CASE WHEN attempts + 1 >= max_attempts THEN 'failed' ELSE 'queued' END,
         last_error = 'stale_worker_claim_recovered',
         worker_claimed_at = NULL, heartbeat_at = NULL,
         available_at = now(), updated_at = now()
     WHERE state = 'processing'
       AND COALESCE(heartbeat_at, worker_claimed_at, updated_at) < now() - interval '2 minutes';
     ```
     Also add `AND attempts < max_attempts` to `_claim_next_operation()`.
  3. Move `run_bulk_worker_tick` and `process_due_deletion_jobs` out of `workers/dispatcher.py` into a dedicated `workers/cleanup_worker.py` **(Proposed New)** Compose service (or dedicated Celery `cleanup` queue), leaving `dispatcher.py` fast and purely DB->broker.
  4. In `backend/services/storage.py:store_asset_bytes()`: when `settings.storage_backend == "cloudinary"`, raise/return failure on Cloudinary upload error instead of writing container-local files across multi-replica deployments.

- **Post-Fix Effect:** Eliminates permanent `'pending_cleanup'` deadlocks and infinite bulk crash loops, prevents slow Cloudinary HTTP calls from blocking document ingestion dispatch, and eliminates silent local-disk asset split-brain.
- **Cross-Layer Dependencies:** Paired with `DB-03` (role grants for `cleanup_worker`), `DB-11`, `BE-M-25`, and Contract 3 (`store_asset_bytes` fail behavior).
- **Verified References:**
  - https://www.postgresql.org/docs/current/explicit-locking.html

---

### Step DB-14: [DB-B-10] Wire `fetch_cache` Redis Invalidation into All Workers and Back `widget_cache` with Redis + Pub/Sub

- **Severity:** Blocker
- **Global Phase:** Phase 2
- **Original Review Reference(s):** `DB-B-10` (`database_code_review.md` Sections 1 & 7)
- **Affected File(s) & Line(s):** `backend/workers/dispatcher.py:1-135`; `backend/workers/enrichment.py:1-91`; `backend/workers/ingestion.py:1-796`; `backend/workers/bulk_deletion_worker.py:485,526`; `backend/services/asset_enrichment.py:290`; `backend/services/widget_cache.py:1-76`; `backend/api/app.py:25-27`
- **What Needs to Be Fixed:** Workers (`dispatcher`, `ingestion`, `enrichment`, `bulk_deletion_worker`) never call `fetch_cache.configure_redis()`, so their `fetch_cache.invalidate_*` calls only mutate empty process-local dicts while API replicas serve stale Redis caches. Meanwhile `api/app.py:26` gates `fetch_cache` Redis on `rate_limit_backend == "redis"`, and `widget_cache` is strictly process-local (`OrderedDict`), leaving revoked widgets or deleted origins live on other API replicas for up to 30s.
- **How to Fix It (Production-Ready Implementation):**
  1. In `backend/api/app.py:25`: configure `fetch_cache.configure_redis(settings.redis_cache_url)` whenever `fetch_cache_enabled` and `fetch_cache_backend in {"auto", "redis"}` and `settings.redis_cache_url` is set.
  2. Call `fetch_cache.configure_redis(get_settings().redis_cache_url)` in `workers/celery_app.py` (`worker_process_init`), `workers/dispatcher.py:main()`, `workers/cleanup_worker.py`, and invalidate `("documents", owner_id)` + `("jobs", owner_id)` at the end of `workers/ingestion.py` and `workers/enrichment.py` after DB commit.
  3. Upgrade `backend/services/widget_cache.py` (`WidgetConfigCache`):
     - Use `redis-cache` (`rag:wc:{public_id}`, 30s TTL; `rag:wc_miss:{public_id}`, 10s negative TTL) as the shared L2 source of truth across API replicas, with a short (2s) local L1 cache.
     - On `invalidate(public_id)`: delete both `rag:wc:{public_id}` and `rag:wc_miss:{public_id}` in Redis **and** `PUBLISH rag:wc:inv <public_id>` so a daemon subscriber thread in every API replica clears its local L1 cache immediately (<50ms).

- **Post-Fix Effect:** Ingestion completions, enrichment completions, bulk deletes, widget revokes, and origin removals take effect across every API replica immediately rather than serving stale caches.
- **Cross-Layer Dependencies:** Depends on `DB-02` (`redis-cache`) and aligns with `BE-B-10` and Contracts 3 & 4.
- **Verified References:**
  - https://redis.io/docs/latest/develop/use-cases/pub-sub/

---

### Step DB-15: [DB-M-02] Preserve DLP `'quarantined'` State in `restore_document()`

- **Severity:** Major
- **Global Phase:** Phase 2
- **Original Review Reference(s):** `DB-M-02` (`database_code_review.md` Sections 1 & 4)
- **Affected File(s) & Line(s):** `backend/db/repository.py:385-406`
- **What Needs to Be Fixed:** `restore_document()` unconditionally executes `SET deleted_at=NULL, lifecycle_state='active', retrieval_enabled=(state='ready')`, silently overriding `lifecycle_state='quarantined'` if a DLP-quarantined document was moved to Trash and restored.
- **How to Fix It (Production-Ready Implementation):**
  Update `backend/db/repository.py:389-393` to lock the row and preserve `'quarantined'` when `screening_status = 'quarantined'` or `quarantine_reason IS NOT NULL`:

  ```sql
  UPDATE documents
  SET deleted_at = NULL,
      lifecycle_state = CASE
          WHEN screening_status = 'quarantined' OR quarantine_reason IS NOT NULL THEN 'quarantined'
          ELSE 'active'
      END,
      retrieval_enabled = CASE
          WHEN screening_status = 'quarantined' OR quarantine_reason IS NOT NULL THEN false
          ELSE (state = 'ready')
      END,
      public_approved = false,
      policy_version = policy_version + 1
  WHERE id = %s AND owner_id = %s AND deleted_at IS NOT NULL
  RETURNING ...;
  ```

- **Post-Fix Effect:** Restoring a quarantined document from Trash never clears its DLP quarantine or re-enables retrieval.
- **Cross-Layer Dependencies:** Aligns with `DB-09` (`retry_job` quarantine exclusion) and `BE-M-20` (DLP guard).
- **Verified References:**
  - https://www.postgresql.org/docs/current/explicit-locking.html

---

### Phase 3: Edge Security, Auth/Cookies, Middleware & Trust Boundaries

---

### Step DB-16: [DB-M-15] Harden Distributed Rate Limiter (`auth` Fail-Closed, Lua Clock, Bounded Keys) and Consolidate Redis Pools

- **Severity:** Major
- **Global Phase:** Phase 3
- **Original Review Reference(s):** `DB-M-15` (`database_code_review.md` Sections 1 & 7)
- **Affected File(s) & Line(s):** `backend/core/rate_limiter.py:79,188,221,295`; `backend/api/app.py:24-27,31-35`; `backend/api/routes/health.py:15-21`; `backend/core/redis_pools.py` **(Proposed New)**
- **What Needs to Be Fixed:** `rate_limiter.py` leaves `"auth"` out of `_FAIL_CLOSED_TIERS` (multiplying credential-stuffing allowance by replica count during a Redis outage), passes client `time.time()` instead of server-side clock, maintains an unlocked `_redis_retry_after` float, and creates 4 separate un-capped `Redis.from_url` pools per API process (`rate_limiter.py`, `session_store.py`, `fetch_cache.py`, `health.py`) with no `max_connections`, `health_check_interval`, or TLS check.
- **How to Fix It (Production-Ready Implementation):**
  1. Create `backend/core/redis_pools.py` **(Proposed New)** providing two shared `redis.ConnectionPool` singletons per process: `get_broker_redis()` (`settings.redis_url`) and `get_cache_redis()` (`settings.redis_cache_url`), both configured with `max_connections=32`, `health_check_interval=30`, `socket_connect_timeout=0.5`, `socket_timeout=0.5`, and `ssl_cert_reqs="required"` when `rediss://` is used. Reuse them across `rate_limiter.py`, `fetch_cache.py`, `widget_cache.py`, `session_store.py`, and `health.py`.
  2. Add `"auth"` to `_FAIL_CLOSED_TIERS` in `backend/core/rate_limiter.py:79`.
  3. Guard `_redis_retry_after` updates/reads with a `Lock` (or atomic swap) and bypass middleware limiting on `/health/live` when converted to pure ASGI middleware (`BE-M-04`).
  4. Use Redis 7's `redis.call('TIME')` inside `_REDIS_TOKEN_BUCKET_LUA` (`tonumber(t[1]) + tonumber(t[2]) / 1e6`) — note Redis 7 executes Lua with verbatim/single-master semantics (`eval-scripts` docs), eliminating cross-replica Python `time.time()` clock skew—and enforce bounded key TTL (`<= 300s`) plus edge WAF IP limits.

- **Post-Fix Effect:** Prevents brute-force multiplication on `/v1/auth/*` during Redis blips, eliminates cross-replica clock skew in token buckets, and bounds Redis file descriptors per API process.
- **Cross-Layer Dependencies:** Depends on `DB-02`; aligns with `BE-M-03`, `BE-M-04`, and Contract 1 (`503` handling on FE).
- **Verified References:**
  - https://redis.io/docs/latest/develop/programmability/eval-scripts/
  - https://redis.io/docs/latest/develop/programmability/lua-api/

---

### Step DB-17: [DB-M-16] Configure `rag.security.audit` Handler Across API and Workers and Audit Widget Deletion

- **Severity:** Major
- **Global Phase:** Phase 3
- **Original Review Reference(s):** `DB-M-16` (`database_code_review.md` Sections 1 & 6)
- **Affected File(s) & Line(s):** `backend/db/migrations/013_cleanup_unused_schema.sql:12`; `backend/core/audit.py:19,115`; `backend/api/app.py:62-64`; `backend/api/routes/widgets.py`
- **What Needs to Be Fixed:** Migration `013` dropped `security_audit_events`, and `api/app.py` configures logging only for `"services.rag_service"`, leaving `rag.security.audit` (`audit.py:19`) at Python's default `lastResort` (`WARNING`) so all `INFO` security audit events are silently discarded. `delete_widget()` also emits no audit event.
- **How to Fix It (Production-Ready Implementation):**
  1. In `backend/api/app.py:_configure_logging()` (and a shared `core.logging_setup.configure_audit_logger()` called by `dispatcher.py`, `cleanup_worker.py`, and `celery_app.py`), attach a non-propagating stdout `StreamHandler` at `logging.INFO` to `logging.getLogger("rag.security.audit")` so structured JSON events always reach container log collectors/SIEM.
  2. Emit `emit_audit_event("widget_deleted", decision="tombstone" if permanent else "deny", tenant_id=user.user_id, resource_type="widget", resource_id=widget_id)` in `backend/api/routes/widgets.py:delete_widget()`.
  3. Optionally (if compliance queries require SQL retention beyond log aggregation), add append-only `security_audit_events` partitioned by month with `INSERT`-only grant to `rag_api`/`rag_worker` (`REVOKE UPDATE, DELETE`).

- **Post-Fix Effect:** Guarantees zero silent drops of redacted security audit events across API and worker processes and creates a complete widget lifecycle audit trail.
- **Cross-Layer Dependencies:** Aligns with `BE-M-05` and Contract 6.
- **Verified References:**
  - https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html

---

### Phase 4: Token Scoping, Widget Security, Asset Proxy & Release Immutability

---

### Step DB-18: [DB-M-05] Fix `rollback_widget_version()` Release Immutability, Lock Linked Documents `FOR SHARE`, and Bump `security_epoch` on Revoke

- **Severity:** Major
- **Global Phase:** Phase 4
- **Original Review Reference(s):** `DB-M-05` (`database_code_review.md` Sections 1 & 4)
- **Affected File(s) & Line(s):** `backend/db/widget_repository.py:221-296,314-406,427-443`
- **What Needs to Be Fixed:** `rollback_widget_version()` reads only `config` from `widget_config_versions`, then writes current *draft* `existing["system_instructions"]` and current *draft* `widget_documents` into a new live `widget_releases` row—exposing unreviewed draft prompts/docs on rollback (violating F01 release immutability). Both `publish_widget()` and `rollback_widget_version()` read linked `documents` without `FOR SHARE`, creating a TOCTOU window if a document is reclassified concurrently. `revoke_widget()` also leaves `widgets.security_epoch` unbumped.
- **How to Fix It (Production-Ready Implementation):**
  1. In `backend/db/widget_repository.py:rollback_widget_version()`:
     - Query `SELECT config, system_instructions, approved_documents FROM widget_releases WHERE widget_id = %s AND version = %s` instead of `widget_config_versions`.
     - Extract pinned `document_id`s from `target["approved_documents"]`, lock those `documents` rows with `ORDER BY id ASC FOR SHARE`, verify every one is still `active`, `ready`, `retrieval_enabled=true`, `classification='L0_PUBLIC'`, `public_approved=true`, and refresh `(content_version, policy_version)` into the new release row—restoring `target["system_instructions"]` (and updating `widgets.system_instructions` + `widget_documents` only if `also_update_draft=True`).
  2. In `publish_widget()` (`L233-L238`): add `ORDER BY d.id ASC FOR SHARE OF d` when reading linked `documents`.
  3. In `revoke_widget()` (`L429-L433`): increment `security_epoch = security_epoch + 1` so live checks immediately invalidate any cached session epoch.

- **Post-Fix Effect:** Rolling back a widget restores the exact immutable config, instructions, and document set of the target release without leaking draft edits, and prevents reclassification TOCTOU races at publish/rollback time.
- **Cross-Layer Dependencies:** Enforces Contract 3 alongside `BE-B-05`, `BE-M-09`, `DB-14` (`widget_cache` Pub/Sub invalidation), and `FE-M-WGT*` version history UI.
- **Verified References:**
  - https://www.postgresql.org/docs/current/explicit-locking.html

---

### Phase 5: RAG Provenance, Search Performance & Query Bounds

---

### Step DB-19: [DB-M-06] Fix `search_chunks` 3-Way `OR` Plan, Verify pgvector `>= 0.8.0`, Guard `::tsquery` Backslashes, and Merge Ready-Doc Precheck

- **Severity:** Major
- **Global Phase:** Phase 5
- **Original Review Reference(s):** `DB-M-06` (`database_code_review.md` Sections 1 & 4)
- **Affected File(s) & Line(s):** `backend/db/pool.py:25-39`; `backend/db/repository.py:524-551,572-686`; `backend/services/rag_service.py:630-660`
- **What Needs to Be Fixed:** `SET hnsw.iterative_scan = relaxed_order` silently fails on pgvector `< 0.8.0` (truncating filtered ANN recall). In `search_chunks`, the 3-way `OR` across `search_tsv @@`, `search_tsv_simple @@`, and `% <% c.content` prevents Postgres from combining GIN indexes efficiently (`BitmapOr` often falls back to a sequential scan alongside `CROSS JOIN query_or`), literal backslashes `\` in lexemes can throw `invalid syntax in tsquery`, and `_verify_ready_documents` adds an extra SQL RTT per search (up to 12 queries/turn).
- **How to Fix It (Production-Ready Implementation):**
  1. In `pool.py:_configure_connection`: query `extversion` of `vector` once per process and emit an explicit `ERROR`/`CRITICAL` log if `< 0.8.0` (so operators never ship silent filtered HNSW recall truncation).
  2. In `repository.py:search_chunks`:
     - Replace `string_agg(quote_literal(lex), ' | ')::tsquery` with a safe Python/SQL sanitization helper stripping `\`, `'`, `:`, `&`, `|`, `!`, `(`, `)`, `*` from lexemes before building `to_tsquery` (or build `tsquery` safely with `phraseto_tsquery`/`plainto_tsquery` / regex-cleaned tokens).
     - Rewrite the `lexical_candidates` query from a 3-way `OR` into a `UNION` of 3 separate `LIMIT`ed index-driven branches (`en_hits UNION sm_hits UNION trgm_hits`), each joining `documents d` with the exact security predicates.
     - Merge `_verify_ready_documents` into the retrieval check (or keep a single query returning authorized `document_ids` alongside `dense_rows`) to eliminate 1 SQL RTT per `search_chunks` call.

- **Post-Fix Effect:** Guarantees GIN/trgm index usage on lexical retrieval, prevents HTTP 500 `tsquery` syntax crashes on backslashes, catches outdated pgvector installs loudly, and cuts retrieval DB RTTs by ~33%.
- **Cross-Layer Dependencies:** Paired with `DB-05`, `DB-06`, and `BE-M-17` / `BE-M-21`.
- **Verified References:**
  - https://github.com/pgvector/pgvector/blob/master/README.md#iterative-index-scans
  - https://www.postgresql.org/docs/current/pgtrgm.html

---

### Step DB-20: [DB-M-09] Bound `get_document_chunks()`, `get_chat_thread_with_messages()`, `dispatcher.py` Stale Queries, and Tombstone Replay

- **Severity:** Major
- **Global Phase:** Phase 5
- **Original Review Reference(s):** `DB-M-09` (`database_code_review.md` Sections 1 & 4)
- **Affected File(s) & Line(s):** `backend/db/repository.py:280-290,906-959`; `backend/workers/dispatcher.py:14-18,58-62`; `backend/workers/deletion_worker.py:121-130`
- **What Needs to Be Fixed:** Unbounded `SELECT` queries in `get_document_chunks()`, `get_chat_thread_with_messages()`, `duplicate_chat_thread()`, `replay_tombstones_after_restore()`, and `dispatcher.py` stale recoveries can exhaust API/worker RAM or hit `statement_timeout` on large documents, long chat threads, or large backup restores.
- **How to Fix It (Production-Ready Implementation):**
  1. Add `after_ordinal: int = -1, limit: int = 200` (capped `<= 500`) to `get_document_chunks()` and `get_chat_thread_with_messages()` (`ORDER BY ordinal ASC LIMIT %s`).
  2. Add `LIMIT 50` to `stale_jobs` (`dispatcher.py:14-18`) and `stale_docs` (`dispatcher.py:58-62`).
  3. Rewrite `duplicate_chat_thread()` (`repository.py:925-939`) as a single set-based `INSERT INTO chat_messages (...) SELECT gen_random_uuid(), %s, ordinal, ... FROM chat_messages WHERE thread_id=%s`.
  4. Rewrite `replay_tombstones_after_restore()` (`deletion_worker.py:121-130`) to keyset-paginate `deletion_jobs` in batches of `500` `document_id`s per short transaction (`ORDER BY document_id`).

- **Post-Fix Effect:** Bounds memory and query duration on transcripts, threads, thread duplication, job recovery, and PITR tombstone replay.
- **Cross-Layer Dependencies:** Aligns with Contract 6 (`BE` transcript/thread pagination and `FE` incremental loading).
- **Verified References:**
  - https://www.postgresql.org/docs/current/runtime-config-client.html#GUC-STATEMENT-TIMEOUT

---

### Step DB-21: [DB-M-10] Enforce Server-Authoritative `source_provenance` and Invalidate Stale Provenance on Message Edits

- **Severity:** Major
- **Global Phase:** Phase 5
- **Original Review Reference(s):** `DB-M-10` (`database_code_review.md` Sections 1 & 4)
- **Affected File(s) & Line(s):** `backend/api/routes/chats.py:125`; `backend/db/repository.py:981-1038,1041-1082`
- **What Needs to Be Fixed:** `append_chat_message()` persists client-supplied `source_provenance` and sets `provenance_verified = bool(prov)` (`TRUE`), allowing an authenticated user to forge trusted provenance records on arbitrary chat messages. `update_chat_message()` updates `content` or `sources` without clearing `source_provenance` or `provenance_verified`.
- **How to Fix It (Production-Ready Implementation):**
  1. In `repository.py:append_chat_message()`: require explicit `provenance_verified: bool = False` parameter controlled strictly by server-verified callers (`rag_service` / signed `provenance_token` verification in `chats.py:append_message` per Contract 5); ignore/clear `source_provenance` (`[]`, `provenance_verified=False`) when a client submits `POST /v1/chats/{id}/messages` without a valid server-signed `provenance_token`.
  2. In `repository.py:update_chat_message()`: whenever `content is not None` or `sources is not None`, append `source_provenance = '[]'::jsonb, provenance_verified = false` to `updates` (unless updated with a freshly verified server provenance payload).

- **Post-Fix Effect:** Clients can no longer forge `provenance_verified=true` entries, and edited assistant messages never carry stale provenance from before the edit.
- **Cross-Layer Dependencies:** Enforces Contract 5 alongside `BE-B-06`, `BE-M-17`, `BE-M-21`, and `FE` chat persistence.
- **Verified References:**
  - https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html

---

### Phase 6: Retention/GDPR, Probes & Hygiene

---

### Step DB-22: [DB-M-11] Add Bounded TTL Sweepers for Idempotency Keys, Expired Widget Sessions, Orphaned Threads, Bulk Ops, and Completed Deletion Jobs

- **Severity:** Major
- **Global Phase:** Phase 6
- **Original Review Reference(s):** `DB-M-11` (`database_code_review.md` Sections 1, 2, 4, 5)
- **Affected File(s) & Line(s):** `backend/db/repository.py:1109-1160`; `backend/db/widget_repository.py:659-700,812-826`; `008_idempotency_and_usage_ledger.sql:4-17`; `012_bulk_operations.sql:5-60`; `backend/workers/maintenance.py` **(Proposed New)**
- **What Needs to Be Fixed:** Zero TTL sweepers exist: expired `idempotency_keys` stay forever unless the exact key is retried, crashed `'in_progress'` idempotency rows block client retries for 24h, expired `widget_sessions` and orphaned visitor `chat_threads` accumulate without bound, and terminal `bulk_operations`/`bulk_operation_items` and completed `deletion_jobs` grow indefinitely.
- **How to Fix It (Production-Ready Implementation):**
  Create `backend/workers/maintenance.py` **(Proposed New)** (invoked periodically every 5–15 min from `cleanup_worker.py` or Celery Beat, using bounded `LIMIT 1000` batches per txn so autovacuum and locks stay light):
  1. **Crashed Idempotency Recovery:** `DELETE FROM idempotency_keys WHERE ctid = ANY(ARRAY(SELECT ctid FROM idempotency_keys WHERE state='in_progress' AND created_at < now() - interval '5 minutes' LIMIT 1000))`.
  2. **Expired Idempotency Keys & Revoked Sessions:** `DELETE` where `expires_at < now() - interval '1 hour'` (`LIMIT 1000`).
  3. **Expired Widget Sessions & Orphaned Widget Threads:** `DELETE FROM widget_sessions` where `expires_at < now() - interval '7 days'` (`LIMIT 1000`); then `DELETE FROM chat_threads` where `source='widget'` AND `updated_at < now() - interval '7 days'` AND `NOT EXISTS (SELECT 1 FROM widget_sessions ws WHERE ws.thread_id = chat_threads.id)` (`LIMIT 1000`).
  4. **Aged Bulk Ops & Completed Deletion Jobs:** `DELETE FROM bulk_operations` (cascading `bulk_operation_items`) where `state IN ('completed','completed_with_errors','failed') AND completed_at < now() - interval '30 days'`; retain minimal tombstone or purge `deletion_jobs` where `state='completed' AND completed_at < now() - interval '90 days'`.

- **Post-Fix Effect:** Caps table/index bloat across anonymous widget traffic and idempotency caches, and unblocks crashed idempotency keys within 5 minutes instead of 24 hours.
- **Cross-Layer Dependencies:** Uses indexes added in `DB-05` (`widget_sessions_expires_at_idx`, `revoked_sessions_expires_at_idx`) and aligns with `DB-29` (`idempotency` failed-state fix).
- **Verified References:**
  - https://www.postgresql.org/docs/current/routine-vacuuming.html

---

### Step DB-23: [DB-M-12] Implement GDPR User-Account Deletion Pipeline and Eliminate Plaintext Redis Cache Exposure

- **Severity:** Major
- **Global Phase:** Phase 6
- **Original Review Reference(s):** `DB-M-12` (`database_code_review.md` Sections 1, 6, 7)
- **Affected File(s) & Line(s):** `001`–`015`; `backend/services/fetch_cache.py:213-216`; `backend/api/routes/documents.py:482,508,540`; `backend/api/routes/chats.py:78`
- **What Needs to Be Fixed:** There is no user-account deletion pipeline to purge a user's DB rows, Cloudinary originals/parts/assets, and Redis caches upon account deletion (`auth.users`). Additionally, `/transcript`, `/preview` signed URLs, and `/chats/{thread_id}` store plaintext customer content and credentials inside Redis cache (`rag:fc:*`), which previously persisted to disk AOF.
- **How to Fix It (Production-Ready Implementation):**
  1. **GDPR User Deletion Endpoint & Service (`DELETE /v1/auth/me` or admin account-delete webhook + `repository.purge_user_account(user_id)`):**
     - Mark all user `documents` tombstoned, enqueue every file's `cloud_public_id`, `storage_parts`, and `document_assets` keys into `deletion_jobs` (`state='pending'`), and delete `chunks`, `document_assets`, `jobs`, `documents`, `chat_threads`, `widgets`, `idempotency_keys`, `bulk_operations`.
     - Leave `tenants` row intact (`status='deleted'`) **only** until all `deletion_jobs` for that `tenant_id` reach `'completed'` (enforced by `DB-04` `ON DELETE RESTRICT`), then delete `tenants` in `maintenance.py` once `NOT EXISTS (SELECT 1 FROM deletion_jobs WHERE tenant_id = t.id AND state != 'completed')`.
     - Invalidate `fetch_cache` namespaces (`documents`, `chats`, `widgets`, `jobs`) and revoke active user sessions in `SessionRevocationStore`.
  2. **Plaintext Cache Minimization:** Disable Redis L2 caching on `/v1/documents/{id}/preview` (keep short-lived signed URL generation uncached or RAM-only) and `/v1/documents/{id}/transcript` (`fetch_cache` bypassed or `ttl_sec=0` in `documents.py:482,508` when strict data-residency mode is enabled), complementing `DB-02`'s AOF-disabled `redis-cache`.

- **Post-Fix Effect:** Complete, verifiable erasure of user data across PostgreSQL, Cloudinary, and Redis without breaking pending storage cleanup manifests.
- **Cross-Layer Dependencies:** Depends on `DB-02` (RAM-only `redis-cache`), `DB-04` (`ON DELETE RESTRICT`), and `DB-13` (`deletion_worker`).
- **Verified References:**
  - https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html

---

### Step DB-24: [DB-M-17] Fail Fast on Missing `WIDGET_HMAC_SECRET` in Production and Make `/health/ready` Unauthenticated with Migration Checksum Verification

- **Severity:** Major
- **Global Phase:** Phase 6
- **Original Review Reference(s):** `DB-M-17` (`database_code_review.md` Sections 1 & 6)
- **Affected File(s) & Line(s):** `backend/core/config.py:15,57-68`; `backend/api/routes/health.py:38-45`
- **What Needs to Be Fixed:** `_resolve_widget_hmac_secret()` falls back to an ephemeral random secret per process (`_EPHEMERAL_WIDGET_HMAC_SECRET`), breaking signed preview/asset URLs and bulk selection tokens across restarts and multiple replicas. Meanwhile `/health/ready` requires a Supabase JWT (`dependencies=protected`), returning `401` to container/load-balancer readiness probes, and checks only `SELECT 1 FROM schema_migrations LIMIT 1`.
- **How to Fix It (Production-Ready Implementation):**
  1. In `backend/core/config.py:_resolve_widget_hmac_secret()`: raise `RuntimeError` at startup if `WIDGET_HMAC_SECRET` is unset when `APP_ENV == "production"` or `PUBLIC_WIDGETS_ENABLED=true` (or when `RATE_LIMIT_BACKEND=redis` in multi-replica mode).
  2. In `backend/api/routes/health.py`:
     - Remove `dependencies=protected` from `/health/ready`.
     - Verify `schema_migrations` contains all expected local migration filenames (and matching `checksum_sha256`), ping `get_broker_redis().ping()`, and return minimal `{"status": "ready"}` (returning `503` `{"status": "unavailable"}` on failure without leaking internal topology strings).

- **Post-Fix Effect:** Preview/asset/bulk-selection HMAC signatures remain consistent across all API replicas, and orchestrators/load balancers receive accurate unauthenticated readiness probes.
- **Cross-Layer Dependencies:** Aligns with `BE-B-08`, `DB-01` (`checksum_sha256`), `DB-16` (`get_broker_redis`), and Contract 6.
- **Verified References:**
  - https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html

---

### Step DB-25: [DB-N-01, DB-N-02, DB-N-03, DB-N-04, DB-N-05] Optimize Write Amplification, N+1 Loops, and Correlated Subqueries

- **Severity:** Nit (`DB-N-01`–`DB-N-05`)
- **Global Phase:** Phase 6
- **Original Review Reference(s):** `DB-N-01`, `DB-N-02`, `DB-N-03`, `DB-N-04`, `DB-N-05` (`database_code_review.md` Sections 1 & 4)
- **Affected File(s) & Line(s):** `backend/db/repository.py:14-31,258-266,292-406,842-854,906-941`; `backend/db/widget_repository.py:80-91,94-137,140-218,477-495,675,816`; `backend/workers/bulk_deletion_worker.py:213-225`
- **What Needs to Be Fixed:**
  - `DB-N-01`: `ensure_personal_tenant()` adds 2 `INSERT ... ON CONFLICT DO NOTHING` RTTs on almost every write, including unauthenticated `create_visitor_session()` and `reset_visitor_conversation()`.
  - `DB-N-02`: `list_chat_threads()` aggregates every message across all user threads before `LIMIT %s`; `duplicate_chat_thread()` loops inserts (fixed alongside `DB-20`).
  - `DB-N-03`: `SELECT *`/`RETURNING *` in `widget_repository.py` and `job_status()`; `list_widgets()` runs 3 correlated subqueries; `get_widget_analytics()` runs 5 correlated scalar subqueries.
  - `DB-N-04`: `create_widget()`/`update_widget()` insert `widget_documents` in a Python loop; `update_widget()` updates `widgets` twice and permits editing `'archived'` widgets.
  - `DB-N-05`: `set_document_retrieval`, `set_document_classification`, `soft_delete_document`, `restore_document`, and bulk soft-delete rewrite `chunks.policy_version`/`classification` and `document_assets` even though retrieval queries join `documents d` as authority.
- **How to Fix It (Production-Ready Implementation):**
  1. Remove `ensure_personal_tenant()` from `create_visitor_session()` and `reset_visitor_conversation()` (`widgets` FK already guarantees `tenant_id`), and invoke `ensure_personal_tenant()` only on `/v1/auth/me` or `ForeignKeyViolation` (`23503`) fallback (`DB-N-01`).
  2. In `list_chat_threads()`: select `LIMIT %s` threads in a CTE first, then `LEFT JOIN LATERAL` / aggregate `chat_messages` only for those rows (`DB-N-02`).
  3. Replace `SELECT *`/`RETURNING *` with explicit column lists in `job_status()` and `widget_repository.py`; rewrite `list_widgets()` and `get_widget_analytics()` with grouped CTEs (`DB-N-03`).
  4. Replace `widget_documents` Python loops with `INSERT INTO widget_documents (widget_id, document_id) SELECT %s, x FROM unnest(%s::uuid[]) AS x ON CONFLICT DO NOTHING`, add `AND status != 'archived'` in `update_widget()`, and coalesce the double `UPDATE widgets` (`DB-N-04`).
  5. Stop executing `UPDATE chunks SET policy_version=...` and `UPDATE document_assets SET policy_version=...` inside `set_document_retrieval`, `set_document_classification`, `soft_delete_document`, `restore_document`, and `bulk_deletion_worker._process_soft_delete_items` since all retrieval queries join `documents d` (`DB-N-05`).

- **Post-Fix Effect:** Cuts per-request DB round trips by 50–80% on widgets and documents, eliminates dead-tuple churn on `chunks` during toggle/trash operations, and speeds up chat listing.
- **Cross-Layer Dependencies:** Coordinates with `DB-10` (removing chunk rewrites prevents bulk soft-delete timeouts), `DB-20`, and `BE-N-*`.
- **Verified References:**
  - https://www.postgresql.org/docs/current/routine-vacuuming.html

---

### Step DB-26: [DB-N-06, DB-N-07, DB-N-08, DB-N-09, DB-N-10] Apply Schema Constraints, Composite FKs, Partial Index Cleanup, and Autovacuum Tuning (`018_retention_and_constraints.sql`)

- **Severity:** Nit (`DB-N-06`–`DB-N-10`)
- **Global Phase:** Phase 6
- **Original Review Reference(s):** `DB-N-06`, `DB-N-07`, `DB-N-08`, `DB-N-09`, `DB-N-10` (`database_code_review.md` Sections 1, 2, 3, 6)
- **Affected File(s) & Line(s):** `001:4,48-86`, `003:59-121`, `004:5-8`, `005:94-95`, `006:24,56`, `007:4-25`, `011:4-47`, `012:41-54`, `014:5`, `015:5-15`; `backend/core/config.py:189`; `backend/db/bulk_repository.py:440`; `backend/db/migrations/018_retention_and_constraints.sql` **(Proposed New)**
- **What Needs to Be Fixed:** Missing composite FKs `(tenant_id, document_id)` on `chunks`, `jobs`, `document_assets`; missing `CHECK`s (`>=0` counters, `jsonb_typeof(...)= 'array'`, `widget_sessions.expires_at > created_at`, `source='widget' <=> widget_id IS NOT NULL`, `deletion_jobs.source_type IN ('file','youtube')`); missing `UNIQUE (document_id, asset_index)` on `document_assets`; missing `updated_at` trigger on `documents` / `tenants` / `widgets`; duplicate index `chat_messages_thread_ordinal`; missing FK on `bulk_operation_items.deletion_job_id`; sub-optimal `deletion_jobs_dispatch` (missing `attempts < 8` and `in_progress` index); `documents_public_approved_idx` indexing `tenant_id` instead of `owner_id`; `EMBEDDING_DIM` vs `vector(384)` unchecked at startup; `vector`/`pg_trgm` in `public` instead of `extensions`; and default 20% autovacuum scale factor on `chunks` and `jobs`.
- **How to Fix It (Production-Ready Implementation):**
  1. Create `backend/db/migrations/018_retention_and_constraints.sql` **(Proposed New)** (`-- transactional: false` for concurrent index swaps, or split DDL + concurrent indexes):
     - Drop duplicate `chat_messages_thread_ordinal` (`UNIQUE(thread_id, ordinal)` covers it).
     - Replace `deletion_jobs_dispatch` with `WHERE state IN ('pending','failed') AND attempts < 8` and add `deletion_jobs_stale_idx (updated_at) WHERE state='in_progress'`.
     - Replace `documents_public_approved_idx` to index `(owner_id, id)`.
     - Add `NOT VALID` -> `VALIDATE CONSTRAINT` composite FKs `(tenant_id, document_id) REFERENCES documents(tenant_id, id) ON DELETE CASCADE` on `chunks`, `jobs`, `document_assets`, and `CHECK` invariants (`chunk_count >= 0`, `expires_at > created_at`, `(source = 'widget') = (widget_id IS NOT NULL)`, `jsonb_typeof(...) = 'array'`, `UNIQUE (document_id, asset_index)`).
     - Add `bulk_operation_items.deletion_job_id REFERENCES deletion_jobs(id) ON DELETE SET NULL` (`NOT VALID` -> `VALIDATE`).
     - Tune autovacuum on `chunks` and `jobs`: `ALTER TABLE chunks SET (autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01); ALTER TABLE jobs SET (autovacuum_vacuum_scale_factor = 0.02, autovacuum_analyze_scale_factor = 0.01);`.
  2. Update `bulk_repository.py:create_bulk_operation()` to snapshot `d.name` into `bulk_operation_items.document_name`, and update `list_bulk_operation_items()` (`L440`) to select `COALESCE(d.name, boi.document_name) AS document_name`.
  3. Validate `settings.embedding_dim == 384` at startup against DB column typmod (`format_type(atttypid, atttypmod)`) in `pool.py`, and document `extensions` schema isolation for fresh clusters (`DB-N-10`).

- **Post-Fix Effect:** Enforces cross-tenant FK integrity at the database engine level, drops redundant index overhead, preserves deleted names in bulk operation logs, and keeps `chunks`/`jobs` vacuumed under write churn.
- **Cross-Layer Dependencies:** Aligns with `DB-04` (`bulk_operation_items.document_name`), `DB-05` (`jobs_document_created_idx`), and Contract 6.
- **Verified References:**
  - https://www.postgresql.org/docs/current/routine-vacuuming.html
  - https://www.postgresql.org/docs/current/sql-createindex.html#SQL-CREATEINDEX-CONCURRENTLY

---

### Step DB-27: [DB-N-11] Harden `FetchCache` (`ttl_sec` Clamp, Scope Guard, Locked `close()`, Pipeline RTT Reduction)

- **Severity:** Nit (`DB-N-11`)
- **Global Phase:** Phase 6
- **Original Review Reference(s):** `DB-N-11` (`database_code_review.md` Sections 1 & 7)
- **Affected File(s) & Line(s):** `backend/services/fetch_cache.py:40,86-87,253,399-400,447`
- **What Needs to Be Fixed:** `_scope_str("")` silently collapses empty scopes to `"global"`, `ttl_sec` is not clamped `<= _MIN_VERSION_TTL_SEC` (`86400`), `close()` clears `self._redis` without holding `self._lock`, and `_try_get` performs 2 sequential Redis `GET` RTTs per hit.
- **How to Fix It (Production-Ready Implementation):**
  1. Raise `ValueError("Cache scope must be non-empty")` in `_scope_str()` when empty (callers wanting global config must pass `"global"` explicitly).
  2. Clamp `effective_ttl = min(effective_ttl, _MIN_VERSION_TTL_SEC)`.
  3. Guard `configure_redis()` and `close()` with a dedicated `self._conn_lock = Lock()`.
  4. Use a small Redis Lua lookup (`local v = redis.call('GET', KEYS[1]) or '0'; return {v, redis.call('GET', KEYS[2] .. ':v' .. v .. ':' .. ARGV[1])}`) to fetch version + payload in **1 Redis RTT** instead of 2.

- **Post-Fix Effect:** Halves Redis RTTs on cache hits, eliminates silent `"global"` scope fallback bugs, and prevents race errors during shutdown.
- **Cross-Layer Dependencies:** Depends on `DB-14` and `DB-16`.
- **Verified References:**
  - https://redis.io/docs/latest/develop/programmability/eval-scripts/

---

### Step DB-28: [DB-N-13] Update `backend/.env.example` Redis Docs and Consolidate `widget_public.py` Live Re-Auth Queries

- **Severity:** Nit (`DB-N-13`)
- **Global Phase:** Phase 6
- **Original Review Reference(s):** `DB-N-13` (`database_code_review.md` Sections 1 & 4)
- **Affected File(s) & Line(s):** `backend/.env.example`; `backend/api/routes/widget_public.py:199,588,594,603`
- **What Needs to Be Fixed:** `REDIS_URL` and `REDIS_CACHE_URL` are missing from `backend/.env.example`. Meanwhile `widget_public.py:_reauthorize_live()` re-runs `resolve_valid_session()` + `get_active_widget_document_ids()` 3 times per visitor turn (plus initial auth), totaling ~18+ DB queries per turn.
- **How to Fix It (Production-Ready Implementation):**
  1. Document `REDIS_URL` and `REDIS_CACHE_URL` clearly in `backend/.env.example`.
  2. Replace `_reauthorize_live()`'s full `resolve_valid_session()` + `get_active_widget_document_ids()` re-runs with one lightweight SQL function `widget_repository.check_live_session_and_docs(session_id, widget_id, release_id, expected_epoch, doc_versions)` that performs 1 single index query checking widget/session status, `security_epoch`, and pinned `documents` `policy_version`/`content_version`.

- **Post-Fix Effect:** Cuts per-turn visitor DB queries from ~18+ down to ~4–5 and keeps `.env.example` accurate for operators.
- **Cross-Layer Dependencies:** Aligns with `DB-02` and `DB-25`.
- **Verified References:**
  - https://www.postgresql.org/docs/current/explicit-locking.html

---

### Step DB-29: [DB-N-14] Fix Code Hygiene in `repository.py` and `bulk_deletion_worker.py` (`Jsonb` Import, Failed Idempotency Retry, Asset Limit, and Attempt Cap)

- **Severity:** Nit (`DB-N-14`)
- **Global Phase:** Phase 6
- **Original Review Reference(s):** `DB-N-14` (`database_code_review.md` Sections 1 & 4)
- **Affected File(s) & Line(s):** `backend/db/repository.py:445,1109-1141,1282-1296`; `backend/workers/bulk_deletion_worker.py:526-539`
- **What Needs to Be Fixed:** `repository.py:445` re-imports `Jsonb` mid-function; `begin_idempotency_key()` returns `'in_progress'` when `existing["state"] == 'failed'`; `list_document_assets()` omits SQL `LIMIT` and uses `COALESCE(a.page, 0)` (defeating index order); and `bulk_deletion_worker.py:532-539`'s blanket `except` increments `attempts` without transitioning to `'failed'` when `attempts >= max_attempts`.
- **How to Fix It (Production-Ready Implementation):**
  1. Remove the redundant `from psycopg.types.json import Jsonb` at `repository.py:445`.
  2. In `begin_idempotency_key()`: `DELETE` or `UPDATE SET state='in_progress'` when `existing["state"] == 'failed'` so clients can safely retry failed idempotent requests.
  3. In `list_document_assets()`: add `LIMIT %s` (default `200`) and replace `ORDER BY COALESCE(a.page, 0) ASC, a.asset_index ASC` with `ORDER BY a.page ASC NULLS LAST, a.asset_index ASC` to match B-tree order.
  4. In `bulk_deletion_worker.py:532-539`: compute `next_state = 'failed' if int(op.get('attempts') or 0) + 1 >= int(op.get('max_attempts') or 5) else 'queued'` inside the fallback `except` handler.

- **Post-Fix Effect:** Cleans up idempotency retry blocking, ensures bounded ordered asset listings, and caps non-transient bulk error retries.
- **Cross-Layer Dependencies:** Complements `DB-13` and `DB-22`.
- **Verified References:**
  - https://www.postgresql.org/docs/current/sql-createindex.html

---

## 5. Verification & Rollout Checklist

Run the following verification checks on staging before enabling `PUBLIC_WIDGETS_ENABLED=true` or multi-replica production traffic:

1. **Migrations, Drift & Security Grants (`DB-01`, `DB-03`, `DB-04`, `DB-05`, `DB-07`):**
   ```bash
   cd backend
   python -m db.run_migrations_and_audit
   ```
   Confirm exit code `0`, zero `anon`/`PUBLIC` privileges across all 20 tables, `relrowsecurity = true` AND `relforcerowsecurity = true` on every table, zero `SECURITY DEFINER` issues, and `0` rows across all 5 cross-tenant checks.

2. **PostgreSQL Engine & Extension Checks (`DB-06`, `DB-19`, `DB-26`):**
   ```sql
   SELECT extname, extversion FROM pg_extension WHERE extname IN ('vector', 'pg_trgm', 'pg_stat_statements');
   SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname LIKE 'rag_%';
   SELECT COUNT(*) FROM deletion_jobs WHERE state = 'in_progress' AND attempts >= 8;
   SELECT COUNT(*) FROM bulk_operations WHERE state = 'processing' AND heartbeat_at < now() - interval '2 minutes';
   ```
   Verify `vector >= 0.8.0`, all `rag_*` runtime roles have `rolsuper = false` and `rolbypassrls = false`, and zero stuck `deletion_jobs` / `bulk_operations`.

3. **Redis Topology & ACL Verification (`DB-02`, `DB-08`, `DB-14`, `DB-16`):**
   ```bash
   redis-cli -u "$REDIS_URL" CONFIG GET maxmemory-policy       # expect: noeviction
   redis-cli -u "$REDIS_CACHE_URL" CONFIG GET maxmemory-policy # expect: allkeys-lru
   redis-cli -u "$REDIS_CACHE_URL" CONFIG GET appendonly       # expect: no
   # Confirm parser worker ACL rejects LPUSH to enrich queue:
   redis-cli -u "$REDIS_WORKER_URL" LPUSH enrich "test"        # expect: NOPERM
   ```

4. **Health Probe & Secret Verification (`DB-24`):**
   - `curl -i http://127.0.0.1:8000/health/ready` returns `200 {"status":"ready"}` without an `Authorization` header.
   - Starting the API in `APP_ENV=production` without `WIDGET_HMAC_SECRET` or with `sslmode=require` fails fast at boot.
