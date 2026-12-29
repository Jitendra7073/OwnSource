-- Migration 015: Durable post-ingestion visual asset enrichment queue state on documents.
-- Keeps the untrusted parser worker free of GOOGLE_API_KEY (F06 least privilege) while
-- triggering automatic, restart-safe enrichment on the isolated `enrich` queue.

ALTER TABLE documents
    ADD COLUMN IF NOT EXISTS asset_enrichment_state text NOT NULL DEFAULT 'none'
        CHECK (asset_enrichment_state IN ('none', 'pending', 'running', 'ready', 'failed')),
    ADD COLUMN IF NOT EXISTS asset_enrichment_attempts integer NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS asset_enrichment_error text,
    ADD COLUMN IF NOT EXISTS asset_enrichment_heartbeat_at timestamptz,
    ADD COLUMN IF NOT EXISTS asset_enrichment_dispatched_at timestamptz,
    ADD COLUMN IF NOT EXISTS asset_enrichment_available_at timestamptz NOT NULL DEFAULT now();

CREATE INDEX IF NOT EXISTS documents_asset_enrichment_due_idx
    ON documents (asset_enrichment_state, asset_enrichment_available_at)
    WHERE asset_enrichment_state IN ('pending', 'running') AND deleted_at IS NULL;
