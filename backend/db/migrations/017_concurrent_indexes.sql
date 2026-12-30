-- transactional: false
CREATE INDEX CONCURRENTLY IF NOT EXISTS jobs_document_created_idx ON jobs (document_id, created_at DESC);
CREATE INDEX CONCURRENTLY IF NOT EXISTS documents_name_trgm_idx ON documents USING gin (name gin_trgm_ops);
CREATE INDEX CONCURRENTLY IF NOT EXISTS chunks_glossary_idx ON chunks (document_id, ordinal) WHERE metadata->>'content_type' = 'glossary';
CREATE INDEX CONCURRENTLY IF NOT EXISTS chunks_asset_idx ON chunks (document_id, (metadata->>'asset_id')) WHERE metadata->>'asset_id' IS NOT NULL;
CREATE INDEX CONCURRENTLY IF NOT EXISTS deletion_jobs_stale_idx ON deletion_jobs (updated_at) WHERE state='in_progress';
CREATE INDEX CONCURRENTLY IF NOT EXISTS bulk_item_cleanup_idx ON bulk_operation_items (deletion_job_id) WHERE deletion_job_id IS NOT NULL;
