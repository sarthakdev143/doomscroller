// The app's own address, https://doomscroller-app.pages.dev: the app Pages project (pages/) in front of this Worker,
// both on the real runtime (see pages-helpers.mjs), with a stand-in for the laptop (a Node HTTP server).
//
// Run: npm test   (from edge-app/; this file alone: node --test test/pages.test.mjs)
import { after, before, describe, test } from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import { createHash, createHmac } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";

import { APP_ORIGIN as CONFIGURED_ORIGIN, APP_PAGES_PROJECT } from "../src/origin.js";
import { APP_ORIGIN, BMC_SECRET, EDGE_SECRET, REPO, RELAY_TOKEN, SITE_ORIGIN, makeAppSite } from "./pages-helpers.mjs";
import sitePages from "../../saas/web/site_pages.json" with { type: "json" };

const PUBLIC = APP_ORIGIN;

// ---- the stand-in laptop ---------------------------------------------------------------------------
const laptop = { requests: [], handlers: new Map() };
const server = http.createServer((req, res) => {
  const record = { method: req.method, url: req.url, headers: req.headers, rawHeaders: req.rawHeaders, body: null };
  laptop.requests.push(record);
  const handler = laptop.handlers.get(`${req.method} ${req.url.split("?")[0]}`);
  if (handler) return handler(req, res, record);
  const chunks = [];
  req.on("data", (c) => chunks.push(c));
  req.on("end", () => {
    record.body = Buffer.concat(chunks);
    res.writeHead(200, { "Content-Type": "application/json", "X-From": "laptop" });
    res.end(JSON.stringify({ echo: req.url }));
  });
});

const BROWSER = { Accept: "text/html,application/xhtml+xml", "CF-Connecting-IP": "203.0.113.7" };
const GA_CLARITY = /googletagmanager|google-analytics|analytics\.google|clarity\.ms|c\.bing\.com/i;
let mf, base, site, closedPort;

function rawCount(record, name) {
  return record.rawHeaders.filter((h, i) => i % 2 === 0 && h.toLowerCase() === name).length;
}

function withTimeout(promise, ms, what) {
  let t;
  return Promise.race([promise, new Promise((_, rej) => { t = setTimeout(() => rej(new Error(`timed out: ${what}`)), ms); })])
    .finally(() => clearTimeout(t));
}

const get = (path, init = {}) => mf.dispatchFetch(`${PUBLIC}${path}`, { redirect: "manual", ...init, headers: { ...BROWSER, ...(init.headers || {}) } });

before(async () => {
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  const probe = http.createServer();
  await new Promise((r) => probe.listen(0, "127.0.0.1", r));
  closedPort = probe.address().port;
  await new Promise((r) => probe.close(r));
  ({ mf, base, site } = await makeAppSite({ laptopPort: server.address().port, offlinePort: closedPort, noBinding: true, broken: true }));
});

after(async () => {
  if (mf) await mf.dispose();
  await new Promise((r) => server.close(r));
});

// ---- the one config value ------------------------------------------------------------------------------
describe("the app origin is one config value", () => {
  test("app-origin.json names the Pages project in pages/wrangler.toml, and the origin is https://<name>.pages.dev", () => {
    const toml = readFileSync(join(REPO, "edge-app", "pages", "wrangler.toml"), "utf8");
    assert.equal(/^name\s*=\s*"([^"]+)"/m.exec(toml)[1], APP_PAGES_PROJECT);
    assert.equal(CONFIGURED_ORIGIN, `https://${APP_PAGES_PROJECT}.pages.dev`);
    assert.equal(CONFIGURED_ORIGIN, APP_ORIGIN); // what these tests dispatch to
    assert.match(toml, /\[\[services\]\]\s*\nbinding\s*=\s*"APP"\s*\nservice\s*=\s*"doomscroller-app-edge"/);
    const routes = JSON.parse(readFileSync(join(REPO, "edge-app", "pages", "public", "_routes.json"), "utf8"));
    assert.deepEqual([routes.include, routes.exclude], [["/*"], []]); // every path runs the proxy, /static/* included
  });
});

