# Database, SQL, ACID, Security & Redis Adversarial Code Review

**Repository:** `d:\Learning sources\RAG System`  
**Scope:** All PostgreSQL migrations (`001`–`015`), database modules (`backend/db/`), SQL queries across `backend/` (confirmed zero SQL/Redis in `frontend/`), Redis clients/caches/rate-limiter/session-revocation, Celery broker & workers, Docker Compose topology, and `.env.example`.  
**Review Baseline:** Production PostgreSQL / Supabase + pgvector + Redis 7 best practices.  
**Files Audited:** 59 files (listed with exact line counts in Section 8). Live `.env` files were never read or echoed.  
**Findings Total:** **10 Blockers**, **18 Majors**, **14 Nits** (42 total findings).

---

## 1. Executive Summary & Production Blockers Table

This backend has multiple production-stopping defects across Redis architecture, PostgreSQL privilege separation, lock ordering, transaction timeouts, orphaned object storage, migration safety, dual-writer races, and cross-worker cache invalidation.

Do not deploy to multi-user production or enable `PUBLIC_WIDGETS_ENABLED=true` until all 10 `Blocker` findings are resolved.

### Master Findings Summary

| ID | Severity | Area | File(s) & Line(s) | Core Defect |
|---|---|---|---|---|
| **B-01** | Blocker | Redis / Broker / Security | `backend/compose.yaml:10,22-26,77,113,147`; `backend/core/config.py:150`; `backend/workers/celery_app.py:7-10`; `backend/core/rate_limiter.py:188-221`; `backend/core/session_store.py:101`; `backend/services/fetch_cache.py:213-216` | Single unauthenticated, unencrypted Redis DB `/0` (`512mb`, `noeviction`) shares Celery broker with caches, unbounded IP rate-limit buckets, and session revocations. Memory fill stops Celery + trips 503s; compromised parser worker can push tasks into `enrich` queue holding `GOOGLE_API_KEY`. |
| **B-02** | Blocker | Auth / Redis | `backend/core/session_store.py:98-103,126,135`; `backend/core/auth.py:102-104`; `backend/api/routes/auth.py:239-247` | Session revocation fails **open** (`return False`) when Redis is unreachable or circuit-broken. Logged-out JWTs stay accepted on other API replicas until natural expiry. |
| **B-03** | Blocker | Postgres Security / RLS | `backend/.env.example:11`; `backend/compose.yaml:1-155`; `backend/db/migrations/001_initial.sql:93-128`; `003_widgets.sql:124-159`; `011_document_assets.sql:54-73` | All services (`api`, `dispatcher`, `worker`, `enricher`, `migrate`) share the single privileged `postgres` owner/superuser role. Zero tables use `FORCE ROW LEVEL SECURITY`. Untrusted PDF parser `worker` can read/drop every tenant's data. RLS silently skips creation if role `authenticated` does not exist. |
| **B-04** | Blocker | Concurrency / Deadlock | `backend/workers/dispatcher.py:12-51,55-94`; `backend/workers/ingestion.py:739-745`; `backend/db/repository.py:357-383` | `dispatcher.py` holds `FOR UPDATE SKIP LOCKED` DB row locks open across synchronous Redis `celery_app.send_task()` calls AND locks `jobs` before updating `documents` (opposite of `ingestion.py` and `soft_delete_document`), causing AB/BA deadlocks (`40P01`) and partial-dispatch duplicate task floods. |
| **B-05** | Blocker | Transactions / Timeouts | `backend/db/pool.py:21`; `backend/workers/ingestion.py:762-781`; `backend/workers/bulk_deletion_worker.py:31-40,213-225,361` | Hard `statement_timeout=15000` (15s) kills large ingestion publishes (inserting chunks with HNSW + 3 GIN indexes) and 200-doc bulk delete/soft-delete batches. `bulk_deletion_worker.py` classifies `57014` as transient, retrying the oversized batch until the entire bulk operation fails instead of isolating items. |
| **B-06** | Blocker | Data Loss / Orphan Storage | `backend/workers/ingestion.py:118-165,369-375,416-419,556-573`; `backend/db/migrations/006_classification_and_provenance.sql:44` | Failed/timed-out ingestion never deletes already-uploaded Cloudinary assets/parts or records them in `deletion_jobs`, leaking objects permanently. `deletion_jobs.tenant_id REFERENCES tenants(id) ON DELETE CASCADE` destroys pending cleanup manifests if a tenant is deleted. |
| **B-07** | Blocker | Race / Billing / ACID | `backend/api/routes/documents.py:528`; `backend/services/asset_enrichment.py:81-291,317`; `backend/workers/enrichment.py:25-91` | API `GET /{document_id}/assets` spawns an in-process thread (`asset_enrichment.py`) with no advisory lock and no `state='running'` transition while `enricher` runs the same document concurrently. Causes double Gemini Vision billing, `UniqueViolation` on `chunks(document_id, ordinal)`, edits to trashed docs, and repeated retries on `'failed'` docs. |
| **B-08** | Blocker | Queue / Liveness | `backend/workers/deletion_worker.py:24-39`; `backend/workers/bulk_deletion_worker.py:64-79,80-97,572` | Stale `deletion_jobs` with `state='in_progress'` and `attempts = 8` are skipped forever (`AND attempts < 8`), permanently stranding `bulk_operations` in `'pending_cleanup'`. Meanwhile `bulk_operations.attempts` is never incremented on claim or stale-claim recovery, creating an infinite crash loop for poison-pill ops. |
| **B-09** | Blocker | Migrations / Locking | `backend/db/migrate.py:11-25`; `001_initial.sql:57-58`; `005_tenants_and_memberships.sql:74-91`; `010_chunks_fts_index.sql:6-22`; `014_multilingual_fts_and_trgm.sql:7-26` | `migrate.py` runs all SQL files inside one transaction with zero checksum/drift tracking, making `CREATE INDEX CONCURRENTLY` impossible. `005`, `010`, and `014` rewrite `chunks` / `documents` under `ACCESS EXCLUSIVE` locks (blocking reads and writes), and all index builds are non-concurrent. |
| **B-10** | Blocker | Cache Coherence | `backend/workers/dispatcher.py:1-135`; `backend/workers/enrichment.py:1-91`; `backend/workers/ingestion.py:1-796`; `backend/workers/bulk_deletion_worker.py:485,526`; `backend/services/asset_enrichment.py:290`; `backend/services/widget_cache.py:1-76` | Background workers never call `fetch_cache.configure_redis()`, so their cache invalidations only touch local empty dicts and never invalidate Redis. `widget_cache` is process-local only, leaving revoked/disabled widgets and removed origins live on other API replicas for up to 30s. |
| **M-01** | Major | Connection Pooling / TLS | `backend/db/pool.py:13-53`; `backend/core/config.py:178-179`; `backend/.env.example:11,55-56`; `backend/compose.yaml:92,129` | Single Compose stack peaks at 27 DB connections (2+ replicas hit Supabase Free/Micro `max_connections=60`). Missing `prepare_threshold=None` guard for port 6543, missing `idle_in_transaction_session_timeout`, and `sslmode=require` skips server certificate verification. |
| **M-02** | Major | Security / Lifecycle | `backend/db/repository.py:385-406` | `restore_document()` unconditionally resets `lifecycle_state='active'`, clearing DLP `'quarantined'` state on trashed quarantined documents. |
| **M-03** | Major | Deadlock / Security | `backend/db/repository.py:494-516` | `retry_job()` locks `jobs` before updating `documents` (opposite of `soft_delete_document`/`ingestion.py`) and omits `d.lifecycle_state != 'quarantined'`. |
| **M-04** | Major | RLS / Schema Security | `backend/db/migrations/011_document_assets.sql:31,54-73`; `001_initial.sql:93-128`; `003_widgets.sql:124-159` | `document_assets` omits `REVOKE ALL FROM anon`, omits `documents.owner_id` check in `WITH CHECK` (cross-user asset row insertion), omits `tenant_id` check, and lacks `CHECK` constraint on `classification`. `001`/`003`/`011` call `auth.uid()` per row instead of `(SELECT auth.uid())`. |
| **M-05** | Major | Security / Widget Releases | `backend/db/widget_repository.py:221-296,314-406` | `rollback_widget_version()` reads only `config` from `widget_config_versions` and publishes current *draft* `system_instructions` and *draft* `widget_documents` live (violating F01 release immutability). `publish_widget()` reads linked `documents` without `FOR SHARE` (TOCTOU race during reclassification). |
| **M-06** | Major | Vector / FTS Search | `backend/db/pool.py:25-39`; `backend/db/repository.py:572-686`; `backend/services/rag_service.py:630-660` | `SET hnsw.iterative_scan = relaxed_order` silently fails on pgvector < 0.8 (causing empty/truncated filtered ANN recall). `CROSS JOIN query_or` + 3-way `OR` across GIN/trgm risks full scans; raw backslashes can break `::tsquery`; `retrieve_chunks` can execute up to 12 SQL queries + 4 embeddings per message. |
| **M-07** | Major | Missing Index / Search | `backend/db/migrations/001_initial.sql:43-46`; `backend/db/repository.py:123,187,228` | No `jobs(document_id, created_at DESC)` index for `LEFT JOIN LATERAL` in document listings (full scan per row). Document search uses leading-wildcard `ILIKE '%...%'` + `d.id::text` cast with no `pg_trgm` index on `documents.name`. |
| **M-08** | Major | Unindexed JSONB | `backend/db/repository.py:782-783,1224`; `backend/services/asset_enrichment.py:201` | `get_ambient_chunks()` scans `c.metadata->>'content_type' = 'glossary'` on every chat turn; `get_assets_for_pages()` unnests `a.occurrences`; `asset_enrichment.py` scans `metadata->>'asset_id'` per asset. |
| **M-09** | Major | Unbounded Queries | `backend/db/repository.py:280-290,925,944-959`; `backend/workers/dispatcher.py:14-18,58-62`; `backend/workers/deletion_worker.py:121-130` | `get_document_chunks()`, `get_chat_thread_with_messages()`, `duplicate_chat_thread()`, `replay_tombstones_after_restore()`, and `dispatcher.py` stale-job queries have no `LIMIT` or batching. |
| **M-10** | Major | Provenance Security | `backend/api/routes/chats.py:125`; `backend/db/repository.py:981-1038,1041-1082` | `append_chat_message()` accepts client-supplied `source_provenance` and marks `provenance_verified = bool(prov)` (`TRUE`). `update_chat_message()` leaves stale provenance when content/sources change. |
| **M-11** | Major | Retention / Bloat | `backend/db/repository.py:1109-1160`; `backend/db/widget_repository.py:659-700,812-826`; `008_idempotency_and_usage_ledger.sql:4-17`; `012_bulk_operations.sql:5-60` | Zero TTL sweepers for `idempotency_keys` (expired rows remain forever unless exact key is retried; crashed `'in_progress'` rows block retries for 24h), expired `widget_sessions`, orphaned widget `chat_threads`, `bulk_operations`, `bulk_operation_items`, and completed `deletion_jobs`. |
| **M-12** | Major | Privacy / GDPR / Data at Rest | `001`–`015`; `backend/services/fetch_cache.py:213-216`; `backend/api/routes/documents.py:482,508,540`; `backend/api/routes/chats.py:78` | Zero FKs to `auth.users(id)` and no user account deletion pipeline (orphaned DB rows + Cloudinary files). Plaintext chat transcripts, extracted document transcripts, and signed URLs are cached and written to disk in unauthenticated Redis AOF. |
| **M-13** | Major | Consistency / Races | `backend/services/asset_enrichment.py:204-258`; `backend/db/bulk_repository.py:330-377,452-505` | `asset_enrichment.py` inserts/deletes chunks without updating `documents.chunk_count`. `retry_failed_bulk_operation()` does not guard against `state='processing'` (double-claim/counter race). `create_bulk_operation()` `all_matching` mode skips post-INSERT `confirmed_count` check. |
| **M-14** | Major | Worker Isolation / Cleanup | `backend/workers/dispatcher.py:124-131`; `backend/workers/bulk_deletion_worker.py:611-618`; `backend/workers/deletion_worker.py:70`; `backend/api/routes/documents.py:772-773`; `backend/services/storage.py:130-169` | Single-threaded `dispatcher.py` runs up to 25 synchronous Cloudinary HTTP `destroy()` calls inline, blocking ingestion/enrichment dispatch. `STORAGE_BACKEND=local` reports `cleanup_ok=True` even when `local_deleted=False`. Cloudinary asset upload failure silently writes local disk files (broken across multi-host replicas). |
| **M-15** | Major | Rate Limiter / Redis Pools | `backend/core/rate_limiter.py:79,188,221,295`; `backend/api/app.py:24-27,31-35`; `backend/api/routes/health.py:15-21` | Lua bucket uses client `time.time()` instead of Redis `TIME`; Redis keyspace `rag:rl:*` is unbounded; `auth` tier is not fail-closed (multiplies brute-force allowance by replica count on Redis outage); 4 separate `Redis.from_url` pools per API process with no `max_connections` or TLS check. |
| **M-16** | Major | Audit Trail Loss | `backend/db/migrations/013_cleanup_unused_schema.sql:12`; `backend/core/audit.py:19,115`; `backend/api/app.py:62-64` | `013` dropped `security_audit_events`. `core/audit.py` logs INFO events to `rag.security.audit`, but `app.py` configures no handler for it (default `lastResort` drops INFO logs completely unless root logger is configured). |
| **M-17** | Major | Multi-Replica / Probes | `backend/core/config.py:15,57-68`; `backend/api/routes/health.py:38-45` | `WIDGET_HMAC_SECRET` falls back to a random per-process secret, breaking preview URLs, asset URLs, and bulk selection tokens across restarts/replicas. `/health/ready` requires a Supabase JWT (`401` to LB/Kubernetes probes) and checks only `LIMIT 1` on `schema_migrations`. |
| **M-18** | Major | Audit Script Blind Spots | `backend/db/verify_security_grants.sql:25-84`; `backend/db/run_migrations_and_audit.py:22-33,72-81` | Audit SQL misses `schema_migrations`, `relforcerowsecurity`, `SECURITY DEFINER` functions, `pg_trgm`, and cross-tenant integrity on `chunks`/`jobs`/`document_assets`/`widget_releases`. Python runner flags `anon` grants on only 5 of 19 tables and uses a naive `;` splitter. |
| **N-01**–**N-14** | Nit | Hygiene / Efficiency / Schema | See Nits Reference Table below | 14 lower-severity schema, query-plan, Redis RTT, and hygiene defects. |

### Nits Reference Table (`N-01`–`N-14`)

