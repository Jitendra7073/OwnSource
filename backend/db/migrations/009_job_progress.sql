-- Durable worker telemetry shared by API and UI; no extracted content is stored here.
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS progress_detail jsonb NOT NULL DEFAULT '{}';
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS stage_started_at timestamptz;
