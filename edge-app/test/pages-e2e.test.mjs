// The app origin in front of the REAL product app: the app Pages project (pages/) -> APP binding -> this Worker ->
// saas.main:app under uvicorn from the repo's .venv-saas, in edge mode (SAAS_TRUST_PROXY=edge) with
// SAAS_PUBLIC_URL = https://doomscroller-app.pages.dev, Google sign-in configured with a dummy client, and a
// throwaway SQLite file. Skipped when there is no .venv-saas at the repo root (CI builds one first).
//
// Google itself is never contacted: HTTPS_PROXY points at a closed port, so the app's code exchange fails at once
// with `google_unreachable`. That is the discriminating signal for the cookie round trip: without the g_state cookie
// the callback stops earlier, at `oauth_state_mismatch`.
import { after, before, test } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, rmSync } from "node:fs";
import net from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";

import { APP_ORIGIN as PUBLIC, EDGE_SECRET, REPO, SITE_ORIGIN, makeAppSite } from "./pages-helpers.mjs";

const PY = [join(REPO, ".venv-saas", "Scripts", "python.exe"), join(REPO, ".venv-saas", "bin", "python")].find(existsSync);
const skip = PY ? false : "no .venv-saas in the repo";

async function freePort() {
  const s = net.createServer();
  await new Promise((r) => s.listen(0, "127.0.0.1", r));
  const { port } = s.address();
  await new Promise((r) => s.close(r));
  return port;
}

let app, port, mf, dir;
let logs = "";
before(async () => {
  if (!PY) return;
  port = await freePort();
  const deadProxy = await freePort();
  dir = mkdtempSync(join(tmpdir(), "pages-e2e-"));
  const env = {
    ...process.env,
    DOOMSCROLLER_ENV_FILE: "", SAAS_ENV_FILE: "", SAAS_ENV: "prod", SAAS_ENGINE: "mock",
    SAAS_TRUST_PROXY: "edge", SAAS_EDGE_SECRET: EDGE_SECRET, SAAS_PUBLIC_URL: PUBLIC, SAAS_SITE_URL: SITE_ORIGIN,
    SAAS_DATABASE_URL: `sqlite:///${join(dir, "e2e.db").replace(/\\/g, "/")}`, SAAS_DATA_DIR: join(dir, "data"),
    SAAS_SECRET_KEY: "e2e-secret-key-not-for-production-0123456789", SAAS_HIBP_ENABLED: "false",
    SAAS_TURNSTILE_SECRET_KEY: "", SAAS_SMTP_HOST: "",
    SAAS_GOOGLE_CLIENT_ID: "e2e-client.apps.googleusercontent.com", SAAS_GOOGLE_CLIENT_SECRET: "e2e-client-secret",
    HTTPS_PROXY: `http://127.0.0.1:${deadProxy}`, HTTP_PROXY: `http://127.0.0.1:${deadProxy}`, NO_PROXY: "127.0.0.1,localhost",
  };
  app = spawn(PY, ["-m", "uvicorn", "saas.main:app", "--host", "127.0.0.1", "--port", String(port), "--log-level", "warning"],
    { cwd: REPO, env, stdio: ["ignore", "pipe", "pipe"] });
  app.stdout.on("data", (d) => { logs += d; });
  app.stderr.on("data", (d) => { logs += d; });
  for (let i = 0; ; i++) {
    try {
      await fetch(`http://127.0.0.1:${port}/login`);
      break;
    } catch {
      if (app.exitCode !== null || i > 240) throw new Error(`the app did not start:\n${logs}`);
      await new Promise((r) => setTimeout(r, 500));
    }
  }
  // The production deadline (60 s): a refused connection to the dead proxy can take seconds on Windows.
  ({ mf } = await makeAppSite({ laptopPort: port, appBindings: { UPSTREAM_HEADERS_TIMEOUT_MS: "60000" } }));
});

after(async () => {
  if (mf) await mf.dispose();
  if (app && app.exitCode === null) {
    app.kill();
    await new Promise((r) => app.once("exit", r));
  }
  try {
    if (dir) rmSync(dir, { recursive: true, force: true, maxRetries: 10, retryDelay: 300 });
  } catch {
    // Windows can hold the SQLite file for a moment after the process exits; it is a temp dir.
  }
});

const browser = (ip, extra = {}) => ({ Accept: "text/html,application/xhtml+xml", "CF-Connecting-IP": ip, ...extra });
const visit = (path, init = {}) => mf.dispatchFetch(`${PUBLIC}${path}`, { redirect: "manual", ...init });

test("the raw app refuses anything that did not come through the edge", { skip }, async () => {
  const res = await fetch(`http://127.0.0.1:${port}/api/me`);
  assert.equal(res.status, 403);
  assert.equal((await res.json()).error, "edge_only");
});

test("on the app origin the app accepts the signed visitor and renders its pages", { skip }, async () => {
  const me = await visit("/api/me", { headers: { "CF-Connecting-IP": "203.0.113.70" } });
  assert.equal(me.status, 401, logs); // signed in? no. Refused by the edge gate? also no (that would be 403)
  const login = await visit("/login", { headers: browser("203.0.113.70") });
  assert.equal(login.status, 200);
  assert.match(login.headers.get("content-type"), /text\/html/);
  const csp = login.headers.get("content-security-policy") || "";
  assert.match(csp, /report-uri \/api\/t\/csp/); // the app's own CSP came through, and it allows no analytics host:
  assert.doesNotMatch(csp, /googletagmanager|google-analytics|analytics\.google|clarity\.ms|c\.bing\.com/);
  const html = await login.text();
  assert.doesNotMatch(html, /googletagmanager|clarity\.ms/); // and the page loads no third-party analytics script
});

