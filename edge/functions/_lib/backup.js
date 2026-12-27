// Off-site copies of the product app's database, so users, credits and payments survive the laptop
// (saas/jobs/offsite.py uploads; `scripts/saas_manage.py restore-offsite` reads them back). The app compresses and
// encrypts every copy (AES-256-GCM) before upload: this site stores and returns ciphertext and never sees the key.
//
//   Authorization: Bearer <BACKUP_TOKEN>   a Pages secret of its own, 32+ characters (functions/_lib/machine.js)
//
//   POST /api/backup                 {id, created_at, size, sha256, chunk_size, chunks, key_id, format}
//        begin, or resume: 201/200 {ok, id, complete, have: [chunk index]}. Same id with other facts: 409 conflict.
//   PUT  /api/backup/<id>/<n>        the raw bytes of chunk n, header X-Content-SHA256 (hex of those bytes)
//        200 {ok, idx, stored}; sending the same chunk again changes nothing; a chunk cannot change a completed
//        backup (409); a wrong hash or size is refused (400).
//   POST /api/backup/<id>/complete   checks every chunk is in, then, in one transaction, marks the backup complete and
//        deletes completed backups beyond the newest BACKUP_KEEP (default 12): 200 {ok, id, kept, pruned}.
//   GET  /api/backup                 completed backups, newest first: {ok, keep, backups: [...]}
//   GET  /api/backup/<id>            one backup with its chunk list (index, sha256, size)
//   GET  /api/backup/<id>/<n>        chunk n of a completed backup, raw bytes, X-Content-SHA256
//
// Write paths, on purpose:
// * Two phases. An upload in progress is a row with completed_at NULL: never listed, never restorable, never counted
//   against the keep limit, so a failed upload can never push out a good backup. Pruning happens only when a new
//   backup completes, in the same D1 batch (one transaction) that marks it.
// * "Newest" is this server's `seq` (the order uploads began), never the laptop's clock.
// * Resumable and idempotent: the app names the backup and the chunk index, every chunk carries its hash, and a
//   second PUT of the same bytes changes nothing. Uploads left unfinished for a day are removed on the next begin.
// * Chunks are stored as base64 text, a few dozen KB each by default (the app chooses, up to MAX_CHUNK): far under
//   D1's 2 MB row limit and its 100 KB statement limit, and text reads back as text (a BLOB reads back as a JS Array).
import { fail, json } from "./http.js";
import { authorize, bytesCapped, jsonCapped } from "./machine.js";

export const MIN_CHUNK = 4 * 1024;
export const MAX_CHUNK = 512 * 1024;
export const MAX_SIZE = 24 * 1024 * 1024; // x the keep count must stay well inside D1's 500 MB per database
export const MAX_PENDING = 6;
export const DEFAULT_KEEP = 12;
const STALE_PENDING_MS = 24 * 3600 * 1000;
const GATE = { secret: "BACKUP_TOKEN", bucket: "backup_fail", realm: "backup", what: "Backup storage" };
const ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$/;
const HEX64 = /^[0-9a-f]{64}$/;
const COLUMNS = "seq, id, created_at, received_at, completed_at, size, sha256, chunk_count, chunk_size, key_id, format";

const KEEP_BUDGET_BYTES = 400 * 1024 * 1024; // C17: total kept bytes, not just count (D1 file budget 500 MB)

export function keepCount(env) {
  const n = Number.parseInt(env.BACKUP_KEEP ?? "", 10);
  const byCount = Number.isFinite(n) ? Math.min(100, Math.max(1, n)) : DEFAULT_KEEP;
  // C17 (2026-12-25 audit): 100 x 24 MB = 2.4 GB would blow the file's own 500 MB budget.
  const byBytes = Math.max(1, Math.floor(KEEP_BUDGET_BYTES / MAX_SIZE));
  return Math.min(byCount, byBytes);
}

