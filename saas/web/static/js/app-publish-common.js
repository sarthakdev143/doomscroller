// Shared by the posting panel (app-publish.js) and Settings > Connected accounts (app-connections.js).
import { toast } from "./site.js";

export const NAMES = { youtube: "YouTube", instagram: "Instagram", tiktok: "TikTok" };

const CONNECT_ERRORS = {
  connect_cancelled: "You stopped before allowing access, so nothing was connected.",
  connect_failed: "The connection didn't go through. Try again.",
  connect_state_mismatch: "That connection started in another tab or browser. Start it again here.",
  connect_expired: "That connection took too long. Start it again.",
  connect_other_user: "That connection was started from another account. Start it again here.",
  scope_missing: "Allow every permission on the consent screen, so we can post for you.",
  no_channel: "That Google account has no YouTube channel yet. Create one in YouTube, then connect again.",
  not_professional: "Posting from apps needs an Instagram professional account (Creator or Business).",
  oauth_exchange: "The platform didn't give us access. Try connecting again.",
  publishing_disabled: "Posting there isn't available yet.",
  publishing_not_configured: "Posting there isn't set up yet.",
  rate_limited: "Too many tries in a row. Wait a few minutes, then try again.",
  already_connected: "That account was just connected.",
};

/** After a connect round trip: ?publish=connected or ?publish_error=<code>, shown once, then taken off the URL. */
export function announceConnect() {
  const url = new URL(window.location.href);
  const ok = url.searchParams.get("publish");
  const code = url.searchParams.get("publish_error");
  if (!ok && !code) return;
  const name = NAMES[url.searchParams.get("platform")] || "the account";
  if (ok === "connected") toast(`${name} connected.`);
  else if (code) toast(CONNECT_ERRORS[code] || "The connection didn't go through. Try again.", "error", 6000);
  ["publish", "publish_error", "platform"].forEach((k) => url.searchParams.delete(k));
  window.history.replaceState(null, "", url.pathname + (url.search || "") + url.hash);
}