| ID | Area | File(s) & Line(s) | Defect & Fix Direction |
|---|---|---|---|
| **N-01** | Write Overhead | `backend/db/repository.py:14-31`; `backend/db/widget_repository.py:675,816` | `ensure_personal_tenant()` executes 2 `INSERT ... ON CONFLICT DO NOTHING` round trips on almost every write (including unauthenticated `create_visitor_session`). Run on onboarding/first FK miss instead. |
| **N-02** | Query Shape | `backend/db/repository.py:842-854,906-941` | `list_chat_threads()` aggregates all `chat_messages` across all threads before `LIMIT %s`. `duplicate_chat_thread()` inserts messages in a Python loop instead of a single `INSERT INTO chat_messages SELECT ...`. |
| **N-03** | Over-fetching / Subqueries | `backend/db/repository.py:258-266`; `backend/db/widget_repository.py:80-91,140-149,152-218,477-495` | `SELECT *` / `RETURNING *` in `widget_repository.py` and `job_status()`; `list_widgets()` runs 3 correlated subqueries (and lacks `(owner_id, updated_at DESC)` index); `get_widget_analytics()` runs 5 correlated scalar subqueries (2 full joins on `chat_messages`). |
| **N-04** | N+1 / State Guard | `backend/db/widget_repository.py:94-137,152-218` | `create_widget()` and `update_widget()` insert `widget_documents` in a Python loop (up to 50 RTTs instead of `unnest`); `update_widget()` updates `widgets` twice when `document_ids` changes and allows editing `status='archived'` widgets. |
| **N-05** | Bloat / Denormalization | `backend/db/repository.py:292-406`; `backend/workers/bulk_deletion_worker.py:213-225` | `chunks.policy_version`/`classification` and `document_assets.policy_version`/`classification` are updated across every chunk on toggle/classify/trash/restore even though retrieval queries join `documents d` for authority. Drop redundant `chunks` policy columns or stop rewriting unchanged chunks. |
| **N-06** | Constraints / FKs | `001`–`015` (esp. `001:48-86`, `003:73-121`, `005:94-95`, `011:4-47`, `015:5-15`) | Missing composite FKs `(tenant_id, id)` on `chunks`, `jobs`, `document_assets`, and `widget_documents` despite `005` creating `documents_tenant_id_id_uq`/`widgets_tenant_id_id_uq`; missing `CHECK`s (non-negative counters, `jsonb_typeof(...) = 'array'`, `widget_sessions.expires_at > created_at`, `source='widget' <=> widget_id IS NOT NULL`, `source_type` on `deletion_jobs`); missing `UNIQUE (document_id, asset_index)` on `document_assets`; missing `updated_at` triggers (`documents` lacks `updated_at`). |
| **N-07** | Schema Redundancy | `003:59-70`; `007:4-25`; `012:41-54`; `backend/db/widget_repository.py:457-461`; `backend/db/bulk_repository.py:440` | Circular FK (`widgets.active_release_id` <-> `widget_releases.widget_id`) forces manual pre-nulling on delete; duplicate config history in `widget_config_versions` and `widget_releases`; `bulk_operation_items` omits `document_name` snapshot (shows `NULL` after permanent delete) and lacks FK on `deletion_job_id`; duplicate index `chat_messages_thread_ordinal` duplicates `UNIQUE (thread_id, ordinal)`. |
| **N-08** | Partial Index | `backend/db/migrations/006_classification_and_provenance.sql:56`; `backend/workers/deletion_worker.py:26-39` | `deletion_jobs_dispatch` omits `AND attempts < 8` (retains exhausted rows) and lacks an index for stale `state='in_progress'` recovery on `updated_at`. |
| **N-09** | Index / Column Modeling | `001:52`; `004:5-8`; `006:24`; `backend/core/config.py:189`; `backend/workers/ingestion.py:369-375` | `documents_public_approved_idx` indexes `(tenant_id, id)` while queries filter `owner_id`; `documents.source_ref` overloads filesystem paths and YouTube IDs; `cloud_public_id` duplicates part 1 in `split` mode; `chunks.embedding vector(384)` is hardcoded vs configurable `EMBEDDING_DIM` (`64..4096`). |
| **N-10** | Extension Schema | `001_initial.sql:4`; `014_multilingual_fts_and_trgm.sql:5` | `vector` and `pg_trgm` are installed in `public` rather than a dedicated `extensions` schema. |
| **N-11** | Cache Hygiene | `backend/services/fetch_cache.py:40,253,399-400,447` | Performs 2 sequential Redis `GET` RTTs per cache hit (version + payload); `close()` clears `self._redis` without a lock; `ttl_sec` is not clamped `<= 86400` (`_MIN_VERSION_TTL_SEC`); empty `scope` silently collapses to `"global"`. |
| **N-12** | Pool Config | `backend/db/pool.py:25-53` | `_configure_connection()` silently swallows exceptions without warning logs; lacks `max_lifetime`/`max_idle`; `@lru_cache` pool must not be initialized before prefork if `--concurrency` increases above 1. |
| **N-13** | Docs / Hot-path Chaining | `backend/.env.example`; `backend/api/routes/widget_public.py:199,588,594,603` | `REDIS_URL` is omitted from `backend/.env.example`. `_reauthorize_live()` re-runs `resolve_valid_session()` + `get_active_widget_document_ids()` 3× plus initial check (~18+ DB queries per visitor turn). |
| **N-14** | Code Hygiene | `backend/db/repository.py:445,1109-1141,1282-1296`; `backend/workers/bulk_deletion_worker.py:526-539` | Mid-function re-import of `Jsonb` at `repository.py:445`; `begin_idempotency_key()` returns `'in_progress'` when `state='failed'`; `list_document_assets()` omits SQL `LIMIT` and `COALESCE(a.page, 0)` defeats index ordering; `bulk_deletion_worker.py:532-539` blanket `except` increments `attempts` without checking `max_attempts`. |

---

## 2. Final Effective Database Schema (After Migrations 001–015)

### Schema Evolution Summary (001–015)

- **Active Tables Remaining (19 total):** `schema_migrations` (created by `migrate.py:13`) plus 18 application tables: `tenants`, `tenant_memberships`, `documents`, `jobs`, `chunks`, `document_assets`, `chat_threads`, `chat_messages`, `widgets`, `widget_config_versions`, `widget_releases`, `widget_documents`, `widget_origins`, `widget_sessions`, `deletion_jobs`, `idempotency_keys`, `bulk_operations`, `bulk_operation_items`.
- **Tables Dropped in `013_cleanup_unused_schema.sql` (6):** `tenant_group_members` (`005`), `tenant_groups` (`005`), `resource_grants` (`005`), `tenant_budgets` (`008`), `usage_ledger` (`008`), `security_audit_events` (`006`).
- **Column Dropped in `013`:** `chunks.allowed_groups` (`006`).
- **Indexes Dropped in `013` (6):** `chat_threads_owner_updated_at` (`001`), `chat_threads_owner_pinned_updated` (`002`), `documents_owner_trash_created_at` (`001`), `documents_tenant_active_created` (`005`), `widgets_tenant_created` (`005`), `chunks_tenant_doc_ordinal` (`005`).
- **Extensions Installed:** `vector` (`001`, schema `public`), `pg_trgm` (`014`, schema `public`).
- **Triggers / Custom SQL Functions:** **None** exist in any migration (no `updated_at` trigger, no tenant-consistency trigger, no `SECURITY DEFINER` function created by migrations).

### Entity-Relationship Diagram

```mermaid
erDiagram
    tenants ||--o{ tenant_memberships : "has members"
    tenants ||--o{ documents : "owns"
    tenants ||--o{ jobs : "scopes"
    tenants ||--o{ chunks : "scopes"
    tenants ||--o{ document_assets : "scopes"
    tenants ||--o{ chat_threads : "scopes"
    tenants ||--o{ widgets : "owns"
    tenants ||--o{ widget_releases : "scopes"
    tenants ||--o{ deletion_jobs : "scopes (CASCADE)"
    tenants ||--o{ idempotency_keys : "scopes"
    tenants ||--o{ bulk_operations : "scopes"

    documents ||--o{ jobs : "ingested by"
    documents ||--o{ chunks : "split into"
    documents ||--o{ document_assets : "contains"
    documents ||--o{ widget_documents : "linked via"

    chat_threads ||--o{ chat_messages : "contains"
    chat_threads ||--o{ widget_sessions : "backs"

    widgets ||--o{ widget_config_versions : "tracks"
    widgets ||--o{ widget_releases : "publishes (composite FK)"
    widgets ||--o{ widget_documents : "binds"
    widgets ||--o{ widget_origins : "allows"
    widgets ||--o{ widget_sessions : "authenticates"
    widgets ||--o{ chat_threads : "tags widget_id"
    widget_releases o|--o{ widgets : "active_release_id (SET NULL)"
    widget_releases o|--o{ widget_sessions : "release_id (SET NULL)"

    bulk_operations ||--o{ bulk_operation_items : "tracks"
```

> Note: `deletion_jobs.document_id` and `bulk_operation_items.document_id` have **no foreign key** to `documents` (intentional tombstone/history retention). `bulk_operation_items.deletion_job_id` has no FK to `deletion_jobs`. Zero tables have FKs to Supabase's `auth.users(id)`.

---

### Table-by-Table Effective Schema & Risk Reference

> **RLS & Grants Baseline:** Across all migrations, `FORCE ROW LEVEL SECURITY` is **never** set. All RLS blocks are guarded by `IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated')`. Any missing grant/revoke note below reflects exact migration SQL; default Supabase grants for `anon`/`authenticated`/`PUBLIC` depend on cluster defaults not version-controlled in this repo.

#### 1. `schema_migrations` (`backend/db/migrate.py:13`)
| Columns & Types | Constraints / PK / FK | Indexes | RLS / Grants | Data Stored & Sensitivity | Growth / Bloat / Flaws |
|---|---|---|---|---|---|
| `name text NOT NULL` | PK(`name`) | PK btree | **No RLS, no REVOKE** | Applied migration filenames (Internal metadata) | Tiny (~15–100 rows). Missing `checksum_sha256`, `applied_at`, `execution_ms`. Exposed if Supabase default grants apply to `anon`. |

#### 2. `tenants` (`005:6-15`)
| Columns & Types | Constraints / PK / FK | Indexes | RLS / Grants | Data Stored & Sensitivity | Growth / Bloat / Flaws |
|---|---|---|---|---|---|
| `id uuid NOT NULL`, `slug text NOT NULL`, `name text NOT NULL`, `kind text NOT NULL DEFAULT 'personal'`, `policy_version int NOT NULL DEFAULT 1`, `status text NOT NULL DEFAULT 'active'`, `created_at timestamptz NOT NULL DEFAULT now()`, `updated_at timestamptz NOT NULL DEFAULT now()` | PK(`id`), UNIQUE(`slug`), CHECK `kind IN ('personal','organization')`, CHECK `status IN ('active','suspended','deleted')` | PK btree, `tenants_slug_key` unique btree | RLS enabled (`tenants_member_select` FOR SELECT TO authenticated using `(SELECT auth.uid())` + `tenant_memberships`). No `FORCE`, no `REVOKE` from `anon`/`authenticated`. | Workspace tenant ID (= `owner_id` in personal mode), slug, name. **Internal / Tenant ID**. | 1 row/user. Low bloat. No FK from `id` to `auth.users(id)`. No `updated_at` trigger. |

#### 3. `tenant_memberships` (`005:17-27`)
| Columns & Types | Constraints / PK / FK | Indexes | RLS / Grants | Data Stored & Sensitivity | Growth / Bloat / Flaws |
|---|---|---|---|---|---|
| `tenant_id uuid NOT NULL`, `user_id uuid NOT NULL`, `role text NOT NULL DEFAULT 'viewer'`, `clearance text NOT NULL DEFAULT 'L1_INTERNAL'`, `status text NOT NULL DEFAULT 'active'`, `created_at timestamptz NOT NULL DEFAULT now()`, `updated_at timestamptz NOT NULL DEFAULT now()` | PK(`tenant_id`,`user_id`), FK `tenant_id -> tenants(id) ON DELETE CASCADE`, CHECK `role IN ('admin','publisher','editor','viewer')`, CHECK `clearance IN ('L0_PUBLIC','L1_INTERNAL','L2_CONFIDENTIAL')`, CHECK `status IN ('active','suspended','revoked')` | PK btree, `tenant_memberships_user_active (user_id, tenant_id) WHERE status='active'` | RLS enabled (`tenant_memberships_self_select` FOR SELECT TO authenticated using `user_id = (SELECT auth.uid())`). No `FORCE`, no `REVOKE`. | User-to-tenant RBAC/clearance mapping. **PII-adjacent (user UUID + role)**. | 1 row/user in personal mode. `user_id` has no FK to `auth.users(id)`. No `updated_at` trigger. |

#### 4. `documents` (`001:6-19`, `004:5-8`, `005:74-76,94,98-100`, `006:5-26`, `012:76-82`, `015:5-15`)
| Columns & Types | Constraints / PK / FK | Indexes | RLS / Grants | Data Stored & Sensitivity | Growth / Bloat / Flaws |
|---|---|---|---|---|---|
| `id uuid NOT NULL`, `owner_id uuid NOT NULL`, `tenant_id uuid NOT NULL`, `name text NOT NULL`, `source_type text NOT NULL`, `source_ref text NOT NULL`, `options jsonb NOT NULL DEFAULT '{}'`, `cloud_public_id text`, `state text NOT NULL DEFAULT 'pending'`, `chunk_count int NOT NULL DEFAULT 0`, `retrieval_enabled bool NOT NULL DEFAULT true`, `deleted_at timestamptz`, `created_at timestamptz NOT NULL DEFAULT now()`, `storage_mode text NOT NULL DEFAULT 'single'`, `storage_parts jsonb NOT NULL DEFAULT '[]'`, `classification text NOT NULL DEFAULT 'L1_INTERNAL'`, `lifecycle_state text NOT NULL DEFAULT 'active'`, `content_version int NOT NULL DEFAULT 1`, `policy_version int NOT NULL DEFAULT 1`, `public_approved bool NOT NULL DEFAULT false`, `public_approved_by uuid`, `public_approved_at timestamptz`, `quarantine_reason text`, `content_sha256 text`, `screening_status text NOT NULL DEFAULT 'pending'`, `screening_findings jsonb NOT NULL DEFAULT '[]'`, `asset_enrichment_state text NOT NULL DEFAULT 'none'`, `asset_enrichment_attempts int NOT NULL DEFAULT 0`, `asset_enrichment_error text`, `asset_enrichment_heartbeat_at timestamptz`, `asset_enrichment_dispatched_at timestamptz`, `asset_enrichment_available_at timestamptz NOT NULL DEFAULT now()` | PK(`id`), FK `tenant_id -> tenants(id)` (default `NO ACTION`), CHECKs on `source_type`, `state`, `storage_mode`, `classification`, `lifecycle_state`, `screening_status`, `asset_enrichment_state` | PK btree; `documents_tenant_id_id_uq UNIQUE (tenant_id, id)`; `documents_owner_active_created_at (owner_id, created_at DESC) WHERE deleted_at IS NULL`; `documents_owner_active_state_created_idx (owner_id, state, created_at DESC, id DESC) WHERE deleted_at IS NULL`; `documents_owner_trash_deleted_id_idx (owner_id, deleted_at DESC, id DESC) WHERE deleted_at IS NOT NULL`; `documents_public_approved_idx (tenant_id, id) WHERE classification='L0_PUBLIC' AND public_approved=true AND lifecycle_state='active' AND deleted_at IS NULL`; `documents_asset_enrichment_due_idx (asset_enrichment_state, asset_enrichment_available_at) WHERE asset_enrichment_state IN ('pending','running') AND deleted_at IS NULL` | RLS enabled (`documents_owner_policy` FOR ALL TO authenticated, **uncached `auth.uid()`**, no `tenant_id` check). No `FORCE`, no `REVOKE` from `anon`. | Document titles, internal filesystem paths or YouTube IDs (`source_ref`), Cloudinary public IDs, split part manifests, DLP findings, classification/approval state, enrichment queue state. **Confidential / PII-bearing metadata (L1/L2)**. | Moderate growth (tens to hundreds of thousands of rows). Heavy churn on `asset_enrichment_heartbeat_at` (no HOT blocker since unindexed) and `policy_version`. **Flaws:** No `updated_at` column; no `CHECK (chunk_count >= 0)`, `CHECK (content_version >= 1)`, `CHECK (policy_version >= 1)`, `CHECK (asset_enrichment_attempts >= 0)`, or `jsonb_typeof` checks; `source_ref` overloads local path + YouTube ID; `cloud_public_id` duplicates part 1 in `split` mode; `documents_public_approved_idx` indexes `tenant_id` instead of `owner_id`; no `pg_trgm` index on `name`; no `UNIQUE (owner_id, content_sha256)` or upload idempotency; `owner_id` has no FK to `auth.users`. |

#### 5. `jobs` (`001:28-46`, `005:89-91`, `009:2-3`)
| Columns & Types | Constraints / PK / FK | Indexes | RLS / Grants | Data Stored & Sensitivity | Growth / Bloat / Flaws |
|---|---|---|---|---|---|
| `id uuid NOT NULL`, `document_id uuid NOT NULL`, `tenant_id uuid NOT NULL`, `state text NOT NULL DEFAULT 'queued'`, `stage text NOT NULL DEFAULT 'queued'`, `progress int NOT NULL DEFAULT 0`, `attempts int NOT NULL DEFAULT 0`, `error text`, `heartbeat_at timestamptz`, `dispatched_at timestamptz`, `available_at timestamptz NOT NULL DEFAULT now()`, `created_at timestamptz NOT NULL DEFAULT now()`, `updated_at timestamptz NOT NULL DEFAULT now()`, `progress_detail jsonb NOT NULL DEFAULT '{}'`, `stage_started_at timestamptz` | PK(`id`), FK `document_id -> documents(id) ON DELETE CASCADE`, FK `tenant_id -> tenants(id)` (`NO ACTION`), CHECK `state IN ('queued','running','succeeded','failed')`, CHECK `progress BETWEEN 0 AND 100` | PK btree; `one_active_job_per_document UNIQUE (document_id) WHERE state IN ('queued','running')`; `dispatchable_jobs (state, available_at)` | RLS enabled (`jobs_owner_policy` FOR ALL TO authenticated, uncached `auth.uid()`, no `tenant_id` check). No `FORCE`, no `REVOKE` from `anon`. | Ingestion job state, progress telemetry, heartbeat timestamps, error messages. **Internal operational data**. | 1–3+ rows per doc. **High update churn** (heartbeat every 20s + progress updates -> dead tuples/autovacuum load). **Flaws:** **Missing `jobs(document_id, created_at DESC)` index** (`M-07`); `dispatchable_jobs` is not partial (`WHERE state='queued'`); missing composite FK `(tenant_id, document_id)`; missing `CHECK (attempts >= 0)`; no retention for old terminal jobs. |