// ---- everything goes to the app ------------------------------------------------------------------------
describe("the app origin proxies the app's paths", () => {
  test("pages, the app's static files, its API, robots.txt and icons reach the laptop intact", async () => {
    laptop.requests.length = 0;
    const cases = [["GET", "/app?tab=1"], ["GET", "/login"], ["GET", "/admin/users"], ["GET", "/static/js/app-shell.js?v=abc"],
      ["GET", "/static/css/app.css?v=def"], ["GET", "/admin-static/admin.css"], ["GET", "/ts/t.js"], ["GET", "/favicon.ico"],
      ["GET", "/robots.txt"], ["GET", "/api/v1/jobs?limit=5"], ["POST", "/api/t"], ["POST", "/mcp"], ["GET", "/files/clips/c1/video"],
      ["POST", "/webhooks/stripe"], ["POST", "/webhooks/razorpay"], ["GET", "/billing/return?payment=p1"], ["GET", "/%61pp"], ["GET", "/sitemap.xml"],
      ["POST", "/"]];
    for (const [method, path] of cases) {
      const res = await get(path, { method, body: method === "POST" ? "{}" : undefined });
      assert.equal(res.status, 200, path);
      assert.equal(res.headers.get("x-from"), "laptop", path);
      await res.arrayBuffer();
    }
    assert.deepEqual(laptop.requests.map((r) => `${r.method} ${r.url}`), cases.map(([m, p]) => `${m} ${p}`));
    for (const r of laptop.requests) assert.equal(r.headers.host, "doomscroller-app.pages.dev");
  });

  test("Razorpay webhooks reach the app with the raw body and their signature headers", async () => {
    laptop.requests.length = 0;
    const body = '{"event":"payment_link.paid","payload":{}}';
    const res = await get("/webhooks/razorpay", { method: "POST", body,
      headers: { "Content-Type": "application/json", "X-Razorpay-Signature": "ab".repeat(32), "X-Razorpay-Event-Id": "evt_1" } });
    assert.equal(res.headers.get("x-from"), "laptop");
    await res.arrayBuffer();
    const [r] = laptop.requests;
    assert.equal(r.body.toString(), body);
    assert.equal(r.headers["x-razorpay-signature"], "ab".repeat(32));
    assert.equal(r.headers["x-razorpay-event-id"], "evt_1");
  });

  test("Dodo webhooks reach the app with the raw body and their Standard Webhooks headers", async () => {
    laptop.requests.length = 0;
    const body = '{"type":"payment.succeeded","data":{"payment_id":"pay_1"}}';
    const headers = { "Content-Type": "application/json", "webhook-id": "msg_1", "webhook-timestamp": "1764800000",
      "webhook-signature": "v1,abc+/= v1,def=" };
    const res = await get("/webhooks/dodo", { method: "POST", body, headers });
    assert.equal(res.headers.get("x-from"), "laptop");
    await res.arrayBuffer();
    const [r] = laptop.requests;
    assert.equal(`${r.method} ${r.url}`, "POST /webhooks/dodo");
    assert.equal(r.body.toString(), body);
    for (const h of ["webhook-id", "webhook-timestamp", "webhook-signature"]) assert.equal(r.headers[h], headers[h]);
  });

  test("the marketing site's own pages are sent there (302, path and query kept); its waitlist API is closed here", async () => {
    laptop.requests.length = 0;
    // Every page in the one list (saas/web/site_pages.json), plus a trailing slash and a query.
    const pages = [...sitePages.pages, "/pricing/", "/privacy?x=1", "/waitlist/thanks?code=AB12"];
    assert.ok(sitePages.pages.includes("/") && sitePages.pages.includes("/pricing"));
    for (const p of pages) {
      for (const method of ["GET", "HEAD"]) {
        const res = await get(p, { method });
        assert.equal(res.status, 302, `${method} ${p}`);
        assert.equal(res.headers.get("location"), `${SITE_ORIGIN}${p}`, `${method} ${p}`);
        await res.arrayBuffer();
      }
    }
    for (const [method, p] of [["POST", "/api/waitlist"], ["GET", "/api/waitlist/me?code=x"], ["GET", "/api/waitlist/"]]) {
      const res = await get(p, { method, body: method === "POST" ? "{}" : undefined });
      assert.equal(res.status, 404, p);
      const body = await res.json();
      assert.equal(body.error, "moved");
      assert.ok(body.message.includes(SITE_ORIGIN), body.message);
    }
    assert.equal(laptop.requests.length, 0);
    // They do not depend on the Worker or the laptop.
    const offline = await (await site("pages-offline")).fetch(`${PUBLIC}/pricing`, { headers: BROWSER, redirect: "manual" });
    assert.equal(offline.status, 302);
    assert.equal(offline.headers.get("location"), `${SITE_ORIGIN}/pricing`);
  });

  test("the waitlist dashboard is the site's: every spelling of /waitlist-admin goes there (302), never off the site", async () => {
    laptop.requests.length = 0;
    const siteHost = new URL(SITE_ORIGIN).host;
    // Plain, case, encoded and doubled spellings: all to the same raw path and query on the site, which challenges
    // only its own /waitlist-admin/ and redirects the rest there (edge/test/site-routing.test.mjs).
    for (const p of ["/waitlist-admin", "/waitlist-admin/", "/waitlist-admin/export.csv", "/waitlist-admin/?q=a%40b.co",
      "/Waitlist-Admin/", "/WAITLIST-ADMIN/export.csv", "/waitlist%2Dadmin/", "/waitlist%2dadmin", "/%77aitlist-admin/",
      "//waitlist-admin/", "/waitlist-admin//", "/waitlist-admin%2Fexport.csv"]) {
      for (const method of ["GET", "HEAD"]) {
        const res = await get(p, { method });
        const sent = new URL(`${PUBLIC}${p}`);
        assert.equal(res.status, 302, `${method} ${p}`);
        assert.equal(res.headers.get("location"), `${SITE_ORIGIN}${sent.pathname}${sent.search}`, `${method} ${p}`);
        assert.equal(new URL(res.headers.get("location")).host, siteHost, `${method} ${p}`);
        assert.equal(res.headers.get("cache-control"), "no-store");
        await res.arrayBuffer();
      }
    }
    // Attempts to steer the redirect elsewhere or to break the header: the host is always the site's.
    for (const p of ["/waitlist-admin/..%2F..%2F%2Fevil.example", "/waitlist-admin/%0D%0ASet-Cookie:%20x=1",
      "/waitlist-admin/%2F%2Fevil.example", "/waitlist-admin/@evil.example", "/waitlist-admin/?next=https://evil.example"]) {
      const res = await get(p);
      assert.equal(res.status, 302, p);
      assert.equal(new URL(res.headers.get("location")).host, siteHost, p);
      assert.equal(res.headers.get("set-cookie"), null, p);
      assert.doesNotMatch(res.headers.get("location"), /[\r\n]/, p);
      await res.arrayBuffer();
    }
    assert.equal(laptop.requests.length, 0);
    // Near misses stay the app's, and so does a write (as for the site's other pages).
    for (const [method, p] of [["GET", "/waitlist-administrator"], ["GET", "/waitlist-admins/"], ["GET", "/x/waitlist-admin/"],
      ["POST", "/waitlist-admin/"]]) {
      const res = await get(p, { method, body: method === "POST" ? "{}" : undefined });
      assert.equal(res.status, 200, `${method} ${p}`);
      assert.equal(res.headers.get("x-from"), "laptop", `${method} ${p}`);
      await res.arrayBuffer();
    }
    // Like the site's pages, it works when the Worker cannot be called.
    const offline = await (await site("pages-offline")).fetch(`${PUBLIC}/waitlist-admin/`, { headers: BROWSER, redirect: "manual" });
    assert.equal(offline.status, 302);
    assert.equal(offline.headers.get("location"), `${SITE_ORIGIN}/waitlist-admin/`);
  });

  test("the Worker's own endpoints answer on the app origin, without the laptop", async () => {
    laptop.requests.length = 0;
    const relay = await get("/_relay/bmc/events");
    assert.equal(relay.status, 401);
    await relay.arrayBuffer();
    const authed = await get("/_relay/bmc/events", { headers: { Authorization: `Bearer ${RELAY_TOKEN}` } });
    assert.equal((await authed.json()).ok, true);
    const bad = await get("/webhooks/bmc", { method: "POST", body: "{}", headers: { "x-signature-sha256": "0".repeat(64) } });
    assert.equal(bad.status, 400);
    assert.equal((await bad.json()).error, "invalid_signature");
    assert.equal(laptop.requests.length, 0);
  });

  test("responses come back untouched: the app's own CSP (no analytics hosts), validators, inline scripts, caching", async () => {
    laptop.handlers.set("GET /app/clips", (req, res) => {
      res.writeHead(200, { "Content-Type": "text/html; charset=utf-8", "Content-Security-Policy": "default-src 'self'; script-src 'self'",
        ETag: '"v1"', "Cache-Control": "private, no-cache", "X-Frame-Options": "SAMEORIGIN" });
      res.end("<!doctype html><script>window.app = 1</script>");
    });
    laptop.handlers.set("GET /static/js/api.js", (req, res) => {
      res.writeHead(200, { "Content-Type": "text/javascript", "Cache-Control": "no-cache", ETag: '"js1"' });
      res.end("export const api = 1;");
    });
    laptop.handlers.set("GET /plain", (req, res) => { res.writeHead(200, { "Content-Type": "text/html" }); res.end("<p>plain</p>"); });
    const res = await get("/app/clips", { headers: { "If-None-Match": '"v0"' } });
    assert.equal(res.status, 200);
    assert.equal(res.headers.get("content-security-policy"), "default-src 'self'; script-src 'self'");
    assert.equal(res.headers.get("etag"), '"v1"');
    assert.equal(res.headers.get("cache-control"), "private, no-cache");
    assert.equal(res.headers.get("x-frame-options"), "SAMEORIGIN");
    assert.equal(await res.text(), "<!doctype html><script>window.app = 1</script>"); // no nonce stamped in
    assert.equal(laptop.requests.at(-1).headers["if-none-match"], '"v0"');
    // The app's static files keep its revalidating Cache-Control: a page and its modules are always the running app's.
    const js = await get("/static/js/api.js?v=1234567890");
    assert.equal(js.headers.get("cache-control"), "no-cache");
    assert.equal(js.headers.get("etag"), '"js1"');
    await js.arrayBuffer();
    // Nothing on this origin adds a policy of its own: no CSP appears where the app sent none.
    const plain = await get("/plain");
    assert.equal(plain.headers.get("content-security-policy"), null);
    await plain.arrayBuffer();
    for (const k of ["GET /app/clips", "GET /static/js/api.js", "GET /plain"]) laptop.handlers.delete(k);
  });

  test("a preview deployment's requests are sent to the production app origin", async () => {
    laptop.requests.length = 0;
    const pages = await site("app-pages");
    const res = await pages.fetch("https://3f2a91c4.doomscroller-app.pages.dev/auth/google/start?next=%2Fapp", { headers: BROWSER, redirect: "manual" });
    assert.equal(res.status, 307);
    assert.equal(res.headers.get("location"), `${PUBLIC}/auth/google/start?next=%2Fapp`);
    const branch = await pages.fetch("https://main.doomscroller-app.pages.dev/api/v1/jobs", { method: "POST", body: "{}", redirect: "manual" });
    assert.equal(branch.status, 307); // a branch alias of our own project
    assert.equal(branch.headers.get("location"), `${PUBLIC}/api/v1/jobs`);
    assert.equal(laptop.requests.length, 0);
  });

  // Pages gives a project a suffixed subdomain when its name is taken. Then the configured origin is someone else's,
  // and a redirect there would hand them our visitors' requests: every other host fails closed instead.
  test("on any host that is not the app origin or one of its previews, nothing is forwarded or redirected", async () => {
    laptop.requests.length = 0;
    const pages = await site("app-pages");
    for (const host of ["doomscroller-app-epy.pages.dev", "evildoomscroller-app.pages.dev", "doomscroller-app.pages.dev.evil.example",
      "example.com"]) {
      const page = await pages.fetch(`https://${host}/login`, { headers: BROWSER, redirect: "manual" });
      assert.equal(page.status, 503, host);
      assert.equal(page.headers.get("location"), null, host);
      assert.equal(page.headers.get("retry-after"), null, host);
      const html = await page.text();
      assert.match(html, /This address is not set up/);
      assert.doesNotMatch(html, /http-equiv="refresh"/);
      const api = await pages.fetch(`https://${host}/api/v1/jobs`, { method: "POST", body: '{"url":"x"}', headers: BROWSER, redirect: "manual" });
      assert.equal(api.status, 503, host);
      assert.equal(api.headers.get("location"), null, host);
      assert.equal((await api.json()).error, "edge_misconfigured");
      const home = await pages.fetch(`https://${host}/`, { headers: BROWSER, redirect: "manual" });
      assert.equal(home.headers.get("location"), null, `${host}: not even the site's pages are redirected`);
      await home.arrayBuffer();
    }
    assert.equal(laptop.requests.length, 0);
  });
});

