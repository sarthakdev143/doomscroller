// Route on the decoded, slash-collapsed path, so /webhooks/%62mc or //webhooks/bmc cannot sneak past the
// relay. (The app's own /webhooks/bmc also verifies signatures, so this is tidiness, not a security gate.)
// Shared by the Worker (src/index.js), the app's Pages project (pages/functions/_middleware.js) and the marketing
// site's redirects (edge/functions/_lib/app.js), so all three agree on what a path is.
export function routePath(pathname) {
  let p = pathname;
  try {
    p = decodeURIComponent(pathname);
  } catch {
    /* keep the raw path */
  }
  p = p.replace(/\/{2,}/g, "/");
  return p.length > 1 ? p.replace(/\/$/, "") : p;
}