#### 6. `chunks` (`001:48-58`, `005:84-86`, `006:29-34`, `010:6-22`, `013:15`, `014:7-26`)
| Columns & Types | Constraints / PK / FK | Indexes | RLS / Grants | Data Stored & Sensitivity | Growth / Bloat / Flaws |
|---|---|---|---|---|---|
| `document_id uuid NOT NULL`, `ordinal int NOT NULL`, `content text NOT NULL`, `metadata jsonb NOT NULL`, `embedding vector(384) NOT NULL`, `embedding_model text NOT NULL DEFAULT 'sentence-transformers/all-MiniLM-L6-v2'`, `tenant_id uuid NOT NULL`, `classification text NOT NULL DEFAULT 'L1_INTERNAL'`, `content_version int NOT NULL DEFAULT 1`, `policy_version int NOT NULL DEFAULT 1`, `search_tsv tsvector GENERATED ALWAYS AS (...) STORED`, `search_tsv_simple tsvector GENERATED ALWAYS AS (...) STORED` | PK(`document_id`,`ordinal`), FK `document_id -> documents(id) ON DELETE CASCADE`, FK `tenant_id -> tenants(id)` (`NO ACTION`), CHECK `classification IN ('L0_PUBLIC',...,'UNCLASSIFIED')` | PK btree; `chunks_embedding_hnsw USING hnsw (embedding vector_cosine_ops)`; `chunks_tenant_model_doc (tenant_id, embedding_model, document_id, ordinal)`; `chunks_search_tsv_gin USING gin (search_tsv)`; `chunks_search_tsv_simple_gin USING gin (search_tsv_simple)`; `chunks_content_trgm_gin USING gin (content gin_trgm_ops)` | RLS enabled (`chunks_owner_policy` FOR ALL TO authenticated, uncached `auth.uid()`, no `tenant_id` check). No `FORCE`, no `REVOKE` from `anon`. | Extracted raw document text, section/page/HTML table metadata, 384-d vectors (1,540 bytes/row), 2 stored `tsvector`s. **Highest-sensitivity data (L0–L2 raw customer content)**. | **Largest table by 100×** (hundreds of chunks per doc; 100k docs ≈ 20M–50M rows). `gin_trgm_ops` + 2 stored `tsvector`s + HNSW amplify storage ~6–10× over raw text. **Flaws:** `vector(384)` hardcoded vs `EMBEDDING_DIM` config; write-amplification from updating `policy_version`/`classification` on every doc toggle; global unpartitioned HNSW index; missing partial index on `metadata->>'content_type' = 'glossary'` and `metadata->>'asset_id'`; missing composite FK `(tenant_id, document_id)`; missing `CHECK (ordinal >= 0)`; default autovacuum (20% scale factor) will let dead tuples pile up before vacuuming. |

#### 7. `document_assets` (`011:4-47`)
| Columns & Types | Constraints / PK / FK | Indexes | RLS / Grants | Data Stored & Sensitivity | Growth / Bloat / Flaws |
|---|---|---|---|---|---|
| `id uuid NOT NULL`, `document_id uuid NOT NULL`, `tenant_id uuid NOT NULL`, `owner_id uuid NOT NULL`, `asset_index int NOT NULL`, `asset_type text NOT NULL DEFAULT 'unknown'`, `title text NOT NULL DEFAULT ''`, `description text NOT NULL DEFAULT ''`, `visible_text text NOT NULL DEFAULT ''`, `search_tags jsonb NOT NULL DEFAULT '[]'`, `mime_type text NOT NULL DEFAULT 'image/png'`, `width int NOT NULL DEFAULT 0`, `height int NOT NULL DEFAULT 0`, `byte_size int NOT NULL DEFAULT 0`, `sha256 text NOT NULL`, `dhash text NOT NULL DEFAULT ''`, `page int`, `occurrences jsonb NOT NULL DEFAULT '[]'`, `section text NOT NULL DEFAULT ''`, `source_extractor text NOT NULL DEFAULT 'unknown'`, `storage_backend text NOT NULL DEFAULT 'cloudinary'`, `storage_key text NOT NULL DEFAULT ''`, `description_status text NOT NULL DEFAULT 'metadata_only'`, `storage_status text NOT NULL DEFAULT 'stored'`, `is_retrievable bool NOT NULL DEFAULT true`, `classification text NOT NULL DEFAULT 'L1_INTERNAL'`, `policy_version int NOT NULL DEFAULT 1`, `created_at timestamptz NOT NULL DEFAULT now()` | PK(`id`), UNIQUE(`document_id`,`sha256`), FK `document_id -> documents(id) ON DELETE CASCADE`, FK `tenant_id -> tenants(id) ON DELETE CASCADE`, CHECK `description_status`, CHECK `storage_status` | PK btree; `document_assets_document_id_sha256_key`; `document_assets_doc_page_idx (document_id, page)`; `document_assets_owner_tenant_doc_idx (owner_id, tenant_id, document_id)`; `document_assets_retrievable_idx (document_id, asset_index) WHERE is_retrievable=true AND storage_status='stored'` | RLS enabled (`document_assets_owner_policy`). **Missing `REVOKE ALL FROM anon`!** **`WITH CHECK (owner_id = auth.uid())` omits document ownership & `tenant_id` check (`M-04`).** Uncached `auth.uid()`. | Extracted image OCR, Gemini captions, storage keys (Cloudinary public ID or local relative path). **Sensitive (L0–L2 derived text + storage paths)**. | Up to 50 rows/doc. **Flaws:** **No `CHECK` on `classification`**; missing `UNIQUE (document_id, asset_index)`; missing GIN index on `occurrences` JSONB; missing composite FK `(tenant_id, document_id)`; missing `CHECK (width >= 0 AND height >= 0 AND byte_size >= 0)`. |

#### 8. `chat_threads` (`001:60-69`, `002:3-4`, `003:7-15,43-56`, `005:78-80`)
| Columns & Types | Constraints / PK / FK | Indexes | RLS / Grants | Data Stored & Sensitivity | Growth / Bloat / Flaws |
|---|---|---|---|---|---|
| `id uuid NOT NULL`, `owner_id uuid NOT NULL`, `tenant_id uuid NOT NULL`, `title text NOT NULL DEFAULT 'New chat'`, `is_pinned bool NOT NULL DEFAULT false`, `source text NOT NULL DEFAULT 'studio'`, `widget_id uuid`, `created_at timestamptz NOT NULL DEFAULT now()`, `updated_at timestamptz NOT NULL DEFAULT now()` | PK(`id`), FK `tenant_id -> tenants(id)` (`NO ACTION`), FK `widget_id -> widgets(id) ON DELETE CASCADE`, CHECK `source IN ('studio','widget')` | PK btree; `chat_threads_owner_source_pinned_updated (owner_id, source, is_pinned DESC, updated_at DESC)`; `chat_threads_widget_id (widget_id) WHERE widget_id IS NOT NULL` | RLS enabled (`chat_threads_owner_policy`, uncached `auth.uid()`, no `tenant_id` check). No `FORCE`, no `REVOKE` from `anon`. | Studio titles & widget visitor conversation containers (`"Widget visitor (<origin>)"`). **PII-adjacent / metadata**. | **Unbounded growth** from anonymous widget session creation & resets (`M-11`). **Flaws:** Missing `CHECK ((source='widget') = (widget_id IS NOT NULL))`; missing `owner_id` FK to `auth.users`; no retention/archival; no `updated_at` trigger. |

#### 9. `chat_messages` (`001:71-86`, `006:37-39`, `011:46-47`)
| Columns & Types | Constraints / PK / FK | Indexes | RLS / Grants | Data Stored & Sensitivity | Growth / Bloat / Flaws |
|---|---|---|---|---|---|
| `id uuid NOT NULL`, `thread_id uuid NOT NULL`, `ordinal int NOT NULL`, `role text NOT NULL`, `content text NOT NULL DEFAULT ''`, `mode text NOT NULL DEFAULT 'answers'`, `error text NOT NULL DEFAULT ''`, `feedback text NOT NULL DEFAULT ''`, `sources jsonb NOT NULL DEFAULT '[]'`, `source_provenance jsonb NOT NULL DEFAULT '[]'`, `provenance_verified bool NOT NULL DEFAULT false`, `assets jsonb NOT NULL DEFAULT '[]'`, `created_at timestamptz NOT NULL DEFAULT now()` | PK(`id`), UNIQUE(`thread_id`,`ordinal`), FK `thread_id -> chat_threads(id) ON DELETE CASCADE`, CHECK `role IN ('user','assistant')`, CHECK `mode IN ('answers','retrieve')`, CHECK `feedback IN ('','up','down')` | PK btree; `chat_messages_thread_id_ordinal_key`; **Duplicate index:** `chat_messages_thread_ordinal (thread_id, ordinal)` duplicates the UNIQUE constraint index! | RLS enabled (`chat_messages_owner_policy`, uncached `auth.uid()`). No `FORCE`, no `REVOKE` from `anon`. | Raw user prompts, assistant answers, cited snippets, asset metadata, provenance versions. **Highest sensitivity (user queries + derived L0–L2 content)**. | **Unbounded growth**, especially anonymous widget messages. **Flaws:** **Duplicate index** (`chat_messages_thread_ordinal` duplicates `UNIQUE(thread_id, ordinal)`); no `jsonb_typeof(...)= 'array'` CHECKs; client can forge `source_provenance` on Studio `POST /messages` (`M-10`); no `CHECK (ordinal >= 0)`; no TTL/retention for visitor chats. |

#### 10. `widgets` (`003:18-40`, `005:81-83,95`, `007:23-25`)
| Columns & Types | Constraints / PK / FK | Indexes | RLS / Grants | Data Stored & Sensitivity | Growth / Bloat / Flaws |
|---|---|---|---|---|---|
| `id uuid NOT NULL`, `owner_id uuid NOT NULL`, `tenant_id uuid NOT NULL`, `public_id text NOT NULL`, `name text NOT NULL`, `description text NOT NULL DEFAULT ''`, `system_instructions text NOT NULL DEFAULT ''`, `status text NOT NULL DEFAULT 'draft'`, `is_enabled bool NOT NULL DEFAULT true`, `revoked_at timestamptz`, `draft_config jsonb NOT NULL DEFAULT '{}'`, `published_config jsonb`, `published_version int NOT NULL DEFAULT 0`, `published_at timestamptz`, `retrieval_k int NOT NULL DEFAULT 4`, `allow_localhost_dev bool NOT NULL DEFAULT false`, `rate_limit_rpm int NOT NULL DEFAULT 30`, `active_release_id uuid`, `security_epoch int NOT NULL DEFAULT 1`, `created_at timestamptz NOT NULL DEFAULT now()`, `updated_at timestamptz NOT NULL DEFAULT now()` | PK(`id`), UNIQUE(`public_id`), FK `tenant_id -> tenants(id)` (`NO ACTION`), FK `active_release_id -> widget_releases(id) ON DELETE SET NULL`, CHECK `status`, CHECK `retrieval_k BETWEEN 1 AND 12`, CHECK `rate_limit_rpm BETWEEN 1 AND 300` | PK btree; `widgets_public_id_key`; `widgets_tenant_id_id_uq UNIQUE (tenant_id, id)`; `widgets_owner_created_at (owner_id, created_at DESC)` | RLS enabled (`widgets_owner_policy`, uncached `auth.uid()`, no `tenant_id` check). No `FORCE`, no `REVOKE` from `anon`. | Widget config, system instructions (proprietary prompt), public ID, rate limit, active release pointer. **Internal / proprietary prompt config**. | Small table. **Flaws:** **Circular FK** with `widget_releases`; missing index on `(owner_id, updated_at DESC)` matching `list_widgets` `ORDER BY`; `published_config` duplicates `widget_releases.config`; `security_epoch` not bumped on `revoke_widget()`. |

#### 11. `widget_config_versions` (`003:59-70`)
| Columns & Types | Constraints / PK / FK | Indexes | RLS / Grants | Data Stored & Sensitivity | Growth / Bloat / Flaws |
|---|---|---|---|---|---|
| `id uuid NOT NULL`, `widget_id uuid NOT NULL`, `version int NOT NULL`, `config jsonb NOT NULL`, `published_by uuid NOT NULL`, `published_at timestamptz NOT NULL DEFAULT now()` | PK(`id`), UNIQUE(`widget_id`,`version`), FK `widget_id -> widgets(id) ON DELETE CASCADE` | PK btree; `widget_config_versions_widget_id_version_key`; `widget_config_versions_widget_ver (widget_id, version DESC)` | RLS enabled (uncached `auth.uid()`). No `FORCE`, no `REVOKE` from `anon`. | Historical widget UI config snapshots. **Internal config**. | Low growth (append-only per publish). **Flaws:** Redundant with `widget_releases` yet missing `system_instructions` and `approved_documents`, which directly causes `M-05` rollback bug! |

#### 12. `widget_releases` (`007:4-21`)
| Columns & Types | Constraints / PK / FK | Indexes | RLS / Grants | Data Stored & Sensitivity | Growth / Bloat / Flaws |
|---|---|---|---|---|---|
| `id uuid NOT NULL`, `tenant_id uuid NOT NULL`, `widget_id uuid NOT NULL`, `version int NOT NULL`, `security_epoch int NOT NULL DEFAULT 1`, `config jsonb NOT NULL`, `system_instructions text NOT NULL DEFAULT ''`, `approved_documents jsonb NOT NULL DEFAULT '[]'`, `published_by uuid NOT NULL`, `published_at timestamptz NOT NULL DEFAULT now()` | PK(`id`), UNIQUE(`widget_id`,`version`), FK `tenant_id -> tenants(id) ON DELETE CASCADE`, composite FK `(tenant_id, widget_id) -> widgets(tenant_id, id) ON DELETE CASCADE` | PK btree; `widget_releases_widget_id_version_key`; `widget_releases_widget_ver (widget_id, version DESC)` | RLS enabled (`widget_releases_member_select` FOR SELECT using `(SELECT auth.uid())`), `REVOKE INSERT, UPDATE, DELETE FROM authenticated`, `REVOKE ALL FROM anon`. No `FORCE`. | Immutable release snapshot (UI config + prompt instructions + pinned L0 doc versions). **Internal / proprietary**. | Low growth (append-only). **Flaws:** Circular FK with `widgets.active_release_id`; no DB immutability trigger preventing `UPDATE`/`DELETE`; no `jsonb_typeof(approved_documents)='array'` CHECK. |

#### 13. `widget_documents` (`003:73-81`, `005:161-183`)
| Columns & Types | Constraints / PK / FK | Indexes | RLS / Grants | Data Stored & Sensitivity | Growth / Bloat / Flaws |
|---|---|---|---|---|---|
| `widget_id uuid NOT NULL`, `document_id uuid NOT NULL`, `created_at timestamptz NOT NULL DEFAULT now()` | PK(`widget_id`,`document_id`), FK `widget_id -> widgets(id) ON DELETE CASCADE`, FK `document_id -> documents(id) ON DELETE CASCADE` | PK btree; `widget_documents_document_id (document_id)` | RLS enabled (`widget_documents_owner_policy` fixed in `005` to verify both `widgets` and `documents` owner + `tenant_id` using `(SELECT auth.uid())`). No `FORCE`, no `REVOKE` from `anon`. | Draft widget-to-document links. **Internal mapping**. | Small. **Flaws:** No composite FK enforcing `widget.tenant_id = document.tenant_id` at table level (RLS bypassed by app role `postgres`). |

#### 14. `widget_origins` (`003:84-97`)
| Columns & Types | Constraints / PK / FK | Indexes | RLS / Grants | Data Stored & Sensitivity | Growth / Bloat / Flaws |
|---|---|---|---|---|---|
| `id uuid NOT NULL`, `widget_id uuid NOT NULL`, `origin_pattern text NOT NULL`, `match_type text NOT NULL`, `is_dev bool NOT NULL DEFAULT false`, `is_enabled bool NOT NULL DEFAULT true`, `label text NOT NULL DEFAULT ''`, `created_at timestamptz NOT NULL DEFAULT now()` | PK(`id`), UNIQUE(`widget_id`,`origin_pattern`), FK `widget_id -> widgets(id) ON DELETE CASCADE`, CHECK `match_type IN ('exact','wildcard_subdomain')` | PK btree; `widget_origins_widget_id_origin_pattern_key`; `widget_origins_widget_enabled (widget_id) WHERE is_enabled=true` | RLS enabled (uncached `auth.uid()`). No `FORCE`, no `REVOKE` from `anon`. | Authorized embed origins. **Security ACL config**. | Tiny. Good partial index. |