// ---- headers ------------------------------------------------------------------------------------------
describe("edge headers across both hops", () => {
  test("client-forged X-DS-* and forwarding headers are dropped; the Worker's own are signed for the real visitor", async () => {
    laptop.requests.length = 0;
    const res = await mf.dispatchFetch(`${PUBLIC}/api/jobs/estimate?x=1`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json", Cookie: "sid=abc; csrf=t", "X-CSRF-Token": "t", Origin: PUBLIC,
        Authorization: "Bearer dsk_live_example", "CF-Connecting-IP": "203.0.113.9", "X-Forwarded-For": "6.6.6.6",
        "X-Forwarded-Host": "evil.example", "X-Real-IP": "6.6.6.6", Forwarded: "for=6.6.6.6", "True-Client-IP": "6.6.6.6",
        "X-DS-Edge-Auth": "forged", "x-ds-client-ip": "1.1.1.1", "X-Ds-Client-Sig": "f".repeat(64), "X-DS-Extra": "nope",
      },
      body: JSON.stringify({ url: "https://www.youtube.com/watch?v=abc" }),
    });
    assert.equal(res.status, 200);
    await res.arrayBuffer();
    const r = laptop.requests.at(-1);
    assert.equal(r.url, "/api/jobs/estimate?x=1");
    assert.equal(r.body.toString(), JSON.stringify({ url: "https://www.youtube.com/watch?v=abc" }));
    for (const h of ["x-ds-edge-auth", "x-ds-client-ip", "x-ds-client-sig"]) assert.equal(rawCount(r, h), 1, h);
    assert.equal(rawCount(r, "x-ds-extra"), 0);
    assert.equal(r.headers["x-ds-edge-auth"], EDGE_SECRET);
    assert.equal(r.headers["x-ds-client-ip"], "203.0.113.9");
    const minute = Math.floor(Date.now() / 60000);
    const valid = [minute, minute - 1].map((m) => createHmac("sha256", EDGE_SECRET).update(`203.0.113.9|${m}`).digest("hex"));
    assert.ok(valid.includes(r.headers["x-ds-client-sig"]), "signature is for this visitor and minute");
    for (const h of ["x-forwarded-for", "x-forwarded-host", "x-real-ip", "forwarded", "true-client-ip", "cf-connecting-ip"]) {
      assert.equal(r.headers[h], undefined, h);
    }
    assert.equal(r.headers.host, "doomscroller-app.pages.dev");
    assert.equal(r.headers.origin, PUBLIC); // the app's CSRF check compares this with SAAS_PUBLIC_URL
    assert.equal(r.headers.cookie, "sid=abc; csrf=t");
    assert.equal(r.headers.authorization, "Bearer dsk_live_example");
  });

  test("a Basic Authorization header never reaches the app", async () => {
    laptop.requests.length = 0;
    await (await get("/app/clips", { headers: { Authorization: "Basic YWRtaW46c2VjcmV0" } })).arrayBuffer();
    assert.equal(laptop.requests.at(-1).headers.authorization, undefined);
  });
});

