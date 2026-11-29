// The app's own address on the real runtime: the app Pages project (pages/, its functions bundled by
// `wrangler pages functions build`, nothing uploaded) and this Worker (the `wrangler deploy --dry-run` bundle from
// helpers.mjs), in ONE Miniflare instance (one workerd process):
//
//   test -> "app-pages" (pages/functions)  --APP service binding-->  "doomscroller-app-edge" (src/, relay D1)
//        --STUDIO (stands in for Workers VPC)-->  a Node HTTP server, or the real app
//
// STUDIO is a service binding to a real HTTP address, so streaming is real; a closed port makes env.STUDIO.fetch()
// reject, the same signal Workers VPC gives when the laptop cannot be reached.
import { readFileSync } from "node:fs";
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { join } from "node:path";
import { Miniflare, convertV4MiniflareOptions } from "miniflare";

import { BMC_SECRET, EDGE_SECRET, RELAY_TOKEN, bundle } from "./helpers.mjs";

export const APP_ORIGIN = "https://doomscroller-app.pages.dev";
export const SITE_ORIGIN = "https://doomscroller-studio.pages.dev";
export { BMC_SECRET, EDGE_SECRET, RELAY_TOKEN };

const EDGE_APP = fileURLToPath(new URL("..", import.meta.url));
export const REPO = join(EDGE_APP, "..");
const WRANGLER = join(EDGE_APP, "node_modules", "wrangler", "bin", "wrangler.js");
const PAGES_OUT = join(EDGE_APP, ".wrangler", "test-pages");
const WORKER_BUNDLE = join(EDGE_APP, ".wrangler", "test-bundle", "index.js");
const COMPAT = "2026-11-01";

let built = false;
function build() {
  if (built) return;
  bundle();
  const out = spawnSync(process.execPath, [WRANGLER, "pages", "functions", "build", "functions", "--outdir", PAGES_OUT,
    "--compatibility-date", COMPAT], {
    cwd: join(EDGE_APP, "pages"), encoding: "utf8", env: { ...process.env, WRANGLER_SEND_METRICS: "false", CI: "true" },
  });
  if (out.status !== 0) throw new Error(`wrangler pages functions build failed:\n${out.stdout}\n${out.stderr}`);
  built = true;
}

function pagesWorker(name, appService) {
  return {
    name, modules: true, scriptPath: join(PAGES_OUT, "index.js"), compatibilityDate: COMPAT,
    bindings: { BRAND_NAME: "doomscroller", SITE_URL: SITE_ORIGIN },
    ...(appService ? { serviceBindings: { APP: appService } } : {}),
  };
}

function appWorker(name, studioPort, bindings = {}) {
  return {
    name, modules: true, scriptPath: WORKER_BUNDLE, compatibilityDate: COMPAT,
    bindings: {
      EDGE_SECRET, BMC_WEBHOOK_SECRET: BMC_SECRET, RELAY_TOKEN, BRAND_NAME: "doomscroller", PUBLIC_SITE_URL: SITE_ORIGIN,
      UPSTREAM_HEADERS_TIMEOUT_MS: "1500", BMC_MAX_EVENT_AGE_HOURS: "72", RELAY_RETENTION_DAYS: "90", ...bindings,
    },
    d1Databases: { DB: `relay-${name}` },
    serviceBindings: { STUDIO: { external: { address: `127.0.0.1:${studioPort}`, http: {} } } },
  };
}

async function migrate(mf, worker) {
  const db = await mf.getD1Database("DB", worker);
  const sql = readFileSync(join(EDGE_APP, "migrations", "0001_bmc_relay.sql"), "utf8").replace(/--[^\n]*/g, "");
  for (const stmt of sql.split(";").map((s) => s.trim()).filter(Boolean)) await db.prepare(stmt).run();
}

// "app-pages" -> Worker -> laptopPort, plus optional variants for the failure paths:
//   offlinePort: "pages-offline" -> "app-offline" whose laptop is a closed port
//   noBinding:   "pages-unbound" with no APP binding (the Worker not deployed, or the binding missing)
//   broken:      "pages-broken" whose Worker throws on every request (a crash, or a limit hit, on Cloudflare)
//   appBindings: overrides for the Worker's vars (e.g. the production UPSTREAM_HEADERS_TIMEOUT_MS for the real app)
export async function makeAppSite({ laptopPort, offlinePort, noBinding = false, broken = false, appBindings = {} }) {
  build();
  const workers = [pagesWorker("app-pages", "doomscroller-app-edge"), appWorker("doomscroller-app-edge", laptopPort, appBindings)];
  if (offlinePort) workers.push(pagesWorker("pages-offline", "app-offline"), appWorker("app-offline", offlinePort));
  if (noBinding) workers.push(pagesWorker("pages-unbound", null));
  if (broken) {
    workers.push(pagesWorker("pages-broken", "app-broken"), {
      name: "app-broken", modules: true, compatibilityDate: COMPAT,
      script: 'export default { async fetch() { throw new Error("worker crashed"); } };',
    });
  }
  // upstream: plain HTTP requests to the Miniflare port arrive with the app origin as their URL, as on Cloudflare.
  const mf = new Miniflare(convertV4MiniflareOptions({ upstream: APP_ORIGIN, workers }));
  const base = (await mf.ready).toString().replace(/\/$/, "");
  for (const w of workers) if (w.d1Databases) await migrate(mf, w.name);
  return { mf, base, site: (name) => mf.getWorker(name) };
}
