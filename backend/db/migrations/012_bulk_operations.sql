-- Migration 012: Durable bulk document operations & frozen target snapshots.
-- Reuses existing PostgreSQL infrastructure, deletion_jobs cleanup outbox, and
-- tenants/RLS model. No Redis/Celery/external queue dependencies added.

CREATE TABLE IF NOT EXISTS bulk_operations (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    owner_id uuid NOT NULL,
    action text NOT NULL CHECK (action IN ('move_to_trash', 'permanent_delete')),
    selection_mode text NOT NULL CHECK (selection_mode IN ('explicit', 'all_matching')),
    selection_scope jsonb NOT NULL DEFAULT '{}'::jsonb,
    idempotency_key text NOT NULL,
    request_hash text NOT NULL,
    state text NOT NULL DEFAULT 'queued'
        CHECK (state IN ('queued', 'processing', 'pending_cleanup', 'completed', 'completed_with_errors', 'failed')),
    total_count integer NOT NULL DEFAULT 0 CHECK (total_count >= 0),
    processed_count integer NOT NULL DEFAULT 0 CHECK (processed_count >= 0),
    succeeded_count integer NOT NULL DEFAULT 0 CHECK (succeeded_count >= 0),
    skipped_count integer NOT NULL DEFAULT 0 CHECK (skipped_count >= 0),
    failed_count integer NOT NULL DEFAULT 0 CHECK (failed_count >= 0),
    pending_cleanup_count integer NOT NULL DEFAULT 0 CHECK (pending_cleanup_count >= 0),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_attempts integer NOT NULL DEFAULT 5 CHECK (max_attempts >= 1),
    worker_claimed_at timestamptz,
    heartbeat_at timestamptz,
    available_at timestamptz NOT NULL DEFAULT now(),
    last_error text,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    UNIQUE (owner_id, idempotency_key)
);

CREATE INDEX IF NOT EXISTS bulk_operations_claim_idx
    ON bulk_operations (state, available_at, updated_at)
    WHERE state IN ('queued', 'processing', 'pending_cleanup');

CREATE INDEX IF NOT EXISTS bulk_operations_owner_recent_idx
    ON bulk_operations (owner_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS bulk_operation_items (
    operation_id uuid NOT NULL REFERENCES bulk_operations(id) ON DELETE CASCADE,
    document_id uuid NOT NULL,
    state text NOT NULL DEFAULT 'pending'
        CHECK (state IN ('pending', 'succeeded', 'skipped', 'failed', 'pending_cleanup')),
    expected_content_version integer,
    expected_policy_version integer,
    expected_deleted_at timestamptz,
    deletion_job_id uuid,
    error_code text,
    error_message text,
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (operation_id, document_id)
);

-- Keyset pagination over pending targets (zero OFFSET).
CREATE INDEX IF NOT EXISTS bulk_operation_items_pending_keyset_idx
    ON bulk_operation_items (operation_id, document_id)
    WHERE state = 'pending';

-- Fast sync of pending external storage cleanups.
CREATE INDEX IF NOT EXISTS bulk_operation_items_cleanup_idx
    ON bulk_operation_items (operation_id, deletion_job_id)
    WHERE state = 'pending_cleanup';

-- Fast failed item listing & retry targeting.
CREATE INDEX IF NOT EXISTS bulk_operation_items_failed_idx
    ON bulk_operation_items (operation_id, document_id)
    WHERE state = 'failed';

-- Fast conflict detection for overlapping active bulk operations on a document.
CREATE INDEX IF NOT EXISTS bulk_operation_items_active_doc_idx
    ON bulk_operation_items (document_id)
    WHERE state IN ('pending', 'pending_cleanup');

-- Speed up deterministic server-side filtering & pagination by state.
CREATE INDEX IF NOT EXISTS documents_owner_active_state_created_idx
    ON documents (owner_id, state, created_at DESC, id DESC)
    WHERE deleted_at IS NULL;

CREATE INDEX IF NOT EXISTS documents_owner_trash_deleted_id_idx
    ON documents (owner_id, deleted_at DESC, id DESC)
    WHERE deleted_at IS NOT NULL;

-- Defense-in-depth Row-Level Security & PostgREST lockdown mirroring migration 006/008.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON bulk_operations FROM anon;
        REVOKE ALL ON bulk_operation_items FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        ALTER TABLE bulk_operations ENABLE ROW LEVEL SECURITY;
        ALTER TABLE bulk_operation_items ENABLE ROW LEVEL SECURITY;
        REVOKE INSERT, UPDATE, DELETE ON bulk_operations FROM authenticated;
        REVOKE INSERT, UPDATE, DELETE ON bulk_operation_items FROM authenticated;

        DROP POLICY IF EXISTS bulk_operations_owner_select ON bulk_operations;
        CREATE POLICY bulk_operations_owner_select ON bulk_operations
            FOR SELECT TO authenticated
            USING (owner_id = (SELECT auth.uid()));

        DROP POLICY IF EXISTS bulk_operation_items_owner_select ON bulk_operation_items;
        CREATE POLICY bulk_operation_items_owner_select ON bulk_operation_items
            FOR SELECT TO authenticated
            USING (EXISTS (
                SELECT 1 FROM bulk_operations bo
                WHERE bo.id = bulk_operation_items.operation_id
                  AND bo.owner_id = (SELECT auth.uid())
            ));
    END IF;
END $$;