// ---- Google sign-in: start -> Google -> callback, cookies through both hops -------------------------------
// The stand-in follows the app's contract (saas/auth/routes.py google_start / google_callback): start sets the
// HttpOnly g_state cookie on Path=/auth/google and 303s to Google; the callback signs in only when that cookie
// comes back and equals ?state=. A browser-style cookie jar carries it between the two requests.
describe("Google sign-in cookie round trip on the app origin", () => {
  const STATE = "st_" + "a".repeat(40);
  const jar = new Map();
  function store(setCookies, path) {
    for (const line of setCookies) {
      const [pair, ...attrs] = line.split(";").map((s) => s.trim());
      const [name, value] = [pair.slice(0, pair.indexOf("=")), pair.slice(pair.indexOf("=") + 1)];
      const cookiePath = (attrs.find((a) => /^path=/i.test(a)) || `Path=${path}`).slice(5);
      if (attrs.some((a) => /^max-age=0$/i.test(a))) jar.delete(`${name}@${cookiePath}`);
      else jar.set(`${name}@${cookiePath}`, { name, value, path: cookiePath });
    }
  }
  const cookieHeader = (path) => [...jar.values()].filter((c) => path === c.path || path.startsWith(c.path.endsWith("/") ? c.path : `${c.path}/`))
    .map((c) => `${c.name}=${c.value}`).join("; ");

  before(() => {
    laptop.handlers.set("GET /auth/google/start", (req, res) => {
      const google = new URL("https://accounts.google.com/o/oauth2/v2/auth");
      google.searchParams.set("redirect_uri", `${PUBLIC}/auth/google/callback`);
      google.searchParams.set("state", STATE);
      res.writeHead(303, [["Location", google.toString()],
        ["Set-Cookie", `g_state=${STATE}; HttpOnly; Max-Age=600; Path=/auth/google; SameSite=lax; Secure`],
        ["Set-Cookie", "csrf=c0ffee; Path=/; SameSite=lax; Secure"]]);
      res.end();
    });
    laptop.handlers.set("GET /auth/google/callback", (req, res) => {
      const u = new URL(req.url, "http://x");
      const cookies = Object.fromEntries((req.headers.cookie || "").split(";").filter(Boolean).map((c) => c.trim().split("=")));
      if (!cookies.g_state || cookies.g_state !== u.searchParams.get("state")) {
        res.writeHead(303, { Location: "/login?error=oauth_state_mismatch" });
        return res.end();
      }
      res.writeHead(303, [["Location", "/app?welcome=1"],
        ["Set-Cookie", "sid=session-1; HttpOnly; Max-Age=2592000; Path=/; SameSite=lax; Secure"],
        ["Set-Cookie", 'g_state=""; expires=Thu, 01 Jan 1970 00:00:00 GMT; Max-Age=0; Path=/auth/google; SameSite=lax']]);
      res.end();
    });
  });
  after(() => {
    laptop.handlers.delete("GET /auth/google/start");
    laptop.handlers.delete("GET /auth/google/callback");
  });

  test("start: the 303 to Google and both cookies reach the browser unchanged", async () => {
    const res = await get("/auth/google/start?next=%2Fapp");
    assert.equal(res.status, 303);
    const location = new URL(res.headers.get("location"));
    assert.equal(location.origin, "https://accounts.google.com"); // not followed by either hop
    assert.equal(location.searchParams.get("redirect_uri"), "https://doomscroller-app.pages.dev/auth/google/callback");
    assert.deepEqual(res.headers.getSetCookie(), [
      `g_state=${STATE}; HttpOnly; Max-Age=600; Path=/auth/google; SameSite=lax; Secure`,
      "csrf=c0ffee; Path=/; SameSite=lax; Secure",
    ]);
    store(res.headers.getSetCookie(), "/auth/google");
  });

  test("callback: the browser's g_state cookie reaches the app, and the session cookie comes back", async () => {
    const path = "/auth/google/callback";
    const sent = cookieHeader(path);
    assert.match(sent, new RegExp(`g_state=${STATE}`));
    const res = await get(`${path}?state=${STATE}&code=4%2F0Ab`, { headers: { Cookie: sent } });
    assert.equal(res.status, 303);
    assert.equal(res.headers.get("location"), "/app?welcome=1");
    assert.equal(laptop.requests.at(-1).headers.cookie, sent);
    const set = res.headers.getSetCookie();
    assert.equal(set.length, 2);
    assert.match(set[0], /^sid=session-1; HttpOnly;.*Secure$/);
    store(set, path);
    assert.equal(cookieHeader("/app"), "csrf=c0ffee; sid=session-1"); // g_state is gone, the session is set
  });

  test("callback without the cookie (another browser) is refused by the app, not by the edge", async () => {
    const res = await get(`/auth/google/callback?state=${STATE}&code=x`);
    assert.equal(res.status, 303);
    assert.equal(res.headers.get("location"), "/login?error=oauth_state_mismatch");
  });

  test("an absolute http:// redirect from the app becomes https on the app origin", async () => {
    laptop.handlers.set("GET /app/settings", (req, res) => {
      res.writeHead(307, { Location: "http://doomscroller-app.pages.dev/login?next=%2Fapp%2Fsettings" });
      res.end();
    });
    const res = await get("/app/settings");
    laptop.handlers.delete("GET /app/settings");
    assert.equal(res.headers.get("location"), `${PUBLIC}/login?next=%2Fapp%2Fsettings`);
  });
});

