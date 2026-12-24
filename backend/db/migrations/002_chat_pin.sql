-- Support pinning chat threads cleanly to the top of the ChatGPT-style history sidebar.

ALTER TABLE chat_threads
    ADD COLUMN IF NOT EXISTS is_pinned boolean NOT NULL DEFAULT false;

CREATE INDEX IF NOT EXISTS chat_threads_owner_pinned_updated
    ON chat_threads (owner_id, is_pinned DESC, updated_at DESC);
