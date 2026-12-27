// The marketing site, https://doomscroller-studio.pages.dev, after the app moved to its own origin
// (edge-app/pages/, https://doomscroller-app.pages.dev). This project serves the static site and the backup
// store, and nothing of the app: browsers asking for an app page are sent to the app origin, programs get a 404
// naming it. Runs this project's Functions bundle with public/ as its assets on the real runtime (site-helpers.mjs).
//
// Run: npm test   (from edge/; this file alone: node --test test/site-routing.test.mjs)
import { after, before, describe, test } from "node:test";
import assert from "node:assert/strict";
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { APP_ORIGIN, isAppPath, isMachinePath, routePath } from "../functions/_lib/app.js";
import { PUBLIC_DIR, REPO, SITE, makeSite, run } from "./site-helpers.mjs";
import sitePages from "../../saas/web/site_pages.json" with { type: "json" };

const BROWSER = { Accept: "text/html,application/xhtml+xml", "CF-Connecting-IP": "203.0.113.7" };
let mf;
const get = (path, init = {}) => mf.dispatchFetch(`${SITE}${path}`, { redirect: "manual", ...init, headers: { ...BROWSER, ...(init.headers || {}) } });

before(async () => { mf = await makeSite(); });
after(async () => { if (mf) await mf.dispose(); });

// ---- the route table ---------------------------------------------------------------------------------
const APP_PATHS = ["/app", "/app/", "/app/new", "/app/clips/c1/edit", "/login", "/signup", "/logout", "/settings", "/settings/x",
  "/admin", "/admin/", "/admin/users", "/admin/api/live", "/admin-static/admin.css", "/auth/google/start",
  "/auth/google/callback", "/auth/logout", "/api/me", "/api/jobs", "/api/v1/jobs", "/api/v1/clips/c1", "/api/t",
  "/api/consent", "/api/billing/catalog", "/mcp", "/mcp/", "/files/clips/c1/video", "/webhooks/bmc", "/webhooks/stripe",
  "/_relay", "/_relay/bmc/events", "/_render/v1/ping", "/_render/v1/jobs/j1/spec", "/billing/return", "/verify-email", "/forgot", "/reset/tok", "/ts/t.js",
  "/%61pp", "//app", "/api/backupx"];
const SITE_PATHS = ["/", "/pricing", "/pricing/", "/privacy/", "/terms/", "/refunds/", "/cookies/",
  "/static/css/base.css", "/static/js/site.js", "/favicon.ico", "/og.png", "/robots.txt", "/sitemap.xml",
  "/site.webmanifest",
  "/api/backup", "/api/backup/", "/api/backup/saas-1/0", "/api/backup/saas-1/complete",
  "/apple-touch-icon.png", "/application", "/administrator", "/apis",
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
    // S2: the export's bookkeeping manifests are not excluded, so the middleware can answer them with 404.
    for (const p of ["/.static-export.json", "/.sitemap-lastmod.json"]) assert.equal(runsFunctions(p), true, p);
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

  test("the export's bookkeeping manifests are hidden even when the files sit in public/ (S2)", async (t) => {
    const dir = mkdtempSync(join(tmpdir(), "site-manifests-"));
    t.after(() => rmSync(dir, { recursive: true, force: true }));
    writeFileSync(join(dir, "index.html"), "<!doctype html><title>home</title><p>home</p>");
    writeFileSync(join(dir, ".static-export.json"), '["index.html","secret-bookkeeping"]');
    writeFileSync(join(dir, ".sitemap-lastmod.json"), '{"secret-bookkeeping":"value"}');
    const site = await makeSite({ publicDir: dir });
    t.after(() => site.dispose());
    for (const p of ["/.static-export.json", "/.sitemap-lastmod.json"]) {
      const r = await site.dispatchFetch(`${SITE}${p}`, { headers: BROWSER });
      assert.equal(r.status, 404, p);
      assert.equal((await r.text()).includes("secret-bookkeeping"), false, p);
    }
    const home = await site.dispatchFetch(`${SITE}/`, { headers: BROWSER });
    assert.equal(home.status, 200);
    await home.arrayBuffer();
  });

  test("an app page a browser opens here is sent to the same path and query on the app origin (302)", async () => {
    for (const p of ["/app", "/app/new?tab=2", "/login?next=%2Fapp", "/signup", "/auth/google/start?next=/app",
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

  // Every deployment also answers on <id>.doomscroller-studio.pages.dev for as long as it exists, outside a
  // Cloudflare Access application on the configured host. None of them may serve anything.
  test("a deployment's own address and branch aliases send everything to the configured address", async (t) => {
    const hosts = await makeSite({ asSent: true });
    t.after(() => hosts.dispose());
    for (const [method, url, location] of [
      ["GET", "https://f8f8609a.doomscroller-studio.pages.dev/pricing/", `${SITE}/pricing/`],
      ["GET", "https://f8f8609a.doomscroller-studio.pages.dev/api/backup", `${SITE}/api/backup`],
      ["HEAD", "https://main.doomscroller-studio.pages.dev/pricing", `${SITE}/pricing`],
      ["GET", "https://preview-x.doomscroller-studio.pages.dev/?ref=abc23456", `${SITE}/?ref=abc23456`],
      ["GET", "https://bb290a74.doomscroller-studio.pages.dev/api/backup", `${SITE}/api/backup`],
      ["POST", "https://bb290a74.doomscroller-studio.pages.dev/api/backup", `${SITE}/api/backup`],
      // The configured host with a trailing dot is the same project but another origin and Access hostname.
      ["GET", "https://doomscroller-studio.pages.dev./pricing/", `${SITE}/pricing/`],
      ["GET", "https://f8f8609a.doomscroller-studio.pages.dev../api/backup", `${SITE}/api/backup`],
    ]) {
      const auth = { Authorization: `Basic ${Buffer.from("admin:some-password").toString("base64")}` };
      const r = await hosts.dispatchFetch(url, { method, redirect: "manual", headers: { ...BROWSER, ...auth },
        body: method === "POST" ? "{}" : undefined });
      assert.equal(r.status, 307, `${method} ${url}`);
      assert.equal(r.headers.get("location"), location, `${method} ${url}`);
      assert.equal(r.headers.get("www-authenticate"), null, `${method} ${url}`);
      assert.equal(r.headers.get("cache-control"), "no-store");
      assert.equal((await r.text()).includes("@"), false, `${method} ${url}: an alias serves nothing`);
    }
    // The configured host itself and local development are served as before.
    for (const url of [`${SITE}/`, "http://127.0.0.1:8788/", "http://localhost:8788/pricing/"]) {
      const r = await hosts.dispatchFetch(url, { redirect: "manual", headers: BROWSER });
      assert.equal(r.status, 200, url);
      await r.arrayBuffer();
    }
  });

});