// ---- streaming --------------------------------------------------------------------------------------------
describe("bodies stream through both hops", () => {
  test("download: the first bytes arrive before the app finishes", async () => {
    let release;
    const released = new Promise((r) => { release = r; });
    const first = Buffer.alloc(256 * 1024, 1);
    const second = Buffer.alloc(128 * 1024, 2);
    laptop.handlers.set("GET /api/clips/c1/download", async (req, res) => {
      res.writeHead(200, { "Content-Type": "video/mp4", "Cache-Control": "private, no-store" });
      res.write(first);
      await released;
      res.end(second);
    });
    const got = await withTimeout(new Promise((resolve, reject) => {
      http.get(`${base}/api/clips/c1/download`, { headers: { "CF-Connecting-IP": "203.0.113.7" } }, (res) => {
        let n = 0, early = false;
        res.on("data", (c) => { if (n === 0) { early = true; release(); } n += c.length; });
        res.on("end", () => resolve({ n, early, status: res.statusCode, headers: res.headers }));
      }).on("error", reject);
    }), 15000, "streamed download (a buffering hop deadlocks here)");
    laptop.handlers.delete("GET /api/clips/c1/download");
    assert.equal(got.status, 200);
    assert.equal(got.early, true);
    assert.equal(got.n, first.length + second.length);
    assert.equal(got.headers["cache-control"], "private, no-store");
  });

  test("upload: the app has the first part while the browser is still sending", async () => {
    let gotFirst;
    const firstSeen = new Promise((r) => { gotFirst = r; });
    const part1 = Buffer.alloc(200 * 1024, 7);
    const part2 = Buffer.alloc(100 * 1024, 8);
    laptop.handlers.set("POST /api/uploads", (req, res) => {
      let n = 0;
      req.on("data", (c) => { n += c.length; if (n >= part1.length) gotFirst(); });
      req.on("end", () => { res.writeHead(201, { "Content-Type": "application/json" }); res.end(JSON.stringify({ bytes: n })); });
    });
    const result = await withTimeout(new Promise((resolve, reject) => {
      const req = http.request(`${base}/api/uploads`, {
        method: "POST", headers: { "Content-Type": "application/octet-stream", "CF-Connecting-IP": "203.0.113.7" },
      }, (res) => {
        let body = "";
        res.on("data", (c) => { body += c; });
        res.on("end", () => resolve({ status: res.statusCode, body: JSON.parse(body) }));
      });
      req.on("error", reject);
      req.write(part1);
      firstSeen.then(() => req.end(part2));
    }), 15000, "streamed upload (a buffering hop deadlocks here)");
    laptop.handlers.delete("POST /api/uploads");
    assert.equal(result.status, 201);
    assert.equal(result.body.bytes, part1.length + part2.length);
  });

  test("a chunked upload's part: a PUT streamed through both hops, checksum, length and query intact", async () => {
    // saas/jobs/chunked.py: a big file goes up as parts, each one PUT under Cloudflare's 100 MB limit.
    const first = Buffer.alloc(3 * 1024 * 1024, 5);
    const rest = Buffer.alloc(2 * 1024 * 1024 + 17, 6);
    const whole = Buffer.concat([first, rest]);
    const digest = createHash("sha256").update(whole).digest("hex");
    const path = "/api/uploads/sessions/ups_0123456789abcdef0123456789abcdef/parts/0";
    let gotFirst;
    const firstSeen = new Promise((r) => { gotFirst = r; });
    laptop.handlers.set(`PUT ${path}`, (req, res, record) => {
      const hash = createHash("sha256");
      let n = 0;
      req.on("data", (c) => { hash.update(c); n += c.length; if (n >= first.length) gotFirst(); });
      req.on("end", () => {
        record.got = { n, sha: hash.digest("hex") };
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ n: 0, sha256: record.got.sha }));
      });
    });
    laptop.requests.length = 0;
    const result = await withTimeout(new Promise((resolve, reject) => {
      const req = http.request(`${base}${path}?trace=1`, {
        method: "PUT",
        headers: { "Content-Type": "application/octet-stream", "Content-Length": String(whole.length),
          "X-Part-SHA256": digest, "X-CSRF-Token": "t", Cookie: "sid=s; csrf=t", "CF-Connecting-IP": "203.0.113.7" },
      }, (res) => {
        let body = "";
        res.on("data", (c) => { body += c; });
        res.on("end", () => resolve({ status: res.statusCode, body: JSON.parse(body) }));
      });
      req.on("error", reject);
      req.write(first);
      firstSeen.then(() => req.end(rest));
    }), 15000, "streamed part (a buffering hop deadlocks here)");
    laptop.handlers.delete(`PUT ${path}`);
    const r = laptop.requests.at(-1);
    assert.equal(r.method, "PUT");
    assert.equal(r.url, `${path}?trace=1`);
    assert.equal(r.headers["x-part-sha256"], digest);
    assert.equal(r.headers["x-csrf-token"], "t");
    assert.equal(r.headers.cookie, "sid=s; csrf=t");
    assert.deepEqual(r.got, { n: whole.length, sha: digest }, "every byte, unchanged");
    if (r.headers["content-length"] !== undefined) assert.equal(r.headers["content-length"], String(whole.length));
    assert.equal(result.status, 200);
    assert.equal(result.body.sha256, digest);
  });

  test("Range passes through for video seeking", async () => {
    laptop.handlers.set("GET /api/clips/c2/video", (req, res, record) => {
      record.range = req.headers.range;
      res.writeHead(206, { "Content-Type": "video/mp4", "Accept-Ranges": "bytes", "Content-Range": "bytes 100-199/5000", "Content-Length": "100" });
      res.end(Buffer.alloc(100, 3));
    });
    const res = await get("/api/clips/c2/video", { headers: { Range: "bytes=100-199" } });
    laptop.handlers.delete("GET /api/clips/c2/video");
    assert.equal(res.status, 206);
    assert.equal(res.headers.get("content-range"), "bytes 100-199/5000");
    assert.equal((await res.arrayBuffer()).byteLength, 100);
    assert.equal(laptop.requests.at(-1).range, "bytes=100-199");
  });
});

