// GET /api/waitlist/sync?after=<seq>&limit=<n>   (Authorization: Bearer <WAITLIST_SYNC_TOKEN>)
//   200 {ok: true, rows, next_after, more}: the waitlist for the app's admin panel (functions/_lib/sync.js)
//   401 unauthorized | 403 forbidden (a browser) | 405 | 429 locked_out (Retry-After) | 503 not_configured
import { sync } from "../../_lib/sync.js";

export async function onRequest(context) {
  return sync(context);
}
