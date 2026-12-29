-- Migration 013: Forward cleanup of verified unused tables, columns, and redundant indexes.
-- Historical migrations (001-012) are intentionally untouched so existing databases stay in sync.
-- No CASCADE is used: PostgreSQL will refuse to drop any object with unexpected dependents.

-- 1. Drop unused tables (0 runtime callers in backend/ or frontend/; 0 incoming FKs from active tables).
--    Order respects tenant_group_members -> tenant_groups FK.
DROP TABLE IF EXISTS tenant_group_members;
DROP TABLE IF EXISTS tenant_groups;
DROP TABLE IF EXISTS resource_grants;
DROP TABLE IF EXISTS tenant_budgets;
DROP TABLE IF EXISTS usage_ledger;
DROP TABLE IF EXISTS security_audit_events;

-- 2. Drop unused column (never inserted or queried in SQL; ingestion_guard.py keeps stripping untrusted key).
ALTER TABLE chunks DROP COLUMN IF EXISTS allowed_groups;

-- 3. Drop strictly redundant B-tree indexes verified against repository query patterns.
--    Superseded by chat_threads_owner_source_pinned_updated (owner_id, source, is_pinned DESC, updated_at DESC):
DROP INDEX IF EXISTS chat_threads_owner_updated_at;
DROP INDEX IF EXISTS chat_threads_owner_pinned_updated;

--    Superseded by documents_owner_trash_deleted_id_idx (owner_id, deleted_at DESC, id DESC) WHERE deleted_at IS NOT NULL:
DROP INDEX IF EXISTS documents_owner_trash_created_at;

--    Redundant in personal-workspace model where tenant_id = owner_id and all hot queries filter owner_id:
DROP INDEX IF EXISTS documents_tenant_active_created;
DROP INDEX IF EXISTS widgets_tenant_created;

--    Redundant with PRIMARY KEY (document_id, ordinal) since tenant_id is 1:1 with document_id:
DROP INDEX IF EXISTS chunks_tenant_doc_ordinal;