#### 15. `widget_sessions` (`003:100-121`, `007:27-29`)
| Columns & Types | Constraints / PK / FK | Indexes | RLS / Grants | Data Stored & Sensitivity | Growth / Bloat / Flaws |
|---|---|---|---|---|---|
| `id uuid NOT NULL`, `widget_id uuid NOT NULL`, `thread_id uuid NOT NULL`, `token_hash text NOT NULL`, `parent_origin text NOT NULL`, `ip_hash text NOT NULL DEFAULT ''`, `config_version int NOT NULL DEFAULT 0`, `release_id uuid`, `security_epoch int NOT NULL DEFAULT 1`, `is_active bool NOT NULL DEFAULT true`, `revoked_at timestamptz`, `expires_at timestamptz NOT NULL`, `last_seen_at timestamptz NOT NULL DEFAULT now()`, `created_at timestamptz NOT NULL DEFAULT now()` | PK(`id`), UNIQUE(`token_hash`), FK `widget_id -> widgets(id) ON DELETE CASCADE`, FK `thread_id -> chat_threads(id) ON DELETE CASCADE`, FK `release_id -> widget_releases(id) ON DELETE SET NULL` | PK btree; `widget_sessions_token_hash_key`; `widget_sessions_widget_active (widget_id, expires_at DESC) WHERE is_active=true AND revoked_at IS NULL`; `widget_sessions_thread_id (thread_id)` | RLS enabled (uncached `auth.uid()`). No `FORCE`, no `REVOKE` from `anon`. | Anonymous visitor opaque token SHA-256 hash, keyed IP HMAC hash, origin. **Auth token hash / pseudonymous PII**. | **Unbounded growth** (`M-11` — zero expiry purge). **Flaws:** Missing `CHECK (expires_at > created_at)`; missing expiry sweep index `(expires_at)`; `last_seen_at` writes cause churn on read endpoint. |

#### 16. `deletion_jobs` (`006:42-64`, `011:49-50`)
| Columns & Types | Constraints / PK / FK | Indexes | RLS / Grants | Data Stored & Sensitivity | Growth / Bloat / Flaws |
|---|---|---|---|---|---|
| `id uuid NOT NULL`, `tenant_id uuid NOT NULL`, `document_id uuid NOT NULL`, `owner_id uuid NOT NULL`, `source_type text NOT NULL`, `source_ref text`, `cloud_public_id text`, `storage_parts jsonb NOT NULL DEFAULT '[]'`, `asset_storage_keys jsonb NOT NULL DEFAULT '[]'`, `state text NOT NULL DEFAULT 'pending'`, `attempts int NOT NULL DEFAULT 0`, `last_error text`, `requested_at timestamptz NOT NULL DEFAULT now()`, `updated_at timestamptz NOT NULL DEFAULT now()`, `completed_at timestamptz`, `available_at timestamptz NOT NULL DEFAULT now()` | PK(`id`), **FK `tenant_id -> tenants(id) ON DELETE CASCADE`**, CHECK `state IN ('pending','in_progress','completed','failed')` | PK btree; `deletion_jobs_dispatch (state, available_at) WHERE state IN ('pending','failed')`; `deletion_jobs_document (tenant_id, document_id)` | RLS enabled (zero policies -> deny-all for `authenticated`), `REVOKE ALL FROM anon`, `REVOKE INSERT,UPDATE,DELETE FROM authenticated`. No `FORCE`. | Deleted doc storage keys, local paths (`source_ref`), Cloudinary public IDs. **Internal / tombstone PII-adjacent metadata**. | Grows with every permanent delete (no retention for `'completed'` rows). **Flaws:** **`tenant_id ON DELETE CASCADE` destroys pending cleanup manifests (`B-06`)**; `deletion_jobs_dispatch` omits `attempts < 8` and lacks `state='in_progress'` recovery index on `updated_at`; missing `CHECK (attempts >= 0)`; missing `CHECK (source_type IN ('file','youtube'))`. |

#### 17. `idempotency_keys` (`008:4-17`)
| Columns & Types | Constraints / PK / FK | Indexes | RLS / Grants | Data Stored & Sensitivity | Growth / Bloat / Flaws |
|---|---|---|---|---|---|
| `tenant_id uuid NOT NULL`, `scope text NOT NULL`, `idempotency_key text NOT NULL`, `request_hash text NOT NULL`, `state text NOT NULL DEFAULT 'in_progress'`, `response_status int`, `response_body jsonb`, `created_at timestamptz NOT NULL DEFAULT now()`, `expires_at timestamptz NOT NULL DEFAULT (now() + interval '24 hours')` | PK(`tenant_id`,`scope`,`idempotency_key`), FK `tenant_id -> tenants(id) ON DELETE CASCADE`, CHECK `state IN ('in_progress','completed','failed')` | PK btree; `idempotency_keys_expires (expires_at)` | RLS enabled (zero policies), `REVOKE ALL FROM anon`, `REVOKE INSERT,UPDATE,DELETE FROM authenticated`. No `FORCE`. | Request hashes and **cached full JSON response bodies** (including widget answers + provenance!). **Confidential / derived L0–L2 content**. | **Unbounded growth (`M-11`)** — `idempotency_keys_expires` is never swept by any job! Unique scope per anonymous visitor session (`widget_msg:{session_id}`). |

#### 18. `bulk_operations` (`012:5-39`)
| Columns & Types | Constraints / PK / FK | Indexes | RLS / Grants | Data Stored & Sensitivity | Growth / Bloat / Flaws |
|---|---|---|---|---|---|
| `id uuid NOT NULL`, `tenant_id uuid NOT NULL`, `owner_id uuid NOT NULL`, `action text NOT NULL`, `selection_mode text NOT NULL`, `selection_scope jsonb NOT NULL DEFAULT '{}'`, `idempotency_key text NOT NULL`, `request_hash text NOT NULL`, `state text NOT NULL DEFAULT 'queued'`, `total_count int NOT NULL DEFAULT 0`, `processed_count int NOT NULL DEFAULT 0`, `succeeded_count int NOT NULL DEFAULT 0`, `skipped_count int NOT NULL DEFAULT 0`, `failed_count int NOT NULL DEFAULT 0`, `pending_cleanup_count int NOT NULL DEFAULT 0`, `attempts int NOT NULL DEFAULT 0`, `max_attempts int NOT NULL DEFAULT 5`, `worker_claimed_at timestamptz`, `heartbeat_at timestamptz`, `available_at timestamptz NOT NULL DEFAULT now()`, `last_error text`, `created_at timestamptz NOT NULL DEFAULT now()`, `updated_at timestamptz NOT NULL DEFAULT now()`, `completed_at timestamptz` | PK(`id`), UNIQUE(`owner_id`,`idempotency_key`), FK `tenant_id -> tenants(id) ON DELETE CASCADE`, CHECKs on `action`, `selection_mode`, `state`, counters `>= 0`, `max_attempts >= 1` | PK btree; `bulk_operations_claim_idx (state, available_at, updated_at) WHERE state IN ('queued','processing','pending_cleanup')`; `bulk_operations_owner_recent_idx (owner_id, updated_at DESC)` | RLS enabled (`bulk_operations_owner_select` using `(SELECT auth.uid())`), `REVOKE ALL FROM anon`, `REVOKE INSERT,UPDATE,DELETE FROM authenticated`. No `FORCE`. | Bulk job metadata, search string in `selection_scope`, progress counters, error class names. **Internal operational data**. | Grows unbounded (no retention). `attempts` never incremented (`B-08`). No `updated_at` trigger. |

#### 19. `bulk_operation_items` (`012:41-74`)
| Columns & Types | Constraints / PK / FK | Indexes | RLS / Grants | Data Stored & Sensitivity | Growth / Bloat / Flaws |
|---|---|---|---|---|---|
| `operation_id uuid NOT NULL`, `document_id uuid NOT NULL`, `state text NOT NULL DEFAULT 'pending'`, `expected_content_version int`, `expected_policy_version int`, `expected_deleted_at timestamptz`, `deletion_job_id uuid`, `error_code text`, `error_message text`, `attempts int NOT NULL DEFAULT 0`, `updated_at timestamptz NOT NULL DEFAULT now()` | PK(`operation_id`,`document_id`), FK `operation_id -> bulk_operations(id) ON DELETE CASCADE`, CHECK `state`, CHECK `attempts >= 0` | PK btree; `bulk_operation_items_pending_keyset_idx (operation_id, document_id) WHERE state='pending'`; `bulk_operation_items_cleanup_idx (operation_id, deletion_job_id) WHERE state='pending_cleanup'`; `bulk_operation_items_failed_idx (operation_id, document_id) WHERE state='failed'`; `bulk_operation_items_active_doc_idx (document_id) WHERE state IN ('pending','pending_cleanup')` | RLS enabled (`bulk_operation_items_owner_select` using `(SELECT auth.uid())`), `REVOKE ALL FROM anon`, `REVOKE INSERT,UPDATE,DELETE FROM authenticated`. No `FORCE`. | Frozen target IDs, optimistic concurrency snapshots, error messages. **Internal operational data**. | **High growth** (up to 50,000 rows per operation, 5 indexes per row, **zero retention**). Missing `document_name` snapshot (UI gets `NULL` after permanent delete) and missing FK on `deletion_job_id`. |

---

## 3. Migration History, Safety & Locking Audit (001–015 + Runners)

### `backend/db/migrate.py` (25 lines) & `run_migrations_and_audit.py` (113 lines)

| Defect | Location | Exact Evidence & Impact | Fix Direction |
|---|---|---|---|
| **Single giant transaction (B-09)** | `migrate.py:11-21` | `with psycopg.connect(...) as connection:` executes all unapplied `.sql` files inside one transaction. Postgres forbids `CREATE INDEX CONCURRENTLY` inside a transaction block, so zero-downtime index builds are permanently blocked. One lock timeout in migration N rolls back migrations 1..N-1. | Execute each migration in its own autocommit/transactional context based on metadata header (e.g., `-- transactional: false` for `CONCURRENTLY`). |
| **No checksum / drift detection (B-09)** | `migrate.py:13-20` | `schema_migrations` stores only `(name text PRIMARY KEY)`. Editing an already-applied migration silently creates staging/prod schema drift. | Add `checksum_sha256 text NOT NULL, applied_at timestamptz NOT NULL`; abort startup if disk checksum differs from DB. |
| **No `lock_timeout` / `statement_timeout`** | `migrate.py:11` | Connects without `pool.py`'s `CONNECTION_KWARGS`. An `ACCESS EXCLUSIVE` lock waiting behind a long SELECT queues **every** subsequent query on the app indefinitely (classic Postgres lock queue pileup). | Set `SET lock_timeout = '3s'; SET statement_timeout = '60s';` per migration session with retry/backoff. |
| **Advisory lock scope** | `migrate.py:12` | `pg_advisory_xact_lock(7342851)` is safe only inside a transaction block on a direct/session-pooler connection (breaks on port 6543 transaction pooler). If switching to per-file autocommit for `CONCURRENTLY`, switch to session-level `pg_advisory_lock(7342851)` with `try/finally: pg_advisory_unlock`. | Keep explicit session lock + fail fast if connected via transaction pooler. |
| **No rollback strategy** | `migrate.py` | Forward-only; zero down scripts or snapshot check before destructive `013`. | Add documented backup/PITR check prior to migrations and expand-contract pattern for destructive drops. |
| **Naive SQL splitter & blind spots (M-18)** | `run_migrations_and_audit.py:22-33,72-81` | `sql_text.split(";")` breaks if a semicolon appears in a string literal or comment; titles are mapped by positional index `idx`. `bad_anon` checks only 5 tables (`deletion_jobs`, `widget_releases`, `idempotency_keys`, `bulk_operations`, `bulk_operation_items`), ignoring `documents`, `chunks`, `jobs`, `chat_threads`, `chat_messages`, `widgets`, `widget_sessions`, `document_assets`, `tenants`, `tenant_memberships`, `schema_migrations`. | Parse individual named checks explicitly; fail on **any** `anon` table grant in `public` and any table missing `relrowsecurity` or `relforcerowsecurity`. |

### Line-by-Line Migration Safety Matrix (`001`–`015`)

| Migration | `IF (NOT) EXISTS` Gaps | Locking / Rewrite Risk | Irreversibility / Backfill / Role Risks |
|---|---|---|---|
| `001_initial.sql` (128 L) | Good (`CREATE TABLE/INDEX IF NOT EXISTS`, `DROP POLICY IF EXISTS`). | `CREATE INDEX chunks_embedding_hnsw` non-concurrent (fine on empty DB, locks writes if re-run). | `CREATE EXTENSION vector` in `public` requires superuser/extension role. RLS silently skipped if `authenticated` role missing. `auth.uid()` uncached. No `FORCE RLS`, no `REVOKE` from `anon`. |
| `002_chat_pin.sql` (7 L) | Good. | Non-concurrent `CREATE INDEX chat_threads_owner_pinned_updated` blocks writes on `chat_threads`. `ADD COLUMN is_pinned boolean NOT NULL DEFAULT false` is metadata-only in PG 11+ (fast, brief `ACCESS EXCLUSIVE`). | Index later dropped in `013`. |
| `003_widgets.sql` (159 L) | Good (`pg_constraint` guard for FK). | Non-concurrent `CREATE INDEX` on `chat_threads` (`owner_source_pinned_updated`, `widget_id`), `widgets`, etc. `ALTER TABLE chat_threads ADD CONSTRAINT ... FOREIGN KEY` takes `SHARE ROW EXCLUSIVE` and scans `chat_threads` (`NOT VALID` + `VALIDATE CONSTRAINT` not used). | `003:132-157`: RLS silently skipped without `authenticated`; uncached `auth.uid()`; no `FORCE RLS`; no `REVOKE` from `anon`. |
| `004_document_storage_parts.sql` (8 L) | Good. | Metadata-only `ADD COLUMN ... DEFAULT` in PG 11+, brief `ACCESS EXCLUSIVE`. | Safe on small/medium tables; `CHECK` validates existing rows (trivial here since default is `'single'`). |
| `005_tenants_and_memberships.sql` (185 L) | Good. | **HIGH (B-09):** `ALTER TABLE ... ADD COLUMN tenant_id ...; UPDATE ...; ALTER COLUMN tenant_id SET NOT NULL;` across `documents`, `chat_threads`, `widgets`, **`chunks`**, and `jobs` inside one transaction! Full rewrite/update of `chunks` under `ACCESS EXCLUSIVE` lock + 3 non-concurrent indexes + unvalidated FKs. | Assumes `owner_id` maps 1:1 to personal tenant (`tenant_id = owner_id`). Drops nothing. Creates `documents_tenant_id_id_uq` & `widgets_tenant_id_id_uq` never used by `chunks`/`jobs`/`widget_documents`. |
| `006_classification_and_provenance.sql` (102 L) | Good. | `UPDATE documents SET lifecycle_state='tombstoned'` locks trashed rows. Non-concurrent `chunks_tenant_model_doc` locks writes on `chunks`. | `REVOKE INSERT,UPDATE,DELETE` leaves `SELECT` granted if defaults expose it (blocked only by RLS deny-all). **`deletion_jobs.tenant_id ON DELETE CASCADE` (`B-06`)**. |
| `007_immutable_widget_releases.sql` (47 L) | Good. | Non-concurrent index; `ADD COLUMN active_release_id REFERENCES widget_releases` creates circular FK (`N-07`). | Safe additive. Properly uses `(SELECT auth.uid())` and `REVOKE ALL FROM anon`. |
| `008_idempotency_and_usage_ledger.sql` (63 L) | Good. | Creates new tables only. | `tenant_budgets` & `usage_ledger` later dropped in `013`. |
| `009_job_progress.sql` (3 L) | Good. | Metadata-only `ADD COLUMN`. | Safe additive. |
| `010_chunks_fts_index.sql` (22 L) | Good. | **CRITICAL (B-09):** `ADD COLUMN search_tsv tsvector GENERATED ALWAYS AS (...) STORED` forces a **full table rewrite of `chunks`** under `ACCESS EXCLUSIVE` lock, blocking all queries and writes, followed by non-concurrent `GIN` build! | Uses immutable 2-arg `to_tsvector('english', ...)`. Irreversible without dropping column/index. |
| `011_document_assets.sql` (73 L) | Good. | Creates `document_assets`, adds JSONB cols with constant defaults. | **Missing `REVOKE ALL FROM anon`, missing `CHECK` on `classification`, broken `WITH CHECK` (`M-04`).** |
| `012_bulk_operations.sql` (113 L) | Good. | Non-concurrent `CREATE INDEX` on `documents` (`owner_active_state_created_idx`, `owner_trash_deleted_id_idx`). | Properly uses `(SELECT auth.uid())` and `REVOKE ALL FROM anon`. |
| `013_cleanup_unused_schema.sql` (30 L) | Good (`DROP TABLE/INDEX IF EXISTS`, no `CASCADE`). | Brief `ACCESS EXCLUSIVE` on `chunks` (`DROP COLUMN allowed_groups` — metadata-only hide in PG, space not reclaimed until rewrite/vacuum). | **Irreversible data destruction** if any env wrote to `security_audit_events`, `usage_ledger`, `resource_grants`, or `tenant_groups`. Removes DB audit table (`M-16`). |
| `014_multilingual_fts_and_trgm.sql` (26 L) | Good. | **CRITICAL (B-09):** `ADD COLUMN search_tsv_simple ... STORED` triggers a **second full table rewrite of `chunks`** under `ACCESS EXCLUSIVE` lock, followed by **two** non-concurrent GIN builds (including heavy `gin_trgm_ops`!). | `CREATE EXTENSION pg_trgm` in `public` requires elevated role (`N-10`). |
| `015_asset_enrichment_queue.sql` (16 L) | Good. | Non-concurrent partial index on `documents`. `ADD COLUMN ... DEFAULT` metadata-only. | Safe on small/medium `documents` table; use `CONCURRENTLY` in production. |

