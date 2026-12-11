# Session renewal, stable runtime storage, and targeted UI containment

**Date:** 2026-12-11

**Status:** Design approved in three review sections; written specification awaiting user review

**Source of truth:** `worktree-saas-launch`

## 1. Purpose and scope

Repair three shipped-product defects without introducing a second authentication architecture or redesigning unrelated UI:

1. Ordinary browsing and refresh must not produce avoidable logouts. Active sessions need rolling renewal, the web process must consistently select its configured database, and valid-session form errors must not be treated as logged-out states.
2. The landing header's Google CTA must not reserve an empty slot before its scroll-triggered reveal.
3. The desktop dashboard's **More Shorts** shelf and decorative media effects must remain inside their intended section boundaries.

The exact trigger of every historical logout cannot be reconstructed from existing logs. A working-directory-dependent session-store switch is a reproduced failure mechanism, and the session metadata inspected did not support premature server-side expiry or revocation as an explanation for the sampled sessions. This specification does not claim that the directory switch caused every past incident.

The currently stopped application and its watchdog's nonexistent working directory are an operational incident separate from these source fixes. Repairing that service is not silently included in implementation.

## 2. Confirmed evidence

### Authentication and runtime

- Sessions use an opaque random `sid` cookie; the database stores only its SHA-256 hash.
- The configured absolute session duration is 30 days. Ordinary-user idle expiry is 72 hours; admin idle expiry is 24 hours.
- `sessions.lookup()` touches `last_seen_at` after 60 seconds but never extends `expires_at`. The browser cookie's original `Max-Age` therefore remains fixed as well.
- `scripts/saas_serve.py` computes `ROOT` and gives worker processes that working directory, but the web process inherits its caller's working directory. With `sqlite:///saas.db`, different launch directories select different databases.
- A disposable two-directory reproduction returned `200` for a test session in the first directory and `401 unauthenticated` for that same session in the second.
- `POST /api/me/password` can legitimately return `401 invalid_credentials`; TOTP disable can return `401 invalid_code`. The current `api()` redirects either response to login even though the session may still be valid.
- The app-edge proxy passes application statuses and `Set-Cookie` responses through; it is not the source of these application authentication decisions.

### Landing and shelf

- At the top of the landing page, the hidden Google CTA occupies approximately 194 x 38 CSS pixels because only opacity and visibility are hidden.
- The existing `IntersectionObserver` adds `.is-on` when the hero CTA leaves the viewport.
- At a 1264 x 749 desktop viewport, `.shelf` extends about 50.55 pixels beyond each side of `.sec__body` because of negative margins.
- The actual `<video>` elements exactly match `.reel__frame`; video overflow is zero.
- During hover, the decorative poster glow reaches opacity 0.75, scale 1.04, and `blur(26px) saturate(1.8)`. It extends about 26.69 pixels below the frame and overlaps the title by about 14.69 pixels. The escaping layer is the glow, not the video sizing.

## 3. Non-goals and preserved behavior

- No access-token/refresh-token pair, new refresh endpoint, second cookie, JWT conversion, or authentication provider replacement.
- No schema migration or persistent renewal metadata.
- No change to ordinary/admin idle limits, logout, revocation, password/MFA behavior, recent-authentication requirements, or privilege-change token rotation.
- No change to other marketing headers, mobile carousel rules, the dashboard deck, playback, poster crossfades, `object-fit: cover`, or media JavaScript.
- No broad repository cleanup, stale-worktree pruning, dependency addition, generated-export hand editing, or unrelated visual redesign.
- No production database, browser storage, cookie, credential, or token inspection in tests.
- No production restart, watchdog repair, push, or deployment without the corresponding authorization.

## 4. Stable runtime session store

Anchor only the SaaS entry script, not global application configuration:

1. In `scripts/saas_serve.py`, resolve `ROOT` from the script file as it does now.
2. Call `os.chdir(ROOT)` immediately after computing `ROOT`, before any import that can load SaaS configuration.
3. Keep `DOOMSCROLLER_ENV_FILE` protection, `sys.path` setup, the absolute SaaS env-file handling, worker `cwd=ROOT`, and existing command-line behavior unchanged.

This makes `sqlite:///saas.db` resolve beside the repository regardless of the caller's initial directory. Explicit absolute database URLs remain unaffected. No database file is moved or merged by this change.

## 5. Rolling session renewal

### Lifetime semantics

Retain the existing server-side opaque session and `sid`. Define the configured lifetime as:

```text
lifetime = timedelta(days=settings.session_days)
renewal threshold = expires_at <= now + lifetime / 2
renewed expiry = now + lifetime
```

With the current 30-day setting, renewal becomes eligible when 15 days or less remain. The threshold is based on remaining expiry, **not** `created_at`; otherwise every activity touch after the first renewal would renew again.

There is no additional fixed cap beyond rolling renewal. An active session can continue indefinitely, but inactivity still ends it at the existing ordinary/admin idle limit. The idle and absolute validity checks happen before any renewal, so renewal never resurrects an invalid session.

### Activity write and concurrency contract

