-- Core tables (PRD Part 3, "Data model"). Every tenant table carries org_id.

CREATE TABLE users (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  email         citext UNIQUE NOT NULL,
  password_hash text,                         -- NULL for OAuth-only users
  created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE organizations (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name       text NOT NULL,
  plan       text NOT NULL DEFAULT 'free',
  quota_json jsonb NOT NULL DEFAULT '{"runsPerDay":500,"tokensPerMonth":2000000,"concurrency":5}',
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TYPE org_role AS ENUM ('owner', 'admin', 'editor', 'viewer');

CREATE TABLE memberships (
  user_id    uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  org_id     uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
  role       org_role NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (user_id, org_id)
);

CREATE TABLE workflows (
  id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id            uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
  name              text NOT NULL,
  draft             jsonb NOT NULL DEFAULT '{"schemaVersion":1,"nodes":[],"edges":[],"settings":{}}',
  draft_revision    int  NOT NULL DEFAULT 0,  -- optimistic locking (PRD non-goal: no co-editing)
  active_version_id uuid,
  deleted_at        timestamptz,              -- soft delete
  created_at        timestamptz NOT NULL DEFAULT now(),
  updated_at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON workflows (org_id) WHERE deleted_at IS NULL;

CREATE TABLE workflow_versions (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id       uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
  workflow_id  uuid NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
  version      int  NOT NULL,
  definition   jsonb NOT NULL,
  compiled     jsonb NOT NULL,
  published_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (workflow_id, version)
);
ALTER TABLE workflows ADD FOREIGN KEY (active_version_id) REFERENCES workflow_versions(id);

CREATE TYPE run_status AS ENUM ('queued','running','succeeded','failed','partial','cancelled');

CREATE TABLE runs (
  id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id              uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
  workflow_version_id uuid NOT NULL REFERENCES workflow_versions(id),
  status              run_status NOT NULL DEFAULT 'queued',
  trigger_type        text NOT NULL,
  trigger_payload     jsonb NOT NULL DEFAULT '{}',
  -- scheduler bookkeeping: remaining in-degree per node, which nodes got a "taken" edge, finished set
  state               jsonb NOT NULL DEFAULT '{}',
  error               text,
  started_at          timestamptz NOT NULL DEFAULT now(),
  finished_at         timestamptz
);
CREATE INDEX ON runs (org_id, started_at DESC);

CREATE TYPE node_status AS ENUM ('queued','running','retrying','succeeded','failed','skipped','cancelled');

CREATE TABLE node_runs (
  org_id      uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
  run_id      uuid NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  node_id     text NOT NULL,
  attempt     int  NOT NULL,
  status      node_status NOT NULL,
  input       jsonb,
  output      jsonb,
  error       text,
  started_at  timestamptz NOT NULL DEFAULT now(),
  duration_ms int,
  heartbeat_at timestamptz,
  PRIMARY KEY (run_id, node_id, attempt)      -- makes redelivered jobs a no-op (idempotency)
);

CREATE TABLE run_logs (                       -- partition by month in Phase 4
  org_id  uuid NOT NULL,
  run_id  uuid NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  node_id text,
  ts      timestamptz NOT NULL DEFAULT now(),
  level   text NOT NULL,
  message text NOT NULL
);
CREATE INDEX ON run_logs (run_id, ts);

-- D3: versioned price table, numeric never float.
CREATE TABLE model_prices (
  id                    uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  provider              text NOT NULL,
  model                 text NOT NULL,
  input_per_mtok        numeric(12,6) NOT NULL,
  output_per_mtok       numeric(12,6) NOT NULL,
  cached_input_per_mtok numeric(12,6),
  effective_from        timestamptz NOT NULL DEFAULT now(),
  effective_to          timestamptz
);

CREATE TABLE usage_events (
  id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id            uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
  run_id            uuid NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  node_id           text NOT NULL,
  provider          text NOT NULL,
  model             text NOT NULL,
  model_price_id    uuid REFERENCES model_prices(id),
  prompt_tokens     int NOT NULL DEFAULT 0,
  completion_tokens int NOT NULL DEFAULT 0,
  cost_usd          numeric(14,8),           -- NULL when price unknown (D3)
  latency_ms        int,
  created_at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ON usage_events (org_id, created_at);