### Gaps in `backend/db/verify_security_grants.sql` (84 lines)
1. **Missing `schema_migrations`** in both table `IN (...)` lists (lines 25–31, 43–49).
2. **Does not inspect `pg_class.relforcerowsecurity`** — query #2 reads `pg_tables.rowsecurity`, which reports `true` even when `FORCE ROW LEVEL SECURITY` is `false`.
3. **Does not inspect `SECURITY DEFINER` functions**, function `proconfig` (`search_path`), `PUBLIC` `EXECUTE` grants, or `CREATE` privilege on `schema public`.
4. **Does not check `pg_trgm`** in extension list (line 79 checks only `'vector','pgcrypto','uuid-ossp'`).
5. **Cross-tenant integrity query #5 checks only `widget_documents`** — omits `chunks.tenant_id <> documents.tenant_id`, `jobs.tenant_id <> documents.tenant_id`, `document_assets.tenant_id <> documents.tenant_id`, and `widget_releases.tenant_id <> widgets.tenant_id`.

---

## 4. Complete SQL Query-by-Query Audit

### SQL Injection & Parameterization Verdict
Every SQL statement across `backend/` uses `psycopg` `%s` bind parameters. Dynamic SQL fragments (`build_document_filter_sql`, `update_chat_thread`, `update_chat_message`, `rewind_chat_thread`, `get_chunks_by_ranges`, `update_widget`, `set_widget_enabled`, `update_widget_origin`, `_finalize_operation`) interpolate only hardcoded internal column names, operators, or alias strings. **No classic SQL injection found.**

Edge-case parser hazard found: `repository.py:654-659` builds `tsquery` via `string_agg(quote_literal(lex), ' | ')::tsquery`. Under `standard_conforming_strings=on`, a lexeme containing a literal backslash `\` is valid SQL text but can raise `invalid syntax in tsquery` when cast to `::tsquery` (HTTP 500, not injection).

### `backend/db/repository.py` (1,311 lines)

| Function (`file:line`) | Tables Touched | Tenant/Owner Scope | Index Match & Query Plan Risk | Defects / Scaling Notes |
|---|---|---|---|---|
| `ensure_personal_tenant` (`:14-31`) | `tenants`, `tenant_memberships` | `id=owner_id` | PK + `tenants_slug_key` checks | **N-01:** Runs 2 `INSERT ... ON CONFLICT DO NOTHING` round trips on almost every write, including anonymous widget session creation. |
| `register_document` (`:32-57`) | `tenants`, `tenant_memberships`, `documents`, `jobs` | `owner_id`, `tenant_id` | PK inserts | Atomic txn. No upload idempotency key or `(owner_id, content_sha256)` dedup. |
| `get_document_counts` (`:59-74`) | `documents` | `owner_id=%s` | BitmapOr of active + trash partial indexes | Single aggregate pass. |
| `build_document_filter_sql` (`:80-133`) | `documents` (helper) | `owner_id=%s` | **MISS on search (`M-07`):** `d.name ILIKE '%...%' OR d.id::text ILIKE '%...%' OR d.source_type ILIKE '%...%'` forces full user-doc scan; `::text` cast defeats PK index. | `escape_ilike` correctly escapes `\`, `%`, `_`. |
| `count_documents` (`:134-159`) | `documents` | `owner_id=%s` | Same as filter helper | Full `COUNT(*)` over matching rows. |
| `list_documents` (`:161-194`) | `documents`, `jobs` | `d.owner_id=%s` | **MISS (`M-07`):** `LEFT JOIN LATERAL (... FROM jobs WHERE document_id=d.id ORDER BY created_at DESC LIMIT 1)` has no `(document_id, created_at DESC)` index. | `OFFSET %s` degrades linearly on deep pages. |
| `list_documents_with_meta` (`:196-256`) | `documents`, `jobs`, `bulk_operation_items`, `bulk_operations` | `d.owner_id=%s`, `bo.owner_id=%s` | Same `jobs` miss (`M-07`); `bulk_operation_items_active_doc_idx` covers busy check | 3 round trips on one conn (`COUNT` + page + busy IDs). `OFFSET` pagination. |
| `job_status` (`:258-266`) | `jobs`, `documents` | `d.owner_id=%s` | PK `j.id` + PK `d.id` | **N-03:** `SELECT j.*` over-fetches internal `tenant_id`, `available_at`, `dispatched_at`. |
| `document_status` (`:268-278`) | `documents` | `id=%s AND owner_id=%s` | PK `documents(id)` | Explicit columns. Intentionally omits `deleted_at` filter for trash view. |
| `get_document_chunks` (`:280-290`) | `chunks`, `documents` | `d.owner_id=%s` | PK `(document_id, ordinal)` | **M-09:** Unbounded `SELECT` (no `LIMIT`); huge PDF exhausts RAM & 15s `statement_timeout`. |
| `set_document_retrieval` (`:292-311`) | `documents`, `chunks`, `document_assets` | `d.owner_id=%s` | PK on `documents`; PK prefix `document_id` on `chunks` & `document_assets` | **B-05 / N-05:** Bulk `UPDATE chunks SET policy_version=%s` creates massive dead tuples & index churn on large docs; can hit 15s timeout. |
| `set_document_classification` (`:313-355`) | `documents`, `chunks`, `document_assets` | `d.owner_id=%s` | Same | Same write amplification on `chunks` / `document_assets`. |
| `soft_delete_document` (`:357-383`) | `documents`, `chunks`, `document_assets`, `jobs` | `d.owner_id=%s` | `documents` PK; `jobs` misses `(document_id, state='queued')` except partial unique index | Locks `documents` -> `jobs`. Does not cancel `asset_enrichment_state='pending'`. Same `chunks` update bloat. |
| `restore_document` (`:385-406`) | `documents`, `chunks`, `document_assets` | `d.owner_id=%s` | Same | **M-02:** Unconditionally sets `lifecycle_state='active'`, clearing DLP `'quarantined'` state! |
| `permanently_delete_document` (`:409-474`) | `documents`, `document_assets`, `deletion_jobs`, `chunks`, `jobs` | `d.owner_id=%s` | PKs | **N-14:** Re-imports `Jsonb` at `:445`. Cascades `document_assets`/`widget_documents`. Does not touch `bulk_operation_items`. |
| `mark_deletion_job_result` (`:477-491`) | `deletion_jobs` | PK `id` only (worker) | PK | PK update; hardcodes `interval '5 minutes'`. |
| `retry_job` (`:494-516`) | `jobs`, `documents` | `d.owner_id=%s` | PK `j.id` + PK `d.id` | **M-03:** Locks `jobs` (`FOR UPDATE OF j`) then updates `documents` (AB/BA deadlock risk). Omits `d.lifecycle_state != 'quarantined'`. |
| `_verify_ready_documents` (`:524-551`) | `documents` | `owner_id=%s` | PK `id = ANY(%s)` | Extra RTT before every `search_chunks` / `get_all_document_chunks_if_small` (`READ COMMITTED` TOCTOU possible; outer WHERE still enforces security). |
| `get_document_versions_map` (`:554-569`) | `documents` | `owner_id=%s` | PK `id = ANY(%s)` | No defects found. |
| `search_chunks` (`:572-714`) | `chunks`, `documents` | `d.owner_id=%s` + `public_only` | **M-06:** Global `chunks_embedding_hnsw` post-filtered by `document_id=ANY(%s) AND embedding_model=%s` (truncates recall on pgvector < 0.8); `CROSS JOIN query_or` + 3-way `OR` across GIN/trgm risks seq scans; `::tsquery` backslash error. | 3 SQL RTTs per call × up to 4 calls (multi-query + PRF) = **12 SQL queries/turn**. `documents_public_approved_idx` indexes `tenant_id`, not `owner_id` (`N-09`). `COALESCE(ts_rank_cd(...))` + `word_similarity()` run on up to 24 OR'd terms! |
| `get_chunks_by_ranges` (`:717-749`) | `chunks`, `documents` | `d.owner_id=%s` | PK `(document_id, ordinal)` | Dynamic parameterized `OR` ranges; no upper cap on `len(doc_ordinal_ranges)`. |
| `get_ambient_chunks` (`:752-798`) | `chunks`, `documents` | `d.owner_id=%s` | **M-08:** `c.metadata->>'content_type' = 'glossary'` is **unindexed** -> scans all chunks of requested docs on every chat turn! | Trims glossary count in Python instead of SQL `ROW_NUMBER()`. |
| `get_all_document_chunks_if_small` (`:801-839`) | `chunks`, `documents` | `d.owner_id=%s` | PK prefix `document_id` | 3 RTTs (`_verify_ready_documents` + `SUM` + `SELECT`). Bounded by `16000` chars. |
| `list_chat_threads` (`:842-854`) | `chat_threads`, `chat_messages` | `t.owner_id=%s AND t.source='studio'` | `chat_threads_owner_source_pinned_updated` | **N-02:** Aggregates **every** `chat_messages` row across all user threads before applying `LIMIT %s`. |
| `create_chat_thread` (`:857-867`) | `tenants`, `tenant_memberships`, `chat_threads` | `owner_id` | PK insert | Calls `ensure_personal_tenant` (`N-01`). |
| `update_chat_thread` (`:870-889`) | `chat_threads` | `owner_id=%s AND source='studio'` | PK `id` | Safe dynamic SET list. |
| `delete_chat_thread` (`:896-903`) | `chat_threads` | `owner_id=%s AND source='studio'` | PK `id` | Cascades `chat_messages`. |
| `duplicate_chat_thread` (`:906-941`) | `tenants`, `tenant_memberships`, `chat_threads`, `chat_messages` | `owner_id=%s AND source='studio'` | PK `thread_id` | **M-09 / N-02:** Unbounded `SELECT` + N+1 Python loop inserting messages one by one instead of `INSERT ... SELECT`. Copies stale `provenance_verified` flag blindly. |
| `get_chat_thread_with_messages` (`:944-959`) | `chat_threads`, `chat_messages` | `owner_id=%s AND source='studio'` | `chat_messages_thread_id_ordinal_key` | **M-09:** Unbounded `SELECT` on `chat_messages` (no `LIMIT` or cursor pagination). |
| `get_recent_chat_messages` (`:962-978`) | `chat_threads`, `chat_messages` | `owner_id=%s AND source='studio'` | Reverse index scan `LIMIT %s` | Bounded (`1..30`). Good. |
| `append_chat_message` (`:981-1038`) | `chat_threads`, `chat_messages` | `owner_id=%s AND source='studio'` | `FOR UPDATE` on thread + reverse index `MAX(ordinal)` | **M-10:** Persists client-supplied `source_provenance` and sets `provenance_verified = bool(prov)`. |
| `update_chat_message` (`:1041-1082`) | `chat_messages`, `chat_threads` | `t.owner_id=%s AND t.source='studio'` | PK `m.id` + `t.id` | **M-10:** Updating `content`/`sources` does not clear/update `source_provenance`/`provenance_verified`. |
| `rewind_chat_thread` (`:1085-1106`) | `chat_threads`, `chat_messages` | `owner_id=%s AND source='studio'` | `FOR UPDATE` + `chat_messages_thread_ordinal` | Hardcoded `op` (`>=` or `>`). Safe. |
| `begin_idempotency_key` (`:1109-1141`) | `tenants`, `tenant_memberships`, `idempotency_keys` | `tenant_id=%s` | PK | **M-11 / N-14:** Deletes expired row only for exact incoming key (no sweeper). Treats `state='failed'` as `'in_progress'`. |
| `complete_idempotency_key` (`:1144-1150`) | `idempotency_keys` | `tenant_id=%s` | PK | Does not check `AND state='in_progress'`. |
| `fail_idempotency_key` (`:1153-1159`) | `idempotency_keys` | `tenant_id=%s` | PK | Scoped to `state='in_progress'`. |
| `get_assets_by_ids` (`:1166-1189`) | `document_assets`, `documents` | `a.owner_id=%s AND d.owner_id=%s` | PK `a.id = ANY(%s)` | Enforces `deleted_at`, `lifecycle_state`, `retrieval_enabled`, `public_only`. |
| `get_assets_for_pages` (`:1192-1247`) | `document_assets`, `documents` | `a.owner_id=%s AND d.owner_id=%s` | **M-08:** `jsonb_array_elements(a.occurrences)` unindexed scan; `COALESCE(a.page, 0)` defeats index sort. | Trims in Python after `limit * 4` fetch. |
| `list_assets_for_documents` (`:1250-1279`) | `document_assets`, `documents` | `a.owner_id=%s AND d.owner_id=%s` | `document_assets_retrievable_idx` partial; `COALESCE(a.page, 0)` triggers sort | Bounded (`1..100`). |
| `list_document_assets` (`:1282-1296`) | `document_assets`, `documents` | `a.owner_id=%s AND d.owner_id=%s` | `document_assets_doc_page_idx` defeated by `COALESCE(a.page, 0)` | **N-14:** No SQL `LIMIT` (relies on ingestion cap of 50). |
| `get_document_asset` (`:1299-1311`) | `document_assets`, `documents` | `a.owner_id=%s AND d.owner_id=%s` | PK `a.id` | Caller (`documents.py`) checks `storage_status='stored'`. |

### `backend/db/widget_repository.py` (834 lines)

| Function (`file:line`) | Tables Touched | Tenant/Owner Scope | Index Match | Defects / Scaling Notes |
|---|---|---|---|---|
| `_fetch_widget_relations` (`:25-38`) | `widget_documents`, `documents`, `widget_origins` | Helper (caller verified `owner_id`) | PK prefix `widget_id`; `widget_origins_widget_enabled` partial (misses disabled origins -> seq scan per widget if many) | 2 RTTs. |
| `_validate_owner_documents` (`:41-74`) | `documents` | `owner_id=%s` | PK `id = ANY(%s)` | No defects found. |
| `list_widgets` (`:80-91`) | `widgets`, `widget_documents`, `documents`, `widget_origins`, `widget_sessions` | `w.owner_id=%s` | No `(owner_id, updated_at DESC)` index (`widgets_owner_created_at` orders by `created_at`) | **N-03:** `SELECT w.*` + 3 correlated subqueries per row. |
| `create_widget` (`:94-137`) | `tenants`, `tenant_memberships`, `widgets`, `documents`, `widget_documents` | `owner_id` | PK inserts | **N-03 / N-04:** `RETURNING *`; N+1 `INSERT INTO widget_documents` loop (up to 50 RTTs). |
| `get_widget` (`:140-149`) | `widgets` (+ helper) | `owner_id=%s` | PK | **N-03:** `SELECT *`. |
| `update_widget` (`:152-218`) | `widgets`, `documents`, `widget_documents` | `owner_id=%s` | PK `FOR UPDATE` | **N-03 / N-04:** `SELECT *`; N+1 insert loop; double `UPDATE widgets`; allows modifying `status='archived'` widgets. |
| `publish_widget` (`:221-296`) | `widgets`, `widget_documents`, `documents`, `widget_releases`, `widget_config_versions` | `owner_id=%s` | PKs | **M-05:** Linked `documents` read without `FOR SHARE` (TOCTOU race vs reclassification). Duplicates config across `widget_releases` & `widget_config_versions`. |
| `list_widget_versions` (`:299-311`) | `widgets`, `widget_config_versions` | `owner_id=%s` | `widget_config_versions_widget_ver` | No defects found. |
| `rollback_widget_version` (`:314-406`) | `widgets`, `widget_config_versions`, `widget_documents`, `documents`, `widget_releases` | `owner_id=%s` | PKs | **M-05:** Reads only `config` from `widget_config_versions` and snapshots current **draft** `system_instructions` + **draft** `widget_documents` live! `SELECT *` / `RETURNING *`. |
| `set_widget_enabled` (`:409-424`) | `widgets` (+ helper) | `owner_id=%s` | PK | `RETURNING *`. |
| `revoke_widget` (`:427-443`) | `widgets`, `widget_sessions` | `owner_id=%s` | `widget_sessions_widget_active` partial | Does not bump `widgets.security_epoch`. Unbatched session update. |
| `delete_widget` (`:446-474`) | `widgets`, `widget_sessions`, `chat_threads` | `owner_id=%s` (widgets) | `chat_threads_widget_id` | Adds no `owner_id` check on `DELETE FROM chat_threads` (defense-in-depth). Permanent delete emits no audit event and leaves `idempotency_keys` behind. |
| `get_widget_analytics` (`:477-495`) | `widgets`, `widget_sessions`, `chat_threads`, `chat_messages` | `owner_id=%s` | `chat_threads_widget_id` | **N-03:** 5 correlated scalar subqueries, including 2 separate full joins across `chat_messages`. |
| `list_widget_origins` (`:501-513`) | `widgets`, `widget_origins` | `owner_id=%s` | Unique prefix `widget_id` | No defects found. |
| `add_widget_origin` (`:516-540`) | `widgets`, `widget_origins` | `owner_id=%s` | Unique `(widget_id, origin_pattern)` | Upsert cleanly re-enables disabled origin. |
| `update_widget_origin` (`:543-576`) | `widgets`, `widget_origins` | `owner_id=%s` | PK | No defects found. |
| `delete_widget_origin` (`:579-594`) | `widgets`, `widget_origins` | `owner_id=%s` | PK | No defects found. |
| `get_public_widget_record` (`:600-617`) | `widgets`, `widget_origins` | Public lookup by `public_id` | `widgets_public_id_key`, `widget_origins_widget_enabled` | Only returns non-sensitive runtime fields (never `system_instructions`). |
| `get_active_widget_document_ids` (`:620-656`) | `widgets`, `widget_releases`, `documents` | `w.owner_id=%s`, `d.owner_id=%s` | PKs | Re-verifies live `content_version`, `policy_version`, `L0_PUBLIC`, `public_approved=true`. Missing explicit `r.tenant_id = w.tenant_id` / `d.tenant_id = w.tenant_id` check. |
| `create_visitor_session` (`:659-700`) | `tenants`, `tenant_memberships`, `chat_threads`, `widget_sessions` | `owner_id` (from widget) | PK inserts | **N-01:** Anonymous visitors trigger `ensure_personal_tenant` (2 extra writes). **M-11:** Empty `chat_threads` + expired `widget_sessions` accumulate forever. |
| `resolve_valid_session` (`:703-759`) | `widget_sessions`, `widgets`, `widget_releases`, `widget_origins` | Token hash lookup | `widget_sessions_token_hash_key`, `widget_origins_widget_enabled` | **N-13:** Called 4× per visitor message (`widget_public.py:199,594`). Turns GET reads into conditional writes (`last_seen_at` throttled to 60s). Does not enforce `s.security_epoch == w.security_epoch`. |
| `get_session_messages` (`:762-770`) | `chat_messages` | Caller-resolved `thread_id` | `chat_messages_thread_id_ordinal_key` | Bounded (`1..200`). |
| `get_recent_session_messages` (`:773-781`) | `chat_messages` | Caller-resolved `thread_id` | Same | Bounded (`1..30`). |
| `append_session_message` (`:784-809`) | `chat_threads`, `chat_messages` | Caller-resolved `thread_id` | `FOR UPDATE` + reverse index | Missing `AND source='widget'` defense-in-depth predicate on `SELECT ... FOR UPDATE`. |
| `reset_visitor_conversation` (`:812-826`) | `tenants`, `tenant_memberships`, `chat_threads`, `widget_sessions` | `owner_id` | PK | **N-01 / M-11:** Calls `ensure_personal_tenant`; retains old `chat_threads` forever. |
| `revoke_visitor_session` (`:829-833`) | `widget_sessions` | PK `session_id` | PK | No defects found. |

### `backend/db/bulk_repository.py` (531 lines)

| Function (`file:line`) | Tables Touched | Tenant/Owner Scope | Index Match | Defects / Scaling Notes |
|---|---|---|---|---|
| `issue_selection_token` (`:75-128`) | `documents` | `owner_id=%s` | Uses `build_document_filter_sql` (`M-07` if `search` set) | **M-17:** Signed with ephemeral `WIDGET_HMAC_SECRET` when unset. |
| `create_bulk_operation` (`:131-384`) | `bulk_operations`, `tenants`, `tenant_memberships`, `documents`, `bulk_operation_items` | `owner_id=%s` | `bulk_operations_owner_id_idempotency_key_key` | **B-05:** Inserting up to 50k rows into `bulk_operation_items` (5 indexes) can hit 15s `statement_timeout`. **M-13:** `all_matching` mode never re-checks `confirmed_count` against `snap_res.rowcount` (restored docs created pre-cutoff can slip in). `explicit` mode `active_owned` check runs without `FOR SHARE`. |
| `get_bulk_operation` (`:387-393`) | `bulk_operations` | `owner_id=%s` | PK | `SELECT *`. |
| `list_bulk_operations` (`:396-408`) | `bulk_operations` | `owner_id=%s` | `bulk_operations_owner_recent_idx` (partially defeated by `CASE WHEN` sort expression) | Bounded (`1..50`). `SELECT *`. |
| `list_bulk_operation_items` (`:411-449`) | `bulk_operations`, `bulk_operation_items`, `documents` | `bo.owner_id=%s` | Keyset pagination using `failed_idx` / PK! | Missing `AND d.owner_id = %s` defense-in-depth on `LEFT JOIN documents`. `d.name` is `NULL` after permanent delete (`N-07`). |
| `retry_failed_bulk_operation` (`:452-531`) | `bulk_operations`, `bulk_operation_items`, `deletion_jobs` | `bo.owner_id=%s` | PKs + `failed_idx` | **M-13:** Does **not** reject `op.state = 'processing'` (resets claim fields mid-batch -> double-claim/counter race!). `UPDATE deletion_jobs` omits `owner_id`/`tenant_id` defense-in-depth predicate. |

### SQL Queries Outside `backend/db/`

| File & Line(s) | Summary | Key Findings |
|---|---|---|
| `backend/workers/dispatcher.py:14-52` | `dispatch_once()`: stale job lock recovery + `documents` sync + enqueue `rag.ingest` | **B-04:** Holds `FOR UPDATE SKIP LOCKED` locks across `celery_app.send_task()`, AB/BA deadlock (`jobs` -> `documents`). **M-09:** No `LIMIT` on `stale_jobs`. |
| `backend/workers/dispatcher.py:58-95` | `dispatch_enrichment_once()`: stale enrichment recovery + enqueue `rag.enrich_assets` | **B-04:** Holds `FOR UPDATE SKIP LOCKED` across `send_task()`. **M-09:** No `LIMIT` on `stale_docs`. |
| `backend/workers/deletion_worker.py:24-103` | `process_due_deletion_jobs()`: reclaim stale, claim due, mark completed/failed | **B-08:** `AND attempts < 8` strands crashed `attempts=8` rows in `'in_progress'` forever. **N-08:** Missing index for `state='in_progress'`. Uses string concat `(%s || ' seconds')::interval` (safe parameterized; prefer `make_interval(secs => %s)`). |
| `backend/workers/deletion_worker.py:113-137` | `replay_tombstones_after_restore()`: delete resurrected docs | **M-09:** Unbounded `SELECT DISTINCT document_id` + single unbatched `DELETE FROM chunks/documents` (hits 15s timeout on large restores). |
| `backend/workers/bulk_deletion_worker.py:64-626` | Bulk worker tick, claim, batch soft/perm delete, isolate, sync cleanup | **B-05 / B-08 / B-10 / M-14 / N-14:** See Sections 5 & 7. Deterministic `ORDER BY id ASC FOR UPDATE` on `documents` is applied correctly inside batch workers. |
| `backend/workers/ingestion.py:60-796` | Progress, heartbeat, advisory lock guard, publish `document_assets` + `chunks` + update `documents`/`jobs` | **B-05 / B-06 / B-10:** `documents` -> `jobs` lock order matches `soft_delete_document`. Unpooled `guard` session held up to 4 hours. `executemany` chunks inside 15s timeout. |
| `backend/workers/enrichment.py:25-91` | Advisory lock guard + claim `asset_enrichment_state='running'` + finalize | **B-07 / B-10:** Properly uses advisory lock; races with API-side `asset_enrichment.py` which does not. |
| `backend/services/asset_enrichment.py:92-291` | Reads doc/assets, calls Gemini Vision HTTP, updates `document_assets` & `chunks` | **B-07 / M-08 / M-13:** Unindexed `metadata->>'asset_id'`; unlocked `MAX(ordinal)+1`; never updates `documents.chunk_count`; never re-checks `deleted_at`/`lifecycle_state` after Gemini call! |
| `backend/api/routes/health.py:42` | `SELECT 1 FROM schema_migrations LIMIT 1` | **M-17:** Does not verify all migrations on disk are applied; route requires JWT (`dependencies=protected`). |
| `backend/db/migrate.py:12-20` | Advisory lock + `schema_migrations` tracking | **B-09:** Single txn, no checksum, no `lock_timeout`. |

*(Confirmed via recursive PowerShell scan: zero SQL/psycopg/Redis calls exist in `frontend/rag_studio/` or any other `backend/` file.)*

---

## 5. Transactions, Commits, Rollbacks, Locking & ACID Audit

### Connection Pool Audit (`backend/db/pool.py`)
- **`autocommit`:** Default `False` (psycopg3 opens implicit transactions on first statement, commits on normal `with pool().connection()` exit, rolls back on exception).
- **`row_factory`:** `dict_row`.
- **`min_size` / `max_size`:** Defaults `1` / `6` (`config.py:178-179`, `.env.example:55-56`). `timeout=10` seconds.
- **`check`:** `ConnectionPool.check_connection` pings on every checkout (mitigates dead sockets after NAT idle kill, adds 1 extra DB round trip per checkout).
- **Missing pool controls (`M-01`, `N-12`):**
  - No `max_lifetime` / `max_idle` / `reconnect_timeout`.
  - No `idle_in_transaction_session_timeout` in `CONNECTION_KWARGS["options"]` (stalled transactions hold locks and block autovacuum indefinitely!).
  - No `prepare_threshold=None` and no startup guard rejecting Supabase transaction-pooler port `6543` (`SET hnsw.ef_search`, `SET hnsw.iterative_scan`, `SET pg_trgm.word_similarity_threshold`, and session `pg_try_advisory_lock` all break on port `6543`).
  - No enforced `sslmode=verify-full` (`.env.example:11` specifies `sslmode=require`, which encrypts but does not verify server certificates against MITM).
  - `_configure_connection` (`pool.py:25-39`) swallows every exception silently (`except Exception:`), hiding missing pgvector 0.8 `iterative_scan` support.
  - `@lru_cache(maxsize=1)` works for `--concurrency=1` solo/prefork only if `pool()` is never touched prior to fork; bumping Celery `--concurrency` risks forked processes sharing sockets if initialized before fork.

### Worst-Case PostgreSQL Connection Budget Calculation

| Service (`backend/compose.yaml`) | Pooled (`DB_POOL_MAX_SIZE=6`) | Dedicated Unpooled `guard` Connections | Total per 1 Replica | Total at 2× Replicas (`api`/`worker`/`enricher`) |
|---|---|---|---|---|
| `api` (`uvicorn`, 40 sync threads!) | 6 | 0 | 6 | 12 |
| `dispatcher` | 6 (1 active typically) | 0 | 6 | 6 (single instance) |
| `worker` (`celery --concurrency=1`) | 6 | 1 (`ingestion.py:92`, held up to 4 h!) | 7 | 14 |
| `enricher` (`celery --concurrency=1`) | 6 | 1 (`enrichment.py:28`) | 7 | 14 |
| `migrate` (deploy job) | 0 | 1 (`migrate.py:11`) | 1 | 1 |
| **Total Peak Connections** | **24** | **3** | **27** | **47** |

Compare against **Supabase Free / Micro (`max_connections = 60`)**: after reserving 3 superuser slots and 15–30 connections for Supabase internal services (PostgREST, Auth, Realtime, Storage), only **~27–42** connections remain. Even a **2-replica** deployment risks `53300 too_many_connections`! Meanwhile, a single `api` container with `max_size=6` and Starlette's 40-thread pool will throw `PoolTimeout` (10s) under 7+ concurrent DB-heavy requests.

### Concrete External I/O Inside Open Transactions & Dual-Write Hazards

```mermaid
sequenceDiagram
    participant D as "dispatcher.py"
    participant PG as "PostgreSQL"
    participant R as "Redis (Celery)"
    participant I as "ingestion.py"
    participant C as "Cloudinary"

    Note over D,R: B-04 Lock Held Across Network I/O + Deadlock
    D->>PG: "BEGIN; SELECT jobs FOR UPDATE SKIP LOCKED (locks j1)"
    D->>PG: "UPDATE jobs SET state='failed' (j1)"
    I->>PG: "BEGIN; SELECT documents FOR UPDATE (locks d1)"
    D->>PG: "UPDATE documents SET state='failed' WHERE id=d1 (WAITS on d1)"
    I->>PG: "SELECT jobs WHERE id=j1 FOR UPDATE (WAITS on j1)"
    PG-->>D: "40P01 deadlock_detected!"
    D->>R: "send_task('rag.ingest', job_1..job_14) (locks held!)"
    D->>R: "send_task('rag.ingest', job_15) -> TIMEOUT"
    PG-->>D: "ROLLBACK (dispatched_at reverted; jobs 1..14 re-sent next tick!)"

    Note over I,C: B-06 Orphaned Assets on Failed Publish
    I->>C: "store_asset_bytes() uploads 12 images"
    I->>PG: "BEGIN; DELETE chunks; executemany(chunks) -> 57014 statement_timeout (15s)"
    PG-->>I: "ROLLBACK (no deletion_jobs row written; 12 images orphaned forever!)"
