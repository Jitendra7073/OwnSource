-- Migration 014: Additive multilingual FTS ('simple' config) + pg_trgm trigram index.
-- Zero-downtime and preserves vector(384) chunks; enables Devanagari/non-English/acronym
-- exact lexical matching and typo-tolerant trigram search across any uploaded document.

CREATE EXTENSION IF NOT EXISTS pg_trgm;

ALTER TABLE chunks
    ADD COLUMN IF NOT EXISTS search_tsv_simple tsvector
    GENERATED ALWAYS AS (
        setweight(
            to_tsvector(
                'simple',
                coalesce(metadata->>'section', '') || ' ' ||
                coalesce(metadata->>'subsection', '') || ' ' ||
                coalesce(metadata->>'topic', '')
            ),
            'A'
        ) ||
        setweight(to_tsvector('simple', content), 'B')
    ) STORED;

CREATE INDEX IF NOT EXISTS chunks_search_tsv_simple_gin
    ON chunks USING gin (search_tsv_simple);

CREATE INDEX IF NOT EXISTS chunks_content_trgm_gin
    ON chunks USING gin (content gin_trgm_ops);
