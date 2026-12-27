// Four middlewares, in order (the fourth, rupeePages, is described where it is defined) (https://developers.cloudflare.com/pages/functions/middleware/):
//
// 1. appRoute (functions/_lib/app.js): the product app's paths (/app, /auth/*, /api/* except the backup store,
//    /admin*, /mcp, /files/*, /webhooks/*, /_relay/* ...) do not live here. Pages a browser opens are redirected
//    to the app's own origin; machine endpoints get a 404 naming it. This project cannot reach the app.
// 2. canonicalHost: every deployment also answers on its own <id>.doomscroller-studio.pages.dev address (and each
//    branch alias), for as long as the deployment exists, with the code and bindings it was deployed with and the
//    production D1. A Cloudflare Access application on doomscroller-studio.pages.dev does not cover those hosts.
//    So nothing is served on them: every request to a host under the configured address (PUBLIC_URL) is sent to
//    the same path there (307), and an older deployment left behind cannot be reached around this code. Local
//    hosts (wrangler pages dev, tests) are left alone.
// 3. securityHeaders: security headers for every other response on the site, static pages from public/ and
//    the backup Function.
//
// HTML pages get a strict CSP with a fresh per-response nonce, and HTMLRewriter stamps that nonce on
// the page's own inline <script> tags (Google Analytics / Clarity bootstrap snippets) so they run
// while any injected script would not. Because a cached page would carry a stale nonce, HTML is
// served without validators (no ETag / Last-Modified, conditional headers stripped) and always 200.
import { appRoute } from "./_lib/app.js";

const TURNSTILE = "https://challenges.cloudflare.com";
const GA = ["https://www.googletagmanager.com", "https://*.google-analytics.com", "https://*.analytics.google.com",
  "https://*.googletagmanager.com"];
const CLARITY = ["https://*.clarity.ms", "https://c.bing.com"];

function csp(nonce, https) {
  return [
    "default-src 'self'",
    `script-src 'self' 'nonce-${nonce}' ${TURNSTILE} https://www.googletagmanager.com ${CLARITY[0]}`,
    // Turnstile, GA and Clarity inject styles; style injection cannot run code.
    "style-src 'self' 'unsafe-inline'",
    `img-src 'self' data: blob: ${GA.join(" ")} ${CLARITY.join(" ")}`,
    "font-src 'self' data:",
    `connect-src 'self' ${TURNSTILE} ${GA.join(" ")} ${CLARITY.join(" ")}`,
    `frame-src ${TURNSTILE} https://www.googletagmanager.com`,
    "worker-src 'self' blob:",
    "manifest-src 'self'",
    "media-src 'self' blob:",
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
    "frame-ancestors 'none'",
    ...(https ? ["upgrade-insecure-requests"] : []),
  ].join("; ");
}

const BASE = {
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
  "Referrer-Policy": "strict-origin-when-cross-origin",
  "Permissions-Policy": "accelerometer=(), camera=(), display-capture=(), geolocation=(), gyroscope=(), " +
    "magnetometer=(), microphone=(), midi=(), payment=(), usb=(), serial=(), hid=(), bluetooth=(), " +
    "xr-spatial-tracking=(), browsing-topics=(), fullscreen=(self), autoplay=(self), picture-in-picture=(self)",
  "Cross-Origin-Opener-Policy": "same-origin-allow-popups",
  "Cross-Origin-Resource-Policy": "same-site",
  "X-Permitted-Cross-Domain-Policies": "none",
};

class NonceScripts {
  constructor(nonce) { this.nonce = nonce; }
  element(el) {
    // Only the page's own inline scripts; external ones are governed by the host allowlist.
    if (!el.hasAttribute("src")) el.setAttribute("nonce", this.nonce);
  }
}

