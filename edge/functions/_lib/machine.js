// Bearer-token gate for the endpoints only the app's server calls: the waitlist feed and status push
// (WAITLIST_SYNC_TOKEN, functions/_lib/sync.js) and the database backups (BACKUP_TOKEN, functions/_lib/backup.js).
//
// * The secret must be a Pages secret of 32+ characters, or every request gets a 503.
// * A request carrying Fetch Metadata (Sec-Fetch-Site, which page scripts cannot remove) is refused before the token is
//   looked at: no browser ever needs these, and nothing here sends CORS headers.
// * Compared in constant time; wrong tokens from one network host lock that host out for 15 minutes after FAIL_LIMIT
//   tries (checked before the compare, so a locked-out guesser learns nothing more). Each secret has its own bucket.
import { clientIp, fail, hmacHex, hostKey, ipSalt, safeEqual } from "./http.js";

export const MIN_TOKEN_LENGTH = 32;
const FAIL_LIMIT = 10; // wrong tokens per host per 15 minutes before a lockout
const FAIL_WINDOW = 900;

async function failures(env, bucket, key) {
  const now = Math.floor(Date.now() / 1000);
  const ws = now - (now % FAIL_WINDOW);
  const rows = await env.DB.prepare(
    "SELECT window_start, count FROM rate_limits WHERE bucket = ?1 AND key = ?2 AND window_start IN (?3, ?4)",
  ).bind(bucket, key, ws, ws - FAIL_WINDOW).all();
  let cur = 0, prev = 0;
  for (const r of rows.results || []) (r.window_start === ws ? (cur = r.count) : (prev = r.count));
  return { estimate: prev * ((FAIL_WINDOW - (now - ws)) / FAIL_WINDOW) + cur, ws };
}

async function recordFailure(env, bucket, key, ws) {
  await env.DB.prepare(
    "INSERT INTO rate_limits (bucket, key, window_start, count) VALUES (?1, ?2, ?3, 1) " +
    "ON CONFLICT (bucket, key, window_start) DO UPDATE SET count = count + 1",
  ).bind(bucket, key, ws).run();
}

/**
 * null when the request carries the right token; otherwise the refusal to return.
 * `secret` is the env name, `bucket` the lockout counter's name, `what` names the endpoint in messages.
 */
export async function authorize(context, { secret, bucket, realm, what }) {
  const { request, env } = context;
  if (request.headers.has("Sec-Fetch-Site")) {
    return fail(403, "forbidden", "This endpoint is for the app's server, not a browser.");
  }
  const token = env[secret] || "";
  if (token.length < MIN_TOKEN_LENGTH || !env.DB) {
    return fail(503, "not_configured", `${what} is not configured.`);
  }
  const key = await hmacHex(ipSalt(env, request) || token, `${bucket}:${hostKey(clientIp(request))}`);
  const { estimate, ws } = await failures(env, bucket, key);
  if (estimate >= FAIL_LIMIT) {
    return fail(429, "locked_out", "Too many failed attempts. Try again in 15 minutes.", { "Retry-After": "900" });
  }
  const header = request.headers.get("Authorization") || "";
  const m = /^Bearer\s+(\S+)\s*$/i.exec(header);
  if (!(await safeEqual(m ? m[1] : "", token))) {
    // Only a request that tried a token counts (one without the header costs no D1 write).
    if (header) await recordFailure(env, bucket, key, ws);
    return fail(401, "unauthorized", "A valid token is required.", { "WWW-Authenticate": `Bearer realm="${realm}"` });
  }
  return null;
}

/** The body as bytes, or null once it passes maxBytes (read in pieces, so a chunked body is never buffered whole). */
export async function bytesCapped(request, maxBytes) {
  const len = Number(request.headers.get("Content-Length") || 0);
  if (len > maxBytes) return null;
  if (!request.body) return new Uint8Array(0);
  const reader = request.body.getReader();
  const parts = [];
  let size = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > maxBytes) {
      await reader.cancel().catch(() => {});
      return null;
    }
    parts.push(value);
  }
  const out = new Uint8Array(size);
  let at = 0;
  for (const p of parts) { out.set(p, at); at += p.byteLength; }
  return out;
}

/** A JSON object body, {tooLarge: true}, or null when it is not a JSON object. */
export async function jsonCapped(request, maxBytes) {
  const raw = await bytesCapped(request, maxBytes);
  if (raw === null) return { tooLarge: true };
  try {
    const data = JSON.parse(new TextDecoder().decode(raw) || "{}");
    return data && typeof data === "object" && !Array.isArray(data) ? data : null;
  } catch {
    return null;
  }
}
