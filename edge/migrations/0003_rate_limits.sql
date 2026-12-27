-- Fixed windows for the sliding-window rate limiter (functions/_lib/machine.js, functions/_lib/http.js).
-- The table used to live in 0001_waitlist.sql; deleting the waitlist also deleted this table from the repo, which
-- broke token gates (backup/relay) on any fresh D1 and in local tests. Recreated here idempotently, so an existing
-- database that still has it is unchanged.
CREATE TABLE IF NOT EXISTS rate_limits (
  bucket       TEXT    NOT NULL,
  key          TEXT    NOT NULL,
  window_start INTEGER NOT NULL,  -- epoch seconds
  count        INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (bucket, key, window_start)
);
CREATE INDEX IF NOT EXISTS ix_rate_limits_window ON rate_limits (window_start);
