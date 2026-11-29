// /waitlist-admin/            read-only waitlist dashboard (/waitlist-admin redirects here, before any challenge)
// /waitlist-admin/export.csv  every entry as a spreadsheet-safe CSV (what `saas_manage.py import-waitlist` reads)
// (Was /admin: /admin* now redirects to the product app's admin panel on the app origin, functions/_lib/app.js.)
// HTTP Basic (ADMIN_PASSWORD) with a per-IP lockout; meant to sit behind Cloudflare Access too.
import { ADMIN_HOME, dashboard, exportCsv, guard } from "../_lib/admin.js";

export async function onRequest(context) {
  const { request, env, params } = context;
  if (request.method !== "GET" && request.method !== "HEAD") {
    return new Response("Method not allowed", { status: 405, headers: { Allow: "GET", "Cache-Control": "no-store" } });
  }
  const url = new URL(request.url);
  if (!url.pathname.startsWith(ADMIN_HOME)) {
    // Never challenge outside /waitlist-admin/ (the bare path, or an encoded spelling of it): credentials given
    // there would be sent with every request to the site.
    return new Response(null, { status: 308, headers: { Location: `${ADMIN_HOME}${url.search}`, "Cache-Control": "no-store" } });
  }
  const denied = await guard(request, env);
  if (denied) return denied;
  const path = (params.path || []).join("/");
  if (path === "") return dashboard(request, env);
  if (path === "export.csv") return exportCsv(env);
  return new Response("Not found", { status: 404, headers: { "Cache-Control": "no-store" } });
}
