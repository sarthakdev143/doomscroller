// POST /api/waitlist/status   (Authorization: Bearer <WAITLIST_SYNC_TOKEN>)
//   {updates: [{id, seq, state: waiting|invited|redeemed|removed, invite_code?, invite_expires_at?}]}
//   200 {ok: true, matched, missing}: the app's decisions, for /api/waitlist/me (functions/_lib/sync.js)
//   400 bad_request | 401 unauthorized | 403 forbidden (a browser) | 405 | 413 | 429 locked_out | 503 not_configured
import { status } from "../../_lib/sync.js";

export async function onRequest(context) {
  return status(context);
}
