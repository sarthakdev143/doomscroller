// The app's own address. This Pages project (name in edge-app/app-origin.json, served at https://<name>.pages.dev)
// has one job: hand EVERY request, unchanged, to the doomscroller-app Worker (edge-app/src/) over the service
// binding APP. That Worker signs it (X-DS-Edge-Auth / Client-IP / Client-Sig), strips client-forged headers and
// reaches the laptop through Workers VPC. Nothing is served from this project's own files and no site middleware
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
// * Any other host (a preview deployment, <hash>.<name>.pages.dev) is redirected to the production origin, because
//   the app's sign-in, cookies and CSRF origin are tied to SAAS_PUBLIC_URL.

import { unavailable } from "../../src/pages.js";
import { routePath } from "../../src/paths.js";
import { APP_ORIGIN } from "../../src/origin.js";

const ORIGIN = new URL(APP_ORIGIN);

// The offline page's brand and its link home (the marketing site).
function pageEnv(env) {
  return { BRAND_NAME: env.BRAND_NAME || "doomscroller", PUBLIC_SITE_URL: env.SITE_URL || "" };
}

export async function onRequest(context) {
  const { request, env } = context;
  const url = new URL(request.url);
  const path = routePath(url.pathname);

  if (url.host !== ORIGIN.host) {
    // 307 keeps the method; nothing is cached, because a preview address is temporary.
    return new Response(null, {
      status: 307,
      headers: { Location: `${ORIGIN.origin}${url.pathname}${url.search}`, "Cache-Control": "no-store" },
    });
  }
  if (!env.APP || typeof env.APP.fetch !== "function") {
    console.error("app project misconfigured: the APP service binding (Worker doomscroller-app) is missing");
    return unavailable(request, pageEnv(env), path, "offline");
  }
  try {
    return await env.APP.fetch(new Request(request, { redirect: "manual" }));
  } catch (err) {
    console.error(`app worker call failed on ${request.method} ${url.pathname}: ${(err && err.stack) || err}`);
    return unavailable(request, pageEnv(env), path, "error");
  }
}
