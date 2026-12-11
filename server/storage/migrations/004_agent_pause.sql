-- Agent session pause/freeze: an admin can freeze an agent's lease and block new claims/pushes.
ALTER TABLE agents ADD COLUMN paused_at TEXT;
ALTER TABLE agents ADD COLUMN paused_by TEXT;
ALTER TABLE agents ADD COLUMN paused_reason TEXT
