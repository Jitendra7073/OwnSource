-- Migration 007: Immutable widget releases bound to approved L0_PUBLIC document versions (F01)
-- Ensures draft edits to widget config, instructions, or document selections NEVER modify live visitor access.

CREATE TABLE IF NOT EXISTS widget_releases (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    widget_id uuid NOT NULL,
    version integer NOT NULL,
    security_epoch integer NOT NULL DEFAULT 1,
    config jsonb NOT NULL,
    system_instructions text NOT NULL DEFAULT '',
    approved_documents jsonb NOT NULL DEFAULT '[]'::jsonb, -- [{document_id, content_version, policy_version}]
    published_by uuid NOT NULL,
    published_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (widget_id, version),
    FOREIGN KEY (tenant_id, widget_id) REFERENCES widgets(tenant_id, id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS widget_releases_widget_ver
    ON widget_releases (widget_id, version DESC);

ALTER TABLE widgets
    ADD COLUMN IF NOT EXISTS active_release_id uuid REFERENCES widget_releases(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS security_epoch integer NOT NULL DEFAULT 1;

ALTER TABLE widget_sessions
    ADD COLUMN IF NOT EXISTS release_id uuid REFERENCES widget_releases(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS security_epoch integer NOT NULL DEFAULT 1;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        ALTER TABLE widget_releases ENABLE ROW LEVEL SECURITY;
        DROP POLICY IF EXISTS widget_releases_member_select ON widget_releases;
        CREATE POLICY widget_releases_member_select ON widget_releases
            FOR SELECT TO authenticated
            USING (EXISTS (
                SELECT 1 FROM widgets w
                WHERE w.id = widget_releases.widget_id
                  AND w.owner_id = (SELECT auth.uid())
            ));
        REVOKE INSERT, UPDATE, DELETE ON widget_releases FROM authenticated;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON widget_releases FROM anon;
    END IF;
END $$;
