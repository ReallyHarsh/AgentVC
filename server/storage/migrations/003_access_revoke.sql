-- Access revocation: an admin can revoke a whole human (every token-authenticated call fails)
-- or a single agent session (its X-Agent-Id is refused and cannot be re-registered).
ALTER TABLE humans ADD COLUMN revoked_at TEXT;
ALTER TABLE humans ADD COLUMN revoked_by TEXT;
ALTER TABLE humans ADD COLUMN revoked_reason TEXT;
ALTER TABLE agents ADD COLUMN revoked_at TEXT;
ALTER TABLE agents ADD COLUMN revoked_by TEXT;
ALTER TABLE agents ADD COLUMN revoked_reason TEXT
