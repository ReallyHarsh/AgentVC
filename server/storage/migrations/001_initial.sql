-- AgentVCS initial schema (README section 10).
-- Deviations from the brief, recorded in docs/decisions.md:
--   claims.lease_seconds, claims.approved_by, contracts.branch are added columns.

CREATE TABLE humans (
  id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, token_hash TEXT NOT NULL UNIQUE,
  is_admin INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL
);

CREATE TABLE projects (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, repo_url TEXT, default_branch TEXT DEFAULT 'main',
  config_json TEXT, created_at TEXT NOT NULL
);

CREATE TABLE agents (
  id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
  human_id TEXT NOT NULL REFERENCES humans(id),
  tool TEXT NOT NULL,
  label TEXT, last_seen TEXT,
  UNIQUE (project_id, human_id, tool, label)
);

CREATE TABLE claims (
  id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
  agent_id TEXT NOT NULL REFERENCES agents(id),
  branch TEXT, base_sha TEXT, task TEXT, intent TEXT NOT NULL,
  status TEXT NOT NULL,           -- active | stale | done | abandoned | pending_approval
  lease_expires_at TEXT NOT NULL, created_at TEXT NOT NULL,
  released_at TEXT, summary TEXT, forced_by TEXT,
  lease_seconds INTEGER NOT NULL DEFAULT 1800,
  approved_by TEXT
);
CREATE INDEX idx_claims_project_status ON claims(project_id, status);

CREATE TABLE claim_paths (
  claim_id TEXT NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
  path TEXT NOT NULL, mode TEXT NOT NULL,   -- exclusive | shared
  PRIMARY KEY (claim_id, path)
);

CREATE TABLE contracts (
  id TEXT PRIMARY KEY, project_id TEXT NOT NULL, claim_id TEXT REFERENCES claims(id),
  agent_id TEXT NOT NULL, target TEXT NOT NULL, kind TEXT NOT NULL,
  before_text TEXT, after_text TEXT, status TEXT NOT NULL,   -- proposed | committed | merged
  blast_json TEXT, created_at TEXT NOT NULL,
  branch TEXT
);

CREATE TABLE notices (
  id TEXT PRIMARY KEY, project_id TEXT NOT NULL, to_agent TEXT NOT NULL REFERENCES agents(id),
  kind TEXT NOT NULL,             -- contract_change | claim_overlap | claim_taken_over | approval | info
  payload_json TEXT NOT NULL, created_at TEXT NOT NULL, read_at TEXT
);
CREATE INDEX idx_notices_to_unread ON notices(to_agent, read_at);

CREATE TABLE decisions (
  id TEXT PRIMARY KEY, project_id TEXT NOT NULL, agent_id TEXT, human_id TEXT,
  text TEXT NOT NULL, created_at TEXT NOT NULL
);

CREATE TABLE path_policies (
  project_id TEXT NOT NULL, pattern TEXT NOT NULL, policy TEXT NOT NULL,  -- protected
  PRIMARY KEY (project_id, pattern)
);

CREATE TABLE honesty (
  claim_id TEXT PRIMARY KEY REFERENCES claims(id), agent_id TEXT NOT NULL,
  claimed_json TEXT, touched_json TEXT, undeclared_json TEXT,
  precision REAL, computed_at TEXT NOT NULL
);

CREATE TABLE forecasts (
  project_id TEXT NOT NULL, branch_a TEXT NOT NULL, branch_b TEXT NOT NULL,
  result TEXT NOT NULL,           -- clean | same_file_clean | conflict | unknown
  files_json TEXT, computed_at TEXT NOT NULL,
  PRIMARY KEY (project_id, branch_a, branch_b)
);

CREATE TABLE events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, project_id TEXT NOT NULL,
  type TEXT NOT NULL, agent_id TEXT, claim_id TEXT,
  payload_json TEXT NOT NULL, ts TEXT NOT NULL
);
CREATE INDEX idx_events_project_seq ON events(project_id, seq);
