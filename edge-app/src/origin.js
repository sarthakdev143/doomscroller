// The app's public origin comes from ONE value: the name of the Cloudflare Pages project in edge-app/pages/, kept in
// edge-app/app-origin.json. Pages serves a project named N at https://N.pages.dev.
//
// Read by: the app project's Function (its canonical host, edge-app/pages/functions/_middleware.js), the marketing
// site's redirects (edge/functions/_lib/app.js) and the static export's links into the app
// (scripts/saas_export_static.py). edge-app/pages/wrangler.toml's `name` must be the same value;
// edge-app/test/pages.test.mjs fails when it is not. Outside the repo the same origin goes in `.env.saas`
// (SAAS_PUBLIC_URL, SAAS_BMC_RELAY_URL), the Google OAuth client and the Buy Me a Coffee webhook (docs/saas/go-live.md).
import config from "../app-origin.json" with { type: "json" };

if (!/^[a-z0-9][a-z0-9-]{0,56}[a-z0-9]$/.test(config.pages_project || "")) {
  throw new Error(`edge-app/app-origin.json: "${config.pages_project}" is not a Pages project name`);
}

export const APP_PAGES_PROJECT = config.pages_project;
export const APP_ORIGIN = `https://${APP_PAGES_PROJECT}.pages.dev`;