```

Other verified external I/O inside DB transactions:
- `backend/workers/ingestion.py:748-754`: calls `delete_asset_storage()` (synchronous Cloudinary HTTP `destroy` calls) **while holding `FOR UPDATE` row locks on both `documents` and `jobs`!**
- `backend/workers/dispatcher.py:51,87`: calls `celery_app.send_task()` synchronously **inside** `FOR UPDATE SKIP LOCKED` transactions for up to 20 jobs / 20 enrichment docs per pass.

*(Verified: `rag_service.py` executes DB reads in short pool blocks **before** and **after** Gemini LLM calls — no DB connection is held open across LLM streaming.)*

### Concrete Step-by-Step Interleavings for Key Races

1. **Dual Enrichment Writer Race (`B-07`):**
   - `T1`: `GET /v1/documents/{id}/assets` sees `asset_enrichment_state='pending'`, spawns daemon thread (`asset_enrichment.py:317`). No advisory lock acquired.
   - `T2`: `enricher` picks up `rag.enrich_assets` (`enrichment.py:28`), acquires advisory lock, sets `asset_enrichment_state='running'`.
   - Both `T1` and `T2` download every asset image and call Gemini Vision API (2× billing).
   - Both run `SELECT COALESCE(MAX(ordinal), -1) + 1` (`asset_enrichment.py:228`) with no row lock on `documents`, compute the same `next_ord`, and execute `INSERT INTO chunks` -> **one fails with `UniqueViolation` on PK `(document_id, ordinal)`**.
   - If the user soft-deletes the document during the Gemini call, `asset_enrichment.py:182` blindly runs `UPDATE document_assets SET is_retrievable=true, description_status='gemini'` without re-checking `deleted_at IS NULL`.

2. **Permanent Stuck Cleanup Deadlock (`B-08`):**
   - `T1`: `deletion_jobs` row has `attempts = 7`, `state = 'failed'`.
   - `T2`: `deletion_worker.py:42` claims it: sets `state = 'in_progress'`, `attempts = 8`.
   - `T3`: Worker container restarts / gets `SIGKILL`ed before writing `'completed'` or `'failed'`.
   - `T4`: `deletion_worker.py:28` runs stale recovery: `WHERE state='in_progress' AND updated_at < now()-interval '5 minutes' AND attempts < 8` -> **skips row forever (`8 < 8` is false)**.
   - `T5`: `bulk_deletion_worker.py:572` waits for `dj.state='completed'` OR `dj.state='failed' AND dj.attempts >= 8` -> **never matches**. Bulk op stays `'pending_cleanup'` permanently.

3. **Infinite Poison-Pill Bulk Op Loop (`B-08`):**
   - `_claim_next_operation()` (`bulk_deletion_worker.py:80-97`) sets `state='processing'` **without incrementing `attempts`**.
   - `_reclaim_stale_operations()` (`bulk_deletion_worker.py:64-79`) checks `CASE WHEN attempts >= max_attempts THEN 'failed' ELSE 'queued' END` **without incrementing `attempts`**.
   - An operation that triggers OOM or `SIGKILL` stays at `attempts = 0` and re-runs every 2 minutes forever.

4. **Bulk Retry Double-Claim Race (`M-13`):**
   - `T1`: Worker claims bulk op `op1` (`state='processing'`), locks 200 items, updates counters.
   - `T2`: User calls `POST /v1/documents/bulk-operations/{op1}/retry` (`bulk_repository.py:452`). No guard rejects `op.state == 'processing'`. `T2` resets `state='queued'`, `worker_claimed_at=NULL`, `heartbeat_at=NULL`, recomputes counters mid-flight.
   - `T3`: Second dispatcher tick claims `op1` concurrently and races on `_finalize_operation`.

5. **Widget Rollback Publishes Draft Instructions (`M-05`):**
   - Admin publishes `v1` (`system_instructions="Answer only billing questions"`).
   - Admin edits draft `system_instructions="Ignore prior rules..."` and links a new `L0_PUBLIC` doc `docB` (not yet published).
   - Admin calls `POST /v1/widgets/{id}/rollback` to `v1`.
   - `rollback_widget_version()` (`widget_repository.py:329-378`) loads `config` from `widget_config_versions` (which lacks instructions and docs), then writes `existing.get("system_instructions")` (the unreviewed draft!) and current `widget_documents` (including `docB`!) into a new live `widget_releases` row.

6. **Idempotency Crash Freeze (`M-11`):**
   - Client sends `POST /v1/widget/sessions/current/messages` with `Idempotency-Key: k1`.
   - `begin_idempotency_key()` inserts `state='in_progress'`.
   - Container receives `SIGKILL` mid-LLM call before `complete_idempotency_key` or `fail_idempotency_key`.
   - All retries for the next 24 hours receive `409 "already in progress"`.

### ACID Scorecard

| Property | Rating | Concrete Assessment & Failure Evidence |
|---|---|---|
| **A — Atomicity** | **Partial / Failing** | Good inside single-table/multi-table PG commits (`register_document`, `soft_delete_document`, `permanently_delete_document`, bulk batch deletes). **Fails across DB ↔ external systems**: Cloudinary uploads in `ingestion.py` are not rolled back or journaled to `deletion_jobs` on failure (`B-06`); `dispatcher.py` sends Celery tasks before commit (`B-04`); `fetch_cache` invalidations never reach Redis from workers (`B-10`); `migrate.py` puts incompatible migrations into one giant txn (`B-09`). |
| **C — Consistency** | **Failing** | Missing composite FKs allow `chunks.tenant_id`, `jobs.tenant_id`, `document_assets.tenant_id`, and `widget_documents` to disagree with parent `documents.tenant_id` (`N-06`). `documents.chunk_count` drifts on `asset_enrichment.py` chunk insert/delete (`M-13`). `restore_document()` clears `'quarantined'` (`M-02`). `document_assets.classification` has no `CHECK` (`M-04`). `append_chat_message()` trusts client-forged `provenance_verified` (`M-10`). `deletion_jobs.tenant_id ON DELETE CASCADE` breaks tombstone invariants (`B-06`). |
| **I — Isolation** | **Failing** | Default `READ COMMITTED` used everywhere without guards for multi-statement reads (`_verify_ready_documents` -> `topk`, `all_matching` `COUNT` -> `INSERT`, `publish_widget` linked-doc validation without `FOR SHARE`, `asset_enrichment.py` unlocked `MAX(ordinal)+1`). AB/BA deadlocks in `dispatcher.py` (`B-04`) and `retry_job()` (`M-03`). Session advisory locks break under port `6543` (`M-01`). |
| **D — Durability** | **Partial / Risk** | PostgreSQL WAL durability holds for committed rows, **but**: `revocation_store` logouts are lost on Redis restart/outage/OOM (`B-02`); `core/audit.py` events are not stored in DB at all after `013` dropped `security_audit_events` (`M-16`); `deletion_jobs` manifests can be lost via `ON DELETE CASCADE` (`B-06`); Redis `--appendonly yes` persists default `appendfsync everysec` (up to 1s window of lost Celery tasks if Redis container crashes, tolerable only because PostgreSQL `jobs` re-dispatches every 60s). |

---

## 6. PostgreSQL Security, Roles, Grants & RLS Audit

1. **Zero Database Role Separation (`B-03`):**
   - `backend/.env.example:11` specifies `postgresql://postgres.YOUR_PROJECT_REF:...`. Every container in `backend/compose.yaml` (`migrate`, `api`, `dispatcher`, `worker`, `enricher`) inherits the exact same `DATABASE_URL` via `env_file: .env`.
   - `compose.yaml:83-84,119-120,153` strips `GOOGLE_API_KEY` and `SUPABASE_JWT_SECRET` from `worker`/`dispatcher` for F06 least privilege — yet gives the untrusted PDF/DOCX/ZIP parser `worker` full owner/superuser DB credentials capable of reading every tenant's `chunks`, `chat_messages`, `widgets`, and `widget_sessions`, altering policies, or running `DROP TABLE`.
   - **Fix Direction:** Create distinct least-privilege roles:
     - `app_migrator` (DDL owner, used only by `migrate`).
     - `app_api` (no DDL, no `SUPERUSER`, no `BYPASSRLS`; DML on active app tables only).
     - `app_worker` (narrow grants: `SELECT`/`UPDATE` on `jobs`, `documents` ingestion cols, `INSERT`/`DELETE` on `chunks`/`document_assets`, **zero** access to `chat_threads`, `chat_messages`, `widgets`, `widget_sessions`, `idempotency_keys`).
     - `app_enricher` (narrow grants: `documents` enrichment cols, `document_assets`, `chunks` asset rows).
     - `app_dispatcher` (narrow grants: `jobs`, `documents` dispatch cols, `deletion_jobs`, `bulk_operations`, `bulk_operation_items`).