test("the app origin is the app only: the site's pages go to the site, and search engines are told nothing", { skip }, async () => {
  const home = await visit("/", { headers: browser("203.0.113.73") });
  assert.equal(home.status, 302);
  assert.equal(home.headers.get("location"), `${SITE_ORIGIN}/`);
  const robots = await visit("/robots.txt", { headers: { "CF-Connecting-IP": "203.0.113.73" } });
  assert.equal(await robots.text(), "User-agent: *\nDisallow: /\n");
  const sitemap = await visit("/sitemap.xml", { headers: { "CF-Connecting-IP": "203.0.113.73" } });
  assert.equal(sitemap.status, 404);
  await sitemap.arrayBuffer();
  const login = await (await visit("/login", { headers: browser("203.0.113.73") })).text();
  assert.ok(login.includes(`class="auth__brand" href="${SITE_ORIGIN}/"`), "the sign-in layout's brand links to the site");
  assert.ok(login.includes(`<link rel="canonical" href="${PUBLIC}/login">`));
});

// The app's own static files come from the app, revalidating, so a page never runs against a stale module: the fix for
// a module whose ?v= (the hash of its own file) stays the same while a module it imports changes.
test("the app's static files come from the app itself, with no-cache and a validator", { skip }, async () => {
  const js = await visit("/static/js/app-shell.js?v=0123456789", { headers: { "CF-Connecting-IP": "203.0.113.72" } });
  assert.equal(js.status, 200);
  assert.match(js.headers.get("content-type"), /javascript/);
  assert.equal(js.headers.get("cache-control"), "no-cache");
  const etag = js.headers.get("etag");
  assert.ok(etag, "a validator for the 304");
  await js.arrayBuffer();
  const again = await visit("/static/js/app-shell.js?v=0123456789", { headers: { "CF-Connecting-IP": "203.0.113.72", "If-None-Match": etag } });
  assert.equal(again.status, 304);
});

test("forged X-DS-* headers through both hops never reach the app (it would answer 403 edge_headers)", { skip }, async () => {
  const res = await visit("/api/me", { headers: { "CF-Connecting-IP": "203.0.113.71", "X-DS-Edge-Auth": "forged",
    "X-DS-Client-IP": "1.1.1.1", "X-DS-Client-Sig": "f".repeat(64) } });
  assert.equal(res.status, 401);
});

test("Google sign-in: start sets g_state for /auth/google and sends the browser to Google with our callback", { skip }, async () => {
  const res = await visit("/auth/google/start?next=%2Fapp%2Fnew", { headers: browser("198.51.100.80") });
  assert.equal(res.status, 303, logs);
  const google = new URL(res.headers.get("location"));
  assert.equal(google.origin + google.pathname, "https://accounts.google.com/o/oauth2/v2/auth");
  assert.equal(google.searchParams.get("redirect_uri"), "https://doomscroller-app.pages.dev/auth/google/callback");
  const state = google.searchParams.get("state");
  const cookie = res.headers.getSetCookie().find((c) => c.startsWith("g_state="));
  assert.ok(cookie, res.headers.getSetCookie().join(" | "));
  assert.equal(cookie.split(";")[0], `g_state=${state}`);
  assert.match(cookie, /HttpOnly/i);
  assert.match(cookie, /Path=\/auth\/google/i);
  assert.match(cookie, /SameSite=lax/i);
  assert.match(cookie, /Secure/i); // SAAS_ENV=prod

  // Back from Google WITH the cookie: the state check passes, and only the (blocked) code exchange fails.
  const back = await visit(`/auth/google/callback?state=${encodeURIComponent(state)}&code=4%2F0Ab-e2e`,
    { headers: browser("198.51.100.80", { Cookie: `g_state=${state}` }) });
  assert.equal(back.status, 303);
  assert.equal(new URL(back.headers.get("location"), PUBLIC).searchParams.get("error"), "google_unreachable", back.headers.get("location"));
});

test("Google sign-in: a callback without the g_state cookie is refused as another browser's", { skip }, async () => {
  const start = await visit("/auth/google/start", { headers: browser("198.51.100.81") });
  const state = new URL(start.headers.get("location")).searchParams.get("state");
  const back = await visit(`/auth/google/callback?state=${encodeURIComponent(state)}&code=x`, { headers: browser("198.51.100.81") });
  assert.equal(back.status, 303);
  assert.equal(new URL(back.headers.get("location"), PUBLIC).searchParams.get("error"), "oauth_state_mismatch");
});

test("CSRF: the pages.dev Origin is same-site for the app; another origin is refused", { skip }, async () => {
  const ours = await visit("/api/jobs/estimate", { method: "POST", body: "{}",
    headers: { "CF-Connecting-IP": "198.51.100.82", "Content-Type": "application/json", Origin: PUBLIC } });
  assert.equal(ours.status, 401, await ours.clone().text()); // past the origin check, stopped at sign-in
  const theirs = await visit("/api/jobs/estimate", { method: "POST", body: "{}",
    headers: { "CF-Connecting-IP": "198.51.100.83", "Content-Type": "application/json", Origin: "https://evil.example" } });
  assert.equal(theirs.status, 403);
  assert.equal((await theirs.json()).error, "bad_origin");
});
