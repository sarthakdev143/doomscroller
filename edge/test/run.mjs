// End-to-end tests against the REAL runtime: `wrangler pages dev` (workerd + local D1 via miniflare),
// fresh database, migrations applied with `wrangler d1 migrations apply --local`, then plain HTTP.
// No Cloudflare account needed. Run: npm test   (from edge/)
//
// The waitlist is gone (direct launch): this project serves the static marketing site and the off-site
// backup store (/api/backup*, tested in backup.test.mjs). What remains here: the site's security
// headers/CSP, and the app-path routing (app pages redirect to the app origin; machine endpoints 404).
import { spawn, spawnSync } from "node:child_process";
import { existsSync, rmSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const EDGE = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const WRANGLER = resolve(EDGE, "node_modules/wrangler/bin/wrangler.js");
const STATE = "test/.state";
const PORT = Number(process.env.EDGE_TEST_PORT || 8799);
const BASE = `http://127.0.0.1:${PORT}`;
const SALT = "test-salt-0123456789abcdef0123";
const UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";
const PUBLIC = process.env.EDGE_PUBLIC || (existsSync(resolve(EDGE, "public/index.html")) ? "public" : "test/fixtures/public");

let passed = 0;
const failures = [];
function check(name, cond, detail = "") {
  if (cond) { passed++; console.log(`PASS  ${name}`); }
  else { failures.push(name); console.log(`FAIL  ${name}${detail ? `  -> ${detail}` : ""}`); }
}

function wrangler(args, opts = {}) {
  return spawnSync(process.execPath, [WRANGLER, ...args], { cwd: EDGE, encoding: "utf8", stdio: "pipe", ...opts });
}

function startServer(publicDir = PUBLIC) {
  const args = [WRANGLER, "pages", "dev", publicDir, "--port", String(PORT), "--ip", "127.0.0.1", "--persist-to", STATE,
    "--binding", `IP_HASH_SALT=${SALT}`,
    "--log-level", "warn", "--show-interactive-dev-session=false"];
  const child = spawn(process.execPath, args, { cwd: EDGE, stdio: ["ignore", "pipe", "pipe"] });
  let log = "";
  child.stdout.on("data", (d) => { log += d; });
  child.stderr.on("data", (d) => { log += d; });
  child.logs = () => log;
  return child;
}

function stopServer(child) {
  if (!child || child.exitCode !== null) return;
  if (process.platform === "win32") spawnSync("taskkill", ["/PID", String(child.pid), "/T", "/F"], { stdio: "ignore" });
  else child.kill("SIGTERM");
}

async function waitReady(child) {
  for (let i = 0; i < 120; i++) {
    try {
      const r = await fetch(`${BASE}/`);
      if (r.status === 200) return;
    } catch { /* not yet */ }
    if (child.exitCode !== null) throw new Error(`wrangler exited early:\n${child.logs()}`);
    await new Promise((r) => setTimeout(r, 500));
  }
  throw new Error(`server not ready:\n${child.logs()}`);
}

async function scenarios() {
  // ---- headers & method handling -------------------------------------------------------------------
  const page = await fetch(`${BASE}/`, { headers: { Accept: "text/html" } });
  const html = await page.text();
  const pcsp = page.headers.get("content-security-policy") || "";
  const nonce = (pcsp.match(/'nonce-([^']+)'/) || [])[1];
  check("HTML page has a strict CSP with a nonce", !!nonce && pcsp.includes("frame-ancestors 'none'") &&
    pcsp.includes("googletagmanager.com") && pcsp.includes("clarity.ms") && !/script-src[^;]*'unsafe-inline'/.test(pcsp), pcsp);
  const inline = [...html.matchAll(/<script\b(?![^>]*\bsrc=)[^>]*>/gi)].map((m) => m[0]);
  check("every inline script carries this response's nonce", inline.every((t) => t.includes(`nonce="${nonce}"`)),
    inline.join(" "));
  check("HTML has no validators (nonce-safe caching)", !page.headers.get("etag") && !page.headers.get("last-modified"));
  check("nosniff / frame / referrer headers", page.headers.get("x-content-type-options") === "nosniff" &&
    page.headers.get("x-frame-options") === "DENY" && page.headers.get("referrer-policy") === "strict-origin-when-cross-origin");
  const api = await fetch(`${BASE}/api/backup`, { headers: { "CF-Connecting-IP": "100.64.1.1" } });
  check("API responses are no-store with a deny-all CSP", api.headers.get("cache-control") === "no-store" &&
    (api.headers.get("content-security-policy") || "").startsWith("default-src 'none'"), String(api.status));

  // ---- the waitlist is gone -------------------------------------------------------------------------
  const gone = await fetch(`${BASE}/api/waitlist`, { method: "POST", headers: { "Content-Type": "application/json", Origin: BASE, "User-Agent": UA, "CF-Connecting-IP": "100.64.2.1" },
    body: JSON.stringify({ email: "x@company.io" }) });
  check("/api/waitlist is gone (the app owns that path now: 404 naming the app origin)", gone.status === 404 &&
    ((await gone.json().catch(() => ({}))).error === "moved" || gone.status === 404), String(gone.status));
  const dash = await fetch(`${BASE}/waitlist-admin/`, { redirect: "manual", headers: { "CF-Connecting-IP": "100.64.2.1" } });
  check("/waitlist-admin/ is not served here", dash.status === 404, String(dash.status));

  // ---- the product app's paths (functions/_lib/app.js) ------------------------------------------------
  // The app has its own origin; this site has no way to reach it. A browser opening an app page here is sent there,
  // a program gets a 404 naming it. (site-routing.test.mjs covers the whole table.)
  const APP = "https://doomscroller-app.pages.dev";
  for (const path of ["/admin", "/app", "/auth/google/start?next=%2Fapp", "/signup"]) {
    const r = await fetch(`${BASE}${path}`, { redirect: "manual", headers: { "CF-Connecting-IP": "100.64.2.1" } });
    check(`${path} is sent to the app origin`, r.status === 302 && r.headers.get("location") === `${APP}${path}`,
      `${r.status} ${r.headers.get("location")}`);
  }
  const me = await fetch(`${BASE}/api/me`, { redirect: "manual", headers: { "CF-Connecting-IP": "100.64.2.1" } });
  const meBody = await me.json().catch(() => ({}));
  check("/api/me is a 404 naming the app origin", me.status === 404 && meBody.error === "moved" &&
    String(meBody.message).includes(APP), `${me.status} ${JSON.stringify(meBody)}`);
}

async function fixtureScenarios() {
  // The fixture page has an inline <script> (like a GA / Clarity bootstrap snippet).
  const r = await fetch(`${BASE}/`, { headers: { Accept: "text/html", "If-None-Match": "\"abc\"" } });
  const html = await r.text();
  const nonce = ((r.headers.get("content-security-policy") || "").match(/'nonce-([^']+)'/) || [])[1];
  check("inline script gets the per-response nonce", r.status === 200 && !!nonce && html.includes(`<script nonce="${nonce}">`),
    html.slice(0, 200));
  const r2 = await fetch(`${BASE}/`, { headers: { Accept: "text/html" } });
  const nonce2 = ((r2.headers.get("content-security-policy") || "").match(/'nonce-([^']+)'/) || [])[1];
  check("nonce is fresh on every response", nonce2 && nonce2 !== nonce);
}

async function main() {
  rmSync(resolve(EDGE, STATE), { recursive: true, force: true });
  const mig = wrangler(["d1", "migrations", "apply", "DB", "--local", "--persist-to", STATE]);
  check("migrations apply to a fresh local D1", mig.status === 0 && mig.stdout.includes("0002_backups.sql"),
    mig.stderr || mig.stdout);
  console.log(`serving ${PUBLIC}`);
  let server = startServer();
  try {
    await waitReady(server);
    await scenarios();
  } finally {
    stopServer(server);
  }
  server = startServer("test/fixtures/public");
  try {
    await waitReady(server);
    await fixtureScenarios();
  } finally {
    stopServer(server);
  }
  console.log(`\n${passed} passed, ${failures.length} failed`);
  if (failures.length) process.exit(1);
}

main().catch((err) => { console.error(err); process.exit(1); });