function hex(buf) {
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function toBase64(bytes) {
  let s = "";
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  return btoa(s);
}

function fromBase64(text) {
  const s = atob(text);
  const out = new Uint8Array(s.length);
  for (let i = 0; i < s.length; i++) out[i] = s.charCodeAt(i);
  return out;
}

function view(row) {
  return {
    seq: row.seq, id: row.id, created_at: row.created_at, received_at: row.received_at, completed_at: row.completed_at,
    complete: !!row.completed_at, size: row.size, sha256: row.sha256, chunks: row.chunk_count, chunk_size: row.chunk_size,
    key_id: row.key_id, format: row.format,
  };
}

function expectedSize(b, idx) {
  return idx < b.chunk_count - 1 ? b.chunk_size : b.size - b.chunk_size * (b.chunk_count - 1);
}

async function find(db, id) {
  return db.prepare(`SELECT ${COLUMNS} FROM backups WHERE id = ?1`).bind(id).first();
}

async function have(db, id) {
  const { results } = await db.prepare("SELECT idx FROM backup_chunks WHERE backup_id = ?1 ORDER BY idx").bind(id).all();
  return (results || []).map((r) => r.idx);
}

function validBegin(d) {
  if (!d || typeof d !== "object") return null;
  const id = String(d.id || "");
  const size = Number(d.size), chunkSize = Number(d.chunk_size), chunks = Number(d.chunks);
  const sha = String(d.sha256 || "").toLowerCase();
  const keyId = String(d.key_id || "").toLowerCase();
  const format = String(d.format || "");
  const created = Date.parse(String(d.created_at || ""));
  if (!ID_RE.test(id) || !HEX64.test(sha) || !/^[0-9a-f]{8,64}$/.test(keyId) || !/^[a-z0-9._-]{1,40}$/.test(format)) return null;
  if (!Number.isSafeInteger(size) || size < 1 || size > MAX_SIZE) return null;
  if (!Number.isSafeInteger(chunkSize) || chunkSize < MIN_CHUNK || chunkSize > MAX_CHUNK) return null;
  if (!Number.isSafeInteger(chunks) || chunks !== Math.ceil(size / chunkSize)) return null;
  if (!Number.isFinite(created)) return null;
  return { id, size, chunkSize, chunks, sha, keyId, format, created: new Date(created).toISOString() };
}

async function begin(request, db) {
  const data = await jsonCapped(request, 4096);
  if (data && data.tooLarge) return fail(413, "payload_too_large", "Request body too large.");
  const b = validBegin(data);
  if (!b) {
    return fail(400, "bad_request", `Send {id, created_at, size (1..${MAX_SIZE}), sha256, chunk_size ` +
      `(${MIN_CHUNK}..${MAX_CHUNK}), chunks, key_id, format}.`);
  }
  const existing = await find(db, b.id);
  if (existing) {
    const same = existing.size === b.size && existing.sha256 === b.sha && existing.chunk_size === b.chunkSize &&
      existing.chunk_count === b.chunks && existing.key_id === b.keyId && existing.format === b.format;
    if (!same) return fail(409, "conflict", "A different backup already has this id.");
    const got = existing.completed_at ? [...Array(existing.chunk_count).keys()] : await have(db, b.id);
    return json({ ok: true, id: b.id, complete: !!existing.completed_at, have: got });
  }
  // Room for this upload: unfinished uploads older than a day go, then the oldest unfinished ones past the cap.
  // Completed backups are never touched here.
  const stale = new Date(Date.now() - STALE_PENDING_MS).toISOString();
  const { results } = await db.prepare(
    "SELECT id, received_at FROM backups WHERE completed_at IS NULL ORDER BY seq",
  ).all();
  const pending = results || [];
  const drop = pending.filter((p) => p.received_at < stale).map((p) => p.id);
  const fresh = pending.filter((p) => p.received_at >= stale);
  drop.push(...fresh.slice(0, Math.max(0, fresh.length - (MAX_PENDING - 1))).map((p) => p.id));
  const statements = [];
  for (const id of drop) {
    statements.push(db.prepare("DELETE FROM backup_chunks WHERE backup_id = ?1").bind(id));
    statements.push(db.prepare("DELETE FROM backups WHERE id = ?1 AND completed_at IS NULL").bind(id));
  }
  statements.push(db.prepare(
    "INSERT INTO backups (id, created_at, received_at, size, sha256, chunk_count, chunk_size, key_id, format) " +
    "VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)",
  ).bind(b.id, b.created, new Date().toISOString(), b.size, b.sha, b.chunks, b.chunkSize, b.keyId, b.format));
  try {
    await db.batch(statements);
  } catch (err) {
    // Two begins for the same id at once: the loser answers like a resume.
    if (!String(err && err.message).includes("UNIQUE")) throw err;
    const again = await find(db, b.id);
    if (!again || again.sha256 !== b.sha || again.size !== b.size) return fail(409, "conflict", "A different backup already has this id.");
    return json({ ok: true, id: b.id, complete: !!again.completed_at, have: await have(db, b.id) });
  }
  return json({ ok: true, id: b.id, complete: false, have: [] }, 201);
}

async function putChunk(request, db, id, idx) {
  const b = await find(db, id);
  if (!b) return fail(404, "not_found", "No such backup.");
  if (!(idx >= 0 && idx < b.chunk_count)) return fail(400, "bad_request", `Chunk index must be 0..${b.chunk_count - 1}.`);
  const want = String(request.headers.get("X-Content-SHA256") || "").toLowerCase();
  if (!HEX64.test(want)) return fail(400, "bad_request", "Send the chunk's SHA-256 (hex) in X-Content-SHA256.");
  const bytes = await bytesCapped(request, b.chunk_size);
  if (bytes === null) return fail(413, "payload_too_large", `A chunk is at most ${b.chunk_size} bytes.`);
  if (bytes.byteLength !== expectedSize(b, idx)) {
    return fail(400, "bad_size", `Chunk ${idx} must be ${expectedSize(b, idx)} bytes.`);
  }
  const got = hex(await crypto.subtle.digest("SHA-256", bytes));
  if (got !== want) return fail(400, "hash_mismatch", "The chunk does not match its X-Content-SHA256.");
  if (b.completed_at) {
    const row = await db.prepare("SELECT sha256 FROM backup_chunks WHERE backup_id = ?1 AND idx = ?2").bind(id, idx).first();
    if (row && row.sha256 === got) return json({ ok: true, idx, stored: false });
    return fail(409, "complete", "That backup is complete and cannot change.");
  }
  // The completed_at check above is a fast path only: `complete` may seal (and prune) the backup between that read
  // and this write (S4). The write itself is conditional on the backup still being incomplete, so a chunk can never
  // land in a sealed backup; a skipped write is answered like any other late chunk.
  const res = await db.prepare(
    "INSERT INTO backup_chunks (backup_id, idx, sha256, size, data) SELECT ?1, ?2, ?3, ?4, ?5 " +
    "WHERE EXISTS (SELECT 1 FROM backups WHERE id = ?1 AND completed_at IS NULL) " +
    "ON CONFLICT (backup_id, idx) DO UPDATE SET sha256 = excluded.sha256, size = excluded.size, data = excluded.data",
  ).bind(id, idx, got, bytes.byteLength, toBase64(bytes)).run();
  if ((res.meta && res.meta.changes) > 0) {
    // #186: keep a pending upload fresh so begin()'s oldest-received_at eviction does not drop it mid-send.
    // Guarded on completed_at IS NULL so a backup sealed by a racing complete never changes.
    await db.prepare("UPDATE backups SET received_at = ?1 WHERE id = ?2 AND completed_at IS NULL")
      .bind(new Date().toISOString(), id).run();
    return json({ ok: true, idx, stored: true });
  }
  const now = await find(db, id);
  if (!now) return fail(404, "not_found", "No such backup.");
  if (!now.completed_at) return fail(409, "conflict", "That backup changed while the chunk was being written. Begin the upload again.");
  const row = await db.prepare("SELECT sha256 FROM backup_chunks WHERE backup_id = ?1 AND idx = ?2").bind(id, idx).first();
  if (row && row.sha256 === got) return json({ ok: true, idx, stored: false });
  return fail(409, "complete", "That backup is complete and cannot change.");
}

async function completedIds(db) {
  const { results } = await db.prepare("SELECT id FROM backups WHERE completed_at IS NOT NULL").all();
  return new Set((results || []).map((r) => r.id));
}

async function complete(db, env, id) {
  const b = await find(db, id);
  if (!b) return fail(404, "not_found", "No such backup.");
  const keep = keepCount(env);
  if (!b.completed_at) {
    const stats = await db.prepare(
      "SELECT COUNT(*) AS n, COALESCE(SUM(size), 0) AS total FROM backup_chunks WHERE backup_id = ?1 AND idx < ?2",
    ).bind(id, b.chunk_count).first();
    if ((stats?.n ?? 0) !== b.chunk_count || (stats?.total ?? 0) !== b.size) {
      const got = new Set(await have(db, id));
      const missing = [...Array(b.chunk_count).keys()].filter((i) => !got.has(i));
      return json({ ok: false, error: "incomplete", message: "Some chunks are missing.", missing: missing.slice(0, 1000) }, 409);
    }
    const before = await completedIds(db);
    const beyond = "SELECT seq FROM backups WHERE completed_at IS NOT NULL ORDER BY seq DESC LIMIT -1 OFFSET ?1";
    // One transaction: mark this one, then drop completed backups past the newest `keep` (this one counted).
    await db.batch([
      db.prepare("UPDATE backups SET completed_at = ?2 WHERE id = ?1 AND completed_at IS NULL").bind(id, new Date().toISOString()),
      db.prepare(`DELETE FROM backup_chunks WHERE backup_id IN (SELECT id FROM backups WHERE seq IN (${beyond}))`).bind(keep),
      db.prepare(`DELETE FROM backups WHERE seq IN (${beyond})`).bind(keep),
    ]);
    const after = await completedIds(db);
    const pruned = [...before].filter((x) => !after.has(x));
    return json({ ok: true, id, complete: after.has(id), kept: after.size, keep, pruned });
  }
  const kept = await db.prepare("SELECT COUNT(*) AS n FROM backups WHERE completed_at IS NOT NULL").first();
  return json({ ok: true, id, complete: true, kept: kept?.n ?? 0, keep, pruned: [] });
}

async function list(db, env, url) {
  const pending = url.searchParams.get("pending") === "1";
  const { results } = await db.prepare(
    `SELECT ${COLUMNS} FROM backups ${pending ? "" : "WHERE completed_at IS NOT NULL "}ORDER BY seq DESC`,
  ).all();
  return json({ ok: true, keep: keepCount(env), backups: (results || []).map(view) });
}

async function manifest(db, id) {
  const b = await find(db, id);
  if (!b) return fail(404, "not_found", "No such backup.");
  const { results } = await db.prepare(
    "SELECT idx, sha256, size FROM backup_chunks WHERE backup_id = ?1 ORDER BY idx",
  ).bind(id).all();
  return json({ ok: true, backup: view(b), chunks: results || [] });
}

async function getChunk(db, id, idx) {
  const b = await find(db, id);
  if (!b || !b.completed_at) return fail(404, "not_found", "No such completed backup.");
  const row = await db.prepare("SELECT sha256, size, data FROM backup_chunks WHERE backup_id = ?1 AND idx = ?2")
    .bind(id, idx).first();
  if (!row) return fail(404, "not_found", "No such chunk.");
  return new Response(fromBase64(row.data), {
    status: 200,
    headers: { "Content-Type": "application/octet-stream", "Cache-Control": "no-store", "X-Content-SHA256": row.sha256,
      "X-Robots-Tag": "noindex, nofollow" },
  });
}

export async function backup(context) {
  const { request, env } = context;
  const url = new URL(request.url);
  const parts = url.pathname.replace(/^\/api\/backup\/?/, "").split("/").filter(Boolean);
  const method = request.method.toUpperCase();
  const allowed = parts.length === 0 ? ["GET", "POST"] : parts.length === 1 ? ["GET"]
    : parts[1] === "complete" ? ["POST"] : ["GET", "PUT"];
  if (parts.length > 2 || !allowed.includes(method)) {
    return fail(405, "method_not_allowed", `Use ${allowed.join(" or ")}.`, { Allow: allowed.join(", ") });
  }
  try {
    const refused = await authorize(context, GATE);
    if (refused) return refused;
    const db = env.DB;
    if (parts.length === 0) return method === "POST" ? await begin(request, db) : await list(db, env, url);
    const id = decodeURIComponent(parts[0]);
    if (!ID_RE.test(id)) return fail(404, "not_found", "No such backup.");
    if (parts.length === 1) return await manifest(db, id);
    if (parts[1] === "complete") return await complete(db, env, id);
    if (!/^\d{1,7}$/.test(parts[1])) return fail(404, "not_found", "No such chunk.");
    const idx = Number(parts[1]);
    return method === "PUT" ? await putChunk(request, db, id, idx) : await getChunk(db, id, idx);
  } catch (err) {
    console.error("backup store unavailable", err && err.message);
    return fail(503, "unavailable", "The backup store is unavailable right now.");
  }
}
