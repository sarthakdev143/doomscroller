// The marketing site on the real runtime, for site-routing.test.mjs: this project's Pages Functions, bundled as
// Cloudflare builds them (`wrangler pages functions build`, nothing uploaded), with public/ as their assets and a
// local D1, in Miniflare. There is deliberately no APP binding: this project cannot reach the app.
import { existsSync, readFileSync } from "node:fs";
import { spawnSync } from "node:child_process";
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

// `upstream: SITE` makes every request.url read as the configured address. Pass {asSent: true} to keep the URL a
// test dispatches, host included (a deployment's own <id>.doomscroller-studio.pages.dev address, localhost ...).
// `bindings` adds or overrides vars and secrets: the Basic-auth dashboard is off unless they say
// WAITLIST_ADMIN_ENABLED: "true" (ADMIN_ON), as in production (wrangler.toml).
export const ADMIN_ON = { WAITLIST_ADMIN_ENABLED: "true" };

export async function makeSite({ asSent = false, bindings = {} } = {}) {
  build();
  const mf = new Miniflare(convertV4MiniflareOptions({
    ...(asSent ? {} : { upstream: SITE }),
    workers: [{
      name: "site", modules: true, scriptPath: join(PAGES_OUT, "index.js"), compatibilityDate: COMPAT,
      bindings: { PUBLIC_URL: SITE, REFERRAL_BUMP: "5", IP_HASH_SALT: SALT, ADMIN_PASSWORD, ...bindings },
      d1Databases: { DB: "waitlist" },
      // Pages' asset server: Functions first (public/_routes.json includes /*), /foo/ -> foo/index.html, unknown
      // paths -> 404.html.
      assets: {
        directory: PUBLIC_DIR, binding: "ASSETS",
        routerConfig: { has_user_worker: true, invoke_user_worker_ahead_of_assets: true },
        assetConfig: { html_handling: "auto-trailing-slash", not_found_handling: "404-page" },
      },
    }],
  }));
  await mf.ready;
  const db = await mf.getD1Database("DB", "site");
  const sql = readFileSync(join(EDGE, "migrations", "0001_waitlist.sql"), "utf8").replace(/--[^\n]*/g, "");
  for (const stmt of sql.split(";").map((s) => s.trim()).filter(Boolean)) await db.prepare(stmt).run();
  return mf;
}
