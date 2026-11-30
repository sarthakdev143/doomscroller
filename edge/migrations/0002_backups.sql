-- Off-site copies of the product app's database (functions/_lib/backup.js, saas/jobs/offsite.py). The app encrypts
-- each copy (AES-256-GCM) before it leaves the laptop; this database only ever holds ciphertext.
--
-- A backup is written in two phases: rows in `backups` with completed_at NULL are uploads still in progress (never
-- listed for restore, never counted against the keep limit); `complete` checks every chunk and only then marks it,
-- pruning older completed backups in the same transaction. A failed upload therefore never removes a good one.
CREATE TABLE IF NOT EXISTS backups (
  seq          INTEGER PRIMARY KEY AUTOINCREMENT,  -- this server's order: "newest" never trusts the laptop's clock
  id           TEXT    NOT NULL UNIQUE,            -- chosen by the app, e.g. saas-20261130-120000-123
  created_at   TEXT    NOT NULL,                   -- when the app took the snapshot (its clock, for display)
  received_at  TEXT    NOT NULL,                   -- this server's clock, when the upload began
  completed_at TEXT,                               -- NULL until every chunk is in
  size         INTEGER NOT NULL,                   -- bytes of the encrypted file
  sha256       TEXT    NOT NULL,                   -- of the whole encrypted file
  chunk_count  INTEGER NOT NULL,
  chunk_size   INTEGER NOT NULL,
  key_id       TEXT    NOT NULL,                   -- fingerprint of the encryption key (never the key)
  format       TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_backups_done ON backups (completed_at, seq);

-- Chunks are base64 text, small enough to stay far under D1's row and statement limits whatever the encoding.
CREATE TABLE IF NOT EXISTS backup_chunks (
  backup_id TEXT    NOT NULL,
  idx       INTEGER NOT NULL,
  sha256    TEXT    NOT NULL,                      -- of the raw chunk bytes
  size      INTEGER NOT NULL,                      -- raw bytes
  data      TEXT    NOT NULL,                      -- base64 of the raw bytes
  PRIMARY KEY (backup_id, idx)
);
