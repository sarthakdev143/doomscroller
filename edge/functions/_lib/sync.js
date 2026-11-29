// GET /api/waitlist/sync?after=<seq>&limit=<n>: the waitlist for the product app's server, which pulls it into its own
// admin panel (saas/waitlist/edge_sync.py). The owner manages the waitlist there, behind Google sign-in and an
// authenticator, so this site needs no dashboard of its own (WAITLIST_ADMIN_ENABLED, functions/waitlist-admin/).
//
//   Authorization: Bearer <WAITLIST_SYNC_TOKEN>   a Pages secret, 32+ characters, or every request gets a 503
//   200 {ok, rows: [{seq, id, email, ...}], next_after, more}   rows with seq > after, oldest first
//
// A machine endpoint, on purpose:
// * Only the token opens it. Compared in constant time; wrong tokens from one network host lock that host out for
//   15 minutes after FAIL_LIMIT tries (checked before the compare, so a locked-out guesser learns nothing more).
// * No browser ever needs it: a request carrying Fetch Metadata (Sec-Fetch-Site, which page scripts cannot remove)
//   is refused before the token is looked at, and nothing here sends CORS headers, so no page on any origin can
//   read a reply. The middleware adds no-store and a deny-all CSP to everything under /api/.
// * Only the columns the app's import reads (saas/auth/waitlist_bridge.py import_rows). No ip/network hashes, user
//   agents, cities or ASNs leave D1 this way.
// * Read-only. The cursor is `seq` (the join order, never reused): the app asks for rows after the last one it has,
//   and re-reads from 0 now and then, because a counted referral changes the referrer's own row.
import { clientIp, fail, hmacHex, hostKey, ipSalt, json, safeEqual } from "./http.js";

export const SYNC_COLUMNS = ["seq", "id", "email", "role", "channel_url", "status", "created_at", "referral_code",
  "referrals_counted", "referred_by_seq", "referral_status", "referral_reason", "country", "referrer_host",
  "landing_path", "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "flagged", "risk"];
export const MIN_TOKEN_LENGTH = 32;
export const DEFAULT_LIMIT = 200;
export const MAX_LIMIT = 500;
const FAIL_LIMIT = 10; // wrong tokens per host per 15 minutes before a lockout
const FAIL_WINDOW = 900;

async function failures(env, key) {
  const now = Math.floor(Date.now() / 1000);
  const ws = now - (now % FAIL_WINDOW);
  const rows = await env.DB.prepare(
    "SELECT window_start, count FROM rate_limits WHERE bucket = 'sync_fail' AND key = ?1 AND window_start IN (?2, ?3)",
  ).bind(key, ws, ws - FAIL_WINDOW).all();
  let cur = 0, prev = 0;
  for (const r of rows.results || []) (r.window_start === ws ? (cur = r.count) : (prev = r.count));
  return { estimate: prev * ((FAIL_WINDOW - (now - ws)) / FAIL_WINDOW) + cur, ws };
}

async function recordFailure(env, key, ws) {
  await env.DB.prepare(
    "INSERT INTO rate_limits (bucket, key, window_start, count) VALUES ('sync_fail', ?1, ?2, 1) " +
    "ON CONFLICT (bucket, key, window_start) DO UPDATE SET count = count + 1",
  ).bind(key, ws).run();
}

function intParam(value, fallback, lo, hi) {
  const n = Number.parseInt(value ?? "", 10);
  return Number.isFinite(n) ? Math.min(hi, Math.max(lo, n)) : fallback;
}

export async function sync(context) {
  const { request, env } = context;
  if (request.method !== "GET") return fail(405, "method_not_allowed", "Use GET.", { Allow: "GET" });
  if (request.headers.has("Sec-Fetch-Site")) {
    return fail(403, "forbidden", "This endpoint is for the app's server, not a browser.");
  }
  const token = env.WAITLIST_SYNC_TOKEN || "";
  if (token.length < MIN_TOKEN_LENGTH || !env.DB) {
    return fail(503, "not_configured", "Waitlist sync is not configured.");
  }
  try {
    const key = await hmacHex(ipSalt(env, request) || token, `sync:${hostKey(clientIp(request))}`);
    const { estimate, ws } = await failures(env, key);
    if (estimate >= FAIL_LIMIT) {
      return fail(429, "locked_out", "Too many failed attempts. Try again in 15 minutes.", { "Retry-After": "900" });
    }
    const header = request.headers.get("Authorization") || "";
    const m = /^Bearer\s+(\S+)\s*$/i.exec(header);
    if (!(await safeEqual(m ? m[1] : "", token))) {
      // Only a request that tried a token counts (one without the header costs no D1 write).
      if (header) await recordFailure(env, key, ws);
      return fail(401, "unauthorized", "A valid sync token is required.", { "WWW-Authenticate": 'Bearer realm="waitlist-sync"' });
    }
    const url = new URL(request.url);
    const after = intParam(url.searchParams.get("after"), 0, 0, Number.MAX_SAFE_INTEGER);
    const limit = intParam(url.searchParams.get("limit"), DEFAULT_LIMIT, 1, MAX_LIMIT);
    const { results } = await env.DB.prepare(
      `SELECT ${SYNC_COLUMNS.join(", ")} FROM waitlist WHERE seq > ?1 ORDER BY seq LIMIT ?2`,
    ).bind(after, limit).all();
    const rows = results || [];
    return json({ ok: true, rows, next_after: rows.length ? rows[rows.length - 1].seq : after, more: rows.length === limit },
      200, { "X-Robots-Tag": "noindex, nofollow" });
  } catch (err) {
    console.error("waitlist sync unavailable", err && err.message);
    return fail(503, "unavailable", "The waitlist store is unavailable right now.");
  }
}