Keep the existing 60-second activity-touch throttle. When no touch is due, do nothing. When a touch is due but the renewal threshold has not been reached, update only `last_seen_at`. When both are due, update `last_seen_at` and `expires_at` together.

Use one conditional SQL update for the selected activity write. Its predicates must:

- match the session ID and the SHA-256 hash of the **presented** cookie;
- require `revoked_at IS NULL`;
- require `expires_at > now`; and
- require the stored `last_seen_at` to be older than this request's activity timestamp, preventing an older concurrent request from moving activity backwards.

A successful renewal is one affected row from the conditional update that also extends expiry. Reflect the successfully written timestamps on the returned `AuthSession`; a zero-row result does not mark renewal or update that object. This guarded write rechecks the stored token hash and validity before renewal. A stale cookie cannot extend a rotated or revoked session. Ordinary concurrent requests retain the same token and cannot overwrite a newer activity/expiry value with an older one.

`lookup()` may accept the existing request through `from_request()` without changing its current callers' required arguments. Only after the guarded renewal succeeds, it records the renewed session on `request.state`. It does not store or log the raw token in request state. Existing per-request authentication caching in `deps.py` remains unchanged.

### Response cookie contract

Register one small response middleware in the application factory. After the route returns:

- Continue only when request state records a successful guarded renewal.
- Read the presented raw `sid` from the request cookie solely to reissue the same value; never log it.
- If the response already sets or clears a cookie named `sid`, leave that response untouched. Login, logout, rotation, and revocation responses take precedence.
- Otherwise call the existing cookie setter with the renewed session so the browser receives the same `sid`, current security attributes, and a `Max-Age` derived from the new server expiry.

Do not emit renewal cookies for unauthenticated requests, static assets that never resolve authentication, failed guarded writes, or responses with an explicit `sid` mutation. Ordinary renewal does not rotate the token.

Update the `sessions.py` module documentation so it describes rolling absolute expiry rather than claiming that the original absolute timestamp is always fixed.

## 6. Client authentication error handling

Change only the redirect decisions in `saas/web/static/js/api.js`:

- For `api()`, redirect to `/login?next=...` only for a non-`/auth/` response with HTTP 401 and the parsed error code exactly `unauthenticated`.
- For `upload()`, apply the same HTTP-401-plus-`unauthenticated` rule using the parsed response body.
- Preserve the existing reauthentication flow for `403 reauth_required`.
- Do not redirect for `invalid_credentials`, `invalid_code`, malformed/non-JSON errors, network failures, aborts, HTTP 500, or any other status/code combination. Throw or reject the existing `ApiError` so the calling form displays the error inline.

No API response schema changes are required.

## 7. Landing header CTA

Scope the display change to `.e-head [data-head-cta]` in `site.css`:

- The base state uses `display: none`, in addition to the existing hidden opacity/visibility state, so the CTA has no layout box and reserves no blank slot.
- The existing `headerCta()` observer and `.is-on` trigger remain unchanged.
- In the `.is-on` state, restore `display: inline-flex` and run a scoped entry keyframe from opacity 0 and `translateY(-4px)` to the existing visible state. Use the existing `--motion-base` (220 ms) and `--ease-out` tokens.
- Removing `.is-on` when the hero returns hides the CTA again. The requested smooth treatment applies to its reveal; no persistent width animation or duplicate button is introduced.
- Under reduced motion, disable the entry animation and retain immediate visibility switching.

No template or JavaScript change is needed. The other `data-head-cta` users outside `.e-head` retain their current layout behavior.

## 8. Desktop More Shorts containment

Scope these rules to the dashboard section identified by `[data-shelf-section]`. The desktop breakpoint is **`min-width: 900px`**, matching the app's desktop navigation/sidebar transition. Rules at 899 px and below remain unchanged.

### Shelf geometry

At the desktop breakpoint:

- Set shelf horizontal margins to zero, removing the current full-bleed negative margins.
- Set shelf horizontal padding and horizontal scroll padding to zero so its content aligns with `.sec__body`.
- Preserve horizontal overflow, drag scrolling, scroll snapping, overscroll containment, column sizing, gaps, bottom scrollbar room, and existing mobile rules.

### Decorative glow and focus containment

At the same breakpoint, give the shelf's `.reel__stage` a dedicated clipping/clearance box:

```text
overflow: clip
padding: 6px 6px 32px
margin: -6px -6px 0
```

The 6-pixel top/side buffer preserves the reel's existing frame position and outer width while leaving room for the frame's 4-pixel focus outline. The 32-pixel bottom reserve exceeds the measured 26.69-pixel glow escape. Clipping applies to the stage's decorative overflow; the glow cannot repaint over the title or beyond the stage's intended buffer. The title shifts down by the reserved clearance rather than being overlapped.

Do not change `.reel__frame`, its `overflow: hidden`, the video/image sizing rules, or `object-fit: cover`. Do not apply these stage rules to the dashboard deck or to mobile reel layouts.

## 9. Test and acceptance plan

Each new defect-regression test must fail against the pre-fix behavior for the intended reason before implementation, then pass afterward. Preservation checks for unchanged security and responsive behavior must pass both before and after. Keep production accounts, credentials, cookies, and databases out of every test.

