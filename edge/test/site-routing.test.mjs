// The marketing site, https://doomscroller-studio.pages.dev, after the app moved to its own origin
// (edge-app/pages/, https://doomscroller-app.pages.dev). This project serves the static site, the waitlist and its
// dashboard, and nothing of the app: browsers asking for an app page are sent to the app origin, programs get a 404
// naming it. Runs this project's Functions bundle with public/ as its assets on the real runtime (site-helpers.mjs).
//
// Run: npm test   (from edge/; this file alone: node --test test/site-routing.test.mjs)
import { after, before, describe, test } from "node:test";
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";

import { APP_ORIGIN, isAppPath, isMachinePath, routePath } from "../functions/_lib/app.js";
import { scriptRead } from "../functions/_lib/admin.js";
import { ADMIN_ON, ADMIN_PASSWORD, PUBLIC_DIR, REPO, SITE, makeSite, run } from "./site-helpers.mjs";
import sitePages from "../../saas/web/site_pages.json" with { type: "json" };

const BROWSER = { Accept: "text/html,application/xhtml+xml", "CF-Connecting-IP": "203.0.113.7" };
let mf;
const get = (path, init = {}) => mf.dispatchFetch(`${SITE}${path}`, { redirect: "manual", ...init, headers: { ...BROWSER, ...(init.headers || {}) } });

// The Basic-auth dashboard is off in production (wrangler.toml); these tests cover it switched on.
before(async () => { mf = await makeSite({ bindings: ADMIN_ON }); });
after(async () => { if (mf) await mf.dispose(); });

// ---- the route table ---------------------------------------------------------------------------------
const APP_PATHS = ["/app", "/app/", "/app/new", "/app/clips/c1/edit", "/login", "/signup", "/logout", "/settings", "/settings/x",
  "/admin", "/admin/", "/admin/users", "/admin/api/live", "/admin-static/admin.css", "/auth/google/start",
  "/auth/google/callback", "/auth/logout", "/api/me", "/api/jobs", "/api/v1/jobs", "/api/v1/clips/c1", "/api/t",
  "/api/consent", "/api/billing/catalog", "/mcp", "/mcp/", "/files/clips/c1/video", "/webhooks/bmc", "/webhooks/stripe",
  "/_relay", "/_relay/bmc/events", "/_render/v1/ping", "/_render/v1/jobs/j1/spec", "/billing/return", "/verify-email", "/forgot", "/reset/tok", "/ts/t.js",
  "/waitlist/confirm/tok", "/%61pp", "//app", "/api/waitlistx", "/api/backupx"];
const SITE_PATHS = ["/", "/pricing", "/pricing/", "/privacy/", "/terms/", "/refunds/", "/cookies/", "/waitlist/thanks/",
  "/static/css/base.css", "/static/js/site.js", "/favicon.ico", "/og.png", "/robots.txt", "/sitemap.xml",
  "/site.webmanifest", "/api/waitlist", "/api/waitlist/", "/api/waitlist/me", "/api/waitlist/sync", "/api/waitlist/status",
  "/api/backup", "/api/backup/", "/api/backup/saas-1/0", "/api/backup/saas-1/complete", "/waitlist-admin", "/waitlist-admin/",
  "/waitlist-admin/export.csv", "/waitlist%2Dadmin/", "/apple-touch-icon.png", "/application", "/administrator", "/apis",
  "/no-such-page"];

