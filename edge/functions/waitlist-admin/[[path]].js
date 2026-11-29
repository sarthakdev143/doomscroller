// /waitlist-admin/            read-only waitlist dashboard (/waitlist-admin redirects here, before any challenge)
// /waitlist-admin/export.csv  every entry as a spreadsheet-safe CSV (what `saas_manage.py import-waitlist` reads)
// (Was /admin: /admin* now redirects to the product app's admin panel on the app origin, functions/_lib/app.js.)
// HTTP Basic (ADMIN_PASSWORD) with a per-IP lockout; meant to sit behind Cloudflare Access too.
//
// This origin also runs Google Analytics and Clarity after consent (docs/saas/go-live.md, "The waitlist dashboard
// shares its origin with the analytics"). A script on a marketing page in the owner's browser is same-origin with
// the dashboard, and the browser adds the Access cookie and the cached Basic password to its requests. So the
// dashboard and the CSV are only ever given to a top-level navigation (scriptRead in _lib/admin.js: no fetch(), XHR, iframe,
// <img>/<script> or prefetch), and they carry Cross-Origin-Opener-Policy: same-origin, which takes a window that a
// marketing page opened onto them out of that page's reach.
//
// Off by default (WAITLIST_ADMIN_ENABLED, _lib/admin.js): the waitlist lives in the app's admin panel now, and
// every path here answers 404 before anything else runs.
import { ADMIN_HOME, adminEnabled, dashboard, exportCsv, guard, scriptRead } from "../_lib/admin.js";

// On every response from here, the challenge and the refusals included.
const ISOLATE = {
  "Cross-Origin-Opener-Policy": "same-origin",
  "Cross-Origin-Resource-Policy": "same-origin",
};

function isolate(response) {
  const out = new Response(response.body, response);
  for (const [k, v] of Object.entries(ISOLATE)) out.headers.set(k, v);
  return out;
}

async function handle(context) {
  const { request, env, params } = context;
  if (!adminEnabled(env)) {
    // Before the redirect, the Fetch Metadata check and the password: a switched-off dashboard asks for nothing.
    return new Response("Not found", {
      status: 404,
      headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store", "X-Robots-Tag": "noindex" },
    });
  }
  if (request.method !== "GET" && request.method !== "HEAD") {
    return new Response("Method not allowed", { status: 405, headers: { Allow: "GET", "Cache-Control": "no-store" } });
  }
  const url = new URL(request.url);
  if (!url.pathname.startsWith(ADMIN_HOME)) {
    // Never challenge outside /waitlist-admin/ (the bare path, or an encoded spelling of it): credentials given
    // there would be sent with every request to the site.
    return new Response(null, { status: 308, headers: { Location: `${ADMIN_HOME}${url.search}`, "Cache-Control": "no-store" } });
  }
  if (scriptRead(request)) {
    // Before the password check: a refused read neither counts as a failed sign-in nor learns anything.
    return new Response("Open the waitlist dashboard in a browser tab.", {
      status: 403,
      headers: { "Content-Type": "text/plain; charset=utf-8", "Cache-Control": "no-store", "X-Robots-Tag": "noindex", Vary: "Sec-Fetch-Mode, Sec-Fetch-Dest" },
    });
  }
  const denied = await guard(request, env);
  if (denied) return denied;
  const path = (params.path || []).join("/");
  if (path === "") return dashboard(request, env);
  if (path === "export.csv") return exportCsv(env);
  return new Response("Not found", { status: 404, headers: { "Cache-Control": "no-store" } });
}

export async function onRequest(context) {
  return isolate(await handle(context));
}
