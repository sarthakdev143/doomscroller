// The app's own address. This Pages project (name in edge-app/app-origin.json, served at https://<name>.pages.dev)
// has one job: hand every request, unchanged, to the doomscroller-app-edge Worker (edge-app/src/) over the service
// binding APP, except the marketing site's own pages and its waitlist dashboard, which are sent to the site
// (SITE_PAGES, SITE_ADMIN below). That Worker signs each request (X-DS-Edge-Auth / Client-IP / Client-Sig), strips
// client-forged headers and reaches the laptop through Workers VPC. Nothing is served from this project's own files and no site middleware
// runs here, so the app's pages carry the app's own CSP and no third-party script ever shares this origin
// (the marketing site, with Google Analytics and Clarity, is https://doomscroller-studio.pages.dev).
//
//   browser -> this Function -> env.APP.fetch() -> Worker edge-app/ -> VPC -> 127.0.0.1:8700
//
// Docs (read 2026-11-29):
//   https://developers.cloudflare.com/pages/functions/bindings/#service-bindings   context.env.SERVICE.fetch(request)
//   https://developers.cloudflare.com/pages/functions/middleware/                  functions/_middleware.js runs first
//   https://developers.cloudflare.com/workers/runtime-apis/bindings/service-bindings/  Request in, Response out
//
// * The Request goes on as it arrived: URL (the Worker builds the app's Host header and its Location rewrites from
//   it), headers (the Worker reads CF-Connecting-IP and is the trust boundary), body stream. redirect: "manual",
//   so a 303 to Google with its state cookie reaches the browser.
// * The Response comes back as the Worker built it: status, every Set-Cookie, the app's headers, the streamed body.
// * /static/* is the app's too: the laptop serves it with Cache-Control: no-cache and validators, so a page and the
//   modules it imports are always the running app's own (no export, no deploy to keep in step).
// * The Worker unreachable (binding missing, not deployed, a thrown error): the Worker's own branded offline page.
// * A preview deployment or branch alias of the configured origin (<hash>.<name>.pages.dev) is redirected to it,
//   because the app's sign-in, cookies and CSRF origin are tied to SAAS_PUBLIC_URL.
// * Any other host fails closed: nothing is forwarded and nothing is redirected. Pages gives a project a suffixed
//   subdomain when its name is taken (<name>-xyz.pages.dev), and then the configured origin belongs to a stranger: a
//   307 there would hand them our visitors' requests, bodies included. go-live.md step 1 claims the name and checks it.

import { unavailable } from "../../src/pages.js";
import { routePath } from "../../src/paths.js";
import { APP_ORIGIN } from "../../src/origin.js";
import sitePages from "../../../saas/web/site_pages.json" with { type: "json" };

const ORIGIN = new URL(APP_ORIGIN);

// The marketing site's own pages. The laptop's app still renders copies of them, and runs a waitlist of its own that
// is not the live one (D1, on the site), but they belong to the site: a browser asking for one here is sent to the
// same path and query there, and the app's waitlist API is closed here. The mirror image of the site sending app
// paths here (edge/functions/_lib/app.js). Everything else, robots.txt included, is the app's. The list is the one in
// saas/web/site_pages.json, which the app and the export's tests read too.
const SITE_PAGES = new Set(sitePages.pages);
const SITE_API = "/api/waitlist";
// The live waitlist's dashboard (edge/functions/waitlist-admin/), on the site only. Matched on the decoded,
// slash-collapsed path and without regard to case, so /Waitlist-Admin/, /waitlist%2Dadmin/ and //waitlist-admin all
// go to the site, which challenges only its own exact /waitlist-admin/ spelling.
const SITE_ADMIN = "/waitlist-admin";

function isSiteAdmin(path) {
  const p = path.toLowerCase();
  return p === SITE_ADMIN || p.startsWith(`${SITE_ADMIN}/`);
}

function siteOrigin(env) {
  try {
    const u = new URL(env.SITE_URL || "");
    return u.protocol === "https:" || u.protocol === "http:" ? u.origin : "";
  } catch {
    return "";
  }
}

// A response for the site's own paths, or null for the app's.
function sitePath(request, url, path, site) {
  if (!site) return null;
  if (path === SITE_API || path.startsWith(`${SITE_API}/`)) {
    return new Response(JSON.stringify({ error: "moved", message: `The waitlist is on ${site}${url.pathname}` }), {
      status: 404,
      headers: { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff" },
    });
  }
  const method = request.method.toUpperCase();
  if ((SITE_PAGES.has(path) || isSiteAdmin(path)) && (method === "GET" || method === "HEAD")) {
    // 302, not 301: a permanent redirect would sit in browsers' caches if either address ever moves.
    // The Location is the site's fixed origin plus the request's own raw path (it always starts with "/", so the
    // host can never change) and query; never the decoded path, where %3F, %23 or %0D%0A would turn into a query,
    // a fragment or a header break.
    return new Response(null, { status: 302, headers: { Location: `${site}${url.pathname}${url.search}`, "Cache-Control": "no-store" } });
  }
  return null;
}

// The offline page's brand and its link home (the marketing site).
function pageEnv(env) {
  return { BRAND_NAME: env.BRAND_NAME || "doomscroller", PUBLIC_SITE_URL: env.SITE_URL || "" };
}

export async function onRequest(context) {
  const { request, env } = context;
  const url = new URL(request.url);
  const path = routePath(url.pathname);

  if (url.host !== ORIGIN.host) {
    if (url.host.endsWith(`.${ORIGIN.host}`)) {
      // A preview or branch alias of our own project. 307 keeps the method; nothing is cached, a preview is temporary.
      return new Response(null, {
        status: 307,
        headers: { Location: `${ORIGIN.origin}${url.pathname}${url.search}`, "Cache-Control": "no-store" },
      });
    }
    console.error(`app project misconfigured: served on ${url.host}, but the app origin is ${ORIGIN.host} (edge-app/app-origin.json)`);
    return unavailable(request, pageEnv(env), path, "misconfigured");
  }
  // The site's own pages work even when the Worker or the laptop does not.
  const site = sitePath(request, url, path, siteOrigin(env));
  if (site) return site;
  if (!env.APP || typeof env.APP.fetch !== "function") {
    console.error("app project misconfigured: the APP service binding (Worker doomscroller-app-edge) is missing");
    return unavailable(request, pageEnv(env), path, "offline");
  }
  try {
    return await env.APP.fetch(new Request(request, { redirect: "manual" }));
  } catch (err) {
    console.error(`app worker call failed on ${request.method} ${url.pathname}: ${(err && err.stack) || err}`);
    return unavailable(request, pageEnv(env), path, "error");
  }
}
