// The waitlist channel between this site and the product app's server (saas/waitlist/edge_sync.py). The owner manages
// the waitlist in the app's admin panel, behind Google sign-in and an authenticator, so this site needs no dashboard
// of its own (WAITLIST_ADMIN_ENABLED, functions/waitlist-admin/).
//
//   GET  /api/waitlist/sync?after=<seq>&limit=<n>   200 {ok, rows: [{seq, id, email, ...}], next_after, more}
//        rows with seq > after, oldest first: the app pulls sign-ups into its admin panel
//   POST /api/waitlist/status  {updates: [{id, seq, state, invite_code?, invite_expires_at?}]}
//        200 {ok, matched: [id], missing: [id]}: the app pushes what it decided (an invite, a sign-up, a removal), so
//        /api/waitlist/me can tell a person they are in. Each update names the row by id and seq, never by email.
//   Authorization: Bearer <WAITLIST_SYNC_TOKEN>   a Pages secret, 32+ characters (functions/_lib/machine.js)
//
// Machine endpoints, on purpose: only the token opens them, browsers are refused, no CORS, and the middleware adds
// no-store and a deny-all CSP to everything under /api/. The feed carries only the columns the app's import reads
// (saas/auth/waitlist_bridge.py import_rows): no ip/network hashes, user agents, cities or ASNs leave D1 this way.
// The cursor is `seq` (the join order, never reused); the app re-reads from 0 now and then, because a counted
// referral changes the referrer's own row.
import { fail, json } from "./http.js";
import { authorize, jsonCapped } from "./machine.js";

export { MIN_TOKEN_LENGTH } from "./machine.js";

export const SYNC_COLUMNS = ["seq", "id", "email", "role", "channel_url", "status", "created_at", "referral_code",
  "referrals_counted", "referred_by_seq", "referral_status", "referral_reason", "country", "referrer_host",
  "landing_path", "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "flagged", "risk"];
export const DEFAULT_LIMIT = 200;
export const MAX_LIMIT = 500;
export const MAX_UPDATES = 100;
const GATE = { secret: "WAITLIST_SYNC_TOKEN", bucket: "sync_fail", realm: "waitlist-sync", what: "Waitlist sync" };

function intParam(value, fallback, lo, hi) {
  const n = Number.parseInt(value ?? "", 10);
  return Number.isFinite(n) ? Math.min(hi, Math.max(lo, n)) : fallback;
}

export async function sync(context) {
  const { request, env } = context;
  if (request.method !== "GET") return fail(405, "method_not_allowed", "Use GET.", { Allow: "GET" });
  try {
    const refused = await authorize(context, GATE);
    if (refused) return refused;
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

// What each app state means here. `status` keeps the site's own vocabulary (joined = waiting in line).
const STATES = {
  waiting: { status: "joined", invite: false, redeemed: false },
  invited: { status: "invited", invite: true, redeemed: false },
  redeemed: { status: "invited", invite: true, redeemed: true },
  removed: { status: "removed", invite: false, redeemed: false },
};
const ID_RE = /^wl_[A-Za-z0-9]{1,60}$/;
const CODE_RE = /^[A-Z0-9][A-Z0-9-]{3,31}$/;

function validUpdate(u) {
  if (!u || typeof u !== "object") return null;
  const seq = Number(u.seq);
  const spec = STATES[u.state];
  if (!ID_RE.test(String(u.id || "")) || !Number.isSafeInteger(seq) || seq < 1 || !spec) return null;
  let code = null, expires = null;
  if (spec.invite) {
    code = String(u.invite_code || "").toUpperCase();
    const t = Date.parse(String(u.invite_expires_at || ""));
    if (!CODE_RE.test(code) || !Number.isFinite(t)) return null;
    expires = new Date(t).toISOString();
  }
  return { id: String(u.id), seq, spec, code, expires };
}

export async function status(context) {
  const { request, env } = context;
  if (request.method !== "POST") return fail(405, "method_not_allowed", "Use POST.", { Allow: "POST" });
  try {
    const refused = await authorize(context, GATE);
    if (refused) return refused;
    const body = await jsonCapped(request, 64 * 1024);
    if (body && body.tooLarge) return fail(413, "payload_too_large", "Request body too large.");
    const raw = body && Array.isArray(body.updates) ? body.updates : null;
    if (!raw || raw.length > MAX_UPDATES) {
      return fail(400, "bad_request", `Send {updates: [...]} with at most ${MAX_UPDATES} entries.`);
    }
    const updates = raw.map(validUpdate);
    if (updates.some((u) => u === null)) return fail(400, "bad_request", "An update is malformed.");
    if (!updates.length) return json({ ok: true, matched: [], missing: [] });
    const now = new Date().toISOString();
    // One transaction. The row must match both id and seq, so a row the app made itself never touches someone else's.
    const results = await env.DB.batch(updates.map((u) => env.DB.prepare(
      "UPDATE waitlist SET status = ?3, invite_code = ?4, invite_expires_at = ?5, " +
      "redeemed_at = CASE WHEN ?6 = 1 THEN COALESCE(redeemed_at, ?7) ELSE NULL END, app_updated_at = ?7 " +
      "WHERE id = ?1 AND seq = ?2",
    ).bind(u.id, u.seq, u.spec.status, u.code, u.expires, u.spec.redeemed ? 1 : 0, now)));
    const matched = [], missing = [];
    updates.forEach((u, i) => ((results[i]?.meta?.changes ?? 0) > 0 ? matched : missing).push(u.id));
    return json({ ok: true, matched, missing }, 200, { "X-Robots-Tag": "noindex, nofollow" });
  } catch (err) {
    console.error("waitlist status unavailable", err && err.message);
    return fail(503, "unavailable", "The waitlist store is unavailable right now.");
  }
}