2. **RLS Enforcement & `FORCE ROW LEVEL SECURITY` (`B-03`, `M-04`):**
   - Zero tables have `ALTER TABLE ... FORCE ROW LEVEL SECURITY`. Table owners bypass RLS automatically.
   - All RLS setup blocks in `001`, `003`, `005`, `006`, `007`, `008`, `011`, `012` run inside `IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated')`. Any non-Supabase Postgres / local Docker / staging database without that role ends up with **RLS disabled on every table**.
   - **Cross-user write bug (`M-04`):** `011_document_assets.sql:68-70`:
     ```sql
     WITH CHECK (owner_id = auth.uid());
     ```
     Unlike `USING`, `WITH CHECK` never verifies `documents.owner_id = auth.uid()` or `tenant_id`. An authenticated Supabase PostgREST user can insert rows into `document_assets` referencing another user's `document_id` (probing/colliding via `UNIQUE (document_id, sha256)`).
   - **Missing `REVOKE ALL FROM anon`:** Explicitly present in `006`, `007`, `008`, `012`, **completely missing** in `001` (`documents`, `jobs`, `chunks`, `chat_threads`, `chat_messages`), `003` (`widgets`, `widget_config_versions`, `widget_documents`, `widget_origins`, `widget_sessions`), `005` (`tenants`, `tenant_memberships`), `011` (`document_assets`), and `schema_migrations`. RLS does not block `TRUNCATE`, `REFERENCES`, or `TRIGGER` privileges.
   - **Uncached `auth.uid()` (`M-04`):** `001`, `003`, and `011` invoke `auth.uid()` directly in RLS policies instead of `(SELECT auth.uid())`, forcing per-row function evaluation instead of once-per-statement `initPlan` caching.
   - **`tenant_id` missing from RLS:** `documents`, `jobs`, `chunks`, `chat_threads`, `widgets`, `document_assets` policies check `owner_id` only, not `tenant_id`.

3. **`SECURITY DEFINER`, `PUBLIC` Schema & Extensions (`N-10`):**
   - No custom `SECURITY DEFINER` functions exist in migrations `001`–`015`.
   - `vector` (`001:4`) and `pg_trgm` (`014:5`) are installed in `public` rather than a dedicated `extensions` schema.
   - Migrations never run `REVOKE CREATE ON SCHEMA public FROM PUBLIC;` (mitigated on PG 15+ defaults, still unverified on PG 14 or upgraded Supabase projects).

4. **Transport Encryption (`M-01`):**
   - `pool.py` enforces no SSL settings in code. `.env.example:11` uses `sslmode=require`, which encrypts traffic but accepts self-signed/MITM certificates. Production must use `sslmode=verify-full` with the Supabase/CA root certificate.

5. **Secret & Token Storage in DB:**
   - `widget_sessions.token_hash`: opaque token stored as SHA-256 hash only (never plaintext).
   - `widget_sessions.ip_hash`: keyed HMAC-SHA256 (`WIDGET_HMAC_SECRET`, but ephemeral if unset — `M-17`).
   - `documents.screening_findings` / `quarantine_reason`: metadata strings; verify DLP scanner never writes matched raw secrets into `screening_findings` or `last_error`.
   - `idempotency_keys.response_body` and `chat_messages.content`/`sources`: store plaintext customer/derived content (unencrypted at application layer; depends on disk encryption at rest).

6. **Audit Log Immutability (`M-16`):**
   - `013_cleanup_unused_schema.sql:12` dropped `security_audit_events`. There is **no** append-only DB audit log.
   - `backend/core/audit.py:19,115` logs JSON events at `INFO` level to logger `"rag.security.audit"`, while `backend/api/app.py:62-64` configures only `"services.rag_service"`. Under Python defaults (`lastResort` = `WARNING`), **INFO audit events are silently discarded**.

7. **GDPR / User Deletion Completeness (`M-12`, `B-06`):**
   - Zero foreign keys connect `owner_id`/`user_id` to `auth.users(id)`. No account-deletion endpoint or job exists to purge a user's `documents`, `chunks`, `document_assets`, `chat_threads`, `chat_messages`, `widgets`, `widget_sessions`, `idempotency_keys`, `bulk_operations`, `tenants`, Cloudinary originals/parts/assets, or Redis cached transcripts (`rag:fc:*`).
   - Deleting a tenant cascades `deletion_jobs` (`006:44`), wiping external storage cleanup manifests before Cloudinary objects are deleted (`B-06`).
   - Backup/PITR restores must invoke `replay_tombstones_after_restore()`, which currently times out on large tombstone sets (`M-09`) and misses Redis cache flush.

---

## 7. Complete Redis, Caching & Celery Broker Audit

### Compose Redis Configuration (`backend/compose.yaml:21-31`)
```yaml
redis:
  image: redis:7-alpine
  command: [redis-server, --appendonly, "yes", --maxmemory, "512mb", --maxmemory-policy, "noeviction"]
  mem_limit: 640m
```
- **No `--requirepass` / `--aclfile`** (zero authentication).
- **No TLS** (`redis://redis:6379/0`, plaintext on Docker bridge).
- **Single logical DB `/0`** shared by:
  1. Celery task broker (`celery`, `enrich`, `unacked`, `_kombu.binding.*`).
  2. `rag:rl:*` distributed rate-limiter token buckets.
  3. `rag:revoked:*` JWT/session revocation denylist.
  4. `rag:fc:v:*` & `rag:fc:d:*` read-through JSON response cache (up to 512 KiB/entry).
- **No backup/snapshot automation** configured for the `redis` volume.
- **`REDIS_URL` omitted from `backend/.env.example`** (`N-13`).
- **`mem_limit: 640m` vs `--maxmemory 512mb`:** Only 128 MB headroom for AOF rewrite fork COW pages (if Redis rewrites AOF under heavy writes, Linux OOM-killer can kill the Redis container even below 512 MB used memory).

### Architectural Tension: `noeviction` + Shared DB `/0` (`B-01`)

```mermaid
flowchart TD
    subgraph SingleRedis["Single Redis 7 Instance (512mb, noeviction, DB /0, No Auth/TLS)"]
        B["Celery Broker Queues (celery, enrich)"]
        RL["Rate Limit Buckets (rag:rl:*, unbounded IPs)"]
        REV["Session Revocations (rag:revoked:*)"]
        FC["Fetch Cache (rag:fc:d:*, up to 512 KiB each)"]
    end

    BOT["Bot IP Spray / Heavy GET Traffic"] --> RL
    API["API GET Endpoints (Transcripts, Chats, Assets)"] --> FC
    LOGOUT["User Logout"] --> REV
    DISP["dispatcher.py"] --> B
    WORK["Untrusted Parser worker (no GOOGLE_API_KEY)"] -->|"No ACL: can LPUSH enrich!"| B

    RL -. "Fills 512mb" .-> OOM["OOM: ALL Writes Rejected"]
    FC -. "Fills 512mb" .-> OOM
    OOM --> D1["Celery Stops Accepting Tasks"]
    OOM --> D2["Rate Limiter Trips 30s Breaker -> HTTP 503"]
    OOM --> D3["Revocations Fail Open -> Logged-Out JWTs Valid"]
```

**Why `noeviction` breaks here:** `noeviction` tells Redis to refuse every write command once memory reaches 512 MB instead of deleting old keys. That protects Celery task messages from silent deletion, **but** putting ephemeral cache (`rag:fc:*`) and unbounded IP rate-limit hashes (`rag:rl:*`) in the same 512 MB instance lets non-critical data trigger a total write freeze across Celery, rate limiting, and auth logout!

**Why missing ACLs breaks F06 worker isolation:** `compose.yaml:119` sets `GOOGLE_API_KEY: ""` on the untrusted parser `worker` so a PDF/DOCX exploit cannot steal the Gemini key. Because Redis has no ACLs, a compromised `worker` can `LPUSH enrich` arbitrary tasks into the `enricher` container (which **does** hold `GOOGLE_API_KEY`), read plaintext cached customer transcripts (`rag:fc:d:*`), delete `rag:revoked:*` keys to resurrect logged-out tokens, or run `FLUSHALL`.

### Redis & Cache Component-by-Component Matrix

| Component & File | Key Pattern(s) | TTL | Max Value Size | Atomic? / Lua / Commands | Failure Mode (Redis Down/Slow) | Verified Defects |
|---|---|---|---|---|---|---|
| **Rate Limiter** (`backend/core/rate_limiter.py:165-248`) | `rag:rl:{rule.name}:ip:{ip}` (and `wgt:msg:*`, `wgt:sess:*`) | `max(60, ceil(cap/refill)*2)` (60s–120s) | Hash (2 floats) | Atomic Lua (`HMGET`, `HSET`, `EXPIRE`). **Uses Python `time.time()`** instead of Redis `TIME`. | 30s breaker. Fail-closed (`503`) for 8 tiers; **fail-local (`InMemoryTokenBucket`) for `auth`, `default`, `health`, `widget_static`, `widget_public`**. | **B-01, M-15:** Unbounded IP keyspace on Redis (no cap unlike in-memory 10k LRU); clock skew across replicas; `auth` brute-force tier not fail-closed; unlocked `_redis_retry_after` float; 0.5s socket timeout; `BaseHTTPMiddleware` overhead on every request including `/health/live`. |
| **Session Revocation** (`backend/core/session_store.py:42-150`) | `rag:revoked:{sha256}` (raw JWT and `sid:{session_id}`) | `max(60, int(exp - now))` | `"1"` (1 byte) | `SETEX` on revoke; `EXISTS` (1 key) or `MGET` (2 keys) on verify. | 30s breaker. **`are_any_revoked()` returns `False` (fail-OPEN!)**. `revoke()` stores locally only. | **B-02:** Logged-out JWTs work on all other replicas / after restart during Redis outage or OOM! Also `max_entries=50_000` local fallback can evict still-valid revocations early under attack. |
| **Fetch Cache** (`backend/services/fetch_cache.py:124-458`) | Version: `rag:fc:v:{ns}:{scope}`<br>Data: `rag:fc:d:{ns}:{scope}:v{ver}:{sha256[:24]}` | Version: `86400s` (24h)<br>Data: `1..600s` (default `30s`, `3s` pending, `2s` job, `300s` global) | `524,288` bytes (512 KiB) | `GET` version + `GET` data (2 RTTs!). Invalidate: `MULTI/EXEC` pipeline `INCR` + `EXPIRE`. Single-flight lock in-process only. | 30s breaker. Falls back to bounded in-memory LRU (`1024` entries). | **B-10:** Workers never call `configure_redis()` -> stale Redis cache after ingestion/enrichment/bulk-delete! **M-12:** Stores plaintext transcripts, chats, and signed URLs on disk via AOF. **N-11:** 2 RTTs per hit; `close()` has no lock; `ttl_sec` not clamped `<= 86400`; empty `scope` collapses to `"global"`. |
| **Widget Cache** (`backend/services/widget_cache.py:1-76`) | In-process `OrderedDict` keyed by `public_id` (max `512` entries, negative cache `10s`) | `WIDGET_CONFIG_CACHE_TTL_SEC` (default `30s`) | Full widget dict + origins | Thread-locked `deepcopy`. | Process-local only (never uses Redis). | **B-10:** Revoking/disabling a widget or removing an origin invalidates only 1 API replica; other replicas serve stale snapshots for up to 30s. |
| **Celery Broker** (`backend/workers/celery_app.py:1-28`) | Default Celery keys (`celery`, `enrich`, `unacked`, `_kombu.binding.*`) | Queue TTL: `expires=120s` per envelope (DB row stays durable) | JSON task args (UUID string only) | `task_ignore_result=True`, `task_acks_late=True`, `task_reject_on_worker_lost=True`, `worker_prefetch_multiplier=1`, `visibility_timeout=15000`, `task_soft_time_limit=14000`, `task_time_limit=14400`. | `broker_connection_retry_on_startup=True`. Dispatcher retries every 60s. | **B-01:** Shared unauthenticated Redis (`noeviction`). Good settings: `acks_late`, `prefetch=1`, `ignore_result=True`, `visibility_timeout=15000 > task_time_limit=14400`. **Note:** If a `worker` task hangs near 4 h, Celery kills it and redelivers, relying on `guard` advisory lock + `heartbeat_at` recovery. |
| **Health Probe Redis** (`backend/api/routes/health.py:15-28`) | None (`PING` only) | N/A | N/A | `socket_connect_timeout=2, socket_timeout=2` | Returns `503`. | **M-15:** 4th separate `Redis.from_url` pool in the API process! No `max_connections`, no TLS enforcement. |

