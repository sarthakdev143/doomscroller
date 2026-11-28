// Shared by the app-routing test files: the site's Pages Functions and the edge-app Worker, each bundled exactly
// as Cloudflare would build it (`wrangler pages functions build`, `wrangler deploy --dry-run`; nothing is uploaded),
// run together in ONE Miniflare instance (one workerd process) on the real runtime:
//
//   test -> "pages" (functions bundle + public/ as ASSETS + D1)  --APP service binding-->  "doomscroller-app"
//        (edge-app bundle + relay D1)  --STUDIO (stands in for Workers VPC)-->  a Node HTTP server or the real app
//
// The STUDIO binding is a service binding to a real HTTP address, so streaming is real; a closed port makes
// env.STUDIO.fetch() reject, the same signal Workers VPC gives when the laptop cannot be reached.
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { join } from "node:path";
import { Miniflare, convertV4MiniflareOptions } from "miniflare";

export const PUBLIC = "https://doomscroller-studio.pages.dev";
export const EDGE_SECRET = "edge-secret-for-tests-0123456789abcdef";
export const BMC_SECRET = "bmc-signing-secret-for-tests";
export const RELAY_TOKEN = "relay-token-for-tests-0123456789abcdef0123";
export const ADMIN_PASSWORD = "correct-horse-battery-staple";
export const SALT = "test-salt-0123456789abcdef0123";

const EDGE = fileURLToPath(new URL("..", import.meta.url));
export const REPO = join(EDGE, "..");
const EDGE_APP = join(REPO, "edge-app");
const WRANGLER = join(EDGE, "node_modules", "wrangler", "bin", "wrangler.js");
const PAGES_OUT = join(EDGE, ".wrangler", "test-pages");
const APP_OUT = join(EDGE, ".wrangler", "test-app");
export const PUBLIC_DIR = existsSync(join(EDGE, "public", "index.html")) ? join(EDGE, "public") : join(EDGE, "test", "fixtures", "public");
const COMPAT = "2026-11-01";

function run(args, cwd) {
  const out = spawnSync(process.execPath, [WRANGLER, ...args], {
    cwd, encoding: "utf8", env: { ...process.env, WRANGLER_SEND_METRICS: "false", CI: "true" },
  });
  if (out.status !== 0) throw new Error(`wrangler ${args.join(" ")} failed:\n${out.stdout}\n${out.stderr}`);
  return out.stdout;
}

let bundled = false;
export function bundle() {
  if (bundled) return;
  run(["pages", "functions", "build", "functions", "--outdir", PAGES_OUT, "--compatibility-date", COMPAT], EDGE);
  // The edge-app Worker from its own wrangler.toml (also checks this wrangler accepts its [[vpc_services]]).
  const dry = run(["deploy", "--dry-run", "--outdir", APP_OUT], EDGE_APP);
  assert.match(dry, /env\.STUDIO .*VPC Service/);
  bundled = true;
}

// One migration file, statement by statement (comments stripped; no statement here contains a semicolon).
async function migrate(mf, worker, file) {
  const db = await mf.getD1Database("DB", worker);
  const sql = readFileSync(file, "utf8").replace(/--[^\n]*/g, "");
  for (const stmt of sql.split(";").map((s) => s.trim()).filter(Boolean)) await db.prepare(stmt).run();
}

function pagesWorker(name, appService) {
  return {
    name,
    modules: true,
    scriptPath: join(PAGES_OUT, "index.js"),
    compatibilityDate: COMPAT,
    bindings: { PUBLIC_URL: PUBLIC, REFERRAL_BUMP: "5", BRAND_NAME: "doomscroller", IP_HASH_SALT: SALT, ADMIN_PASSWORD },
    d1Databases: { DB: `waitlist-${name}` },
    ...(appService ? { serviceBindings: { APP: appService } } : {}),
    // Pages' asset server: Functions run first (public/_routes.json includes /*), then /foo/ -> foo/index.html
    // and unknown paths -> 404.html, as on Pages.
    assets: {
      directory: PUBLIC_DIR,
      binding: "ASSETS",
      routerConfig: { has_user_worker: true, invoke_user_worker_ahead_of_assets: true },
      assetConfig: { html_handling: "auto-trailing-slash", not_found_handling: "404-page" },
    },
  };
}

function appWorker(name, studioPort, bindings = {}) {
  return {
    name,
    modules: true,
    scriptPath: join(APP_OUT, "index.js"),
    compatibilityDate: COMPAT,
    bindings: {
      EDGE_SECRET, BMC_WEBHOOK_SECRET: BMC_SECRET, RELAY_TOKEN, BRAND_NAME: "doomscroller",
      PUBLIC_SITE_URL: PUBLIC, UPSTREAM_HEADERS_TIMEOUT_MS: "1500", BMC_MAX_EVENT_AGE_HOURS: "72",
      RELAY_RETENTION_DAYS: "90", ...bindings,
    },
    d1Databases: { DB: `relay-${name}` },
    serviceBindings: { STUDIO: { external: { address: `127.0.0.1:${studioPort}`, http: {} } } },
  };
}

// Sites: "pages" (-> Worker -> laptopPort), plus optional variants for the failure paths:
//   offlinePort: "pages-offline" -> "app-offline" whose laptop is a closed port
//   noBinding:   "pages-unbound" with no APP binding at all (the Worker not deployed / binding missing)
//   broken:      "pages-broken" whose Worker throws on every request (a crash, or a limit hit, on Cloudflare)
//   appBindings: overrides for the Worker's vars (e.g. a longer UPSTREAM_HEADERS_TIMEOUT_MS for the real app)
export async function makeSite({ laptopPort, offlinePort, noBinding = false, broken = false, appBindings = {} }) {
  bundle();
  const workers = [pagesWorker("pages", "doomscroller-app"), appWorker("doomscroller-app", laptopPort, appBindings)];
  if (offlinePort) workers.push(pagesWorker("pages-offline", "app-offline"), appWorker("app-offline", offlinePort));
  if (noBinding) workers.push(pagesWorker("pages-unbound", null));
  if (broken) {
    workers.push(pagesWorker("pages-broken", "app-broken"), {
      name: "app-broken", modules: true, compatibilityDate: COMPAT,
      script: 'export default { async fetch() { throw new Error("worker crashed"); } };',
    });
  }
  const mf = new Miniflare(convertV4MiniflareOptions({ upstream: PUBLIC, workers }));
  const base = (await mf.ready).toString().replace(/\/$/, "");
  const edgeMigrations = join(EDGE, "migrations", "0001_waitlist.sql");
  const relayMigrations = join(EDGE_APP, "migrations", "0001_bmc_relay.sql");
  for (const w of workers) {
    if (w.d1Databases) await migrate(mf, w.name, w.name.startsWith("pages") ? edgeMigrations : relayMigrations);
  }
  const site = async (name) => mf.getWorker(name);
  return { mf, base, site };
}
