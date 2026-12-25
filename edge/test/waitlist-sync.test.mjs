// The app's waitlist feed (GET /api/waitlist/sync, functions/_lib/sync.js) and the switch that turns the old
// Basic-auth dashboard off (WAITLIST_ADMIN_ENABLED, functions/_lib/admin.js). Same runtime as site-routing.test.mjs.
//
// Run: npm test   (from edge/; this file alone: node --test test/waitlist-sync.test.mjs)
import { after, before, describe, test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";

import { APP_ORIGIN } from "../functions/_lib/app.js";
import { SYNC_COLUMNS } from "../functions/_lib/sync.js";
import { inviteView, seenToken } from "../functions/_lib/waitlist.js";
import { hostKey, hmacHex } from "../functions/_lib/http.js";
import { ADMIN_ON, ADMIN_PASSWORD, REPO, SALT, SITE, makeSite } from "./site-helpers.mjs";

const TOKEN = "0123456789abcdef".repeat(4); // 64 hex characters, like scripts/waitlist_sync_setup.ps1 makes
const BASIC = { Authorization: `Basic ${Buffer.from(`admin:${ADMIN_PASSWORD}`).toString("base64")}` };
const BROWSER = { Accept: "text/html,application/xhtml+xml", "CF-Connecting-IP": "203.0.113.30" };
const bearer = (t) => ({ Authorization: `Bearer ${t}` });

async function seed(mf, n) {
  const db = await mf.getD1Database("DB", "site");
  for (let seq = 1; seq <= n; seq++) {
    await db.prepare(
      `INSERT INTO waitlist (id, email, email_canonical, role, status, created_at, rank_key, referral_code,
         referred_by_seq, referral_status, referrals_counted, ip_hash, net_hash, country, city, asn, as_org, user_agent,
         referrer, referrer_host, utm_source, turnstile, flagged, risk)
       VALUES (?1, ?2, ?2, 'creator', ?3, ?4, ?5, ?6, ?7, ?8, ?9, 'iphash-secret', 'nethash-secret', 'IN', 'Pune', 13335,
         'Cloudflare', 'Mozilla/5.0 secret-ua', 'https://news.example/a', 'news.example', ?10, 1, ?11, ?12)`,
    ).bind(`wl_${String(seq).padStart(24, "0")}`, `person${seq}@company.io`, seq === 4 ? "removed" : "joined",
      `2026-11-30T10:00:${String(seq).padStart(2, "0")}.000Z`, seq, `code${String(seq).padStart(4, "0")}`,
      seq === 3 ? 1 : null, seq === 3 ? "counted" : null, seq === 1 ? 1 : 0, seq === 2 ? "=cmd" : null,
      seq === 5 ? 1 : 0, seq === 5 ? "datacenter_ip" : null).run();
  }
}

describe("the dashboard switch", () => {
  test("wrangler.toml ships the Basic-auth dashboard switched off", () => {
    const toml = readFileSync(join(REPO, "edge", "wrangler.toml"), "utf8");
    assert.match(toml, /^\s*WAITLIST_ADMIN_ENABLED\s*=\s*"false"\s*$/m);
  });

  for (const [label, bindings] of [["unset", {}], ['"1" (only "true" turns it on)', { WAITLIST_ADMIN_ENABLED: "1" }]]) {
    test(`switched off (${label}): every /waitlist-admin path is a plain 404, the right password included`, async (t) => {
      const mf = await makeSite({ bindings });
      t.after(() => mf.dispose());
      for (const path of ["/waitlist-admin", "/waitlist-admin/", "/waitlist-admin/export.csv", "/waitlist-admin/?q=a",
        "/Waitlist-admin/", "/waitlist-admin/nope"]) {
        for (const headers of [{}, BASIC]) {
          const r = await mf.dispatchFetch(`${SITE}${path}`, { redirect: "manual", headers: { ...BROWSER, ...headers } });
          const body = await r.text();
          // The capitalised spelling is normalised to the lower-case path by the runtime first (a redirect), as
          // site-routing.test.mjs shows; it lands on the same 404.
          if (r.status >= 301 && r.status <= 308) {
            assert.match(r.headers.get("location") || "", /^\/waitlist-admin/, path);
          } else {
            assert.equal(r.status, 404, `${path} ${headers.Authorization ? "with" : "without"} the password`);
            assert.equal(r.headers.get("cache-control"), "no-store", path);
          }
          assert.equal(r.headers.get("www-authenticate"), null, path);
          assert.doesNotMatch(body, /@company\.io|Waitlist admin/, path);
        }
      }
    });
  }

  test("switched on, the dashboard is back as it was (password, then the page)", async (t) => {
    const mf = await makeSite({ bindings: ADMIN_ON });
    t.after(() => mf.dispose());
    const anon = await mf.dispatchFetch(`${SITE}/waitlist-admin/`, { redirect: "manual", headers: BROWSER });
    assert.equal(anon.status, 401);
    assert.match(anon.headers.get("www-authenticate") || "", /^Basic/);
    await anon.arrayBuffer();
    const ok = await mf.dispatchFetch(`${SITE}/waitlist-admin/`, { redirect: "manual", headers: { ...BROWSER, ...BASIC } });
    assert.equal(ok.status, 200);
    assert.match(await ok.text(), /Joins per day/);
  });
});

describe("GET /api/waitlist/sync", () => {
  let mf;
  const call = (path, headers = {}, init = {}) => mf.dispatchFetch(`${SITE}${path}`,
    { redirect: "manual", ...init, headers: { "CF-Connecting-IP": "198.51.100.90", ...headers } });
  before(async () => {
    mf = await makeSite({ bindings: { WAITLIST_SYNC_TOKEN: TOKEN } });
    await seed(mf, 7);
  });
  after(async () => { if (mf) await mf.dispose(); });

  test("fails closed without a token secret, or with one shorter than 32 characters", async (t) => {
    for (const bindings of [{}, { WAITLIST_SYNC_TOKEN: "x".repeat(31) }]) {
      const site = await makeSite({ bindings });
      t.after(() => site.dispose());
      for (const headers of [{}, bearer("x".repeat(31)), bearer(TOKEN)]) {
        const r = await site.dispatchFetch(`${SITE}/api/waitlist/sync`, { headers });
        assert.equal(r.status, 503);
        assert.equal((await r.json()).error, "not_configured");
      }
    }
  });

  test("needs the exact token, in the Authorization header", async () => {
    for (const headers of [{}, bearer(""), bearer(TOKEN.slice(0, -1)), bearer(`${TOKEN}x`), bearer(TOKEN.toUpperCase()),
      { Authorization: `Basic ${Buffer.from(`admin:${TOKEN}`).toString("base64")}` }, { Authorization: TOKEN }]) {
      const r = await call("/api/waitlist/sync", { ...headers, "CF-Connecting-IP": "198.51.100.91" });
      const body = await r.text();
      assert.equal(r.status, 401, JSON.stringify(headers));
      assert.match(r.headers.get("www-authenticate") || "", /^Bearer/);
      assert.doesNotMatch(body, /@/);
    }
    const inQuery = await call(`/api/waitlist/sync?token=${TOKEN}&access_token=${TOKEN}`);
    assert.equal(inQuery.status, 401);
    await inQuery.arrayBuffer();
  });

  test("returns the rows the app imports, oldest first, and nothing else", async () => {
    const r = await call("/api/waitlist/sync", { ...bearer(TOKEN), Origin: "https://evil.example" });
    assert.equal(r.status, 200);
    assert.match(r.headers.get("content-type") || "", /^application\/json/);
    assert.equal(r.headers.get("cache-control"), "no-store");
    assert.match(r.headers.get("x-robots-tag") || "", /noindex/);
    assert.match(r.headers.get("content-security-policy") || "", /^default-src 'none'/);
    for (const [name] of r.headers) assert.doesNotMatch(name, /^access-control-/i, "no CORS");
    const body = await r.json();
    assert.equal(body.ok, true);
    assert.deepEqual(body.rows.map((x) => x.seq), [1, 2, 3, 4, 5, 6, 7]);
    assert.equal(body.next_after, 7);
    assert.equal(body.more, false);
    for (const row of body.rows) assert.deepEqual(Object.keys(row).sort(), [...SYNC_COLUMNS].sort());
    const text = JSON.stringify(body);
    for (const secret of ["iphash-secret", "nethash-secret", "secret-ua", "Pune", "Cloudflare", "news.example/a"]) {
      assert.equal(text.includes(secret), false, `${secret} must stay in D1`);
    }
    const [first, , third, fourth, fifth] = body.rows;
    assert.equal(first.email, "person1@company.io");
    assert.equal(first.referrals_counted, 1);
    assert.equal(third.referred_by_seq, 1);
    assert.equal(third.referral_status, "counted");
    assert.equal(fourth.status, "removed", "removed rows come too, so the app never adds them back");
    assert.equal(fifth.flagged, 1, "flagged rows come too, marked");
    assert.equal(fifth.risk, "datacenter_ip");
    assert.equal(body.rows[1].utm_source, "=cmd", "JSON, not CSV: no formula escaping");
  });

  test("pages by seq: after and limit (1..500)", async () => {
    const page = async (q) => (await call(`/api/waitlist/sync?${q}`, bearer(TOKEN))).json();
    const p1 = await page("after=0&limit=3");
    assert.deepEqual(p1.rows.map((x) => x.seq), [1, 2, 3]);
    assert.equal(p1.next_after, 3);
    assert.equal(p1.more, true);
    const p2 = await page(`after=${p1.next_after}&limit=3`);
    assert.deepEqual(p2.rows.map((x) => x.seq), [4, 5, 6]);
    const p3 = await page(`after=${p2.next_after}&limit=3`);
    assert.deepEqual(p3.rows.map((x) => x.seq), [7]);
    assert.equal(p3.more, false);
    const done = await page("after=7");
    assert.deepEqual(done.rows, []);
    assert.equal(done.next_after, 7);
    assert.equal(done.more, false);
    assert.deepEqual((await page("after=-5&limit=0")).rows.map((x) => x.seq), [1], "clamped to after=0, limit=1");
    assert.equal((await page("after=abc&limit=99999")).rows.length, 7, "junk is the default, limits are capped");
  });

  test("is for programs: browsers, other methods and CORS preflights get nothing", async () => {
    const browser = await call("/api/waitlist/sync", { ...bearer(TOKEN), "Sec-Fetch-Site": "same-origin",
      "Sec-Fetch-Mode": "cors", "Sec-Fetch-Dest": "empty" });
    assert.equal(browser.status, 403);
    assert.doesNotMatch(await browser.text(), /@/);
    for (const method of ["POST", "PUT", "DELETE", "OPTIONS"]) {
      const r = await call("/api/waitlist/sync", { ...bearer(TOKEN), Origin: "https://evil.example",
        "Access-Control-Request-Method": "GET" }, { method, body: method === "POST" || method === "PUT" ? "{}" : undefined });
      assert.equal(r.status, 405, method);
      assert.equal(r.headers.get("access-control-allow-origin"), null, method);
      assert.doesNotMatch(await r.text(), /@/, method);
    }
  });

  test("locks a host out after 10 wrong tokens, before looking at the token", async () => {
    const ip = { "CF-Connecting-IP": "198.51.100.99" };
    for (let i = 0; i < 10; i++) {
      const r = await call("/api/waitlist/sync", { ...bearer(`wrong-token-${i}-`.padEnd(64, "z")), ...ip });
      assert.equal(r.status, 401);
      await r.arrayBuffer();
    }
    const locked = await call("/api/waitlist/sync", { ...bearer(TOKEN), ...ip });
    assert.equal(locked.status, 429);
    assert.equal(locked.headers.get("retry-after"), "900");
    assert.doesNotMatch(await locked.text(), /@/);
    const other = await call("/api/waitlist/sync", { ...bearer(TOKEN), "CF-Connecting-IP": "198.51.100.100" });
    assert.equal(other.status, 200, "per host");
    await other.arrayBuffer();
    // Requests with no Authorization header cost nothing and never lock anyone out.
    for (let i = 0; i < 12; i++) {
      const r = await call("/api/waitlist/sync", { "CF-Connecting-IP": "198.51.100.101" });
      assert.equal(r.status, 401);
      await r.arrayBuffer();
    }
    const fine = await call("/api/waitlist/sync", { ...bearer(TOKEN), "CF-Connecting-IP": "198.51.100.101" });
    assert.equal(fine.status, 200);
    await fine.arrayBuffer();
  });
});

describe("POST /api/waitlist/status: the app's decisions, never disclosed by a public code lookup", () => {
  let mf;
  const call = (path, headers = {}, init = {}) => mf.dispatchFetch(`${SITE}${path}`,
    { redirect: "manual", ...init, headers: { "CF-Connecting-IP": "198.51.100.120", ...headers } });
  const push = (updates, headers = bearer(TOKEN)) => call("/api/waitlist/status",
    { ...headers, "Content-Type": "application/json" }, { method: "POST", body: JSON.stringify({ updates }) });
  const me = async (code) => (await call(`/api/waitlist/me?code=${code}`)).json();
  const id = (n) => `wl_${String(n).padStart(24, "0")}`;
  // A row's own status is no longer disclosed by /me, so tests that care read it from D1.
  const dbRow = async (seq) => (await mf.getD1Database("DB", "site"))
    .prepare("SELECT status FROM waitlist WHERE seq = ?1").bind(seq).first();
  const future = new Date(Date.now() + 7 * 86400e3).toISOString();
  before(async () => {
    mf = await makeSite({ bindings: { WAITLIST_SYNC_TOKEN: TOKEN } });
    await seed(mf, 7);
  });
  after(async () => { if (mf) await mf.dispose(); });

  test("same gate as the feed: the token, no browsers, POST only", async () => {
    for (const headers of [{}, bearer(`${TOKEN}x`)]) {
      const r = await push([], { ...headers, "CF-Connecting-IP": "198.51.100.121" });
      assert.equal(r.status, 401);
      await r.arrayBuffer();
    }
    const browser = await push([], { ...bearer(TOKEN), "Sec-Fetch-Site": "same-origin" });
    assert.equal(browser.status, 403);
    await browser.arrayBuffer();
    const get = await call("/api/waitlist/status", bearer(TOKEN));
    assert.equal(get.status, 405);
    await get.arrayBuffer();
  });

  test("an invite is recorded, but /me (a public code) gives out no status, invite code or link", async () => {
    assert.equal((await me("code0007")).position, 5);
    const r = await push([{ id: id(1), seq: 1, state: "invited", invite_code: "ABCD-EFGH-JKMN", invite_expires_at: future }]);
    assert.equal(r.status, 200);
    assert.deepEqual(await r.json(), { ok: true, matched: [id(1)], missing: [] });
    const m = await me("code0001");
    assert.equal(m.status, undefined);
    assert.equal(m.sign_in_url, undefined);
    assert.equal(m.invite_expired, undefined);
    assert.equal(m.position, null);
    assert.equal(m.referral_code, "code0001");
    assert.doesNotMatch(JSON.stringify(m), /ABCD-EFGH-JKMN|@company\.io/);
    const behind = await me("code0007");
    assert.equal(behind.position, 4, "one fewer ahead");
    assert.equal(behind.sign_in_url, undefined, "only the invited get a link, and only from the join itself");
  });

  test("the connection that joined keeps seeing its own invite state, and nobody else does", async () => {
    // C3 (2026-12-25 audit): same IP alone is no longer enough — the private view also needs
    // the join-time `wl_seen` cookie. Same IP WITHOUT the cookie gets the public view.
    const ip = "198.51.100.120";
    const db = await mf.getD1Database("DB", "site");
    await db.prepare("UPDATE waitlist SET ip_hash = ?1, status = 'invited', invite_code = 'SAME-NETW-ORK1', " +
      "invite_expires_at = ?2 WHERE seq = 2").bind(await hmacHex(SALT, hostKey(ip)), future).run();
    const noCookie = await me("code0002");
    assert.equal(noCookie.status, undefined, "same IP but no join cookie: public view only");
    assert.equal(noCookie.sign_in_url, undefined);
    const seen = await seenToken(SALT, id(2));
    const own = await (await call("/api/waitlist/me?code=code0002", { Cookie: `wl_seen=${seen}` })).json();
    assert.equal(own.status, "invited");
    assert.match(own.sign_in_url || "", /\/signup\?invite=SAME-NETW-ORK1$/);
    const other = await me("code0001");  // a different network asks about the same public code family
    assert.equal(other.status, undefined);
    assert.equal(other.sign_in_url, undefined);
    await db.prepare("UPDATE waitlist SET ip_hash = 'iphash-secret', status = 'joined', invite_code = NULL, " +
      "invite_expires_at = NULL WHERE seq = 2").run();  // the tests after this one read the seeded row
  });

  test("inviteView still builds the link for the join's own browser (already())", () => {
    const now = Date.now();
    const open = inviteView({ status: "invited", invite_code: "ABCD-EFGH-JKMN",
      invite_expires_at: new Date(now + 86400e3).toISOString() }, now);
    assert.equal(open.sign_in_url, `${APP_ORIGIN}/signup?invite=ABCD-EFGH-JKMN`);
    assert.equal(inviteView({ status: "invited", redeemed_at: "2026-01-01T00:00:00Z" }, now).sign_in_url,
      `${APP_ORIGIN}/login`);
    assert.equal(inviteView({ status: "invited", invite_code: "X", invite_expires_at: "2026-01-01T00:00:00Z" }, now)
      .invite_expired, true);
  });

  test("matched by id and seq together; anything else is reported missing and changes nothing", async () => {
    const r = await push([
      { id: id(2), seq: 3, state: "invited", invite_code: "AAAA-BBBB-CCCC", invite_expires_at: future },
      { id: "wl_0123456789abcdef0123456789abcdef", seq: 2, state: "invited", invite_code: "AAAA-BBBB-CCCC",
        invite_expires_at: future },
    ]);
    const body = await r.json();
    assert.deepEqual(body.matched, []);
    assert.equal(body.missing.length, 2);
    assert.equal((await dbRow(2)).status, "joined");
  });

  test("an expired invite, a sign-up, a removal and a take-back", async () => {
    const r = await push([
      { id: id(2), seq: 2, state: "invited", invite_code: "OLDX-OLDX-OLDX", invite_expires_at: "2026-01-01T00:00:00Z" },
      { id: id(3), seq: 3, state: "redeemed", invite_code: "DONE-DONE-DONE", invite_expires_at: future },
      { id: id(6), seq: 6, state: "removed" },
    ]);
    assert.equal((await r.json()).matched.length, 3);
    for (const code of ["code0002", "code0003"]) {
      const m = await me(code);
      assert.equal(m.status, undefined);
      assert.equal(m.sign_in_url, undefined);
      assert.equal(m.invite_expired, undefined);
    }
    const removed = await call("/api/waitlist/me?code=code0006");
    assert.equal(removed.status, 404);
    await removed.arrayBuffer();
    const back = await push([{ id: id(2), seq: 2, state: "waiting" }]);
    assert.equal((await back.json()).matched.length, 1);
    const waiting = await me("code0002");
    assert.ok(waiting.position >= 1);
    assert.equal(waiting.sign_in_url, undefined);
  });

  test("one malformed update refuses the whole request", async () => {
    for (const updates of [
      [{ id: id(7), seq: 7, state: "invited" }],
      [{ id: id(7), seq: 7, state: "invited", invite_code: "bad code", invite_expires_at: future }],
      [{ id: "x", seq: 7, state: "waiting" }],
      [{ id: id(7), seq: 7, state: "admin" }],
      Array.from({ length: 101 }, () => ({ id: id(7), seq: 7, state: "waiting" })),
    ]) {
      const r = await push(updates);
      assert.equal(r.status, 400, JSON.stringify(updates).slice(0, 80));
      await r.arrayBuffer();
    }
    assert.equal((await dbRow(7)).status, "joined");
  });
});
