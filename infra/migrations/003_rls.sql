GRANT USAGE ON SCHEMA public TO nodeweave_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO nodeweave_app;

SELECT tablename, rowsecurity FROM pg_tables WHERE schemaname = 'public';
-- organizations: the active tenant, or any org the user belongs to (org switcher)
ALTER TABLE organizations ENABLE ROW LEVEL SECURITY;
CREATE POLICY org_access ON organizations
  USING (id = app_tenant() OR id IN (SELECT org_id FROM memberships WHERE user_id = app_user()))
  WITH CHECK (id = app_tenant());

ALTER TABLE memberships ENABLE ROW LEVEL SECURITY;
CREATE POLICY membership_access ON memberships
  USING (org_id = app_tenant() OR user_id = app_user())
  WITH CHECK (org_id = app_tenant());

-- every other tenant table: org_id must equal the transaction's tenant
DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['workflows','workflow_versions','runs','node_runs','run_logs','usage_events'] LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('CREATE POLICY tenant_isolation ON %I USING (org_id = app_tenant()) WITH CHECK (org_id = app_tenant())', t);
  END LOOP;
END $$;