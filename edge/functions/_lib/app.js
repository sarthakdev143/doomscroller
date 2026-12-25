// The app does NOT live on this address. https://doomscroller-studio.pages.dev is the marketing site and the
// waitlist; it loads Google Analytics and Microsoft Clarity, and a script on the app's origin could act as the
// signed-in user (it can read the csrf cookie and call the app's API). So the app has its own origin, a second
// Pages project (edge-app/pages/, origin from edge-app/app-origin.json), and this project has no binding to the
// app at all: nothing here can reach it.
//
// What this file does with the app's paths, on purpose:
// * Pages a browser navigates to (GET/HEAD of /app, /login, /signup, /auth/*, /admin, /settings, /files/* ...):
//   302 to the same path and query on the app origin, so old links, bookmarks and invite links keep working.
//   Nothing sensitive crosses: cookies are host-only, no body is re-sent, and the target is our fixed origin.
//   302, not 301, because a permanent redirect would sit in browsers' caches if the app's address ever moves.
// * Machine endpoints (/api/*, /mcp, /webhooks/*, /_relay/*, /_render/*), and any method that is not GET or HEAD: 404 with
//   the app's error envelope naming the new address. A redirect there helps nobody: clients drop Authorization on
//   a cross-origin redirect (an API key would turn into a confusing 401), a 307 would re-send uploads, and
//   Buy Me a Coffee does not follow redirects. Their URLs moved with SAAS_PUBLIC_URL anyway.
// * Everything else falls through, unchanged, to the site's security-headers middleware, the waitlist Functions
//   and the static files. The live waitlist (/api/waitlist*), the backup store (/api/backup*) and /waitlist-admin/
//   stay here.

import { APP_ORIGIN } from "../../../edge-app/src/origin.js";
import { routePath } from "../../../edge-app/src/paths.js";

export { APP_ORIGIN, routePath };

// Exact paths (after normalising) that belong to the app.
export const APP_EXACT = new Set([
  "/app", "/login", "/signup", "/logout", "/settings", "/admin", "/mcp", "/verify-email", "/forgot", "/_relay",
  "/_render", "/healthz", // C11 (2026-12-25 audit): the SaaS app's liveness probe lives on the app route table
]);

// Path prefixes that belong to the app. Each ends in "/", so "/app/" never matches "/apple-touch-icon.png"
// and "/admin/" never matches "/admin-static/" (listed on its own).
export const APP_PREFIXES = [
  "/app/", "/auth/", "/settings/", "/admin/", "/admin-static/", "/api/", "/mcp/", "/files/", "/webhooks/",
  "/_relay/", "/_render/", "/billing/", "/reset/", "/ts/", "/waitlist/confirm/",
];

// Inside the app prefixes, the paths this project answers itself (Pages Functions + D1): the live waitlist, and the
// encrypted off-site copies of the app's database (functions/_lib/backup.js).
export const SITE_EXCEPTIONS = ["/api/waitlist", "/api/backup"];

// Paths only programs call. They get a 404 that names the new address instead of a redirect.
const MACHINE = ["/api", "/mcp", "/webhooks", "/_relay", "/_render", "/healthz"];

export function isAppPath(path) {
  if (SITE_EXCEPTIONS.some((s) => path === s || path.startsWith(`${s}/`))) return false;
  return APP_EXACT.has(path) || APP_PREFIXES.some((p) => path.startsWith(p));
}

export function isMachinePath(path) {
  return MACHINE.some((m) => path === m || path.startsWith(`${m}/`));
}

// First middleware in functions/_middleware.js.
export async function appRoute(context) {
  const { request } = context;
  const url = new URL(request.url);
  const path = routePath(url.pathname);
  if (!isAppPath(path)) return context.next();

  const method = request.method.toUpperCase();
  if ((method === "GET" || method === "HEAD") && !isMachinePath(path)) {
    return new Response(null, {
      status: 302,
      headers: { Location: `${APP_ORIGIN}${url.pathname}${url.search}`, "Cache-Control": "no-store" },
    });
  }
  return new Response(JSON.stringify({
    error: "moved",
    message: `The studio has its own address now: ${APP_ORIGIN}${url.pathname}`,
  }), {
    status: 404,
    headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff" },
  });
}
