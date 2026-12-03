// The marketing site on the real runtime, for site-routing.test.mjs: this project's Pages Functions, bundled as
// Cloudflare builds them (`wrangler pages functions build`, nothing uploaded), with public/ as their assets and a
// local D1, in Miniflare. There is deliberately no APP binding: this project cannot reach the app.
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { spawn, spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { join } from "node:path";
import { Miniflare, convertV4MiniflareOptions } from "miniflare";

export const SITE = "https://doomscroller-studio.pages.dev";
export const ADMIN_PASSWORD = "correct-horse-battery-staple";
export const SALT = "test-salt-0123456789abcdef0123";

const EDGE = fileURLToPath(new URL("..", import.meta.url));
export const REPO = join(EDGE, "..");
const WRANGLER = join(EDGE, "node_modules", "wrangler", "bin", "wrangler.js");
const PAGES_OUT = join(EDGE, ".wrangler", "test-pages");
export const PUBLIC_DIR = existsSync(join(EDGE, "public", "index.html")) ? join(EDGE, "public") : join(EDGE, "test", "fixtures", "public");
const COMPAT = "2026-11-01";

let built = false;
function build() {
  if (built) return;
  const out = spawnSync(process.execPath, [WRANGLER, "pages", "functions", "build", "functions", "--outdir", PAGES_OUT,
    "--compatibility-date", COMPAT], { cwd: EDGE, encoding: "utf8", env: { ...process.env, WRANGLER_SEND_METRICS: "false", CI: "true" } });
  if (out.status !== 0) throw new Error(`wrangler pages functions build failed:\n${out.stdout}\n${out.stderr}`);
  built = true;
}

// A child process without blocking this one: spawnSync would freeze the event loop for as long as the child runs
// (a cold Python import is ~20 s on Windows), and Miniflare's idle connection to workerd is reset meanwhile, so the
// next dispatchFetch fails with ECONNRESET. -> {status, stdout, stderr}
export function run(cmd, args, { timeout = 180_000, ...opts } = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(cmd, args, { ...opts, stdio: ["ignore", "pipe", "pipe"] });
    let stdout = "", stderr = "";
    child.stdout.setEncoding("utf8").on("data", (d) => { stdout += d; });
    child.stderr.setEncoding("utf8").on("data", (d) => { stderr += d; });
    const timer = setTimeout(() => child.kill(), timeout);
    child.on("error", (err) => { clearTimeout(timer); reject(err); });
    child.on("close", (status) => { clearTimeout(timer); resolve({ status, stdout, stderr }); });
  });
}

// `upstream: SITE` makes every request.url read as the configured address. Pass {asSent: true} to keep the URL a
// test dispatches, host included (a deployment's own <id>.doomscroller-studio.pages.dev address, localhost ...).
// `bindings` adds or overrides vars and secrets: the Basic-auth dashboard is off unless they say
// WAITLIST_ADMIN_ENABLED: "true" (ADMIN_ON), as in production (wrangler.toml).
export const ADMIN_ON = { WAITLIST_ADMIN_ENABLED: "true" };

// `port` (0 = any free one) also serves it over HTTP on 127.0.0.1, for a client outside this process (backup.test.mjs
// drives it from the app's Python); `await mf.ready` is then its address.
export async function makeSite({ asSent = false, bindings = {}, port, publicDir = PUBLIC_DIR } = {}) {
  build();
  const mf = new Miniflare(convertV4MiniflareOptions({
    ...(asSent ? {} : { upstream: SITE }),
    ...(port === undefined ? {} : { host: "127.0.0.1", port }),
    workers: [{
      name: "site", modules: true, scriptPath: join(PAGES_OUT, "index.js"), compatibilityDate: COMPAT,
      bindings: { PUBLIC_URL: SITE, REFERRAL_BUMP: "5", IP_HASH_SALT: SALT, ADMIN_PASSWORD, ...bindings },
      d1Databases: { DB: "waitlist" },
      // Pages' asset server: Functions first (public/_routes.json includes /*), /foo/ -> foo/index.html, unknown
      // paths -> 404.html.
      assets: {
        directory: publicDir, binding: "ASSETS",
        routerConfig: { has_user_worker: true, invoke_user_worker_ahead_of_assets: true },
        assetConfig: { html_handling: "auto-trailing-slash", not_found_handling: "404-page" },
      },
    }],
  }));
  await mf.ready;
  const db = await mf.getD1Database("DB", "site");
  // Every migration, in order, as `wrangler d1 migrations apply` would.
  for (const name of readdirSync(join(EDGE, "migrations")).filter((f) => f.endsWith(".sql")).sort()) {
    const sql = readFileSync(join(EDGE, "migrations", name), "utf8").replace(/--[^\n]*/g, "");
    for (const stmt of sql.split(";").map((s) => s.trim()).filter(Boolean)) await db.prepare(stmt).run();
  }
  return mf;
}
