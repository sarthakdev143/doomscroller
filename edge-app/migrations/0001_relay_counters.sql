-- C18 (2026-12-25 audit): the relay counters table, as a migration instead of a runtime
-- CREATE TABLE IF NOT EXISTS per isolate (relay.js ensureCounters still works as belt-and-braces
-- for pre-migration deploys, and is a no-op once this exists).
CREATE TABLE IF NOT EXISTS rate_limits (
  bucket       TEXT NOT NULL,
  key          TEXT NOT NULL,
  window_start INTEGER NOT NULL,
  count        INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (bucket, key, window_start)
);
