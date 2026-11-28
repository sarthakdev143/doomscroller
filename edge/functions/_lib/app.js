// The product app on the site's own address. https://doomscroller-studio.pages.dev serves the static site
// and the waitlist (this project) AND the app (saas.main:app on the owner's laptop). App paths are handed,
// untouched, to the `doomscroller-app` Worker (edge-app/) over the service binding `APP`; that Worker signs
// them (X-DS-Edge-Auth / Client-IP / Client-Sig), strips client-forged headers and reaches the laptop
// through Workers VPC. Everything else falls through to the site middleware and the static files.
//
//   browser -> Pages Function (this file) -> env.APP.fetch() -> Worker edge-app/ -> VPC -> 127.0.0.1:8700
//
// Docs this follows (read 2026-11-29):
//   https://developers.cloudflare.com/pages/functions/bindings/#service-bindings   context.env.SERVICE.fetch(request)
//   https://developers.cloudflare.com/pages/functions/routing/                     _routes.json, exclude beats include
//   https://developers.cloudflare.com/pages/configuration/headers/                 _headers never applies to Functions
//   https://developers.cloudflare.com/workers/runtime-apis/bindings/service-bindings/  Request in, Response out
//
// What this hop guarantees, and why it does nothing else:
// * The Request is passed on as it arrived: same URL (the Worker derives the app's Host header and its
//   Location rewrites from it), same headers (the Worker reads CF-Connecting-IP and drops client copies of
//   X-DS-* and the forwarding headers; that is the trust boundary, not this file), same body stream.
//   `redirect: "manual"`, so a 303 to Google with its state cookie reaches the browser, not the binding.
// * The Response comes back as the Worker built it: status, every Set-Cookie, the app's own CSP and
//   Cache-Control, and the streamed body. The site middleware (CSP nonce, HTMLRewriter, validators) never
//   touches it, because it is returned before that middleware runs.
// * When the Worker cannot be called (binding missing, Worker not deployed, a thrown error) the visitor
//   gets the same branded offline page the Worker serves when the laptop is off (edge-app/src/pages.js).
// * Only the production address is proxied. A preview deployment (<hash>.doomscroller-studio.pages.dev,
//   branch aliases) shares the binding, but the app's sign-in, cookies and CSRF origin are tied to
//   SAAS_PUBLIC_URL, so app paths there are redirected to the production address instead.
//
// App static files under /static/* are NOT proxied: public/_routes.json excludes /static/* from Functions,
// so Pages serves them from the export (scripts/saas_export_static.py publishes the app's CSS/JS too).
// /admin-static/* and /ts/* are not in the export and are proxied like any app path.

import { unavailable } from "../../../edge-app/src/pages.js";

// Exact paths (after normalising) that belong to the app.
export const APP_EXACT = new Set([
  "/app", "/login", "/signup", "/logout", "/settings", "/admin", "/mcp", "/verify-email", "/forgot", "/_relay",
]);

// Path prefixes that belong to the app. Each ends in "/", so "/app/" never matches "/apple-touch-icon.png"
// and "/admin/" never matches "/admin-static/" (listed on its own).
export const APP_PREFIXES = [
  "/app/", "/auth/", "/settings/", "/admin/", "/admin-static/", "/api/", "/mcp/", "/files/", "/webhooks/",
  "/_relay/", "/billing/", "/reset/", "/ts/", "/waitlist/confirm/",
];

// Inside the app prefixes, the paths this project answers itself: the live waitlist (Pages Functions + D1).
export const SITE_EXCEPTIONS = ["/api/waitlist"];

// The same normalisation the Worker routes on (edge-app/src/index.js routePath): decoded, slashes collapsed,
// no trailing slash. So /%61pp, //app and /app/ are the app, and /api/waitlist/ stays the waitlist.
export function routePath(pathname) {
  let p = pathname;
  try {
    p = decodeURIComponent(pathname);
  } catch {
    /* keep the raw path */
  }
  p = p.replace(/\/{2,}/g, "/");
  return p.length > 1 ? p.replace(/\/$/, "") : p;
}

export function isAppPath(path) {
  if (SITE_EXCEPTIONS.some((s) => path === s || path.startsWith(`${s}/`))) return false;
  return APP_EXACT.has(path) || APP_PREFIXES.some((p) => path.startsWith(p));
}

function productionOrigin(env) {
  try {
    const u = new URL(env.PUBLIC_URL || "");
    return u.protocol === "https:" || u.protocol === "http:" ? u : null;
  } catch {
    return null;
  }
}

// The offline page needs a brand and a link home; on this project the link home is the site itself.
function pageEnv(env) {
  return { BRAND_NAME: env.BRAND_NAME || "doomscroller", PUBLIC_SITE_URL: env.PUBLIC_URL || "" };
}

// First middleware in functions/_middleware.js. App paths end here; every other path goes on, unchanged,
// to the site's security-headers middleware and then to the waitlist Functions or the static files.
export async function appRoute(context) {
  const { request, env } = context;
  const url = new URL(request.url);
  const path = routePath(url.pathname);
  if (!isAppPath(path)) return context.next();

  const origin = productionOrigin(env);
  if (!origin) {
    console.error("app route misconfigured: PUBLIC_URL is not an absolute URL");
    return unavailable(request, pageEnv(env), path, "offline");
  }
  if (url.host !== origin.host) {
    // 307 keeps the method; nothing is cached, because a preview address is temporary.
    return new Response(null, {
      status: 307,
      headers: { Location: `${origin.origin}${url.pathname}${url.search}`, "Cache-Control": "no-store" },
    });
  }

  if (!env.APP || typeof env.APP.fetch !== "function") {
    console.error("app route misconfigured: the APP service binding (Worker doomscroller-app) is missing");
    return unavailable(request, pageEnv(env), path, "offline");
  }
  try {
    return await env.APP.fetch(new Request(request, { redirect: "manual" }));
  } catch (err) {
    console.error(`app worker call failed on ${request.method} ${url.pathname}: ${(err && err.stack) || err}`);
    return unavailable(request, pageEnv(env), path, "error");
  }
}