async function securityHeaders(context) {
  const { request } = context;
  const url = new URL(request.url);
  // The export writes these two bookkeeping files into public/ (scripts/saas_export_static.py) and keeps them out of
  // _routes.json's exclude list so they reach this Function: refuse them instead of letting Pages serve them (S2).
  if (url.pathname === "/.static-export.json" || url.pathname === "/.sitemap-lastmod.json") {
    return new Response("Not Found\n", { status: 404, headers: { "Content-Type": "text/plain; charset=utf-8",
      "Cache-Control": "no-store", ...BASE } });
  }
  const wantsHtml = request.method === "GET" && !url.pathname.startsWith("/api/") &&
    (request.headers.get("Accept") || "").includes("text/html");
  let forward = request;
  if (wantsHtml && (request.headers.has("If-None-Match") || request.headers.has("If-Modified-Since"))) {
    const headers = new Headers(request.headers);
    headers.delete("If-None-Match");
    headers.delete("If-Modified-Since");
    forward = new Request(request, { headers });
  }

  let response;
  try {
    response = await context.next(forward);
  } catch (err) {
    console.error("unhandled error", url.pathname, err && err.stack);
    response = new Response(JSON.stringify({ ok: false, error: "server_error", message: "Something went wrong." }),
      { status: 500, headers: { "Content-Type": "application/json; charset=utf-8" } });
  }

  const headers = new Headers(response.headers);
  for (const [k, v] of Object.entries(BASE)) if (!headers.has(k)) headers.set(k, v);
  const https = url.protocol === "https:";
  if (https) headers.set("Strict-Transport-Security", "max-age=63072000; includeSubDomains");
  if (url.pathname.startsWith("/api/")) {
    headers.set("Cache-Control", "no-store");
    headers.set("X-Robots-Tag", "noindex, nofollow");
  }

  // Site pages always get this middleware's CSP, replacing any static fallback from public/_headers
  // (which cannot allow GA / Clarity safely without a nonce).
  const isHtml = (headers.get("Content-Type") || "").includes("text/html");
  const ownsCsp = url.pathname.startsWith("/api/");
  if (isHtml && !(ownsCsp && headers.has("Content-Security-Policy"))) {
    const nonce = btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(16))));
    headers.set("Content-Security-Policy", csp(nonce, https));
    headers.delete("ETag");
    headers.delete("Last-Modified");
    if (!headers.has("Cache-Control") || headers.get("Cache-Control").includes("max-age")) {
      headers.set("Cache-Control", "no-cache");
    }
    const out = new Response(response.body, { status: response.status, statusText: response.statusText, headers });
    return new HTMLRewriter().on("script", new NonceScripts(nonce)).transform(out);
  }
  // API responses opened directly as a document get a CSP that allows nothing at all. Static assets
  // (CSS/JS/images/fonts) need none of their own.
  if (!headers.has("Content-Security-Policy") &&
      (url.pathname.startsWith("/api/") || (headers.get("Content-Type") || "").includes("json"))) {
    headers.set("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'; base-uri 'none'");
  }
  return new Response(response.body, { status: response.status, statusText: response.statusText, headers });
}

// The configured site address (PUBLIC_URL) as a URL, or null when it is unset or not https (then nothing is redirected).
function canonicalOrigin(env) {
  try {
    const u = new URL(env.PUBLIC_URL || "");
    return u.protocol === "https:" ? u : null;
  } catch {
    return null;
  }
}

const LOCAL_HOSTS = new Set(["localhost", "127.0.0.1", "[::1]"]);

export async function canonicalHost(context) {
  const { request, env } = context;
  const url = new URL(request.url);
  const canon = canonicalOrigin(env);
  if (!canon || url.host === canon.host || LOCAL_HOSTS.has(url.hostname)) return context.next();
  // "doomscroller-studio.pages.dev." (a trailing dot) reaches this same project, but it is another origin to a
  // browser and another hostname to an Access application, so it is treated like an alias.
  const host = url.hostname.replace(/\.+$/, "");
  if (host === canon.hostname || host.endsWith(`.${canon.hostname}`)) {
    // A deployment's own address, a branch alias or the dotted spelling: same path and query on the configured
    // address. 307 keeps the method; never cached,
    // the alias is not ours to pin. Nothing is challenged or answered here, so no Basic password is ever typed there.
    return new Response(null, {
      status: 307,
      headers: { Location: `${canon.origin}${url.pathname}${url.search}`, "Cache-Control": "no-store" },
    });
  }
  return context.next();
}

// 4. rupeePages: the export writes every page twice, priced in US dollars at its own path and in rupees under /inr/
//    (scripts/saas_export_static.py). A visitor Cloudflare places in India gets the rupee copy of the page at the same
//    URL; everyone else, and anyone whose country is unknown, the dollar one. Chosen here, before a byte is sent, so
//    a price never swaps in the browser. Only a 200 copy is used: anything else (a redirect to the trailing-slash
//    URL, a missing page) is the dollar page's own answer.
const RUPEE_PREFIX = "/inr";
const NOT_PAGES = ["/static/", "/og/", "/api/", `${RUPEE_PREFIX}/`];

export function rupeePath(pathname) {
  if (pathname === RUPEE_PREFIX || NOT_PAGES.some((p) => pathname.startsWith(p))) return null;
  const last = pathname.slice(pathname.lastIndexOf("/") + 1);
  if (last.includes(".") && !last.endsWith(".html")) return null; // a file (robots.txt, og.png ...), not a page
  return `${RUPEE_PREFIX}${pathname}`;
}

export async function rupeePages(context) {
  const { request, env } = context;
  const country = String((request.cf && request.cf.country) || request.headers.get("cf-ipcountry") || "").toUpperCase();
  const method = request.method.toUpperCase();
  if (country !== "IN" || (method !== "GET" && method !== "HEAD") || !env.ASSETS) return context.next();
  const url = new URL(request.url);
  const path = rupeePath(url.pathname);
  if (!path) return context.next();
  const copy = await env.ASSETS.fetch(new Request(new URL(path + url.search, url), request));
  return copy.status === 200 ? copy : context.next();
}

export const onRequest = [appRoute, canonicalHost, securityHeaders, rupeePages];
