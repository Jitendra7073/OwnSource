-- Migration 008: Idempotency keys, tenant budgets, and atomic usage ledger (F09 / T11)
-- Additive and restartable. Prevents duplicate logical turns and double-billing on retries/concurrency.

CREATE TABLE IF NOT EXISTS idempotency_keys (
    tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    scope text NOT NULL,
    idempotency_key text NOT NULL,
    request_hash text NOT NULL,
    state text NOT NULL DEFAULT 'in_progress' CHECK (state IN ('in_progress', 'completed', 'failed')),
    response_status integer,
    response_body jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL DEFAULT (now() + interval '24 hours'),
    PRIMARY KEY (tenant_id, scope, idempotency_key)
);

CREATE INDEX IF NOT EXISTS idempotency_keys_expires
    ON idempotency_keys (expires_at);

CREATE TABLE IF NOT EXISTS tenant_budgets (
    tenant_id uuid PRIMARY KEY REFERENCES tenants(id) ON DELETE CASCADE,
    daily_token_limit bigint NOT NULL DEFAULT 1000000 CHECK (daily_token_limit >= 0),
    monthly_cost_cap_microusd bigint NOT NULL DEFAULT 50000000 CHECK (monthly_cost_cap_microusd >= 0),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS usage_ledger (
    id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    principal_hash text NOT NULL,
    channel text NOT NULL CHECK (channel IN ('studio', 'widget_public', 'api', 'ingestion')),
    request_id text,
    model_id text,
    reserved_tokens integer NOT NULL DEFAULT 0 CHECK (reserved_tokens >= 0),
    actual_input_tokens integer NOT NULL DEFAULT 0 CHECK (actual_input_tokens >= 0),
    actual_output_tokens integer NOT NULL DEFAULT 0 CHECK (actual_output_tokens >= 0),
    estimated_cost_microusd bigint NOT NULL DEFAULT 0 CHECK (estimated_cost_microusd >= 0),
    state text NOT NULL DEFAULT 'reserved' CHECK (state IN ('reserved', 'settled', 'released')),
    created_at timestamptz NOT NULL DEFAULT now(),
    settled_at timestamptz
);

CREATE INDEX IF NOT EXISTS usage_ledger_tenant_day
    ON usage_ledger (tenant_id, created_at DESC)
    WHERE state IN ('reserved', 'settled');

-- Lock down internal billing/idempotency tables from client PostgREST roles
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
        REVOKE ALL ON idempotency_keys FROM anon;
        REVOKE ALL ON tenant_budgets FROM anon;
        REVOKE ALL ON usage_ledger FROM anon;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
        ALTER TABLE idempotency_keys ENABLE ROW LEVEL SECURITY;
        ALTER TABLE tenant_budgets ENABLE ROW LEVEL SECURITY;
        ALTER TABLE usage_ledger ENABLE ROW LEVEL SECURITY;
        REVOKE INSERT, UPDATE, DELETE ON idempotency_keys FROM authenticated;
        REVOKE INSERT, UPDATE, DELETE ON tenant_budgets FROM authenticated;
        REVOKE INSERT, UPDATE, DELETE ON usage_ledger FROM authenticated;
    END IF;
END $$;
