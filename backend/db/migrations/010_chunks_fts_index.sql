-- Migration 010: Stored weighted full-text search vector + GIN index on chunks.
-- Indexes structural heading metadata (section/subsection/topic) at weight A
-- and chunk body content at weight B so hybrid search runs at index speed for
-- any document type. All expressions are IMMUTABLE in PostgreSQL 12+.

ALTER TABLE chunks
    ADD COLUMN IF NOT EXISTS search_tsv tsvector
    GENERATED ALWAYS AS (
        setweight(
            to_tsvector(
                'english',
                coalesce(metadata->>'section', '') || ' ' ||
                coalesce(metadata->>'subsection', '') || ' ' ||
                coalesce(metadata->>'topic', '')
            ),
            'A'
        ) ||
        setweight(to_tsvector('english', content), 'B')
    ) STORED;

CREATE INDEX IF NOT EXISTS chunks_search_tsv_gin
    ON chunks USING gin (search_tsv);