### Focused local automated tests

1. **Runtime anchoring:** launch the real SaaS entry-script path from two disposable working directories against isolated temporary SQLite databases and non-production test settings. The same test-only session must authenticate in both. Never print the token.
2. **Renewal timing:** before the threshold, activity touches do not extend expiry or emit a renewal cookie. At/after the threshold, a due activity touch sets expiry to approximately now + 30 days and emits the same `sid` with a corresponding `Max-Age` (allowing a small execution-time tolerance).
3. **Renewal cadence:** no touch due means no write/cookie; repeated activity does not emit cookies on every request; renewed requests do not renew again merely because `created_at` is old.
4. **Security boundaries:** ordinary/admin idle expiry, absolute expiry, revocation, inactive users, logout, password/MFA revocation, and privilege rotation retain their current outcomes. Expired or revoked sessions cannot renew.
5. **Concurrency and precedence:** parallel ordinary activity cannot regress timestamps or expiry; stale tokens cannot extend rotated/revoked rows; responses explicitly setting or clearing `sid` are not overwritten.
6. **Client errors:** run `api()` and `upload()` with mocked fetch/XHR responses. Assert redirect only for `401 unauthenticated`; assert inline errors for `invalid_credentials`, `invalid_code`, non-JSON 401, network errors, aborts, and server failures. Preserve reauth retry behavior.
7. **Static UI regressions:** update the existing scoped CSS expectations for the landing display/animation and desktop shelf containment. Assert that the mobile media query and unrelated header selectors are not broadened accidentally.
8. **Syntax:** run `node --check` or the repository's ES-module parse check for every modified JavaScript file.

### Focused browser acceptance

Use isolated FastAPI dependency overrides, mocked GET responses, and local sample media, not a production session:

- At 1264 x 749, verify the landing CTA has no layout box initially, reveals smoothly after the hero CTA leaves, and returns when the hero re-enters. Repeat with reduced motion.
- At 899 and 900 pixels, verify the intended breakpoint boundary without a horizontal page scrollbar or clipped focus outline.
- On the desktop shelf, assert shelf alignment with `.sec__body`, glow/title non-overlap during hover, play, and keyboard focus, a visible focus outline, and usable horizontal scrolling with snap behavior.
- Confirm video and frame rectangles still match and that playback/poster behavior still works.
- Recheck a representative mobile viewport and the dashboard deck to establish that their geometry and interactions did not change.
- Check the browser console for new errors.

Capture useful before/after evidence where available. Browser geometry and interaction results must be reported separately from visual screenshot signoff; the current model cannot personally inspect returned screenshots.

### CI

Only focused tests run locally. After an authorized push, use GitHub Actions for the full fast/slow regression tiers, `doctor.py`, `final_audit.py --offline`, static exports, screenshot batches, and other heavy validation. Respect the repository-wide serial workflow concurrency group: one run at a time, no matrix fan-out beyond the existing workflow, and polling no more often than five minutes. Generated exports and cache-busting output must come from project tooling, never manual artifact edits.

## 10. Delivery, deployment, and rollback

Implementation edits occur only in the clean `worktree-saas-launch` checkout. `doomscroller-live` is a deployment target, not a second independently edited source tree.

Production deployment requires separate explicit confirmation and this sequence:

1. Review the exact source diff and verify the launch revision.
2. Create and verify a database backup **before any merge, package operation, restart, or watchdog change**.
3. Preflight the live Git metadata and deployment commands. Normal Git commands currently fail in the moved live worktree, and `update-live.ps1` currently performs its Git merge before its internal backup. Do not assume that script is safe to run unattended; the independent pre-merge backup is mandatory.
4. If the live checkout cannot fast-forward cleanly, stop and report. Do not broadly prune worktrees, rewrite repository metadata, or hand-copy a parallel source tree.
5. Deploy the reviewed launch revision through the approved runtime path, restart, and check local and public health without exposing cookies, tokens, settings secrets, or user data.
6. Verify the unauthenticated health response and the targeted landing/app behavior. An authenticated production check requires a user-authorized session; do not reuse stored browser credentials silently.

No schema migration is planned. Rollback is redeployment of the previous reviewed revision. Retain the verified pre-deployment backup for recovery if startup unexpectedly changes the database.

The watchdog's invalid working directory and the current lack of a listener on port 8700 require a separate administrator-approved repair after the backup. Source implementation and design review do not authorize that operational action.

## 11. Expected implementation surface

The minimal expected source surface is:

- `scripts/saas_serve.py`
- `saas/auth/sessions.py`
- `saas/main.py` for renewal-cookie middleware
- `saas/web/static/js/api.js`
- `saas/web/static/css/site.css`
- `saas/web/static/css/app.css`
- Focused authentication, JavaScript, and web regression tests

`deps.py`, templates, media modules, mobile CSS, the dashboard deck, proxy code, and deployment scripts should remain unchanged unless a directly related failing regression proves that the approved design cannot otherwise be completed. Any such discovery returns to design review rather than silently expanding scope.