describe("route table", () => {
  test("app paths are recognised, everything else stays on the site", () => {
    for (const p of APP_PATHS) assert.equal(isAppPath(routePath(p)), true, p);
    for (const p of SITE_PATHS) assert.equal(isAppPath(routePath(p)), false, p);
    for (const p of ["/api/me", "/api/v1/jobs", "/mcp", "/mcp/", "/webhooks/bmc", "/_relay/bmc/events", "/_render/v1/ping"]) assert.equal(isMachinePath(routePath(p)), true, p);
    for (const p of ["/app", "/login", "/auth/google/start", "/admin", "/files/clips/c1/video"]) assert.equal(isMachinePath(routePath(p)), false, p);
  });

  test("this project has no binding to the app, and the app origin is the configured one", () => {
    const toml = readFileSync(join(REPO, "edge", "wrangler.toml"), "utf8");
    assert.doesNotMatch(toml, /^\s*\[\[services\]\]/m);
    assert.equal(APP_ORIGIN, "https://doomscroller-app.pages.dev");
  });

  // public/_routes.json decides which requests run Functions at all (exclude beats include, `*` spans segments:
  // https://developers.cloudflare.com/pages/functions/routing/). An app path excluded there would be a static 404
  // instead of a redirect to the app.
  test("public/_routes.json lets every app path reach the redirect", () => {
    const routes = JSON.parse(readFileSync(join(PUBLIC_DIR, "_routes.json"), "utf8"));
    const re = (rule) => new RegExp(`^${rule.split("*").map((s) => s.replace(/[.+?^${}()|[\]\\]/g, "\\$&")).join(".*")}$`);
    const runsFunctions = (p) => routes.include.some((r) => re(r).test(p)) && !routes.exclude.some((r) => re(r).test(p));
    for (const p of APP_PATHS.filter((x) => !x.includes("%") && !x.startsWith("//"))) assert.equal(runsFunctions(p), true, p);
  });

  // Every route the FastAPI app serves is either recognised here (so an old link is redirected, not a silent 404) or
  // deliberately the marketing site's own page.
  const PY = [join(REPO, ".venv-saas", "Scripts", "python.exe"), join(REPO, ".venv-saas", "bin", "python")].find(existsSync);
  test("every route of saas.main:app is an app path here or deliberately the site's", { skip: PY ? false : "no .venv-saas in the repo" }, async () => {
    const STATIC_ON_PURPOSE = new Set([
      ...sitePages.pages,   // the marketing site's pages (saas/web/site_pages.json), exported to public/
      "/favicon.ico", "/site.webmanifest", "/robots.txt", "/sitemap.xml", "/og.png",   // and its files
      "/static",            // the site's own CSS/JS/fonts (the app's pages load theirs from the app origin)
      "/styleguide",        // a design reference page for local work, not part of the product
      "/api/waitlist", "/api/waitlist/me",  // the live waitlist is this project's Functions + D1
    ]);
    // A Mount (StaticFiles) is a prefix: "/ts" serves /ts/t.js, so it is checked as "/ts/x".
    const script = "import json; from starlette.routing import Mount; from saas.main import app; " +
      "print(json.dumps(sorted({r.path + ('/x' if isinstance(r, Mount) else '') for r in app.routes if getattr(r, 'path', '')})))";
    // Async: a blocking spawn would stall the event loop long enough for Miniflare's connection to be reset.
    const out = await run(PY, ["-c", script], {
      cwd: REPO,
      env: { ...process.env, DOOMSCROLLER_ENV_FILE: "", SAAS_ENV_FILE: "", SAAS_ENV: "prod", SAAS_DATABASE_URL: "sqlite://",
        SAAS_SECRET_KEY: "route-dump-secret-key-not-for-production-0123456789" },
    });
    assert.equal(out.status, 0, out.stderr);
    const paths = JSON.parse(out.stdout.trim().split("\n").pop()).filter(Boolean);
    assert.ok(paths.includes("/app") && paths.includes("/mcp"), paths.join(" "));
    const unrouted = paths.filter((p) => !STATIC_ON_PURPOSE.has(p.replace(/\/x$/, "")) &&
      !isAppPath(routePath(p.replace(/\{[^}]+\}/g, "x"))));
    assert.deepEqual(unrouted, [], `app routes the site neither redirects nor serves: ${unrouted.join(", ")}`);
  });
});

