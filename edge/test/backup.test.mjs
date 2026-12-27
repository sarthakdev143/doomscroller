// The encrypted off-site copies of the app's database (functions/_lib/backup.js) on the real runtime, and a round trip
// from the app's own code: scripts/saas_manage.py backup --offsite and restore-offsite against these Functions, served
// by Miniflare on a local port (needs .venv-saas, like site-routing.test.mjs).
//
// Run: npm test   (from edge/; this file alone: node --test test/backup.test.mjs)
//      OFFSITE_PROOF_DB=<copy of a saas.db> node --test test/backup.test.mjs   round-trips that database instead
import { after, before, describe, test } from "node:test";
import assert from "node:assert/strict";
import { createHash, randomBytes } from "node:crypto";
import { copyFileSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { backup, MAX_CHUNK } from "../functions/_lib/backup.js";
import { REPO, SITE, makeSite, run } from "./site-helpers.mjs";

const TOKEN = "b".repeat(64);
const auth = (t = TOKEN) => ({ Authorization: `Bearer ${t}` });
const sha = (buf) => createHash("sha256").update(buf).digest("hex");
const CHUNK = 4096;

let mf;
const call = (path, init = {}) => mf.dispatchFetch(`${SITE}${path}`, {
  redirect: "manual", ...init, headers: { "CF-Connecting-IP": "198.51.100.20", ...auth(), ...(init.headers || {}) },
});
const post = (path, body, headers = {}) => call(path, { method: "POST", body: JSON.stringify(body),
  headers: { "Content-Type": "application/json", ...headers } });
const put = (path, bytes, hash = sha(bytes), headers = {}) => call(path, { method: "PUT", body: bytes,
  headers: { "Content-Type": "application/octet-stream", "X-Content-SHA256": hash, ...headers } });

function meta(id, blob, extra = {}) {
  return { id, created_at: "2026-11-30T10:00:00Z", size: blob.length, sha256: sha(blob), chunk_size: CHUNK,
    chunks: Math.ceil(blob.length / CHUNK), key_id: "0123456789abcdef", format: "dsb1-zip", ...extra };
}

async function upload(id, blob) {
  const r = await post("/api/backup", meta(id, blob));
  assert.ok([200, 201].includes(r.status), await r.text());
  for (let i = 0; i * CHUNK < blob.length; i++) {
    const p = await put(`/api/backup/${id}/${i}`, blob.subarray(i * CHUNK, (i + 1) * CHUNK));
    assert.equal(p.status, 200, await p.text());
  }
  const c = await post(`/api/backup/${id}/complete`, {});
  assert.equal(c.status, 200);
  return c.json();
}

async function listIds() {
  const r = await call("/api/backup");
  assert.equal(r.status, 200);
  return (await r.json()).backups.map((b) => b.id);
}

before(async () => { mf = await makeSite({ bindings: { BACKUP_TOKEN: TOKEN, BACKUP_KEEP: "3" } }); });
after(async () => { if (mf) await mf.dispose(); });

describe("the gate", () => {
  test("fails closed without a BACKUP_TOKEN secret of 32+ characters", async (t) => {
    for (const bindings of [{}, { BACKUP_TOKEN: "x".repeat(31) }]) {
      const site = await makeSite({ bindings });
      t.after(() => site.dispose());
      const r = await site.dispatchFetch(`${SITE}/api/backup`, { headers: auth("x".repeat(31)) });
      assert.equal(r.status, 503);
      assert.equal((await r.json()).error, "not_configured");
    }
  });

  test("needs its own token: a wrong token or a browser does not open it", async () => {
    for (const headers of [{ Authorization: "" }, auth("cd".repeat(32)), auth(`${TOKEN}x`), { Authorization: TOKEN }]) {
      const r = await call("/api/backup", { headers: { ...headers, "CF-Connecting-IP": "198.51.100.21" } });
      assert.equal(r.status, 401, JSON.stringify(headers));
      assert.match(r.headers.get("www-authenticate") || "", /^Bearer/);
      await r.arrayBuffer();
    }
    const browser = await call("/api/backup", { headers: { "Sec-Fetch-Site": "same-origin" } });
    assert.equal(browser.status, 403);
    await browser.arrayBuffer();
    const r = await call("/api/backup");
    assert.equal(r.status, 200);
    assert.equal(r.headers.get("cache-control"), "no-store");
    assert.match(r.headers.get("content-security-policy") || "", /^default-src 'none'/);
    for (const [name] of r.headers) assert.doesNotMatch(name, /^access-control-/i, "no CORS");
    await r.arrayBuffer();
  });

  test("locks a host out after 10 wrong tokens", async () => {
    const ip = { "CF-Connecting-IP": "198.51.100.29" };
    for (let i = 0; i < 10; i++) {
      const r = await call("/api/backup", { headers: { ...auth(`wrong-${i}`.padEnd(64, "z")), ...ip } });
      assert.equal(r.status, 401);
      await r.arrayBuffer();
    }
    const locked = await call("/api/backup", { headers: ip });
    assert.equal(locked.status, 429);
    assert.equal(locked.headers.get("retry-after"), "900");
    await locked.arrayBuffer();
  });

  test("other methods are refused", async () => {
    for (const [method, path] of [["DELETE", "/api/backup"], ["PUT", "/api/backup"], ["POST", "/api/backup/x"],
      ["GET", "/api/backup/x/complete"], ["POST", "/api/backup/x/0"], ["GET", "/api/backup/x/0/y"]]) {
      const r = await call(path, { method, body: method === "GET" ? undefined : "{}" });
      assert.equal(r.status, 405, `${method} ${path}`);
      await r.arrayBuffer();
    }
  });
});

describe("writing a backup", () => {
  test("round trip: begin, chunks, complete, list, manifest, fetch", async () => {
    const blob = randomBytes(CHUNK * 3 + 123);
    const done = await upload("rt-1", blob);
    assert.equal(done.complete, true);
    const list = await (await call("/api/backup")).json();
    const row = list.backups.find((b) => b.id === "rt-1");
    assert.equal(row.size, blob.length);
    assert.equal(row.sha256, sha(blob));
    assert.equal(row.chunks, 4);
    const m = await (await call("/api/backup/rt-1")).json();
    assert.deepEqual(m.chunks.map((c) => c.idx), [0, 1, 2, 3]);
    const parts = [];
    for (const c of m.chunks) {
      const r = await call(`/api/backup/rt-1/${c.idx}`);
      assert.equal(r.status, 200);
      assert.equal(r.headers.get("content-type"), "application/octet-stream");
      const bytes = Buffer.from(await r.arrayBuffer());
      assert.equal(sha(bytes), r.headers.get("x-content-sha256"));
      parts.push(bytes);
    }
    assert.ok(Buffer.concat(parts).equals(blob), "the same bytes come back");
  });

  test("resumable and idempotent: begin again lists what is there; the same chunk twice changes nothing", async () => {
    const blob = randomBytes(CHUNK * 2 + 10);
    const first = await post("/api/backup", meta("res-1", blob));
    assert.equal(first.status, 201);
    assert.deepEqual((await first.json()).have, []);
    assert.equal((await put("/api/backup/res-1/1", blob.subarray(CHUNK, 2 * CHUNK))).status, 200);
    const again = await post("/api/backup", meta("res-1", blob));
    assert.equal(again.status, 200);
    assert.deepEqual((await again.json()).have, [1]);
    const twice = await put("/api/backup/res-1/1", blob.subarray(CHUNK, 2 * CHUNK));
    assert.equal(twice.status, 200);
    await twice.arrayBuffer();
    const early = await post("/api/backup/res-1/complete", {});
    assert.equal(early.status, 409);
    assert.deepEqual((await early.json()).missing, [0, 2]);
    assert.ok(!(await listIds()).includes("res-1"), "an unfinished upload is never listed");
    const notYet = await call("/api/backup/res-1/1");
    assert.equal(notYet.status, 404, "nor readable");
    await notYet.arrayBuffer();
    for (const i of [0, 2]) assert.equal((await put(`/api/backup/res-1/${i}`, blob.subarray(i * CHUNK, (i + 1) * CHUNK))).status, 200);
    assert.equal((await post("/api/backup/res-1/complete", {})).status, 200);
    const repeat = await post("/api/backup/res-1/complete", {});
    assert.equal(repeat.status, 200, "completing twice is fine");
    assert.equal((await repeat.json()).complete, true);
    const sameAgain = await put("/api/backup/res-1/0", blob.subarray(0, CHUNK));
    assert.equal(sameAgain.status, 200, "re-sending a chunk of a completed backup is a no-op");
    await sameAgain.arrayBuffer();
    const changed = await put("/api/backup/res-1/0", randomBytes(CHUNK));
    assert.equal(changed.status, 409, "but a completed backup never changes");
    await changed.arrayBuffer();
    const after = await call("/api/backup/res-1/0");
    assert.equal(after.status, 200);
    assert.ok(Buffer.from(await after.arrayBuffer()).equals(blob.subarray(0, CHUNK)), "the sealed bytes are intact");
  });

  test("received_at is refreshed by each chunk while pending, and never on a completed backup", async () => {
    const db = await mf.getD1Database("DB", "site");
    const blob = randomBytes(CHUNK * 2 + 5);
    assert.equal((await post("/api/backup", meta("hb-1", blob))).status, 201);
    const old = "2026-01-01T00:00:00.000Z";
    await db.prepare("UPDATE backups SET received_at = ?1 WHERE id = 'hb-1'").bind(old).run();
    const first = await put("/api/backup/hb-1/0", blob.subarray(0, CHUNK));
    assert.equal(first.status, 200);
    await first.arrayBuffer();
    const pending = await db.prepare("SELECT received_at, completed_at FROM backups WHERE id = 'hb-1'").first();
    assert.equal(pending.completed_at, null);
    assert.ok(pending.received_at > old, `a chunk keeps a pending upload fresh (${pending.received_at})`);
    assert.equal((await put("/api/backup/hb-1/1", blob.subarray(CHUNK, 2 * CHUNK))).status, 200);
    assert.equal((await put("/api/backup/hb-1/2", blob.subarray(2 * CHUNK))).status, 200);
    assert.equal((await post("/api/backup/hb-1/complete", {})).status, 200);
    const sealedAt = "2026-02-02T00:00:00.000Z";
    await db.prepare("UPDATE backups SET received_at = ?1 WHERE id = 'hb-1'").bind(sealedAt).run();
    const again = await put("/api/backup/hb-1/0", blob.subarray(0, CHUNK));
    assert.equal(again.status, 200);
    assert.deepEqual(await again.json(), { ok: true, idx: 0, stored: false });
    const sealed = await db.prepare("SELECT received_at FROM backups WHERE id = 'hb-1'").first();
    assert.equal(sealed.received_at, sealedAt, "a completed backup's received_at never changes");
  });

  test("a chunk PUT that loses the race to complete cannot write; the guarded write answers like a late chunk (S4)", async () => {
    const bytes = randomBytes(128);
    const makeContext = (outcome) => {
      let finds = 0;
      let upserts = 0;
      const statements = [];
      const db = {
        prepare(sql) {
          const run = async () => ({ meta: { changes: outcome.changes } });
          const first = async () => {
            if (sql.includes("FROM rate_limits")) return null;
            if (sql.includes("FROM backups WHERE id = ?1")) {
              finds += 1;
              return outcome.backupAfter || finds === 1
                ? { id: "race-1", completed_at: finds === 1 ? null : "2026-11-30T10:01:00.000Z", size: bytes.length,
                  sha256: "0".repeat(64), chunk_count: 1, chunk_size: CHUNK, key_id: "0123456789abcdef",
                  format: "dsb1-zip", created_at: "2026-11-30T10:00:00Z", received_at: "2026-11-30T10:00:00Z", seq: 1 }
                : null;
            }
            if (sql.includes("FROM backup_chunks WHERE backup_id = ?1 AND idx = ?2")) {
              return outcome.storedSha ? { sha256: outcome.storedSha } : null;
            }
            return null;
          };
          const all = async () => {
            if (sql.includes("FROM rate_limits")) return { results: [] };
            return { results: [] };
          };
          return { bind(...args) { return {
            first: () => first(...args),
            all: () => all(...args),
            run: async () => {
              if (sql.startsWith("INSERT INTO backup_chunks")) { upserts += 1; statements.push(sql); }
              return run();
            },
          }; } };
        },
      };
      const request = new Request("https://doomscroller-studio.pages.dev/api/backup/race-1/0", {
        method: "PUT", body: bytes,
        headers: { Authorization: `Bearer ${TOKEN}`, "X-Content-SHA256": sha(bytes),
          "Content-Type": "application/octet-stream", "CF-Connecting-IP": "198.51.100.30" },
      });
      return { context: { request, env: { DB: db, BACKUP_TOKEN: TOKEN, IP_HASH_SALT: "salt-0123456789abcdef" } },
        statements, upserts: () => upserts };
    };

    // complete sealed the backup after our read: the guarded upsert changes 0 rows -> late chunk answers, no write lands.
    const sealedSame = makeContext({ changes: 0, storedSha: sha(bytes), backupAfter: true });
    const same = await backup(sealedSame.context);
    assert.equal(same.status, 200);
    assert.deepEqual(await same.json(), { ok: true, idx: 0, stored: false });
    assert.equal(sealedSame.upserts(), 1);
    assert.match(sealedSame.statements[0], /WHERE EXISTS \(SELECT 1 FROM backups WHERE id = \?1 AND completed_at IS NULL\)/);

    const sealedOther = makeContext({ changes: 0, storedSha: "f".repeat(64), backupAfter: true });
    const other = await backup(sealedOther.context);
    assert.equal(other.status, 409);
    assert.equal((await other.json()).error, "complete");

    // Pruned between the read and the write: not found, never recreated.
    const gone = makeContext({ changes: 0, backupAfter: false });
    const missing = await backup(gone.context);
    assert.equal(missing.status, 404);
    assert.equal((await missing.json()).error, "not_found");

    // Normal path (backup still incomplete, write applied) still answers stored: true.
    const ok = makeContext({ changes: 1 });
    const stored = await backup(ok.context);
    assert.equal(stored.status, 200);
    assert.deepEqual(await stored.json(), { ok: true, idx: 0, stored: true });
  });

  test("refuses what does not add up", async () => {
    const blob = randomBytes(CHUNK + 5);
    const conflict = await post("/api/backup", meta("res-1", blob));
    assert.equal(conflict.status, 409, "same id, other bytes");
    await conflict.arrayBuffer();
    for (const bad of [meta("bad-1", blob, { chunks: 5 }), meta("bad-2", blob, { chunk_size: MAX_CHUNK + 1, chunks: 1 }),
      meta("../etc", blob), meta("bad-3", blob, { sha256: "nothex" }), meta("bad-4", blob, { size: 0, chunks: 0 })]) {
      const r = await post("/api/backup", bad);
      assert.equal(r.status, 400, JSON.stringify(bad));
      await r.arrayBuffer();
    }
    assert.equal((await post("/api/backup", meta("chk-1", blob))).status, 201);
    const wrongHash = await put("/api/backup/chk-1/0", blob.subarray(0, CHUNK), "0".repeat(64));
    assert.equal(wrongHash.status, 400);
    assert.equal((await wrongHash.json()).error, "hash_mismatch");
    const wrongSize = await put("/api/backup/chk-1/1", blob.subarray(0, 4));
    assert.equal((await wrongSize.json()).error, "bad_size");
    const tooBig = await put("/api/backup/chk-1/0", randomBytes(CHUNK + 1));
    assert.equal(tooBig.status, 413);
    await tooBig.arrayBuffer();
    const outOfRange = await put("/api/backup/chk-1/9", blob.subarray(0, 5));
    assert.equal(outOfRange.status, 400);
    await outOfRange.arrayBuffer();
    const unknown = await put("/api/backup/nope/0", blob.subarray(0, 5));
    assert.equal(unknown.status, 404);
    await unknown.arrayBuffer();
  });
});

describe("keeping the newest", () => {
  test("keeps BACKUP_KEEP completed backups by upload order; an unfinished one never pushes a good one out", async () => {
    const db = await mf.getD1Database("DB", "site");
    await db.prepare("DELETE FROM backup_chunks").run();
    await db.prepare("DELETE FROM backups").run();
    // Upload order decides, not the laptop's clock: k-2 claims an older created_at than k-1.
    for (const [i, created] of [[1, "2026-11-30T10:00:00Z"], [2, "2026-01-01T00:00:00Z"], [3, "2026-11-30T12:00:00Z"]]) {
      const blob = randomBytes(CHUNK + i);
      assert.equal((await post("/api/backup", meta(`k-${i}`, blob, { created_at: created }))).status, 201);
      for (let c = 0; c * CHUNK < blob.length; c++) await put(`/api/backup/k-${i}/${c}`, blob.subarray(c * CHUNK, (c + 1) * CHUNK));
      assert.equal((await post(`/api/backup/k-${i}/complete`, {})).status, 200);
    }
    assert.deepEqual(await listIds(), ["k-3", "k-2", "k-1"]);
    // A fourth that never finishes: the three good ones stay.
    const stuck = randomBytes(CHUNK * 2);
    assert.equal((await post("/api/backup", meta("k-stuck", stuck))).status, 201);
    await put("/api/backup/k-stuck/0", stuck.subarray(0, CHUNK));
    assert.equal((await post("/api/backup/k-stuck/complete", {})).status, 409);
    assert.deepEqual(await listIds(), ["k-3", "k-2", "k-1"]);
    // A fifth completes: the oldest goes, with its chunks, in the same step.
    const done = await upload("k-5", randomBytes(CHUNK * 2 + 1));
    assert.deepEqual(done.pruned, ["k-1"]);
    assert.equal(done.kept, 3);
    assert.deepEqual(await listIds(), ["k-5", "k-3", "k-2"]);
    const orphan = await db.prepare("SELECT COUNT(*) AS n FROM backup_chunks WHERE backup_id = 'k-1'").first();
    assert.equal(orphan.n, 0);
    const pending = await (await call("/api/backup?pending=1")).json();
    assert.ok(pending.backups.some((b) => b.id === "k-stuck" && b.complete === false));
  });

  test("an upload left unfinished for a day is cleared at the next begin; completed ones are not", async () => {
    const db = await mf.getD1Database("DB", "site");
    await db.prepare("UPDATE backups SET received_at = '2026-01-01T00:00:00.000Z'").run();
    assert.equal((await post("/api/backup", meta("k-6", randomBytes(CHUNK)))).status, 201);
    const ids = (await db.prepare("SELECT id FROM backups ORDER BY seq").all()).results.map((r) => r.id);
    assert.deepEqual(ids, ["k-2", "k-3", "k-5", "k-6"]);
    const left = await db.prepare("SELECT COUNT(*) AS n FROM backup_chunks WHERE backup_id = 'k-stuck'").first();
    assert.equal(left.n, 0);
  });
});

// ---- the app's own code against these Functions --------------------------------------------------------------------
const PY = [join(REPO, ".venv-saas", "Scripts", "python.exe"), join(REPO, ".venv-saas", "bin", "python")].find(existsSync);

describe("round trip from the app (saas_manage.py backup --offsite, restore-offsite)", { skip: PY ? false : "no .venv-saas" }, () => {
  test("backup, list, fetch, decrypt: integrity_check ok and every table's row count matches", async (t) => {
    const site = await makeSite({ bindings: { BACKUP_TOKEN: TOKEN }, port: 0 });
    t.after(() => site.dispose());
    const url = await site.ready;
    const dir = mkdtempSync(join(tmpdir(), "offsite-rt-"));
    t.after(() => rmSync(dir, { recursive: true, force: true }));
    const db = join(dir, "saas.db");
    if (process.env.OFFSITE_PROOF_DB) {
      copyFileSync(process.env.OFFSITE_PROOF_DB, db);
    } else {
      const made = await run(PY, ["-c", [
        "import sqlite3, sys",
        "c = sqlite3.connect(sys.argv[1]); c.execute('PRAGMA journal_mode=WAL')",
        "c.execute('CREATE TABLE users (id TEXT PRIMARY KEY, email TEXT, credits INTEGER)')",
        "c.execute('CREATE TABLE payments (id INTEGER PRIMARY KEY, user_id TEXT, amount INTEGER, note TEXT)')",
        "c.executemany('INSERT INTO users VALUES (?,?,?)', [(f'u{i}', f'p{i}@example.com', i) for i in range(250)])",
        "c.executemany('INSERT INTO payments (user_id, amount, note) VALUES (?,?,?)', [(f'u{i % 250}', i, 'x' * (i % 97)) for i in range(4000)])",
        "c.commit()",
      ].join("\n"), db]);
      assert.equal(made.status, 0, made.stderr);
    }
    const key = Buffer.from(randomBytes(32)).toString("base64url");
    const envFile = join(dir, ".env.saas");
    writeFileSync(envFile, `SAAS_OFFSITE_BACKUP_URL=${url.origin}/api/backup\nSAAS_OFFSITE_BACKUP_TOKEN=${TOKEN}\n` +
      `SAAS_OFFSITE_BACKUP_KEY=${key}\nSAAS_BRAND_NAME=test\n`);
    const env = { ...process.env, DOOMSCROLLER_ENV_FILE: "", SAAS_ENV_FILE: envFile, SAAS_ENV: "dev",
      SAAS_DATABASE_URL: `sqlite:///${db.replace(/\\/g, "/")}`, SAAS_BACKUP_DIR: join(dir, "backups"),
      SAAS_SECRET_KEY: "round-trip-secret-key-not-for-production-0123456789", SAAS_PORT: "1",
      SAAS_OFFSITE_BACKUP_CHUNK_KB: "16" };
    const manage = (...args) => run(PY, [join(REPO, "scripts", "saas_manage.py"), ...args], { cwd: dir, env });

    const up = await manage("backup", "--offsite");
    assert.equal(up.status, 0, `${up.stdout}\n${up.stderr}`);
    assert.match(up.stdout, /off-site copy stored: saas-/);
    const all = `${up.stdout}${up.stderr}`;
    assert.equal(all.includes(TOKEN), false, "the token is never printed");
    assert.equal(all.includes(key), false, "nor the key");

    const listed = await manage("restore-offsite", "--list");
    assert.equal(listed.status, 0, listed.stderr);
    assert.match(listed.stdout, /^saas-\S+\s+made /m);
    assert.doesNotMatch(listed.stdout, /another key/);

    // What the site holds is ciphertext: no row of the database is readable in it.
    const d1 = await site.getD1Database("DB", "site");
    const chunk = await d1.prepare("SELECT data FROM backup_chunks LIMIT 1").first();
    assert.ok(!Buffer.from(chunk.data, "base64").toString("latin1").includes("SQLite format 3"));

    const out = join(dir, "restored.db");
    const restored = await manage("restore-offsite", "--out", out, "--env-out", join(dir, "restored.env"));
    assert.equal(restored.status, 0, `${restored.stdout}\n${restored.stderr}`);
    assert.match(restored.stdout, /integrity_check: ok/);
    assert.equal(`${restored.stdout}${restored.stderr}`.includes(key), false);
    const counts = await run(PY, ["-c", [
      "import json, sqlite3, sys",
      "def counts(p):",
      "    c = sqlite3.connect(p)",
      "    names = [r[0] for r in c.execute(\"SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'\")]",
      "    return {n: c.execute(f'SELECT COUNT(*) FROM \"{n}\"').fetchone()[0] for n in names}",
      "c = sqlite3.connect(sys.argv[2]); ok = c.execute('PRAGMA integrity_check').fetchone()[0]; c.close()",
      "print(json.dumps({'live': counts(sys.argv[1]), 'restored': counts(sys.argv[2]), 'integrity': ok}))",
    ].join("\n"), db, out]);
    assert.equal(counts.status, 0, counts.stderr);
    const proof = JSON.parse(counts.stdout.trim().split("\n").pop());
    assert.equal(proof.integrity, "ok");
    // The backup's own progress row is written after the snapshot it records, so it is not in that snapshot.
    for (const side of [proof.live, proof.restored]) delete side.offsite_backup_state;
    assert.deepEqual(proof.restored, proof.live);
    assert.ok(Object.keys(proof.live).length >= 2);
    assert.equal(readFileSync(join(dir, "restored.env"), "utf8"), readFileSync(envFile, "utf8"), "the settings file comes back too");
    console.log(`# offsite round trip: ${JSON.stringify(proof)}`);

    // Never over an existing file without --replace; with it, the old file is kept beside the new one.
    const again = await manage("restore-offsite", "--out", out);
    assert.equal(again.status, 1);
    assert.match(again.stderr, /exists; pass --replace/);
    const replaced = await manage("restore-offsite", "--out", out, "--replace");
    assert.equal(replaced.status, 0, replaced.stderr);
    assert.match(replaced.stdout, /kept as .*restored\.pre-restore-/);

    // The wrong key is named as such, not reported as damage.
    writeFileSync(envFile, readFileSync(envFile, "utf8").replace(key, Buffer.from(randomBytes(32)).toString("base64url")));
    const wrong = await manage("restore-offsite", "--out", join(dir, "wrong.db"));
    assert.equal(wrong.status, 1);
    assert.match(wrong.stderr, /made with key [0-9a-f]{16}; the key given is [0-9a-f]{16}/);
  });
});
