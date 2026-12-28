-- Read-only retrieval performance & filtered ANN diagnostic script (SCALABILITY_BREAKPOINTS.md).
-- Replace placeholder UUIDs/vector with representative synthetic test values before running on a staging DB.

-- 1. Table & index sizes (chunks + HNSW)
SELECT
    relname AS object_name,
    pg_size_pretty(pg_relation_size(c.oid)) AS main_size,
    pg_size_pretty(pg_indexes_size(c.oid)) AS index_size,
    pg_size_pretty(pg_total_relation_size(c.oid)) AS total_size
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public'
  AND relname IN ('documents', 'chunks', 'jobs', 'chat_threads', 'chat_messages', 'deletion_jobs')
ORDER BY pg_total_relation_size(c.oid) DESC;

-- 2. Chunk counts & embedding model distribution
SELECT
    embedding_model,
    COUNT(*)::bigint AS chunk_count,
    ROUND(AVG(length(content))::numeric, 1) AS avg_content_chars
FROM chunks
GROUP BY embedding_model
ORDER BY chunk_count DESC;

-- 3. Dead tuple bloat check (vacuum health)
SELECT
    relname,
    n_live_tup,
    n_dead_tup,
    last_autovacuum,
    last_autoanalyze
FROM pg_stat_user_tables
WHERE schemaname = 'public'
  AND relname IN ('documents', 'chunks', 'jobs', 'chat_messages', 'deletion_jobs')
ORDER BY n_dead_tup DESC;

-- 4. Active connection usage vs ceiling
SELECT
    state,
    COUNT(*)::int AS connections
FROM pg_stat_activity
GROUP BY state
ORDER BY connections DESC;

-- 5. Sample filtered ANN EXPLAIN template (uncomment & supply real test UUIDs + 384-d vector)
-- EXPLAIN (ANALYZE, BUFFERS)
-- SELECT c.document_id, c.ordinal, c.embedding <=> '[0,0,...]'::vector AS distance
-- FROM chunks c
-- JOIN documents d ON d.id = c.document_id
-- WHERE d.tenant_id = '00000000-0000-0000-0000-000000000001'
--   AND d.state = 'ready' AND d.deleted_at IS NULL AND d.lifecycle_state = 'active'
--   AND d.retrieval_enabled = true AND c.embedding_model = 'sentence-transformers/all-MiniLM-L6-v2'
-- ORDER BY distance ASC
-- LIMIT 10;
