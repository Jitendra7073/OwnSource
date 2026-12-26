-- Support Hybrid oversized-file handling:
--   single   : original stored as one asset (default, backwards-compatible)
--   split    : oversized PDF split on page boundaries into grouped <= 9 MiB parts
--   rag_only : oversized file indexed into chunks with no cloud original backup
ALTER TABLE documents
    ADD COLUMN IF NOT EXISTS storage_mode text NOT NULL DEFAULT 'single'
        CHECK (storage_mode IN ('single', 'split', 'rag_only')),
    ADD COLUMN IF NOT EXISTS storage_parts jsonb NOT NULL DEFAULT '[]'::jsonb;