// ---- offline --------------------------------------------------------------------------------------------
describe("offline", () => {
  const OFFLINE_JSON = { error: "studio_offline", message: "The studio is offline right now. Try again in a few minutes." };

  for (const [label, name] of [["the laptop is off (the Worker answers)", "pages-offline"],
    ["the Worker is not bound (the Pages project answers)", "pages-unbound"]]) {
    test(`${label}: browsers get the branded page, API clients the JSON envelope`, async () => {
      const w = await site(name);
      const page = await w.fetch(`${PUBLIC}/app`, { headers: BROWSER });
      assert.equal(page.status, 503);
      assert.equal(page.headers.get("retry-after"), "60");
      assert.equal(page.headers.get("cache-control"), "no-store");
      const csp = page.headers.get("content-security-policy");
      assert.match(csp, /^default-src 'none'/);
      assert.doesNotMatch(csp, GA_CLARITY);
      const html = await page.text();
      assert.match(html, /The studio is offline/);
      assert.match(html, /http-equiv="refresh"/);
      assert.ok(html.includes(`href="${SITE_ORIGIN}"`), "links home to the marketing site");
      for (const [method, path] of [["GET", "/api/me"], ["POST", "/api/v1/jobs"], ["POST", "/mcp"], ["GET", "/files/clips/c1/video"]]) {
        const res = await w.fetch(`${PUBLIC}${path}`, { method, headers: BROWSER, body: method === "POST" ? "{}" : undefined });
        assert.equal(res.status, 503, path);
        assert.deepEqual(await res.json(), OFFLINE_JSON, path);
      }
      const head = await w.fetch(`${PUBLIC}/app`, { method: "HEAD", headers: BROWSER });
      assert.equal(head.status, 503);
      assert.equal((await head.arrayBuffer()).byteLength, 0);
    });
  }

  test("the Worker crashing: the app origin answers with its own error page", async () => {
    const w = await site("pages-broken");
    const page = await w.fetch(`${PUBLIC}/app`, { headers: BROWSER });
    assert.equal(page.status, 503);
    assert.match(await page.text(), /Something went wrong on our side/);
    const api = await w.fetch(`${PUBLIC}/api/me`, { headers: BROWSER });
    assert.equal((await api.json()).error, "edge_error");
  });

  test("Buy Me a Coffee deliveries to the app origin are stored while the laptop is off", async () => {
    const body = JSON.stringify({ type: "donation.created", live_mode: true, attempt: 1, created: Math.floor(Date.now() / 1000),
      event_id: 4242, data: { id: 4242, supporter_email: "fan@example.com", amount: 99 } });
    const sig = createHmac("sha256", BMC_SECRET).update(body).digest("hex");
    const w = await site("pages-offline");
    const res = await w.fetch(`${PUBLIC}/webhooks/bmc`, { method: "POST", body,
      headers: { "Content-Type": "application/json", "x-signature-sha256": sig, "CF-Connecting-IP": "203.0.113.50" } });
    assert.equal(res.status, 200);
    assert.equal((await res.json()).stored, true);
    const pull = await w.fetch(`${PUBLIC}/_relay/bmc/events`, { headers: { Authorization: `Bearer ${RELAY_TOKEN}` } });
    const events = (await pull.json()).events;
    assert.equal(events.length, 1);
    assert.equal(Buffer.from(events[0].body_b64, "base64").toString(), body); // byte-exact through both hops
  });
});