// ---- on the real runtime -------------------------------------------------------------------------------
describe("the marketing site on the real runtime", () => {
  test("site pages and files are served by Pages with the site's CSP", async () => {
    const page = await get("/");
    assert.equal(page.status, 200);
    assert.match(page.headers.get("content-security-policy") || "", /'nonce-[^']+'/);
    await page.arrayBuffer();
    for (const p of ["/pricing/", "/static/css/base.css", "/robots.txt"]) {
      const r = await get(p);
      assert.equal(r.status, 200, p);
      await r.arrayBuffer();
    }
    const missing = await get("/no-such-page");
    assert.equal(missing.status, 404);
    await missing.arrayBuffer();
  });

  test("an app page a browser opens here is sent to the same path and query on the app origin (302)", async () => {
    for (const p of ["/app", "/app/new?tab=2", "/login?next=%2Fapp", "/signup?invite=ABC123", "/auth/google/start?next=/app",
      "/admin/users", "/settings", "/files/clips/c1/video", "/billing/return?payment=p1", "/%61pp"]) {
      for (const method of ["GET", "HEAD"]) {
        const r = await get(p, { method });
        assert.equal(r.status, 302, `${method} ${p}`);
        assert.equal(r.headers.get("location"), `${APP_ORIGIN}${p}`, `${method} ${p}`);
        assert.equal(r.headers.get("cache-control"), "no-store");
        await r.arrayBuffer();
      }
    }
    // A preview deployment of the site sends app pages to the app origin too.
    const preview = await mf.dispatchFetch("https://3f2a91c4.doomscroller-studio.pages.dev/login", { redirect: "manual", headers: BROWSER });
    assert.equal(preview.headers.get("location"), `${APP_ORIGIN}/login`);
    await preview.arrayBuffer();
  });

  test("programs and writes get a 404 naming the app origin, never a redirect", async () => {
    for (const [method, p] of [["GET", "/api/me"], ["GET", "/api/v1/jobs"], ["POST", "/api/v1/jobs"], ["POST", "/mcp"],
      ["GET", "/mcp"], ["POST", "/webhooks/bmc"], ["GET", "/_relay/bmc/events"], ["POST", "/auth/logout"], ["POST", "/app/new"],
      ["DELETE", "/api/keys/k1"]]) {
      const r = await get(p, { method, body: method === "POST" ? "{}" : undefined, headers: { Authorization: "Bearer dsk_live_example" } });
      assert.equal(r.status, 404, `${method} ${p}`);
      assert.equal(r.headers.get("location"), null, `${method} ${p}`);
      const body = await r.json();
      assert.equal(body.error, "moved");
      assert.ok(body.message.includes(APP_ORIGIN), body.message);
    }
  });

  test("the waitlist stays: its Functions and D1 answer", async (t) => {
    const g = await get("/api/waitlist");
    assert.equal(g.status, 405);
    assert.equal((await g.json()).error, "method_not_allowed");
    // No Turnstile secret is bound in tests: on a real host a join now fails closed instead of skipping the check.
    const UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";
    const refused = await mf.dispatchFetch(`${SITE}/api/waitlist`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Origin: SITE, "CF-Connecting-IP": "198.51.100.40", "User-Agent": UA },
      body: JSON.stringify({ email: "routing@company.io", ts: Date.now() - 6000, website: "" }),
    });
    assert.equal(refused.status, 503);
    assert.equal((await refused.json()).error, "misconfigured");
    // Local development (the URL the runtime sees is local) needs no secret, so the form works end to end there.
    const local = await makeSite({ asSent: true });
    t.after(() => local.dispose());
    const ORIGIN = "http://localhost:8788";
    const join = await local.dispatchFetch(`${ORIGIN}/api/waitlist`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Origin: ORIGIN, "CF-Connecting-IP": "198.51.100.41", "User-Agent": UA },
      body: JSON.stringify({ email: "routing@company.io", ts: Date.now() - 6000, website: "" }),
    });
    const joined = await join.json();
    assert.equal(join.status, 200, JSON.stringify(joined));
    const me = await local.dispatchFetch(`${ORIGIN}/api/waitlist/me?code=${joined.referral_code}`);
    assert.equal(me.status, 200);
    assert.equal((await me.json()).position, 1);
  });

  test("the waitlist dashboard lives under /waitlist-admin/ and only challenges there", async () => {
    // Basic credentials cover the directory of the URL that asked for them (RFC 7617 2.2), so the challenge is
    // only ever given under /waitlist-admin/, never on a path whose directory is the whole site.
    for (const [bare, location] of [["/waitlist-admin", "/waitlist-admin/"], ["/waitlist-admin?q=a", "/waitlist-admin/?q=a"],
      ["/Waitlist-admin/", "/waitlist-admin/"]]) {
      const r = await get(bare);
      assert.equal(r.status, 308, bare);
      assert.equal(r.headers.get("location"), location, bare);
      assert.equal(r.headers.get("www-authenticate"), null, bare);
      await r.arrayBuffer();
    }
    // Encoded or doubled spellings: whatever the runtime does with them (here it redirects to the plain path
    // first), none of them is challenged. go-live.md has the same check against Cloudflare Access.
    for (const odd of ["/waitlist%2Dadmin/", "/waitlist%2dadmin", "//waitlist-admin/", "/waitlist-admin//"]) {
      const r = await get(odd);
      assert.equal(r.headers.get("www-authenticate"), null, odd);
      assert.ok(r.status === 404 || (r.status >= 301 && r.status <= 308 && (r.headers.get("location") || "").startsWith("/waitlist-admin")),
        `${odd}: ${r.status} ${r.headers.get("location")}`);
      await r.arrayBuffer();
    }
    const anon = await get("/waitlist-admin/");
    assert.equal(anon.status, 401);
    assert.match(anon.headers.get("www-authenticate") || "", /^Basic/);
    await anon.arrayBuffer();
    // A join without a Turnstile secret is refused now (the test above), so the dashboard's data is seeded.
    const db = await mf.getD1Database("DB", "site");
    await db.prepare("INSERT INTO waitlist (id, email, email_canonical, status, created_at, rank_key, referral_code) " +
      "VALUES ('wl_dashboard00000000001', 'routing@company.io', 'routing@company.io', 'joined', " +
      "'2026-12-01T00:00:00.000Z', 1, 'dashcode1')").run();
    const auth = { Authorization: `Basic ${Buffer.from(`admin:${ADMIN_PASSWORD}`).toString("base64")}`, "CF-Connecting-IP": "198.51.100.41" };
    const dash = await get("/waitlist-admin/", { headers: auth });
    const html = await dash.text();
    assert.equal(dash.status, 200);
    assert.match(html, /routing@company\.io/);
    assert.match(html, /href="\/waitlist-admin\/export\.csv"/);
    assert.match(html, /href="\/waitlist-admin\/"/);
    assert.match(html, /action="\/waitlist-admin\/"/);
    assert.equal(dash.headers.get("cache-control"), "no-store");
    assert.match(dash.headers.get("content-security-policy") || "", /^default-src 'none'/);
    const csv = await get("/waitlist-admin/export.csv", { headers: auth });
    assert.equal(csv.status, 200);
    assert.match(await csv.text(), /routing@company\.io/);
  });

  test("the waitlist reads at most 16 KB of a body, with or without a Content-Length", async () => {
    const big = JSON.stringify({ email: "big@company.io", ts: Date.now() - 6000, website: "", role: "x".repeat(40 * 1024) });
    const chunked = () => new ReadableStream({
      start(c) {
        const bytes = new TextEncoder().encode(big);
        for (let i = 0; i < bytes.length; i += 4096) c.enqueue(bytes.subarray(i, i + 4096));
        c.close();
      },
    });
    for (const [label, body, ip] of [["chunked", chunked(), "198.51.100.70"], ["with a length", big, "198.51.100.71"]]) {
      const r = await mf.dispatchFetch(`${SITE}/api/waitlist`, {
        method: "POST", body, duplex: "half",
        headers: { "Content-Type": "application/json", Origin: SITE, "CF-Connecting-IP": ip,
          "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36" },
      });
      assert.equal(r.status, 413, label);
      assert.equal((await r.json()).error, "payload_too_large", label);
    }
  });

  // Every deployment also answers on <id>.doomscroller-studio.pages.dev for as long as it exists, outside a
  // Cloudflare Access application on the configured host. None of them may serve the dashboard or the waitlist.
  test("a deployment's own address and branch aliases send everything to the configured address", async (t) => {
    const hosts = await makeSite({ asSent: true, bindings: ADMIN_ON });
    t.after(() => hosts.dispose());
    for (const [method, url, location] of [
      ["GET", "https://f8f8609a.doomscroller-studio.pages.dev/waitlist-admin/", `${SITE}/waitlist-admin/`],
      ["GET", "https://f8f8609a.doomscroller-studio.pages.dev/waitlist-admin/export.csv", `${SITE}/waitlist-admin/export.csv`],
      ["HEAD", "https://main.doomscroller-studio.pages.dev/waitlist-admin", `${SITE}/waitlist-admin`],
      ["GET", "https://preview-x.doomscroller-studio.pages.dev/?ref=abc23456", `${SITE}/?ref=abc23456`],
      ["GET", "https://bb290a74.doomscroller-studio.pages.dev/api/waitlist/me?code=abc23456", `${SITE}/api/waitlist/me?code=abc23456`],
      ["POST", "https://bb290a74.doomscroller-studio.pages.dev/api/waitlist", `${SITE}/api/waitlist`],
      // The configured host with a trailing dot is the same project but another origin and Access hostname.
      ["GET", "https://doomscroller-studio.pages.dev./waitlist-admin/", `${SITE}/waitlist-admin/`],
      ["GET", "https://f8f8609a.doomscroller-studio.pages.dev../waitlist-admin/export.csv", `${SITE}/waitlist-admin/export.csv`],
    ]) {
      const auth = { Authorization: `Basic ${Buffer.from(`admin:${ADMIN_PASSWORD}`).toString("base64")}` };
      const r = await hosts.dispatchFetch(url, { method, redirect: "manual", headers: { ...BROWSER, ...auth },
        body: method === "POST" ? "{}" : undefined });
      assert.equal(r.status, 307, `${method} ${url}`);
      assert.equal(r.headers.get("location"), location, `${method} ${url}`);
      assert.equal(r.headers.get("www-authenticate"), null, `${method} ${url}`);
      assert.equal(r.headers.get("cache-control"), "no-store");
      assert.equal((await r.text()).includes("@"), false, `${method} ${url}: nothing from the waitlist`);
    }
    // The configured host itself and local development are served as before.
    for (const url of [`${SITE}/`, "http://127.0.0.1:8788/", "http://localhost:8788/pricing/"]) {
      const r = await hosts.dispatchFetch(url, { redirect: "manual", headers: BROWSER });
      assert.equal(r.status, 200, url);
      await r.arrayBuffer();
    }
    const dash = await hosts.dispatchFetch(`${SITE}/waitlist-admin/`, { redirect: "manual", headers: BROWSER });
    assert.equal(dash.status, 401);
    await dash.arrayBuffer();
  });

  test("only a top-level navigation may read the dashboard: a script on a site page gets nothing", async () => {
    // Fetch Metadata as browsers send it (page scripts cannot set or remove these headers).
    const meta = (site, mode, dest) => new Request(`${SITE}/waitlist-admin/`, {
      headers: { "Sec-Fetch-Site": site, "Sec-Fetch-Mode": mode, "Sec-Fetch-Dest": dest } });
    for (const [site, mode, dest] of [["none", "navigate", "document"], ["same-origin", "navigate", "document"],
      ["cross-site", "navigate", "document"]]) {
      assert.equal(scriptRead(meta(site, mode, dest)), false, `${site} ${mode} ${dest}: the owner opening it`);
    }
    for (const [site, mode, dest] of [["same-origin", "cors", "empty"], ["same-origin", "same-origin", "empty"],
      ["same-origin", "no-cors", "empty"], ["same-origin", "no-cors", "image"], ["same-origin", "no-cors", "script"],
      ["same-origin", "navigate", "iframe"], ["same-origin", "navigate", "frame"], ["same-origin", "no-cors", "style"],
      ["same-origin", "cors", "document"], ["same-origin", "navigate", "empty"]]) {
      assert.equal(scriptRead(meta(site, mode, dest)), true, `${site} ${mode} ${dest}: a script's read`);
    }
    // Programs send no Sec-Fetch-Site (Node's fetch adds only Sec-Fetch-Mode: cors): the password decides.
    assert.equal(scriptRead(new Request(`${SITE}/waitlist-admin/`)), false);
    assert.equal(scriptRead(new Request(`${SITE}/waitlist-admin/`, { headers: { "Sec-Fetch-Mode": "cors" } })), false);

    // On the runtime: fetch("/waitlist-admin/export.csv") from a site page, with the owner's cached password.
    const auth = { Authorization: `Basic ${Buffer.from(`admin:${ADMIN_PASSWORD}`).toString("base64")}`, "CF-Connecting-IP": "198.51.100.60" };
    for (const path of ["/waitlist-admin/", "/waitlist-admin/export.csv", "/waitlist-admin/?q=routing"]) {
      const r = await get(path, { headers: { ...auth, "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Dest": "empty" } });
      const body = await r.text();
      assert.equal(r.status, 403, path);
      assert.equal(r.headers.get("www-authenticate"), null, path);
      assert.doesNotMatch(body, /@/, path);
      assert.equal(r.headers.get("cross-origin-opener-policy"), "same-origin", path);
      assert.equal(r.headers.get("cache-control"), "no-store", path);
    }
    // A refused read is not a failed sign-in: wrong passwords sent that way never lock the owner out.
    const wrong = { Authorization: `Basic ${Buffer.from("admin:wrong-password-guess").toString("base64")}`, "CF-Connecting-IP": "198.51.100.61" };
    for (let i = 0; i < 12; i++) {
      const r = await get("/waitlist-admin/", { headers: { ...wrong, "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Dest": "empty" } });
      assert.equal(r.status, 403);
      await r.arrayBuffer();
    }
    const owner = await get("/waitlist-admin/", { headers: { ...auth, "CF-Connecting-IP": "198.51.100.61" } });
    assert.equal(owner.status, 200);
    await owner.arrayBuffer();

    // Every dashboard response, the challenge included, is cut off from a window a site page opened on it.
    const anon = await get("/waitlist-admin/");
    assert.equal(anon.status, 401);
    assert.equal(anon.headers.get("cross-origin-opener-policy"), "same-origin");
    await anon.arrayBuffer();
    for (const path of ["/waitlist-admin/", "/waitlist-admin/export.csv"]) {
      const r = await get(path, { headers: auth });
      assert.equal(r.status, 200, path);
      assert.equal(r.headers.get("cross-origin-opener-policy"), "same-origin", path);
      assert.equal(r.headers.get("cross-origin-resource-policy"), "same-origin", path);
      await r.arrayBuffer();
    }
    // The marketing pages keep their own, looser policy.
    const page = await get("/");
    assert.equal(page.headers.get("cross-origin-opener-policy"), "same-origin-allow-popups");
    await page.arrayBuffer();
  });
});
