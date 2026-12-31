-- Broker-admin tenant model. Files only: do not apply this migration here.
--
-- Existing users are resolved to the seeded default tenant by the platform
-- until an explicit membership exists. The default tenant is client-only.

CREATE TABLE IF NOT EXISTS tenants (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    is_default BOOLEAN NOT NULL DEFAULT FALSE,
    active     BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS one_default_tenant
    ON tenants (is_default) WHERE is_default;

INSERT INTO tenants (id, name, is_default)
VALUES ('default', 'Apex4Traders', TRUE)
ON CONFLICT (id) DO NOTHING;

CREATE TABLE IF NOT EXISTS memberships (
    tenant_id  TEXT NOT NULL REFERENCES tenants(id),
    user_id    UUID NOT NULL,
    role       TEXT NOT NULL CHECK (role IN ('client', 'broker_admin')),
    active     BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, user_id)
);

CREATE INDEX IF NOT EXISTS memberships_user_idx ON memberships (user_id);
CREATE INDEX IF NOT EXISTS memberships_tenant_active_idx
    ON memberships (tenant_id, active, role);

CREATE OR REPLACE FUNCTION forbid_default_broker_admin()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF NEW.tenant_id = 'default' AND NEW.role = 'broker_admin' THEN
        RAISE EXCEPTION 'the default tenant cannot have a broker administrator';
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS memberships_default_admin_guard ON memberships;
CREATE TRIGGER memberships_default_admin_guard
BEFORE INSERT OR UPDATE OF tenant_id, role ON memberships
FOR EACH ROW EXECUTE FUNCTION forbid_default_broker_admin();

-- These tables are server-side only. RLS is enabled now, but this file still
-- must be reviewed and deliberately applied by the owner/operator.
ALTER TABLE tenants ENABLE ROW LEVEL SECURITY;
ALTER TABLE memberships ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE tenants, memberships FROM anon, authenticated;
