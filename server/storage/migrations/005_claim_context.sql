-- Per-claim working context (symbols, progress, assumptions, working summary).
ALTER TABLE claims ADD COLUMN context_json TEXT