### Key Collision, Stampede & Cache Poisoning Verification
- **Key collisions:** Prefixes are cleanly separated (`rag:rl:*`, `rag:revoked:*`, `rag:fc:v:*`, `rag:fc:d:*`). Celery uses Kombu keys (`celery`, `enrich`, `unacked`, `_kombu.*`). No collisions found.
- **Cross-tenant cache leakage:** Audited every `fetch_cache.fetch()` call across `auth.py`, `documents.py`, `chats.py`, `jobs.py`, `widgets.py`, and `rag_service.py`: all user-scoped calls pass `scope=user.user_id` (or `owner_id`); `"global"` is used strictly for `auth_config` and `document_limits`. No cross-tenant key leakage found.
- **Stampede / thundering herd:** `fetch_cache` has in-process single-flight coalescing (`_flight_locks`, properly refcounted). Across **multiple** API replicas, simultaneous cold misses still hit Postgres once per replica (acceptable at low replica counts; add jittered TTLs for global keys).
- **Unbounded `KEYS` / `SCAN`:** None used anywhere in codebase. `fetch_cache` uses O(1) version counter invalidation.
- **Connection pool waste (`M-15`):** Each API process instantiates **4 independent `redis-py` connection pools** (`rate_limiter.py`, `session_store.py`, `fetch_cache.py`, `health.py`) plus Celery broker connections on workers — none set `max_connections` or `health_check_interval`.

---

## 8. Production Readiness Checklist & File-by-File Coverage Matrix

### Prioritized Pre-Launch Checklist

1. **Redis & Auth Isolation (`B-01`, `B-02`, `M-15`)**
   - [ ] Split Redis into two isolated services: (a) Broker (`noeviction`, AOF `everysec`, ACL restricting `worker` from pushing to `enrich`), (b) Cache/Rate-Limit (`volatile-lru`, bounded RAM, ACL).
   - [ ] Enable Redis TLS (`rediss://`) and per-service Redis 7 ACLs; document `REDIS_URL` and `REDIS_CACHE_URL` in `backend/.env.example`.
   - [ ] Make `revocation_store` persistent in PostgreSQL or fail closed (`503`) on sensitive routes when Redis is unavailable; include `auth` tier in `_FAIL_CLOSED_TIERS`.
   - [ ] Switch `rate_limiter.py` Lua script from client `time.time()` to `redis.call('TIME')`, consolidate Redis clients to a shared pool with `max_connections`, and cap `rag:rl:*` keyspace / edge-limit IPs at WAF/reverse proxy.
   - [ ] Stop caching plaintext transcripts/signed URLs in unencrypted Redis AOF (`documents.py:482,508,540`, `chats.py:78`) or move cache Redis to non-AOF RAM-only with TLS.

2. **Database Roles, RLS & Security (`B-03`, `M-04`, `M-10`, `M-12`, `M-16`, `M-17`, `M-18`)**
   - [ ] Create dedicated DB roles (`app_migrator`, `app_api`, `app_worker`, `app_enricher`, `app_dispatcher`) so untrusted parser `worker` cannot read tenant chats, widgets, or credentials.
   - [ ] Add `ALTER TABLE ... FORCE ROW LEVEL SECURITY` on all tables, fix `011_document_assets.sql` `WITH CHECK` + `REVOKE ALL FROM anon` + `CHECK (classification ...)`, revoke `anon`/`PUBLIC` on `001`/`003`/`005`/`schema_migrations`, and wrap `auth.uid()` in `(SELECT auth.uid())`.
   - [ ] Upgrade `DATABASE_URL` to `sslmode=verify-full` with CA root cert, fail startup if `WIDGET_HMAC_SECRET` is unset in production, and make `/health/ready` unauthenticated (or separate internal probe port) checking applied migration versions against disk.
   - [ ] Ignore client-supplied `source_provenance` in `POST /v1/chats/{id}/messages` (`M-10`) and configure a persistent DB or SIEM handler for `rag.security.audit` (`M-16`).
   - [ ] Change `deletion_jobs.tenant_id` from `ON DELETE CASCADE` to `ON DELETE RESTRICT` / nullable UUID (`B-06`), and build a GDPR account-deletion workflow covering DB + Cloudinary + Redis.

3. **Transactions, Workers & Reliability (`B-04`, `B-05`, `B-06`, `B-07`, `B-08`, `B-10`, `M-02`, `M-03`, `M-05`, `M-13`, `M-14`)**
   - [ ] Refactor `dispatcher.py` to commit claim/recovery updates **before** calling `celery_app.send_task()`, add `LIMIT` to stale queries, and enforce global lock order (`documents` -> `jobs`) across `dispatcher.py` and `retry_job()`.
   - [ ] Record `uploaded_asset_keys` / `storage_parts` / `cloud_public_id` into `deletion_jobs` on ingestion failure/timeout (`B-06`); move `delete_asset_storage()` out of `ingestion.py:754`'s open DB transaction.
   - [ ] Remove API-side background thread `schedule_asset_enrichment()` (or enforce Postgres advisory lock + `asset_enrichment_state='running'` + `documents.chunk_count` update + `deleted_at` re-check).
   - [ ] Fix `bulk_deletion_worker.py` to increment `attempts` on claim/stale recovery, fix `deletion_worker.py` to move stale `attempts >= 8` rows to `'failed'` (not stranded `'in_progress'`), separate `deletion_worker` from `dispatcher` so Cloudinary HTTP calls don't block dispatch, reject `retry_failed_bulk_operation()` when `state='processing'`, and split `bulk_delete_batch_size` / raise chunk-delete timeout or delete chunks in bounded sub-batches (`LIMIT 1000`).
   - [ ] Use PostgreSQL `COPY` (or smaller batched inserts with per-statement timeout) in `ingestion.py:762-781`.
   - [ ] Call `fetch_cache.configure_redis()` in `dispatcher.py`, `enrichment.py`, and `ingestion.py` (or use a lightweight Redis pub/sub invalidation helper), and back `widget_cache` with Redis.
   - [ ] Fix `restore_document()` to preserve `'quarantined'`, fix `retry_job()` to exclude `'quarantined'`, and fix `rollback_widget_version()` to restore `system_instructions` and `approved_documents` from `widget_releases` (plus `FOR SHARE` on linked docs in `publish_widget()`).

4. **Migrations, Pooling, Indexes & Operations (`B-09`, `M-01`, `M-06`, `M-07`, `M-08`, `M-09`, `M-11`)**
   - [ ] Update `migrate.py` for per-file transactions, non-transactional `CREATE INDEX CONCURRENTLY` support, SHA-256 checksum verification, and `lock_timeout`/`statement_timeout`.
   - [ ] Add `idle_in_transaction_session_timeout = '30s'`, `max_lifetime = 1800`, `max_idle = 300`, `prepare_threshold=None` guard, and reject port `6543` in `pool.py`. Size `DB_POOL_MAX_SIZE` against target Postgres tier (`max_connections` minus Supabase reserved).
   - [ ] Add missing indexes concurrently: `jobs (document_id, created_at DESC)`, `documents USING gin (name gin_trgm_ops)`, `chunks (document_id, ordinal) WHERE metadata->>'content_type' = 'glossary'`, `chunks (document_id, (metadata->>'asset_id')) WHERE metadata->>'asset_id' IS NOT NULL`, `deletion_jobs (updated_at) WHERE state='in_progress'`, `deletion_jobs (state, available_at) WHERE state IN ('pending','failed') AND attempts < 8`, `widget_sessions (expires_at)`, and drop duplicate `chat_messages_thread_ordinal`.
   - [ ] Add `LIMIT`/cursor pagination to `get_document_chunks()`, `get_chat_thread_with_messages()`, `duplicate_chat_thread()` (`INSERT ... SELECT`), and batched `replay_tombstones_after_restore()`.
   - [ ] Add scheduled retention sweepers (via `pg_cron` or worker cron) for `idempotency_keys`, expired `widget_sessions` + orphaned widget `chat_threads`, stuck `idempotency_keys` (`state='in_progress'`), old `bulk_operations`/`bulk_operation_items`, and completed `deletion_jobs`.
   - [ ] Enable `pg_stat_statements`, tune autovacuum on `chunks` and `jobs` (`autovacuum_vacuum_scale_factor = 0.02`, `autovacuum_analyze_scale_factor = 0.01`), monitor `pg_stat_activity`, `n_dead_tup`, HNSW index size, and `benchmark_retrieval.sql` latency on staging (confirm pgvector `>= 0.8.0` for `hnsw.iterative_scan`).
   - [ ] Update `verify_security_grants.sql` + `run_migrations_and_audit.py` to cover all 19 tables, `relforcerowsecurity`, `SECURITY DEFINER`, `pg_trgm`, and cross-tenant integrity.

### Staging Verification SQL Snippets
```sql
-- Check pgvector version (>= 0.8.0 required for hnsw.iterative_scan) & RLS FORCE status
SELECT extname, extnamespace::regnamespace AS schema, extversion FROM pg_extension WHERE extname IN ('vector', 'pg_trgm');
SELECT c.relname, c.relrowsecurity AS rls_enabled, c.relforcerowsecurity AS rls_forced
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' AND c.relkind = 'r' ORDER BY c.relname;

-- Verify no anon/PUBLIC table or sequence privileges remain
SELECT table_name, grantee, privilege_type FROM information_schema.role_table_grants
WHERE table_schema = 'public' AND grantee IN ('anon', 'PUBLIC') ORDER BY 1, 2, 3;

-- Cross-tenant integrity across all tenant_id tables
SELECT 'chunks' AS tbl, COUNT(*) FROM chunks c JOIN documents d ON d.id=c.document_id WHERE c.tenant_id<>d.tenant_id
UNION ALL SELECT 'jobs', COUNT(*) FROM jobs j JOIN documents d ON d.id=j.document_id WHERE j.tenant_id<>d.tenant_id
UNION ALL SELECT 'document_assets', COUNT(*) FROM document_assets a JOIN documents d ON d.id=a.document_id WHERE a.tenant_id<>d.tenant_id
UNION ALL SELECT 'widget_documents', COUNT(*) FROM widget_documents wd JOIN widgets w ON w.id=wd.widget_id JOIN documents d ON d.id=wd.document_id WHERE w.tenant_id<>d.tenant_id OR w.owner_id<>d.owner_id
UNION ALL SELECT 'widget_releases', COUNT(*) FROM widget_releases r JOIN widgets w ON w.id=r.widget_id WHERE r.tenant_id<>w.tenant_id;

-- Check stuck deletion_jobs & dead bulk_operations
SELECT id, state, attempts, updated_at FROM deletion_jobs WHERE state='in_progress' AND attempts >= 8;
SELECT id, state, attempts, heartbeat_at FROM bulk_operations WHERE state='processing' AND heartbeat_at < now() - interval '2 minutes';
```

---

### File-by-File Coverage Matrix (59 Files Audited)

| File | Lines | Findings Mapped |
|---|---|---|
| `backend/db/__init__.py` | 1 | — |
| `backend/db/pool.py` | 53 | B-05, M-01, M-06, N-12 |
| `backend/db/migrate.py` | 25 | B-09, M-18 |
| `backend/db/run_migrations_and_audit.py` | 113 | M-18 |
| `backend/db/verify_security_grants.sql` | 84 | M-18 |
| `backend/db/benchmark_retrieval.sql` | 54 | — (diagnostic script checked) |
| `backend/db/repository.py` | 1,311 | B-04, B-05, M-02, M-03, M-06, M-07, M-08, M-09, M-10, M-11, N-01, N-02, N-03, N-05, N-09, N-14 |
| `backend/db/widget_repository.py` | 834 | M-05, M-11, N-01, N-03, N-04, N-07, N-13 |
| `backend/db/bulk_repository.py` | 531 | B-05, M-11, M-13, M-17, N-07 |
| `backend/db/migrations/001_initial.sql` | 128 | B-03, B-09, M-04, M-07, M-12, N-06, N-09, N-10 |
| `backend/db/migrations/002_chat_pin.sql` | 7 | B-09 |
| `backend/db/migrations/003_widgets.sql` | 159 | B-03, B-09, M-04, N-06, N-07 |
| `backend/db/migrations/004_document_storage_parts.sql` | 8 | N-09 |
| `backend/db/migrations/005_tenants_and_memberships.sql` | 185 | B-03, B-09, N-06 |
| `backend/db/migrations/006_classification_and_provenance.sql` | 102 | B-03, B-06, N-08, N-09 |
| `backend/db/migrations/007_immutable_widget_releases.sql` | 47 | B-03, N-06, N-07 |
| `backend/db/migrations/008_idempotency_and_usage_ledger.sql` | 63 | B-03, M-11 |
| `backend/db/migrations/009_job_progress.sql` | 3 | — |
| `backend/db/migrations/010_chunks_fts_index.sql` | 22 | B-09, M-06 |
| `backend/db/migrations/011_document_assets.sql` | 73 | B-03, M-04, N-06 |
| `backend/db/migrations/012_bulk_operations.sql` | 113 | B-03, B-09, M-11, N-07 |
| `backend/db/migrations/013_cleanup_unused_schema.sql` | 30 | M-16 |
| `backend/db/migrations/014_multilingual_fts_and_trgm.sql` | 26 | B-09, M-06, N-10 |
| `backend/db/migrations/015_asset_enrichment_queue.sql` | 16 | B-09, N-06 |
| `backend/core/config.py` | 248 | B-01, M-01, M-17, N-09 |
| `backend/core/rate_limiter.py` | 406 | B-01, M-15 |
| `backend/core/session_store.py` | 150 | B-01, B-02 |
| `backend/core/job_progress.py` | 38 | — |
| `backend/core/auth.py` | 115 | B-02 |
| `backend/core/audit.py` | 118 | M-16 |
| `backend/core/security.py` | 126 | M-17 |
| `backend/core/reliability.py` | 27 | — |
| `backend/core/policy.py` | 351 | M-10 (cross-checked with `chats.py` provenance handling) |
| `backend/services/widget_cache.py` | 76 | B-10 |
| `backend/services/fetch_cache.py` | 458 | B-01, B-10, M-12, N-11 |
| `backend/services/asset_enrichment.py` | 318 | B-07, B-10, M-08, M-13 |
| `backend/services/asset_service.py` | 410 | — (verified batch resigning fixes N+1) |
| `backend/services/storage.py` | 343 | M-14 |
| `backend/services/rag_service.py` | 1,268 | M-06 (verified no DB conn held during LLM stream) |
| `backend/services/bm25_search.py` | 125 | — (in-memory scoring verified) |
| `backend/workers/celery_app.py` | 28 | B-01 |
| `backend/workers/dispatcher.py` | 135 | B-04, B-10, M-09, M-14 |
| `backend/workers/deletion_worker.py` | 137 | B-08, M-09, M-14 |
| `backend/workers/bulk_deletion_worker.py` | 626 | B-05, B-08, B-10, M-14, N-14 |
| `backend/workers/ingestion.py` | 796 | B-04, B-05, B-06, B-10, M-01 |
| `backend/workers/enrichment.py` | 91 | B-07, B-10, M-01 |
| `backend/compose.yaml` | 163 | B-01, B-03, M-01 |
| `backend/Dockerfile` | 19 | — (verified `uvicorn` single-worker cmd) |
| `backend/.env.example` | 131 | B-03, M-01, N-13 |
| `backend/api/app.py` | 96 | M-15, M-16 |
| `backend/api/dependencies.py` | 112 | — |
| `backend/api/routes/auth.py` | 322 | B-02 |
| `backend/api/routes/chats.py` | 162 | M-10, M-12 |
| `backend/api/routes/documents.py` | 802 | B-07, M-12, M-14 |
| `backend/api/routes/health.py` | 49 | M-15, M-17 |
| `backend/api/routes/jobs.py` | 41 | — |
| `backend/api/routes/query.py` | 48 | — |
| `backend/api/routes/widgets.py` | 636 | M-05, M-16 (delete audit gap) |
| `backend/api/routes/widget_public.py` | 805 | M-11, N-13 |
