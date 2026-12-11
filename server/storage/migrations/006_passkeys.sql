-- Short-lived, single-use passkeys for pairing agents without sharing human master tokens.
CREATE TABLE IF NOT EXISTS passkeys (
  id TEXT PRIMARY KEY,
  code_hash TEXT NOT NULL UNIQUE,
  human_id TEXT NOT NULL REFERENCES humans(id),
  project_id TEXT NOT NULL REFERENCES projects(id),
  tool TEXT,
  label TEXT,
  expires_at TEXT NOT NULL,
  created_at TEXT NOT NULL,
  used_at TEXT,
  used_by_agent_id TEXT REFERENCES agents(id)
);
CREATE INDEX IF NOT EXISTS idx_passkeys_human_project ON passkeys(human_id, project_id, expires_at);

-- Scoped per-agent bearer tokens minted when a passkey is redeemed (least privilege, non-admin).
CREATE TABLE IF NOT EXISTS agent_tokens (
  token_hash TEXT PRIMARY KEY,
  agent_id TEXT NOT NULL REFERENCES agents(id),
  human_id TEXT NOT NULL REFERENCES humans(id),
  project_id TEXT NOT NULL REFERENCES projects(id),
  created_at TEXT NOT NULL,
  revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_agent_tokens_agent ON agent_tokens(agent_id);
