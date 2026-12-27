# SaaS build contract

Single source of truth for the parallel build. If you change an interface you own, update this file
in the same change. If you need an interface you don't own, code against what is written here and use
`app.dependency_overrides` / monkeypatch in tests until the owner lands it.

## Product scope

The SaaS sells the **clipper**: a creator pastes a link to (or uploads) a long video they have the
rights to, and gets finished 1080x1920 Shorts back: sentence-accurate cuts, word-level captions
(English via Deepgram, Hindi via Sarvam), speaker-focus framing, B-roll, sound effects, music bed,
memes, AI titles/descriptions/hashtags, and (later) scheduled posting to their own YouTube channel.

**Out of scope, never exposed to customers:** the Snapchat Spotlight scrape/crop/repost pipeline, the
owner's growth loop, `app/main.py` (:8000) and `app/review.py` (:8600). The SaaS is its own process
(`saas.main:app`, :8700) with its own database (`SAAS_DATABASE_URL`, default `saas.db`). It never reads
the owner's `.env` (it reads `SAAS_*` / `.env.saas`) and never writes `doomscroller.db`.

## Ground rules for every agent

- Worktree: `D:\Sarthak\Coding\My Codes\Vibe-coding\doomscroller\.claude\worktrees\saas-launch`.
  Work only there. The main checkout (`D:\Sarthak\Coding\My Codes\Vibe-coding\doomscroller`) is
  **read-only** for you: its `content/`, `logs/` and `doomscroller.db` hold the owner's live data.
- Python: SaaS code and tests run on `.venv-saas\Scripts\python.exe` (in the worktree). Pipeline-only
  tests may use `D:\Sarthak\Coding\My Codes\Vibe-coding\doomscroller\venv\Scripts\python.exe`.
- **No git writes.** `git status` / `git diff` / `git log` only. The integrator commits.
- **No new dependencies** without asking the integrator in your final report (the venv is shared).
  Already available: fastapi, sqlalchemy 2, pydantic 2, httpx, jinja2, argon2-cffi, pyotp, segno (QR),
  user-agents, geoip2, email-validator, mcp, pillow, numpy, opencv-headless, yt-dlp.
- Never run `scripts/run.py`, `scripts/clip.py`, `scripts/growth.py` or anything that loads the owner's
  `.env` (it turns on real YouTube uploads). Never print secrets.
- Edit only files you own (table below). Integrator-owned shared files: `saas/config.py` (you may
  append fields inside your own marked section with Edit, never Write), `saas/main.py`, `saas/db.py`,
  `saas/common.py`, `saas/templating.py`, `tests/saas/conftest.py`, `requirements*.txt`, `CLAUDE.md`.
- Tests: `.venv-saas\Scripts\python.exe -m pytest tests/saas -q`. Put yours in `tests/saas/test_<area>_*.py`.
  Fixtures `saas_db` (fresh in-memory schema) and `client` (TestClient) are in `tests/saas/conftest.py`.
- Datetimes are timezone-aware UTC (`saas.common.utcnow()`). Public ids are opaque
  (`saas.common.new_id(prefix)`), never autoincrement ints in URLs.
- JSON errors: `{"error": "<machine_code>", "message": "<human sentence>"}` with a correct status.

## Ownership

| Area | Owner | Paths |
|------|-------|-------|
| Skeleton, config, contract, integration | integrator | `saas/{config,db,common,templating,main}.py`, `saas/models/__init__.py`, `tests/saas/conftest.py`, this file |
| Video pipeline | pipeline agent | `app/clipper/**` (incl. `metering.py` instrumentation), `tests/test_clipper*.py`, `tests/test_memes.py`, `scripts/fetch_memes.py`, `scripts/fetch_sfx.py` |
| Design system + all customer pages | web agent | `saas/web/**`, `saas/models/` none |
| Auth, billing, credits, jobs, API keys, public API v1, MCP | core agent | `saas/auth/**`, `saas/billing/**`, `saas/jobs/**`, `saas/mcp/**`, `saas/models/{core,billing,jobs}.py`, `scripts/saas_*.py` |
| Tracking, consent, fingerprinting, security/abuse, waitlist backend, admin panel | tracking agent | `saas/tracking/**`, `saas/security/**`, `saas/waitlist/**`, `saas/admin/**`, `saas/models/{tracking,security,waitlist}.py` |
| Costs & pricing research | research agent | `docs/saas/costs-and-pricing.md` |
| Outgoing webhooks (API) | API team | `saas/webhooks/**`, `saas/models/webhooks.py`, `tests/saas/test_api_webhooks.py` |
| Autopilot (watch a channel, make and pace Shorts) | autopilot team | `saas/autopilot/**`, `saas/models/autopilot.py`, `saas/web/templates/app/autopilot.html`, `saas/web/static/js/app-autopilot.js`, `tests/saas/test_autopilot.py` |
| Social publishing (YouTube Shorts, Instagram Reels, TikTok) | publishing agent | `saas/publish/**`, `saas/models/publish.py`, `saas/web/static/js/app-publish*.js`, `saas/web/static/js/app-connections.js`, `tests/saas/test_publish_*.py`, `tests/saas/publish_fixtures.py`, `docs/saas/platform-approvals.md` |

## Cross-module interfaces

### Auth (core agent) — `saas.auth.deps`
- `optional_user(request, db) -> User | None` — from the `sid` session cookie.
- `require_user` → 401 JSON for `/api/*`, redirect to `/login?next=` for pages.
- `require_verified_user` → as `require_user`, plus 403 `email_unverified` until the email is verified.
- `require_admin` → user.role == "admin" **and** TOTP enrolled + verified this session; else 403
  (`mfa_required` when the admin has no TOTP or this session has not passed it).
- `require_recent_auth` → 403 `reauth_required` unless the session re-authenticated in the last
  `SAAS_REAUTH_MINUTES` (10). The page then calls `POST /auth/reauth` and retries.
- `require_api_key(scopes)` → for `/api/v1/*` and `/mcp`; `Authorization: Bearer dsk_live_...`.
  Returns `ApiPrincipal(user, key)`.
- `current_session(request) -> AuthSession | None` (set by the deps on `request.state.auth_session`).
- `User` (`saas.models.core.User`, table `users`): `id` (str), `email`, `email_verified_at`, `name`,
  `role` ("user"|"admin"), `status` ("active"|"suspended"|"banned"|"deleted"), `plan_slug`, `created_at`,
  `signup_ip`, `signup_fingerprint`, `signup_country`, `visitor_id`, `referral_code`, `referred_by`,
  `billing_hold` (bool: refund/chargeback; blocks new jobs), `flags` (JSON dict, admin-visible notes),
  `signup_risk` (JSON: the `risk.assess_signup` verdict stored at signup).
- Core tables (all prefixed so no agent collides): `users`, `auth_sessions`, `auth_email_tokens`,
  `auth_totp`, `auth_recovery_codes`, `auth_identities` (Google), `auth_oauth_states`,
  `auth_mfa_challenges`, `api_keys`.
- Errors from every core route use the envelope `{"error", "message"}`; the core routers carry a route
  class that also turns 422s into `{"error": "invalid_request", "message", "fields": [...]}`.

**Auth endpoints** (JSON bodies; when a `sid` cookie is present every POST/PATCH/DELETE needs
`X-CSRF-Token`, per the security middleware). Identity-creating forms also send `fp`, `ts`, `website`,
`cf_turnstile_response`.

| Method & path | Body / query | Response |
|---|---|---|
| `POST /auth/signup` | `{email, password, name?, invite?, ref?, fp, ts, website, cf_turnstile_response?}` | 201 `{ok: true, verify_required: true}` for a new **and** an existing email (no enumeration; an existing owner gets a "you already have an account" mail). Never logs in. Sets an HttpOnly `su` cookie binding this browser to the verify link. `launch_mode=waitlist` needs `invite` (403 `invite_required`). 400 `weak_password` / `breached_password`, 403 `signup_blocked` (risk), 400 `captcha_failed`. The page should say "check your inbox". |
| `POST /auth/login` | `{email, password, fp, ts, website, cf_turnstile_response?}` | `{ok: true, user}` + `sid`, or `{ok: false, mfa_required: true, mfa_token}` when TOTP is on. 401 `invalid_credentials` (same for unknown email). 429 `rate_limited`. |
| `POST /auth/login/mfa` | `{mfa_token, code}` (6-digit TOTP or a recovery code) | `{ok: true, user}` + `sid`. 401 `invalid_code`. |
| `POST /auth/logout` | – | `{ok: true}`, cookie cleared |
| `GET /auth/verify/{token}` | – | small confirm page with a POST button (mail scanners prefetch GETs); bad/expired link → `/verify-email?status=invalid`, or `/login?verified=1` when the address was already verified. |
| `POST /auth/verify/{token}` | form post | consumes the link, verifies, grants the free tier, then 303 → `/app?verified=1` with a session **only in the browser that signed up** (`su` cookie) or one already signed in as that user; otherwise 303 → `/login?verified=1`. Bad/expired link → `/verify-email?status=invalid`, or `/login?verified=1` when the address was already verified. |
| `POST /auth/verify/resend` | – (signed in) | `{ok: true}` |
| `POST /auth/magic` | `{email, next?, fp, ts, website, cf_turnstile_response?}` | always `{ok: true}` |
| `GET /auth/magic/{token}` | – | small confirm page with a POST button (mail scanners prefetch GETs) |
| `POST /auth/magic/{token}` | form post | 303 → `next` or `/app`; with TOTP → 303 `/login?mfa=<mfa_token>` (login page then posts `/auth/login/mfa`) |
| `POST /auth/forgot` | `{email, fp, ts, website, cf_turnstile_response?}` | always `{ok: true}` |
| `POST /auth/reset` | `{token, password}` | `{ok: true}`; every session revoked, user signs in again |
| `GET /auth/google/start?next=/app` | `invite`, `ref`, `fp`, `link=1`, `reauth=1`, `intent=waitlist` | 303 → Google; a signed-in browser → `next`. Unconfigured: browsers → `/login?error=google_unavailable`, JSON → 404 `google_disabled` |
| `GET /auth/google/callback` | Google's query | 303 → `next` (`/app?welcome=1` for a new account), `/login?mfa=...&next=...`, `/signup?waitlist=<referral code>` (joined the waitlist, no account), or `/login?error=<code>` (codes under "Google-only sign-in") |
| `POST /auth/reauth` | `{password}` or `{code}` | `{ok: true, until}` |
| `POST /auth/mfa/verify` | `{code}` | step-up for the current session (admins) `{ok: true}` |

**Account endpoints** (signed in):

| Method & path | Body | Response |
|---|---|---|
| `GET /api/me` | – | `{id, email, email_verified, name, role, status, plan: {slug, name, features}, balance, free: {minutes, shorts}, timezone, notify_ready, mfa_enabled, has_password, google_linked, referral_code, referral_url, created_at, free_credits_granted, billing_hold}` |
| `PATCH /api/me` | `{name?, timezone?, notify_ready?}` (IANA, e.g. `Asia/Kolkata`; 400 `invalid_timezone`; `notify_ready` bool, see "Ready email") | user |
| `POST /api/me/password` | `{current_password?, new_password}` | `{ok}`; other sessions revoked, this one rotated |
| `GET /api/me/sessions` | – | `{sessions: [{id, current, ip, user_agent, created_at, last_seen_at}]}` |
| `DELETE /api/me/sessions/{id}` | – | `{ok}` |
| `POST /api/me/sessions/revoke-others` | – | `{ok, revoked}` |
| `POST /api/me/mfa/totp/setup` | – (recent auth) | `{secret, otpauth_uri, qr_svg}` |
| `POST /api/me/mfa/totp/confirm` | `{code}` | `{ok, recovery_codes: [10]}` (shown once) |
| `POST /api/me/mfa/totp/disable` | `{code}` (recent auth; admins cannot) | `{ok}` |
| `POST /api/me/mfa/recovery-codes` | – (recent auth) | `{recovery_codes}` |
| `GET /api/me/export` | – | JSON attachment of everything we hold about the user |
| `POST /api/me/delete` | `{confirm: "DELETE"}` (recent auth) | `{ok}`; files deleted, row anonymised, sessions/keys revoked |
| `GET /api/keys` | – | `{keys: [{id, name, prefix, scopes, created_at, expires_at, last_used_at, revoked, expired}]}` (`expired` is server-computed: `expires_at` is set and in the past) |
| `POST /api/keys` | `{name, scopes?, expires_in_days?}` (verified, recent auth; plan must include `api`; 1–365 days) | 201 `{id, key, prefix, scopes, expires_at}`; `key` is shown once |
| `POST /api/keys/{id}/rotate` | – (verified, recent auth; plan must include `api`) | 200 `{id, key, ...}` with the same name, scopes and expiry (never extended); the old key is revoked at once; a concurrent rotation of the same key answers 404 |
| `DELETE /api/keys/{id}` | – | `{ok}` |

API key scopes: `jobs:read`, `jobs:write`, `clips:read`, `clips:write`, `billing:read`. Default: all of those.
Opt-in, never in the default set: `publish:read`, `publish:write` (see Publishing), `webhooks:read`, `webhooks:write`
(see Webhooks: an endpoint receives every job's download links, so a key adds one only when it was given the right).

**Production mode** (core agent). `scripts/saas_manage.py init-prod` writes a persistent
`SAAS_SECRET_KEY` (64 url-safe chars) into the SaaS env file (`SAAS_ENV_FILE`, default `.env.saas`,
gitignored), never prints it and refuses to overwrite an existing one. With `SAAS_ENV=prod` the app
refuses to start without a 32+ character secret (`create_app()` raises `SecretKeyMissing`; `saas_serve.py
--check` reports it). `saas_manage.py backup [--keep N] [--dir D]` takes a SQLite online backup
(`saas/jobs/backup.py`: consistent while serving, `PRAGMA quick_check`ed, `saas-YYYYMMDD-HHMMSS-mmm.db`,
newest `SAAS_BACKUP_KEEP`=14 kept, default folder `backups/` beside the DB; Postgres: use pg_dump), and
`saas_serve.py` runs one whenever the newest is older than `SAAS_BACKUP_EVERY_HOURS`=24.

**Off-site backups** (`saas/jobs/offsite.py`; the site's side is `edge/functions/_lib/backup.js`). Every
`SAAS_OFFSITE_BACKUP_EVERY_HOURS`=6 the web process snapshots the DB, zips it with `.env.saas` (the restored 2FA
secrets need its `SAAS_SECRET_KEY`) and a manifest of row counts, encrypts the zip (AES-256-GCM; key fingerprint and
backup id bound in) and uploads it to `<SAAS_SITE_URL>/api/backup` in `SAAS_OFFSITE_BACKUP_CHUNK_KB`=48 chunks:
begin (or resume) -> PUT each missing chunk with its SHA-256 -> complete. The site keeps the newest `BACKUP_KEEP`=12
completed backups by its own upload order and prunes only when a new one completes, in the same D1 transaction, so a
failed upload never removes a good one. The encrypted file waits in `backups/offsite/` until the site has it and is
resumed chunk by chunk. Settings: `SAAS_OFFSITE_BACKUP_TOKEN` (the site's `BACKUP_TOKEN` Pages secret, separate from
the waitlist token), `SAAS_OFFSITE_BACKUP_KEY` (32 bytes, urlsafe base64, generated into `.env.saas` at the first
start without one, under a lock file), `SAAS_OFFSITE_BACKUP_URL` (default `SAAS_SITE_URL` + `/api/backup`),
`_RETRY_MINUTES`=30, `_ALERT_HOURS`=24. Failures are logged once a day (`offsite_backup_state.error_logged_on`) and
shown on the admin Overview's Backups card every time; after 24 h without a good backup the owner gets one ntfy alert
a day (`saas/alerts.py`, `SAAS_ALERT_NTFY_TOPIC`, off while empty). The card's "Download recovery kit"
(`GET /admin/backups/recovery-kit.txt`, audited) holds the URL, token, key and the restore command.
`saas_manage.py backup --offsite` also uploads (exit 3 when only the upload failed; `update-live.ps1` warns and
continues). `saas_manage.py restore-offsite [--list | --id X] --out P [--env-out P] [--kit F] [--replace]` downloads,
checks every chunk hash, the file hash, the authentication tag, `integrity_check` and the manifest's row counts, then
writes a new file; an existing file needs `--replace` (it is kept beside the new one), the live DB also needs the app
stopped (its port must not answer), and the old WAL is removed. It runs before `init_db`, so a fresh machine with the
code and the kit is enough.

**Email.** Plain SMTP: `SAAS_SMTP_HOST/PORT/USER/PASSWORD/FROM`, `SAAS_SMTP_STARTTLS` (default on) or
`SAAS_SMTP_SSL` (465). Gmail: `smtp.gmail.com`, 587, STARTTLS, user and from = the Gmail address,
password = a Google **App Password**. `saas_manage.py mail-test <to>` sends one message synchronously and
prints OK or the reason (never the password).

**Ready email** (`saas/jobs/ready_mail.py`, a thread `saas_serve.py` starts in the web process every 30 s). Jobs take
20-30 minutes and the waiting screen says the tab can close, so a clip job that ends `done` with clips gets one mail
to its owner: subject "Your N Shorts are ready: <source title>" ("Your highlights video is ready: ..." for
highlights), up to 3 clip titles ("and N more"), one button to `SAAS_PUBLIC_URL/app/jobs/<id>`, text and HTML parts
in the app's dark style, no tracking pixel. A `failed` job gets "Your Shorts didn't work out: <title>" with the job's
customer-safe `error_message` and "No credits were used". No mail for `canceled`, `via="autopilot"` or re-render jobs.
- **Exactly once.** Nothing is hooked into the job paths, so a mail can never fail or delay a job. Each tick reads
  final jobs finished in the last 3 h and claims each with a guarded UPDATE of `jobs.ready_mail` (null or a due
  `retry` -> `sending`, the rowcount decides), then records `sent`, `skipped` or `retry` (`ready_mail_at` = when).
  A refused send is retried every 10 min inside those 3 h. A process that dies mid-send leaves `sending`, which is
  never sent again (at most once rather than twice). The first start after deploy mails jobs finished in the 3 h before.
- **Skipped** (logged, never retried): `users.notify_ready` off ("Email me when my Shorts are ready" on /app/settings,
  on by default, in `/api/me` and the export; `delete_account` turns it off), an inactive account, no clips left, or
  SMTP off (`SAAS_SMTP_HOST` empty).

**Google-only sign-in** (`SAAS_AUTH_GOOGLE_ONLY`; `saas/auth/policy.py`; setup in docs/saas/google-sign-in.md).
The owner's choice: Google is the only way in, and no sign-in email exists. With SMTP configured, invites and 2FA
notices are still emailed (owner, 2026-12-01).
- **Default.** Unset (or `auto`), it is on when `SAAS_GOOGLE_CLIENT_ID`/`SECRET` are set and `SAAS_SMTP_HOST` is
  empty. `true`/`false` force it. `policy.google_only()` reads settings live, and pages get `google_only` from
  `_base_context`. `saas_serve.py --check` prints `sign-in=...`, and in prod refuses Google-only with no Google client.
- **Off in this mode:** `POST /auth/signup`, `/auth/login`, `/auth/magic`, `/auth/forgot`, `/auth/reset`,
  `/auth/verify/resend` and `/api/me/password` answer 404 `{"error": "google_only", "sign_in": "/login"}`.
  `/auth/reauth` refuses a password (400 `google_only`). `/forgot`, `/reset/*`, `/verify-email`, `/auth/verify/*`
  and `/auth/magic/*` 303 to `/login?notice=google_only`.
- **Still on:** `/auth/login/mfa`, `/auth/mfa/verify`, `/auth/logout`, and `/auth/reauth` with a TOTP code.
- **Pages.** `/login` and `/signup` show Google's own button (`static/vendor/google-signin`, unmodified PNGs) and one
  line saying we keep only name and email. The settings page drops the password panel. The re-auth dialog offers
  Google (or a 2FA code). When the flag is false, the old email/password pages are unchanged.
- **Mail only with SMTP.** `policy.mail_allowed()` is on in this mode only when `SAAS_SMTP_HOST` is set; then invites
  (single, batch, resend, auto-invite), app-side waitlist confirmations and 2FA notices are emailed, while the
  verification, magic-link and reset mail stays unreachable (its routes 404). Without SMTP, as below:
  `mailer.send`, `mailer.send_test` and `waitlist.emails.send` return before doing anything.
  Callers check `policy.mail_allowed()` first, so they never call them. App-side waitlist joins are confirmed at
  once, with no double opt-in, as on the edge. Invites become links: the admin API returns `invite_url`, the batch
  returns `links`, and `resend` returns `"link"`. `invite_sends` stays 0.
- **Accounts.** `validate_id_token` refuses an address Google has not verified, so an existing account is linked only
  through `email_verified`. `service.find_user_for_google` matches the exact address. For gmail.com it also matches
  one verified account with the same canonical form (dots and +tags), which is how a password-era account gets in.
  A new account gets `/app?welcome=1` and its free tier at once (Google verified the address).
- **`/auth/google/start`** takes `next`, `invite`, `ref`, `fp`, `link=1`, `reauth=1` and `intent=waitlist` (see
  "Waitlist with Google"). A signed-in browser without `link`/`reauth` is sent straight to `next`.
  - `reauth=1` confirms the signed-in user: another Google account fails with `reauth_other_account`, and the new
    session resets `reauth_at`.
  - Google gets `login_hint` with an invite's address, or the signed-in user's on re-auth.
  - Browser navigations get pages, not JSON: unconfigured or rate-limited goes to `/login?error=google_unavailable`
    or `rate_limited`.
- **`/auth/google/callback`** ends signed in, at `/login?mfa=<token>&next=<next>` (`/auth/login/mfa` then answers
  `{ok, user, next}`), on the waitlist at `/signup?waitlist=<referral code>`, or at
  `/login?error=<code>[&next=][&invite=][&reauth=1]`.
  - Codes: `google_cancelled` (`access_denied`), `google_blocked` (policy/org errors), `oauth_state_mismatch`
    (another browser), `oauth_state_expired` (over 10 min or already used), `google_failed`,
    `google_unreachable`, `oauth_unverified_email`, `invite_required` (shown as `invite_other_email` or
    `invite_expired` when the invite is known), `signup_blocked`, `account_unavailable`,
    `google_linked_elsewhere` and `reauth_other_account`.
  - `/login` renders `auth/error.html` for each. Its retry button repeats the same attempt.
  - A replayed callback in a signed-in browser just continues to `next`.
- **Admin.** `saas_manage.py grant-admin <email>` (alias `make-admin`) works before the first sign-in. It creates a
  passwordless, unverified admin row, which the first Google sign-in claims. A Google-verified address on
  `SAAS_ADMIN_EMAILS` skips the invite gate and the risk block. Admin access still needs TOTP:
  Google → `/app/settings` 2FA → `/admin`. Later sign-ins pass the TOTP step and land on `next`. The 2FA-denied page
  links `/login?stepup=1&next=/admin` (a session step-up through `/auth/mfa/verify`) and the settings page.
- **Invites** are bound to the waitlist address. `saas_manage.py invite <email> [--add]` prints
  `SAAS_PUBLIC_URL/signup?invite=<code>`. The admin waitlist page has "Copy invite link". That page's one button is
  `/auth/google/start?invite=<code>`. A Google sign-in without the code uses the invite of the verified address's
  waitlist entry, as if they opened the link (`routes._own_invite`): only the exact address, or any spelling of a
  gmail.com one, since elsewhere a +tag may be another mailbox.
- **Waitlist with Google** (owner, 2026-12-01). In `launch_mode=waitlist`, a Google sign-in with no account, no
  invite in the attempt and no invite of their own joins the waitlist instead of ending on `invite_required`:
  `saas.waitlist.service.join_verified` adds the Google-verified address confirmed at once (no double opt-in, no
  email at all: the page is the confirmation), `source` `{"via": "google"}` (the admin list shows "via google"), the
  attempt's `ref` as a waitlist referral code, the same risk refusals as `POST /api/waitlist` plus disposable
  domains. Someone already listed (from the site or the app, any spelling) keeps their place; a pending entry is
  confirmed. No account, session or name is kept. The callback then 303s to `/signup?waitlist=<referral code>`,
  which shows their place in line and referral link (no address: the code is public) while the entry is
  `confirmed`, else the normal sign-up page. Still `/login?error=invite_required`: an invite in the attempt that
  failed (wrong account, expired, unknown), a `removed` entry, a refused address, an alias's entry that holds an
  invite; an expired invite of their own shows `invite_expired`. `intent=waitlist` is the landing page's "Join the waitlist with Google" button; it needs no
  handling, since a plain sign-in by the same person ends the same way. Existing accounts and admins sign in as usual.

**Edge trust** (`SAAS_TRUST_PROXY=edge`, `SAAS_EDGE_SECRET`; `saas/auth/edge.py`, installed outermost by
`saas.mcp.mount`). For a Cloudflare Pages Function in front of the origin. Every request must carry:
- `X-DS-Edge-Auth: <SAAS_EDGE_SECRET>`, compared in constant time;
- `X-DS-Client-IP: <visitor IP>` (from `CF-Connecting-IP`);
- `X-DS-Client-Sig: hex(HMAC-SHA256(key=SAAS_EDGE_SECRET, msg="<ip>|<floor(unix_seconds/60)>"))`, accepted
  for the current minute ±10. `<ip>` is any text form of the same parsed address: Python's canonical
  `str(ipaddress.ip_address(ip))`, the proxy's folded form for an IPv4-mapped address (`::ffff:a.b.c.d` →
  `a.b.c.d`), or the header's own text as received (e.g. upper-case IPv6).
- **Clock skew (#258).** The window was ±2 and is now ±10 minutes so a drifting origin clock (the laptop's
  `w32time` stopped, +265 s) degrades instead of 403-ing every request. Trade-off: a captured
  `(ip, sig, minute)` stays valid for 21 minutes instead of 5; it still requires `SAAS_EDGE_SECRET` and the
  exact same client IP (wrong IP, wrong secret or tampered sig never verify). On a match more than 2 minutes
  from the origin clock the gate logs a warning `edge clock skew: signed minute is ±N min from origin clock`.
  A `bad_client_ip` denial logs `edge bad_client_ip ip_form=<mapped|ipv4|ipv6|invalid> sig_len=<n>
  sig_prefix=<first 8 hex> skew_minutes=<offset or None>`, where `skew_minutes` comes from a ±120-minute
  probe that is only logged, never accepted — a genuine but too-far-off signature is visible as skew, a
  tampered one shows `None`. No IP and no full signature are logged. `edge.install` logs the window and the
  `w32time` requirement at startup in edge mode.

Anything else gets 403 (`edge_only`, `bad_client_ip`, or `edge_headers` for duplicated X-DS-* headers),
so the raw origin URL is useless. An empty secret refuses everything. The Python form of the received
header becomes the connection address and the X-DS-* headers are removed, so `client_ip()` and every
per-IP limit and ban see the real visitor (a dotted-quad header stays dotted-quad). **The proxy must drop any client-sent `X-DS-*` headers before adding its own, and
must also carry `/webhooks/*`** (BMC etc. can then only reach the origin through it).

**Two origins** (order and rollback in docs/saas/go-live.md). The app and the marketing site never share an origin,
because the site loads Google Analytics and Clarity, and a script on the app's origin could read the `csrf` cookie and
call the API as the signed-in user.
- **The app: `https://doomscroller-app.pages.dev`.** The Pages project `edge-app/pages/` is named in
  `edge-app/app-origin.json` (`pages_project`), the one place the origin is set; `pages/wrangler.toml`'s `name` must
  match, and a test checks it. `SAAS_PUBLIC_URL` and `SAAS_BMC_RELAY_URL` are exactly this origin. Its only Function
  hands every path, `/static/*` included, to the Worker below over the service binding `APP`. The request goes on
  unchanged: URL, headers, body stream and `redirect: "manual"`. The response comes back unchanged too: status, every
  `Set-Cookie`, the app's CSP and cache headers, and the streamed body. So the app's own CSS and JS come from the
  laptop with `Cache-Control: no-cache` and validators (`saas.main._RevalidatingStaticFiles`), never from an export.
  On a preview or branch alias of that origin (`*.<origin host>`) requests 307 to it. On any other host the Function
  fails closed with 503 `edge_misconfigured` and never forwards or redirects, because Pages silently suffixes a taken
  project name and the configured origin would then be someone else's (go-live.md step 1 claims and checks the
  name). When the binding is missing or the Worker throws, the Function serves the Worker's own offline page and JSON
  envelope (`edge_error` for a throw).
  The marketing site's own pages are not the app's: GET/HEAD of the pages in `saas/web/site_pages.json` (`/`,
  `/pricing`, the legal pages, `/waitlist/thanks`; the one list, also read by `routes.MARKETING_PATHS` and checked
  against the export's `PAGES`) get a 302 to the same path and query on the site, and `/api/waitlist*` a 404
  `moved` naming it, before the Worker is called. `SAAS_SITE_URL` (the site's origin) tells the app the same:
  `robots.txt` becomes `Disallow: /`, `/sitemap.xml` a 404, marketing pages it renders name the site as canonical,
  and `partials/header.html` / `partials/footer.html` link to the site (`saas.web.routes._base_context`). Unset,
  the app is its own marketing site, as in local development.
- **The marketing site: `https://doomscroller-studio.pages.dev`** (`edge/`) has no binding to the app. Its first
  middleware (`edge/functions/_lib/app.js`) recognises the app's paths, matched decoded, with slashes collapsed and
  no trailing slash: exactly `/app`, `/login`, `/signup`, `/logout`, `/settings`, `/admin`, `/mcp`, `/verify-email`,
  `/forgot` and `/_relay`, plus everything under `/app/`, `/auth/`, `/settings/`, `/admin/`, `/admin-static/`, `/api/`,
  `/mcp/`, `/files/`, `/webhooks/`, `/_relay/`, `/billing/`, `/reset/`, `/ts/` and `/waitlist/confirm/`. The
  exception is `/api/waitlist` and everything under it, the live waitlist. A GET or HEAD of an app page gets a 302 to
  the same path and query on the app origin. `/api/*`, `/mcp*`, `/webhooks/*`, `/_relay/*` and every other method get
  404 `{"error": "moved", "message": "... <app origin><path>"}`, because programs drop `Authorization` on a
  cross-origin redirect and must not re-send bodies. `edge/test/site-routing.test.mjs` fails when `saas.main:app`
  has a route the site neither recognises nor serves itself, so **a new top-level app path must be added to
  `app.js`**. The static export points its links into the app (`href="/login"`, `/signup`, `/app...`, `/auth/...`) at
  the app origin (`SAAS_APP_URL`, default from `app-origin.json`) and ships none of the app's own CSS or JS
  (`APP_ONLY` in `scripts/saas_export_static.py`); `scripts/deploy_site.ps1` sets `SAAS_API_BASE_URL` to the app
  origin, so the landing page's API and MCP examples are real.

**Edge Worker and BMC relay** (`edge-app/`, `saas/billing/bmc_relay.py`; details in docs/saas/beta-edge.md).
The proxy above is a Worker (`doomscroller-app-edge`; deliberately not the Pages project's name) with no public URL (`workers_dev = false`, `preview_urls = false`).
Only the app's Pages project reaches it, and it reaches the laptop through a Workers VPC binding. It is the trust boundary:
it drops client `X-DS-*`, `X-Forwarded-*`, `Forwarded`, `X-Real-IP`, `True-Client-IP` and `CF-*` headers, and any
`Authorization` that is not `Bearer` (the app accepts nothing else), and signs the visitor's `CF-Connecting-IP`, as it arrives over the binding, in its canonical form
(IPv4-mapped folded to the dotted quad, otherwise `str(ipaddress.ip_address(ip))`; the gate accepts either
form and the raw header text for the same parsed address; shared vectors in `edge-app/test/vectors.json`). If the laptop is unreachable it answers 503 `studio_offline` (504 `studio_timeout`
for a GET with no answer in 60 s). That is a branded HTML page for browsers and `{"error", "message"}` for
`/api`, `/mcp`, `/files` and `/webhooks`. The app's own responses pass through unchanged. The Worker answers
`POST /webhooks/bmc` itself; the app never sees it. Relay endpoints (`Authorization: Bearer <RELAY_TOKEN>` =
`SAAS_BMC_RELAY_TOKEN`, 32+ chars):
- `GET /_relay/bmc/events?after=<seq>&limit=<1-100>` → `{ok, events: [{seq, event_id, type, live_mode, created,
  attempt, received_at, signature, body_b64, failures, last_error}], next_after, more}`. Returns unacked events
  oldest first and does not consume them. `body_b64` is the exact signed body.
- `POST /_relay/bmc/ack {acks: [{seq, result: /^[a-z_]{1,32}$/, detail?}]}` (≤200) → `{ok, acked,
  errors_recorded}`. `result: "error"` counts a failure and keeps the event queued. Any other result removes it.
- The Worker stores each distinct body once (by SHA-256). It refuses bad signatures with 400 and stale events
  with 200 `ignored`, answers 503 when D1 fails, and deletes acked rows after 90 days.
- The poller (`SAAS_BMC_RELAY_URL`, `SAAS_BMC_RELAY_TOKEN`, `SAAS_BMC_RELAY_POLL_SECONDS`=30; started by
  `saas_serve.py` in the web process) re-runs the `/webhooks/bmc` checks with the same code:
  `verify_bmc_signature`, the test-event rule, then `process_event` + `bmc.stable_key`. One difference: age is
  measured from `received_at`, not now. It acks definitive results; 5xx, signature mismatches and undecodable
  bodies stay queued.

**Edge waitlist -> app invites** (core agent, `saas/auth/waitlist_bridge.py`). The live waitlist is D1
(edge/); app signup redeems invites against the app's `waitlist_entries`. **Automatic since 2026-11-30:**
`saas/waitlist/edge_sync.py` pulls edge `GET /api/waitlist/sync` (bearer `SAAS_WAITLIST_SYNC_TOKEN` = the site's
`WAITLIST_SYNC_TOKEN`; `SAAS_WAITLIST_SYNC_URL`) every 5 minutes in the web process and on opening `/admin/waitlist`
(at most once a minute), with `import_rows(..., include_flagged=True, preserve_app_state=True)`: new people are added
(flagged ones marked), existing ones keep their app status, flag and invite, canonical duplicates are skipped. The
cursor (`seq`) is in `waitlist_sync_state`; a full pass from 0 runs hourly for referral counts. The edge dashboard
is off (`WAITLIST_ADMIN_ENABLED`). By hand, still:
`scripts/saas_manage.py import-waitlist <export.csv> [--invite N] [--include-flagged] [--dry-run] [--out invites.csv]`
(and `--outstanding` to re-export every issued, unredeemed invite):
- Reads exactly what edge `/waitlist-admin/export.csv` writes (admin.js `toCsv`: BOM, CRLF, quoting, and the
  `safeCell` formula apostrophe, which is undone).
- Upserts by normalised email, keeping `seq` (join order), position (`rank_key = seq -
  waitlist_referral_bump x referrals_counted`, the formula both sides use), referral code/count and
  referrer, `created_at`, country, role, channel, first-touch source and risk reasons. Imported waiting
  entries are `confirmed`. Flagged rows are skipped unless `--include-flagged`; an entry flagged later is
  held from invites. Edge `removed` removes (and voids an unused invite); a `joined` entry is never touched.
  Idempotent: re-importing the same file changes nothing and never undoes issued invites.
- `--invite N` invites the top N un-invited, unflagged, waiting entries by position (`saas.waitlist.service.invite`,
  no email sent) and prints/writes `email,invite_code,signup_url,expires_at` with
  `signup_url = SAAS_PUBLIC_URL/signup?invite=<code>`. The owner sends them (the app itself never emails in
  Google-only mode; that page's one button is `/auth/google/start?invite=<code>`).

### Security (tracking agent) — `saas.security`
- `limits.enforce(request, bucket: str, limit: int, window_s: int, key: str | None = None)` — raises
  429 `{"error":"rate_limited"}`; key defaults to client IP. `limits.hit(...) -> bool` non-raising.
- `turnstile.verify(token: str | None, ip: str) -> bool` — True when no secret is configured (dev).
- `risk.assess_signup(db, request, email, fingerprint) -> Verdict(score: int, reasons: list[str],
  block: bool, grant_free_credits: bool)` — disposable email, IP/fingerprint clusters, Tor/datacenter,
  velocity, honeypot/timing. Core agent calls it on signup and only grants free credits when allowed.
- `events.log(db, kind, severity, *, ip=None, user_id=None, fingerprint=None, detail=None)`.
- `middleware.install(app)` — security headers (CSP, HSTS in prod, frame-deny, nosniff, referrer,
  permissions), request-size caps, ban checks, global per-IP limits, **CSRF**: double-submit cookie
  `csrf` set on every HTML response; every state-changing `/api/*`, `/auth/*`, `/admin/*` request
  with a session cookie must send header `X-CSRF-Token` equal to it. Exempt: `/webhooks/*`,
  `/api/t*` (beacon; origin-checked), `/api/v1/*` and `/mcp` (API key, no cookies).
- Forms that create identities (waitlist, signup, login, magic link) post: `fp` (fingerprint hash
  from the tracker), `ts` (ms timestamp the form rendered), `website` (honeypot, must be empty),
  `cf_turnstile_response` when Turnstile is configured.
- As built (Python, parked after the edge pivot): state-changing `/api/*`, `/auth/*`, `/admin/*`
  requests with a cross-site `Origin`/`Referer` get 403 `bad_origin` (paths ending `/callback` exempt);
  CSRF compares any non-empty `csrf` cookie with `X-CSRF-Token`. Templates get `request.state.csp_nonce`
  (use `<script nonce="{{ request.state.csp_nonce }}">`; the CSP has no `'unsafe-inline'` for scripts)
  and `request.state.csrf_token`. `events.log(...)` commits the caller's session by default
  (`commit=False` to defer). `risk.assess_signup` also takes optional `honeypot=`, `form_ts=`,
  `turnstile_ok=`; call `risk.record_signup(db, user_id, email, ip, fingerprint)` after creating a user.
  `/api/uploads` gets a body-cap backstop of `max_upload_mb + 64` MB so the route's own 413 fires first; a chunked
  upload's part (`PUT .../uploads/sessions/{id}/parts/{n}`, both prefixes) gets `upload_part_mb + 1` MB and its
  `complete` 1 MB.
  `saas.security.maintenance.run_once()` (retention + Tor list) is not wired to any scheduler yet.
  The waitlist mailer call adapts to the core's `mailer.send(to, subject, paragraphs, button)`.

### Tracking (tracking agent) — `saas.tracking`
- Pages include `<script src="{{ asset('/ts/t.js') }}" defer></script>` (web agent adds it to the
  base template). t.js handles consent, the `vid` first-party cookie, fingerprinting, batching.
- `window.dsTrack(name, props)` for custom events; `window.dsFingerprint()` → `Promise<string>`;
  t.js fills every `input[name=fp]` automatically.
- Markup hooks the web agent must add: `data-track-section="<name>"` on every landing/pricing section
  (dwell + scroll attribution), `data-track="<name>"` on every CTA/link/toggle worth counting,
  `data-track-mask` on anything sensitive (replay masks all inputs anyway).
- `identity.visitor_id(request) -> str | None`; `identity.link(db, visitor_id, *, user_id=None,
  waitlist_id=None)` — core agent calls `link` on signup/login so a user's pre-signup journey shows.
- Endpoints: `POST /api/t` (batched events), `POST /api/t/replay` (rrweb chunks), `POST /api/consent`.

### Waitlist (tracking agent) — `saas.waitlist`
- `POST /api/waitlist` body `{email, role?, channel_url?, ref?, fp, ts, website, cf_turnstile_response?}`
  → `{ok, position, referral_url, already}`. Double opt-in email; referrals move people up.
- `GET /waitlist/confirm/{token}`; `GET /api/waitlist/me?code=<referral_code>` → position/referrals.
- `waitlist.redeem_invite(db, code, email) -> WaitlistEntry | None` — core agent's signup calls it in
  `launch_mode=waitlist`.
- `waitlist.service.find(db, email)` (the entry for an address or another spelling of it, earliest first) and
  `join_verified(db, request, email, *, ref, fp) -> WaitlistEntry | None` (a Google-verified join; see "Waitlist
  with Google" under Auth).
- **Launch implementation: `edge/` (Cloudflare Pages Functions + D1), not Python.** Same request/response
  shape, with these differences: no double opt-in (entries are `joined`, `confirmed_at` reserved), no `fp`
  (ignored), optional extra body fields `page_url` (location.href, for UTM) and `referrer`
  (document.referrer); without them UTM comes from the `Referer` header. Responses also carry
  `referral_code`. Errors: 400 `invalid_email` / `disposable_email` / `too_fast` / `turnstile_failed` /
  `bad_request`, 403 `bad_origin` / `blocked`, 413 `payload_too_large`, 429 `rate_limited` (+`Retry-After`),
  503 `misconfigured`. A filled honeypot gets a fake `200 {ok: true, position: null}`. `GET
  /api/waitlist/me?code=` → `{ok, status, position, total, referrals, referral_url, referral_code}`; `position` and
  `total` count only people still waiting (`status = 'joined'`, unflagged), and an invited row also carries
  `sign_in_url` (`<app>/signup?invite=<code>` while open, `<app>/login` once `signed_up`, null with
  `invite_expired: true`) and `invite_expires_at`. The invite code works only for the Google account of its email, so
  it may be shown to whoever holds the (public) referral code. `/waitlist/thanks/` shows "You're in" with that link.
  Sync: `GET /api/waitlist/sync?after=&limit=` (bearer `WAITLIST_SYNC_TOKEN`, edge `functions/_lib/sync.js`).
  Status push, the other way: `POST /api/waitlist/status {updates: [{id, seq, state: waiting|invited|redeemed|removed,
  invite_code?, invite_expires_at?}]}` (same bearer, at most 100, matched on id AND seq, never email; one transaction;
  `{ok, matched, missing}`). The app sends it after each good sync (`saas/waitlist/site_status.py`) for entries that
  came from the site, once per decision (`waitlist_entries.site_state` holds what the site acknowledged).
- **Auto-invite** (`saas/waitlist/auto_invite.py`, off by default). `SAAS_AUTO_INVITE=off|dry_run|on`,
  `SAAS_AUTO_INVITE_DAILY_CAP`=20 (rolling 24 h, this job's own `InviteBatch(created_by="auto-invite")` rows),
  `_PER_RUN`=5, `_MAX_QUEUE`=3 (hold while that many jobs are queued or running), `_MAX_AI_FAILURES`=3 (hold after that
  many failed LLM calls, from finished jobs' `meter["llm"][*]["failed"]`, in the last hour; that count fails closed),
  and it also holds while the engine's `ai_wait()` (the per-model capacity tracker) says every model is at its limit,
  `_EVERY_MINUTES`=20. The admin Waitlist page's Auto-invite card
  overrides mode and caps (`auto_invite_config`; audited), shows the last 24 h count, the live signals, the next five
  in line and the last runs (`auto_invite_runs`, 30 days), and can run it once. Order: place in line (`rank_key`,
  `seq`), as the manual batches; flagged and invalid/disposable addresses are skipped. Each pick is claimed with a
  conditional UPDATE (`status='confirmed' AND invite_code IS NULL`), so nobody is invited twice.
  Admin (404 unless `WAITLIST_ADMIN_ENABLED=true`): `GET /waitlist-admin/` (the bare path 308s there, before any challenge, so Basic credentials cover only
  that directory), `GET /waitlist-admin/export.csv` (HTTP Basic `ADMIN_PASSWORD`, behind Cloudflare
  Access; it was `/admin` until the app's admin panel took that path on the same address).
  Site-wide security headers and the page CSP (per-response nonce, Turnstile + GA4 + Clarity hosts)
  come from `edge/functions/_middleware.js`, which replaces any CSP in `public/_headers` on HTML pages.

### Billing (core agent) — `saas.billing`
- Credits are **minutes of source video**; 1 credit = 1 source minute. **A job costs
  max(ceil(source minutes), 3 x ceil(finished minutes))** (`SAAS_FINISHED_MINUTE_MULTIPLIER`=3; 0 = source
  minutes only); `job.charge_basis` records which term won. Normal jobs pay source minutes (23 min, 3 x 25 s ->
  23); a short source cut into many long clips pays for the output (5 min, 10 x 60 s -> 30). The free meters use
  the same number. See docs/saas/pricing.md.
- **No cap on Shorts per job** (owner decision, 2026-11-30). `clips` is a number (1 or more) or `"auto"` ("As many
  as possible"); no plan carries a Shorts limit (the retired `features.max_clips` is stripped from live rows by
  `catalog.ensure_seeded` and never served). The video decides: moments never overlap, each runs between the
  configured min and max seconds, and only moments the AI scores at or above its threshold are cut. A number N gets
  up to N of those; fewer means the job's first note says so ("This video had 7 strong moments."). The one limit is
  an abuse guard that scales with length, not a product cap: **at most one Short per
  `SAAS_SECONDS_PER_SHORT_GUARD`=30 seconds of source** (`service.clip_ceiling`; the clipper applies the same 30 s in
  `standalone.clip_target`). Where nothing scores moments (no AI, or frames with a text-only model), `"auto"` takes
  `standalone.AUTO_WITHOUT_A_JUDGE`=3 rather than tiling the video.
- **Paying per Short** (`saas.jobs.budget`). Creating a job reserves what it needs to start: its first Short at its
  longest, `charge_for(source, min(max_clip_seconds, source length))` (for a video of 3 minutes or more, its length
  in minutes); `job_quote`'s `credits`. Before rendering each further Short the engine calls `allow_clip(index,
  finished_s)`; the worker's `ClipGate` tops the hold up (`ledger.hold`, one guarded debit of the difference) to
  `charge_for(source, finished so far + one more Short at its longest)`, and for a free job one more free Short. If
  the balance (or a free meter) can't cover it, the run stops and keeps the Shorts made ("Your balance covered 4
  Shorts, so the job stopped there."); it also stops starting Shorts `SAAS_JOB_CLIP_MARGIN_MINUTES` before
  `SAAS_JOB_TIMEOUT_MINUTES`, so a long job keeps its Shorts instead of timing out with none. At the end
  `budget.fit` makes the hold cover the real charge, topping it up as far as the balance goes or keeping only the
  Shorts it pays for, in order (a render on GitHub Actions can't ask, so it is sent at most the Shorts the balance
  pays for, `budget.affordable`, and is trimmed the same way), with 2 s per Short of tolerance
  for an ending sting; then one settlement charges exactly `charge_for(source, finished)` of what was kept, never
  above the hold. A failed or canceled job releases every hold. `Job.credits_reserved` / `shorts_reserved` track
  the hold as it grows.
- **Long highlights, one rule with Shorts** (docs/saas/highlights.md). A highlights video is a finished output of
  its length, so it costs `charge_for(source, its length)` like any job; its source minutes are every link's
  together. The target (`options.minutes`: 3, 5 or 10) may be at most 1/`SAAS_FINISHED_MINUTE_MULTIPLIER` of the
  source (at least 1x when the rule is off; 400 `source_too_short` otherwise), and the engine never runs past it, so
  the source term always wins: the quote (`service.highlights_quote`, `credits == credits_max`) is exactly the charge,
  the total source minutes rounded up. The job holds all of it at creation (`ledger.reserve`, `shorts=1`: the free
  tier counts the video as one Short), settles it on the video (its finished length capped at the target), and
  releases it on failure or cancel; no per-Short gate. The catalog (`public_catalog()["highlights"]`) and /pricing
  print the same terms (`service.highlights_terms()`).
- **Prompt to video, one rule with the rest** (docs/saas/motion-product.md). A video from a prompt has no source
  minutes, so it pays only the finished term, at `SAAS_MOTION_MINUTE_MULTIPLIER`=10: **10 x ceil(finished minutes)**
  (`service.motion_credits`; a Short of up to 60 s costs 10). Nothing is held while the script is written, checked,
  rewritten or reviewed; confirming it holds exactly `service.motion_quote(seconds)` (`ledger.reserve`, `shorts=1`), the
  video is charged `min(held, motion_credits(its length))`, and a failed or canceled render releases it all. A remake
  after an edit is a new job and pays only its render. The catalog (`public_catalog()["motion"]`) and /pricing print
  `service.motion_terms()`, which is `None` (nothing printed) while `SAAS_MOTION_ENABLED` is off, the default.
- **Free tier**: once per verified identity (one inbox after Gmail dot/+tag folding, one device
  fingerprint, and the risk verdict must allow it), **10 shorts OR 10 source minutes, whichever runs out
  first**, watermarked. Two meters on the account (`free_minutes`, `free_shorts`), separate from paid
  credits; numbers live in the free plan's features (`free_grant_minutes`, `free_grant_shorts`), so
  they are admin-editable. A job is funded entirely by the free meters or entirely by paid credits, in this
  order: the free meters when they cover the whole job (`credits_max` minutes and every Short it may make), else
  paid credits when they cover its start, else the free meters when they cover its start, in which case the job
  stops where they run out. So a paying customer with free Shorts left is never held back by them, and someone
  with only the free tier gets every Short it pays for. Settling a free job charges the minutes used and the
  clips actually produced and returns the rest. Granted when the email is verified.
- **Prices (owner-approved, published, rupees only)** in `seed_catalog.json`, comparison in
  docs/saas/pricing.md:
  - Packs (never expire): ₹99 = 250 min, ₹349 = 1,000 min, ₹1,499 = 5,000 min.
  - Plans, monthly / yearly (10x monthly, 1-month rollover): Creator 1,000/mo ₹299 / ₹2,990, Pro 3,000/mo
    ₹799 / ₹7,990, Autopilot 3,000/mo ₹999 / ₹9,990 (Pro plus Autopilot; see Autopilot), Studio 10,000/mo
    ₹2,499 / ₹24,990.
  - API + MCP on every paid plan; priority queue on Studio (paid plans also queue ahead of the free tier).
  - USD rows for every country but India (2026-12-04); no PPP or BYOK rows.

  `billing_plans.published` / `billing_packs.published` still gate listing and checkout (404), so an item
  can be hidden by flipping it. Since 2026-12-04 the seed also carries USD prices and maps IN -> INR
  (`region_tiers`): India sees and pays rupees, every other country `SAAS_DEFAULT_CURRENCY` (USD); see
  docs/saas/pricing.md "Worldwide". **Web agent:** the landing page's
  seed-file fallback (`saas/web/routes.py`) should also skip `"published": false` items.
- `catalog.public_catalog(db, country: str | None) -> {"currency", "plans": [...], "packs": [...],
  "free": {minutes, shorts, rule, features}}` —
  plans and packs are DB rows editable in admin (seeded from `saas/billing/seed_catalog.json`), with
  per-currency prices and optional regional (PPP) price tiers. Each pack also carries `per_credit_minor` (exact, for
  comparing packs) and `per_minute` (`"₹0.40"`: `saas/billing/money.py format_per_minute`, minor unit, half up, two
  decimals). Every page prints a price per minute through that one function (the app prints `per_minute` as sent), so
  /pricing, the home page and /app/billing can never round it differently.
- `ledger.balance(db, user_id) -> int`; `ledger.grant/reserve/settle/release(...)` — append-only ledger,
  idempotency keys, never negative.
  - `ledger.grant(db, user_id, amount, *, kind, idempotency_key, note=None, actor_id=None, payment_id=None,
    bucket="other") -> CreditEntry | None` (None = that key was already applied). Admin adjustments use
    `kind="admin_adjust"` with `actor_id`; a negative adjustment goes through `ledger.debit(...)`, which
    clamps at the balance and records the shortfall in `meta`.
  - `ledger.reserve(db, user_id, job_id, amount, *, shorts=0, cover=None)` raises `ledger.InsufficientCredits`
    (with `shorts>0` the free meters can fund it, in the order above, `cover` = (minutes, Shorts) being the whole
    job; `entry.meta["source"]` is `"free"` or `"credits"`). `ledger.hold(db, job_id, minutes, *, shorts=0) ->
    bool` makes the job hold at least that much, debiting only the difference from whatever funds it (never
    both); False when it can't, or once the job is finalised. `ledger.held(db, job_id) -> {"minutes", "shorts",
    "source"}`. Every hold is a `reserve` row with the job's id; `hold` and the finalisation take the account row
    lock before reading them, so a top-up and a settle/release of the same job serialise.
    `ledger.settle(db, job_id, actual, *, shorts=None)` / `ledger.release(db, job_id)` sum every hold and share
    one finalisation key per job, so a second settle, a settle after a release, or a release after a settle
    are no-ops. `ledger.grant_free(db, user_id, minutes, shorts, *, idempotency_key)` fills the free
    meters; `ledger.free_balance(db, user_id) -> (minutes, shorts)`. Ledger rows carry the meter changes
    in `free_minutes` / `free_shorts` (`amount` is only ever paid credits).
  - Functions flush, never commit: the caller commits, so a webhook's event row, order transition and
    grant land in one transaction.
- Tables: `billing_plans`, `billing_packs`, `billing_prices`, `billing_region_tiers`,
  `billing_subscriptions`, `billing_payments`, `billing_webhook_events`, `credit_accounts`,
  `credit_ledger`, `billing_promo_codes`, `billing_promo_redemptions`, `billing_referrals`,
  `billing_pending_claims`.
- **Payment providers.** Primary: **Buy Me a Coffee** (`bmc`; no company needed). Memberships = plans,
  shop extras / one-off support = credit packs. Checkout redirects to the item's BMC page
  (`Price.provider_refs["bmc_url"]`, else `SAAS_BMC_PAGE_URL`); the customer must pay with their account
  email. `POST /webhooks/bmc` verifies `x-signature-sha256` (hex HMAC-SHA256 of the raw body with the
  webhook signing secret, `SAAS_BMC_WEBHOOK_SECRET`), ignores dashboard test events (`live_mode=false`)
  and events whose signed `created` is older than `SAAS_BMC_MAX_EVENT_AGE_HOURS`, and is idempotent on
  stable ids (BMC's `event_id` is per delivery attempt): payment `data.id`, membership `data.id` +
  `current_period_start` + signed `created` (lifecycle snapshots are ordered by `created` on the
  subscription; an event older than the last applied one is ignored; a `membership.cancelled` before
  any `membership.started` records an unmatched tombstone claim so the later start grants nothing; a
  newer un-cancel snapshot clears `canceled_at`). There is at most one live subscription per user:
  a second plan checkout while one is active, past_due or incomplete answers 409
  `already_subscribed`, and a second concurrent provider membership/payment is deferred
  (`duplicate_active_subscription`) or rejected without granting credits. Mapping is catalog data on `Price.provider_refs`: `bmc_level_id` /
  `bmc_level_name` (membership level -> plan price, same `duration_type`), `bmc_extra_id` (extra -> pack
  price, x quantity); fallback is an exact amount+currency match. Amounts are BMC major units; paid amount
  must cover what BMC charges for the item or the payment is rejected and flagged. BMC accounts default to
  USD while our catalog is in rupees, so an item can record the BMC page's exact charge in `provider_refs`
  (`bmc_amount_minor` + `bmc_currency`, set with `saas_manage.py bmc-map ... --bmc-amount 1.07 --bmc-currency
  USD`). BMC checkouts and webhooks are then checked against it, and otherwise against our own price. Events handled: `donation.created`,
  `extra_purchase.created` (credit a pack), `membership.started`/`membership.updated` (an active
  membership with a new `current_period_start` = a paid period: monthly credits with the rollover cap),
  `membership.cancelled` (ends at period end), `membership.paused`, `donation.refunded`,
  `extra_purchase.refunded` (reverse). The supporter email must belong to a **verified** account;
  otherwise the payment becomes a `billing_pending_claims` row and is credited automatically when that
  email is verified (`saas.billing.bmc.claim_pending`), or by an operator (`scripts/saas_manage.py
  claims` / `claim`). `POST /api/billing/subscription/cancel` cancels every live non-BMC subscription of the
  user at period end: Stripe/Dodo are cancelled at the provider and flagged, BMC memberships are left
  unchanged (never flagged locally, since BMC keeps billing until cancelled there and a later BMC renewal
  must still fulfil) and the response carries the BMC `portal_url` (the configured `SAAS_BMC_PAGE_URL` or
  the mapped plan's `bmc_url`) plus a state-specific message: "already cancelled" when
  `cancel_at_period_end` is set (even if `past_due`: it ends at period end regardless, #243/#245), else
  finish cancellation on BMC for an active membership or update the payment at BMC for a `past_due` one. A
  provider-confirmed plan switch (a BMC membership for a new period mapped to another plan, Stripe
  `invoice.paid` with `billing_reason=subscription_update`, Dodo `payment.succeeded` with
  `charge_type=plan_change`) migrates the subscription to the new plan, credits, interval and
  amount before recording the period; an unknown or wrong amount is rejected without mutating the
  subscription. A paid subscription period clears `cancel_at_period_end` and `canceled_at`. A
  $0-collected subscription invoice (trial / 100%-off coupon) still grants that period's credits
  but does not set `first_paid_at` or reward a referral until money is actually collected. Stripe,
  Razorpay and Dodo stay dormant: selected only via
  `SAAS_PAYMENT_PROVIDER_DEFAULT` / `SAAS_PAYMENT_PROVIDER_INR` and configured keys. A non-INR checkout whose
  provider isn't configured answers 503 "Payments for your country open soon." **Dodo** (merchant of record for
  non-INR buyers; docs/saas/dodo.md): every price maps to a Dodo product (`provider_refs["dodo_product_id"]`, a
  30-day pass `dodo_pass_product_id`, plus `dodo_mode` test|live; `saas_manage.py dodo-map` / `dodo-products
  --create --yes`, tax category SaaS, tax-exclusive). Checkout is `POST /checkouts` with our payment id in
  `metadata` and the return URL `/billing/return?ref=`; no discount codes or currency switch on Dodo's page, and
  percent-off codes are refused. `POST /webhooks/dodo` verifies Standard Webhooks (`webhook-id`,
  `webhook-timestamp`, `webhook-signature`, 5-minute window), is idempotent on `webhook-id`, and compares the
  pre-tax amount (`total_amount - tax`, or `recurring_pre_tax_amount`) with ours; when `tax` is absent on
  `payment.succeeded` the recorded payment amount is used if the gross total covers it (a gross below
  our price is refused and flagged `payment_mismatch`) and the gross total is stored as
  `Payment.meta["dodo_total"]` for partial refunds: `payment.succeeded` (packs,
  passes, subscription charges), `subscription.renewed`, `subscription.on_hold` (plan stops, `past_due`),
  `subscription.cancelled`/`expired`/`failed`, `refund.succeeded`, `dispute.opened`/`dispute.lost`. Open checkouts
  are reconciled with `GET /checkouts/{id}` + `GET /payments/{id}` on `/billing/return` and every 5 minutes
  (`saas.billing.dodo_sync`).
  The provider is per currency (`catalog.provider_name_for`): INR buyers get `SAAS_PAYMENT_PROVIDER_INR`, everyone
  else `SAAS_PAYMENT_PROVIDER_DEFAULT`. **Razorpay** (for INR; setup and go-live in docs/saas/razorpay.md): packs are
  payment links (`reference_id` = our payment id); plans are Razorpay subscriptions from
  `Price.provider_refs["razorpay_plan_id"]` (`saas_manage.py rzp-map` / `rzp-plans --create --yes`), or, with
  `SAAS_PLAN_BILLING=pass`, a one-off payment link for a 30-day pass (`Subscription.manual_renewal`: credits on
  payment with the rollover cap, `cancel_at_period_end` so `expire_ended_subscriptions` closes it, buying the same
  plan again adds 30 days, no yearly prices; one reminder email 3 days before each period ends). Payment links are
  also reconciled with `GET /v1/payment_links/{id}` on `/billing/return` and every 5 minutes
  (`saas.billing.razorpay_sync`, started by saas_serve when Razorpay is configured), through the webhook's own
  handler, so the amount check and the single grant are the same whichever arrives first. Pages name the providers
  and the renewal rule from `catalog.payment_words()` (template `payments`); the catalog reports `plan_billing`
  (`subscription`|`pass`) and `plan_label`, and subscriptions `manual_renewal` and `label`.
  BMC pages charge one fixed price, so while BMC is the provider the catalog and checkout use the
  default tier only (no INR/PPP prices), BMC payments are only matched against default-tier prices, and
  percent-off codes are refused at checkout (catalog field `promo_codes_at_checkout: false`; credit
  codes via `POST /api/billing/promo` still work). The catalog also reports `provider`.
- `GET /api/billing/catalog?country=` (public) → the catalog. `POST /api/billing/checkout
  {kind: "plan"|"pack", slug, interval?: "month"|"year", promo?}` → `{redirect_url, payment_id, provider,
  amount}`.
  The price tier is chosen from the server-side country (Cloudflare header / GeoIP), never from
  `?country=`, which only changes what the catalog displays.
  `GET /api/billing/ledger?limit=&before=` → `{balance, entries: [{id, kind, amount, balance_after,
  free_minutes, free_shorts, note, job_id, created_at}], next}`, `GET /api/billing/subscription` →
  `{subscription|null, plan, portal_url, message}` (`portal_url`/`message` are set for a BMC membership, so the
  page keeps the BMC portal link across reloads; #243: `message` matches the membership state — "already
  cancelled" for `cancel_at_period_end` (takes precedence over `past_due`, #245), else cancel guidance for
  active or update-payment guidance for `past_due`),
  `POST /api/billing/subscription/cancel` → `{ok, subscription, subscriptions, portal_url, message}` (cancels
  non-BMC live subscriptions at period end; BMC memberships are unchanged and `portal_url`/message point
  the member at BMC per that same state; the billing page hides the in-app cancel for any live BMC
  membership, and its portal box copy/link label come from the same state via `billing-plan.js`
  `portalCopy`, with the box hidden while `cancel_at_period_end` because the plan line already says
  cancellation is handled at BMC),
  `POST /api/billing/promo {code}` → `{ok, credits_granted?, percent_off?}`,
  `GET /api/billing/payments` → `{payments: [...]}`, `GET /api/billing/referrals` → `{code, url, rewarded, pending}`.
  `GET /billing/return?payment_id=` (or `?ref=`) → 303 `/app/billing?status=paid|pending|failed` (an open Razorpay
  payment link or Dodo checkout of the signed-in buyer is checked with the provider first).
  Dev only (`SAAS_ENV=dev`, 404 in prod): `GET /billing/dev/complete/{payment_id}?sig=` credits instantly.
  Webhooks: `POST /webhooks/bmc` (primary), `POST /webhooks/stripe`, `POST /webhooks/razorpay`, `POST /webhooks/dodo`
  (signature-verified, idempotent, amounts re-checked against our own records). A captured payment a webhook
  cannot match to a local `Payment` (unknown Stripe checkout session, Dodo `payment.succeeded` with no local
  checkout/subscription, Razorpay `payment_link.paid` for an unknown link) is kept as
  `billing_pending_claims` (`status="unmatched"`, `reason="no_matching_payment"`; Dodo
  `external_id="pay:<payment_id>"`, only when the event has no subscription id — an unknown subscription
  still answers 503 so Dodo retries until linked), logs `payment_unmatched_captured` high, and answers
  `deferred`; BMC's auto-claim skips unmatched claims and `saas_manage.py claims` lists them for manual
  resolution (`claim` replays BMC claims only).
- Refund/chargeback rule: the credits that payment granted are taken back up to the current balance
  (never below zero); any shortfall is recorded on the ledger entry, the user gets `billing_hold=true`
  and a `flags["chargeback"|"refund"]` note, and new jobs are refused until an admin clears the hold.

### Jobs (core agent) — `saas.jobs`
- `POST /api/jobs/estimate {url, clips?=3 (a number or "auto"), max_clip_seconds?=60}` → `{ok, title, duration_s,
  thumbnail, credits, basis: "source"|"finished", credits_source, credits_max, basis_max, credits_finished_max,
  clips, clips_max, multiplier, seconds_per_short_guard, max_clip_seconds, balance, free: {minutes, shorts},
  funding: "free"|"credits", covers, reason?, message?}`. The price range: `credits` is what the job needs to start
  and costs at least (its first Short; the video's length for one of 3 minutes or more), `credits_max` the most it
  can cost (`clips_max` Shorts, the count asked for or for "auto" the length guard, each at max_clip_seconds).
  Past a third of the source minutes, each further finished minute costs `multiplier`. `covers` is how many Shorts
  at their longest the funding pays for. `insufficient_credits` means the account can't start it; a refused link
  answers 200 with `ok:false`. Same body and fields on `/api/v1/estimate` and the MCP `estimate_video` tool. Job
  objects carry `charge_basis`.
  A highlights estimate: `{url | urls: [1-10 links], output: "highlights", minutes?: 3|5|10}` (`urls` only with
  highlights, else 422 `invalid_request`) → the same fields with `credits == credits_max` (exact), `clips: 1`,
  `output`, `minutes`, `min_source_s` and `sources: [{url, title, duration_s}]`; `ok:false` with `source_too_short`
  or `duplicate_source` (`/api/v1/estimate`, MCP `estimate_highlights`).
- `POST /api/uploads` (multipart, streamed, size-capped, ffprobe-validated) → `{upload_id, duration_s, credits,
  quote}` (`quote`: the estimate's price fields for the default options).
  Files over `SAAS_MAX_UPLOAD_MB` go up in parts instead (`/api/uploads/sessions`, see Uploads below); both end
  in the same Upload.
- `POST /api/jobs {source_url | upload_id, options}` with options
  `{clips: int >= 1 | "auto" (default 3; no upper limit, see "No cap on Shorts per job"), language:
  "auto" | a code from app/clipper/languages.py (en, hi, bn, ta, te, mr, gu, kn, ml, pa, or, as, ne, ur, es, pt, fr,
  de, it, nl, id, tr, pl, ru, uk, vi, ca, ms, sv, fi, no, ro, sk, ar, cs, hr, el, da, bg, hu, gl, zh, ja, ko; anything else is 400
  invalid_options), caption_languages: a list of 0-3 of those codes (not "auto"; repeats dropped, default []),
  layout: "framed"|"fill", captions: bool,
  caption_style: "bold"|"minimal"|"karaoke"|"pop"|"boxed"|"twotone" (default "bold"), broll: bool, memes: bool,
  sfx: bool, music: bool,
  max_clip_seconds: 15-90, logo: bool (default true: use the brand-kit logo), custom_memes: bool (default true:
  offer the brand-kit memes), prompt: str ≤ 200 | null (what the clips should be about; control characters and runs of
  whitespace are folded, empty means null), aspect: "9:16"|"1:1"|"4:5"|"16:9" or a list of 1-4 of them (stored as
  a list, repeats dropped, 9:16 first when listed, default ["9:16"]), output: "shorts"|"highlights" (default
  "shorts"), minutes: 3|5|10 (highlights only, default 5; set on a Shorts job it is a 400)}` → job. `options.clips` keeps what was asked; the engine gets it capped by the length
  guard. Reserves what the job needs to start, from credits or the free meters (see Billing), and the hold grows
  one Short at a time. Unknown option keys, an unknown caption style, and a `clips` that is not a whole number of 1
  or more or "auto", are a 400.
  `caption_style` is the word captions' look (`app/clipper/caption_styles.py`; `saas/jobs/service.py`
  mirrors the names and a test keeps them in step): `bold` white capitals with the spoken word in yellow
  (the house look), `minimal` clean sentence case with words brightening as they are said, `karaoke` each
  word filling yellow over exactly the time it is spoken, `pop` words landing one at a time with a small
  bounce, `boxed` the spoken word on a solid yellow box, `twotone` sentence case with numbers and key
  words in yellow. Every style works in Devanagari and keeps to the same safe band. On the GitHub Actions render
  backend the runner gets it in the spec's `options`, and `standalone.capabilities()` names every style it can draw
  (`caption_style_<name>`) and whether it times Hindi by the word (`sarvam_word_timing`). The dispatch requires only
  the job's own non-default look and, unless the job asked for English, Hindi word timing
  (`saas.render.dispatcher.needed_capabilities`), so a runner checked out at older code refuses just the jobs it would
  get wrong (they render on the owner's machine instead) until `SAAS_GHA_CODE_REF` is moved to this code.
  - **Prompt search.** The engine returns only moments that match the prompt (relevance ≥ 60 of 100), so a job
    may make fewer clips than asked; its note then reads "Only N of the M Shorts you asked for match “…”." (for
    "auto": "N moments in this video match “…”.") Nothing
    matching fails the job with `no_match`, a prompt that could not be searched at all (no AI answer and words
    that name nothing to look for, like "funny moments") with `search_unavailable`; both return the credits and
    tell the customer what to try.
  - **Formats.** Each clip is cut once and rendered in every frame listed; the first (9:16 whenever it is listed) is the clip
    itself. Every
    other frame is a clip row of its own (`aspect`, `primary_id` = the first one's id), so download, package,
    publishing and retention work per file, but it is never billed or counted as a Short (finished minutes, free
    Shorts and the "Only N of M" note count one per moment). Deleting the first deletes every frame of it;
    deleting another frame deletes only that one; title/description/hashtag edits on the first reach every frame.
    Every format opens in the editor (it draws each frame); only the first frame carries the editing bundle, and every
    other format edits and renders from it (see Editor).
  - **Translated captions** (`caption_languages`, app/clipper/translate.py). Each Short comes again in each language
    listed (the speech's own is the Short itself and is skipped), in every frame: one more clip row per (frame,
    language), `primary_id` = the first one's, `language` = the registry code, and its own `title`, `description`
    (the credits line stays as it is) and `hashtags`. The captions are translated line by line: the Short's caption
    words grouped into short lines (a sentence or clause mark, a 0.5 s pause, or 7 words / 40 characters), each shown
    for exactly as long as the speech it carries plays, in the same caption look (whole lines, never highlighted word
    by word: those words were never spoken) and in the font of the translation's own script. The hook, the on-screen
    graphics and the clean-vlog summary lines are translated too; the sound is the original. One AI call per Short
    covers every language asked. A language the AI does not translate completely (no reply, a line missing or empty,
    the wrong script, text left untranslated) is left out of that Short with the note "Clip N has no <Language>
    version: the AI could not translate it."; it never fails or holds up the job, and a half-translated Short is never
    made. Billing: exactly the extra-frame rule. Translated versions are never billed or counted as Shorts (finished
    minutes, free Shorts and every note count one per moment); each later re-render of one is billed as any re-render
    of a clip file (see Editor). Title/description/hashtag edits reach every frame in the edited file's language and
    never another language's. The runner hand-off requires `translated_captions` and each caption language's
    `language_<code>` capability only for a job that asks for them.
- **Long highlights** (`options.output = "highlights"`, docs/saas/highlights.md): one 16:9 video with chapters, from
  `source_url`, `upload_id`, or `source_urls: [2-10 links]` (one job; a one-link list is a `source_url`). Several links
  are only for highlights (400 `invalid_source`); each is checked and probed as a single link, and the same page or
  the same video re-uploaded (title and length) is 400 `duplicate_source`. The plan's `max_source_minutes` caps their
  total ("Highlights can draw on up to N minutes of video on your plan."). Billing: see "Long highlights, one rule"
  under Billing. The same stages, AI-capacity waits, cancel, notes and failure path as Shorts; the engine
  (`Engine.highlights(sources, out_dir, options, watermark_text, on_stage, prepared?)`, app/longform/highlights.py)
  fails with `no_highlights` when the sources hold fewer than three strong moments or under 45 s of them, and the
  credits come back. A cut well short of the target leads its notes: "This video had 6 strong moments, enough for 3:40
  of highlights." The job object says `output`, and `source.urls: [{url, title, duration_s, thumbnail}]` for several
  links; its one clip (`aspect: "16:9"`, `score: null`) carries `chapters: [{start_s, end_s, title, source_index,
  source_title, source_url, source_start_s, source_end_s}]` (tables `jobs.source_urls`, `clips.chapters`). It has
  no captions, so `caption_languages` with `output: "highlights"` is 400 `invalid_options` ("caption_languages is for
  Shorts only: a highlights video has no captions"); the new-job page hides the language chips in Highlights mode.
- **Prompt to video** (`options.output = "motion"`, docs/saas/motion-product.md): a job with no source.
  `POST /api/jobs {options: {output: "motion", prompt: str 3-300, template: "facts"|"ranking", language: "en"|"hi",
  tone: "curious"|"dramatic"|"funny"|"inspiring", voice?: one of the language's (app/motion/worker.py VOICES; its first
  by default), seconds: 30|45|60}}` (the choices are the engine's own lists; anything else, a source, or a Shorts option
  is 400; 503 `motion_unavailable` unless `SAAS_RENDER_BACKEND=gha`; 402 when the balance can't cover the render).
  Statuses: `queued -> writing` (two AI calls: the script, then a check of every beat's claim with the publish package)
  `-> review` (holds nothing, not active, closed as `review_expired` after `SAAS_MOTION_REVIEW_DAYS`=7) `-> queued ->
  rendering -> done`, with `waiting_ai` / `waiting_runner` waits. `GET /api/jobs/{id}/script` → `{job_id, status,
  editable, template, language, heading, beats: [{id, say, ...template fields, check: {verdict ok|wrong|unsure|none|
  unchecked, confidence, note, source, corrected?, edited?, rewritten?, flagged}}], flags, checked, confirmed, post,
  rewriting, rewrites_left, limits, quote: {credits, credits_max, seconds, multiplier, balance, free, funding}}`;
  `PUT .../script {beats: every beat once by id, heading?}` (validated by `app.motion.script.clean`; 400
  `invalid_script`); `POST .../script/rewrite {beat}` (one small AI call, `SAAS_MOTION_REWRITES`=3, 429
  `rewrite_limit`); `POST .../confirm {accept_flags}` (409 `unchecked_claims` while flagged facts are not accepted;
  holds the quote); `POST .../remake` (a finished job's script as a new job in review). Outside review the script is
  409 `not_in_review`. The render goes only to a GitHub runner (see Remote rendering); failures `script_failed`,
  `motion_failed`, `no_runner`. Its one clip is 9:16 with the check's title, description and hashtags and the job's
  `language`. Same routes under `/api/v1` (`jobs:read` / `jobs:write`), and `POST /api/jobs/estimate {output: "motion",
  seconds}`. **Switched off by default** (`SAAS_MOTION_ENABLED=false`, `service.motion_enabled`): creating or
  estimating one (web and v1), a remake, and every `/api/v1/jobs/{id}/script|script/rewrite|confirm|remake` answer
  404 `{"error": "not_found", "message": "Not found."}` before auth; the new-job page has no such choice, the MCP
  server lists no motion tool, the catalog's `motion` is `null`, and /pricing and the API/MCP docs omit it. A motion
  job made before still reads (`GET /api/jobs/{id}`, its page) and, in review, can be edited and confirmed on the web.
- `GET /api/jobs?status=&limit=&before=`, `GET /api/jobs/{id}` → `{id, status, stage, progress (0-1),
  source: {kind, url, upload_id, title, duration_s, thumbnail}, options, credits_reserved, credits_charged,
  funding: "free"|"credits", shorts_reserved, shorts_charged, watermark, via,
  created_at, started_at, finished_at, cancel_requested, notes: [str], clips: [...], error: {code, message} | null}`;
  `notes` are customer-safe engine warnings, led by one plain sentence when there is something to say: "This video
  had N strong moments." (fewer than asked, or any "auto" job), "Your balance covered N Shorts, so the job stopped
  there.", "Your free tier covered N Shorts, so the job stopped there." or "The job stopped at N Shorts to finish
  inside its time limit."
  `POST /api/jobs/{id}/cancel` → job.
- Job creation errors: 402 `insufficient_credits`, 403 `email_unverified` / `billing_hold`,
  429 `too_many_active_jobs` / `daily_limit`, 400 `source_not_allowed` / `source_too_long` / `invalid_options`
  (highlights also `source_too_short` / `duplicate_source` / `invalid_source`).
- Clip object: `{id, job_id, index, title, description, hashtags, duration_s, start_s, end_s, score,
  score_reason, score_parts, aspect, primary_id, language, language_name, created_at, video_url, download_url,
  thumbnail_url}`. `language_name` is the registry's English name for `language` ("" when not listed); a job object
  carries `language` and `language_name` too: its clips' language, else the one asked for ("" for auto).
  - `score` is the 0-100 customers see (app/clipper/scoring.py), built only from measured parts:
    `score_parts = {hook, pacing, completeness, story, relevance}` (each 0-100 or null when not measured;
    `story` is the AI judge's rating, `relevance` exists only for a prompt job), and `score_reason` is one line
    naming the strongest parts and the weakest. A clip made before the shown score has `score: null` (its stored
    number was the picker's own, which is not this score). It says how well-made the clip is, not how many views
    it will get.
  - In a job object each clip is one moment: `clips[]` lists the first frame of each, with
    `formats: [{aspect, language, language_name, title, description, hashtags, clip_id, video_url, download_url,
    thumbnail_url}]` (itself first, then its other frames, then each translated version's frames). `GET /api/clips`
    lists every file, other frames and translated versions included (`primary_id` set). A job object also carries
    `caption_language_names` (the registry names of `options.caption_languages`). A package (`/package`) carries the
    file's `language` and `language_name`; publishing to YouTube sets `defaultLanguage` to the file's language and
    `defaultAudioLanguage` to the speech's (the first clip's).
- Clips: `GET /api/clips?job_id=&limit=&before=`, `GET/PATCH/DELETE /api/clips/{id}` (`title`, `description`, `hashtags`),
  `GET /api/clips/{id}/video` (inline, ranged), `GET /api/clips/{id}/download`, `.../thumbnail`.
- **No auto-posting unless a publishing flag is on** (see Publishing below). Each finished clip has a publish-ready
  package (its `posting` line says "Post it from the clip's page, ..." once some platform's flag is `on`):
  `GET /api/clips/{id}/package?tz=` → `{clip_id, job_id, title, description, hashtags, duration_s, format,
  timezone, schedule_model: "rules-v1", schedule_note, posting, files: {video_url, download_url,
  thumbnail_url, zip_url}, platforms: {youtube_shorts: {label, title (≤100), description (≤5000, with
  #Shorts), tags (≤15 / 500 chars), suggested_times}, instagram_reels: {label, caption (≤2200, ≤30
  hashtags), suggested_times}, tiktok: {label, caption (≤2200, ≤8 hashtags), suggested_times}}}` where
  each `suggested_times` is 3 × `{local (ISO with offset), utc, day, part_of_day}`.
  `GET /api/clips/{id}/package.zip?tz=` → zip of the MP4, thumbnail, `package.json`,
  `youtube_shorts.txt`, `instagram_reels.txt`, `tiktok.txt`, `README.txt`. The time zone is `?tz=`, else
  the account's `timezone` (`PATCH /api/me`), else UTC. A highlights video's package has one platform, `youtube`
  `{label: "YouTube", title (≤100), description (≤5000: its description, "Chapters" with a timestamp per chapter, the
  first at 0:00, "Clips from" naming every source, three hashtags, no #Shorts), tags, suggested_times}` (the YouTube
  Shorts rules-v1 times), and its zip carries `youtube.txt` with its 1280x720 thumbnail. Posting-time model (`saas/jobs/schedule.py`,
  rules-v1, fixed local times, 30-minute lead, clip N of a job starts N slots later): YouTube Shorts
  weekdays 12:00/15:00/19:00, weekends 10:00/14:00/19:00; Instagram Reels weekdays 09:00/12:00/19:00,
  weekends 10:00/13:00/19:00; TikTok weekdays 07:00/12:00/19:00/21:00, weekends 11:00/19:00/21:00.
- **Editor** (`saas/jobs/editor.py`, against `app.clipper.standalone.rerender_clip(manifest_path, spec,
  out_path, *, custom_memes, logo_path, on_stage)`):
  - The engine leaves `<clip>_manifest.json`, `<clip>_source.mp4` and `<clip>_assets/` beside each clip
    (clip dict keys `manifest_path`, `source_excerpt_path`). They are stored on the clip and deleted with
    it (delete or retention), together with every version.
  - `GET /api/clips/{id}/edit` → `{clip_id, version, duration_s, spec, options, words, memes: {in_clip,
    available, editable}, cutaways, beats, hook, layout, language, language_name, caption_preview ("en"|"hi": which
    caption-look stills show the clip's script), logo: {available, url, in_clip, showing},
    active_job_id, limits, transcript, aspect, formats, caption_style, caption_styles, preview}`. Any format of a clip
    answers (the bundle is the first format's, `primary_id`), with one `spec` for every format: the spec of the format
    rendered most recently (a save whose render failed on one format leaves that one behind, never the others).
    - `transcript` (null for a clip with nothing to cut by: a visual clip) = `{words: [{text, start_s, end_s, i}],
      sentences: [[first, last]] | null, cut: [[first, last]], segments, speed, timed, gap_s, excerpt_s, extra_s,
      max_s}`. `words` is every word of the excerpt, the clip's and the sentences around it, in excerpt seconds and
      exactly as the manifest has them; a word's number is its place in this list, and `i` its caption number when
      the first render captioned it. `cut` is the words the clip plays now (each whose middle lies inside the first
      render's `segments`). `gap_s`, `speed`, `excerpt_s` and `extra_s` (what the clip shows after its last word:
      the held ending and a sting) are what the page needs to compute a new cut and its length exactly as the engine
      will; `max_s` is the longest the clip may run (the job's `max_clip_seconds`, never below its first length,
      never above 90). `timed: false` (Hindi timed by the phrase) cuts only at whole sentences.
    - `aspect` is the format opened; `formats` = `[{aspect, clip_id, version, opened, video_url, download_url,
      thumbnail_url, active_job_id, in_step, last_failed, cost}]`, the first format first, then 9:16, 1:1, 4:5,
      16:9. `in_step` is false when that format's newest render is not of the edit the first format has (its last
      render failed: `last_failed`); `cost` is what its next re-render reserves.
    - `caption_style` is the clip's look (its options'), `caption_styles` every look; `preview` = `{url, burned_in,
      broll}`: `GET /api/clips/{id}/edit/source` streams the clean excerpt the clip was cut from (any format's id;
      ranged, `private, max-age=3600`; the bundle's light copy, `preview`, when it has one), for a preview of any
      edit before it renders; `broll` lists the clip's stock
      cutaways `[{at (excerpt seconds), seconds, url}]`, each window served by `GET /api/clips/{id}/edit/broll/{n}`
      (only an MP4 inside the clip's `<stem>_assets/`; 404 otherwise), so the preview shows them where the cut puts
      them.
    - Every clip-timeline time is `*_s` seconds from the clip's first frame, in the manifest, the
      MockEngine bundle and this view alike: `words` are the manifest's caption words
      `{i, text, start_s, end_s}` (what `captions.edits[].i` refers to); `memes.in_clip` and `cutaways`
      are `{…, start_s, duration_s}`; `beats` are `{start_s, style, text}`.
    - `spec` is the clip's current spec (what differs from the first render), `options` the first
      render's options from the manifest (`captions, caption_style, broll, memes, sfx, music,
      max_clip_seconds`).
    - `memes.editable` is false when the clip has no edit plan (not cut from speech): the engine refuses
      memes on it. `memes.available` holds the clip's own library memes `{id, title, provider, mood,
      thumb_url, media_type}` (provider lower-cased; `thumb_url`/`media_type` null when the file can't be
      served), plus brand-kit memes `{id: "custom-<sha1 of the stored file[:20]>", title, provider:
      "custom", media_type, url}` (an id already in the library is listed once). That id is the engine's
      custom-meme id; internal file paths are never returned.
    - `GET /api/clips/{id}/memes/{meme_id}/file` serves a library meme (`Cache-Control: private,
      max-age=3600`): only an id the manifest lists, only a file inside the clip's `<stem>_assets/`, only
      GIF/PNG/JPEG/WebP/MP4/WebM/MOV by suffix; anything else is 404.
    - `logo.in_clip`: the first render had a logo; `logo.showing`: the current version shows one
      (`spec.logo.enabled` when set, else `in_clip`); `logo.available`: there is a logo to show (the
      brand kit's, at `url`, or the clip's own).
    - `active_job_id`: the queued or running re-render of this clip, if any (a reload resumes following
      `GET /api/jobs/{id}`).
    - `limits` = `{max_memes 10, max_caption_chars 40, max_hook_chars 80, min_clip_s 3,
      meme_duration_s [0.5, 4], logo_scale [0.06, 0.25], music_volume_db [-30, -6], free_rerenders,
      rerenders_used, free_left, credit_cost_after_free, balance, save_cost, max_cut_s 90, cut_tolerance_s 2,
      end_hold_s 0.45}`: `save_cost` is what saving now reserves across every format. The spec limits mirror
      app/clipper/editor.py, and a test keeps them in step.
    - A clip without a manifest answers 409 `not_editable`.
  - `POST /api/clips/{id}/render {spec, formats?}` → 202 job (`kind: "rerender"`, `clip_id`) of the clip asked
    about, with `formats: [{aspect, language, clip_id, job_id, funding, credits_reserved}]`: one re-render per format
    of the clip, every one from this spec, rendered on its own canvas (`formats` limits it to those aspects, 400
    `invalid_formats` otherwise). A translated version is a format of the clip: it re-renders in its own language
    (`rerender_clip(caption_language=)`), its lines following the new cut; hook text typed in the editor is the
    original's (a translated version keeps its own hook unless the spec turns the hook off), and caption spelling fixes
    apply to the original's words. The editor's `formats` carry each one's `language` and `language_name`, and the
    page switches between languages (its live preview draws the original's captions; a translated version's lines
    show in its rendered versions). All are queued or none are. The spec is the pipeline's: top-level keys ⊆
    `cut, trim, captions, hook, logo, memes, sfx, music, broll, watermark_text`, at most 32 KB (400 `invalid_spec` /
    413 `spec_too_large` here; a `cut` on a clip with no transcript is a 400). The engine validates the rest; a
    spec it can't apply fails the job with error `invalid_spec` and a customer-safe message.
    - **The watermark is never the customer's.** `watermark_text` is dropped from every posted spec (and
      from stored specs when shown); the worker always sends the engine an explicit `watermark_text` from
      the customer's plan at render time: `SAAS_BRAND_NAME` on the free tier, `""` once they pay (a plan
      without the flag keeps it). The job's `watermark` field says which.
    - **A re-render never gains a logo by accident.** The brand-kit logo is passed (`logo_path`) only
      when the first render had a logo or the spec sets `logo.enabled: true`, never when it says
      `false`. Refused here with 400 `invalid_spec`: `logo` that isn't an object, `logo.enabled: true`
      with no logo in the clip or the brand kit, and `position`/`scale` without `enabled` on a clip that
      had no logo.
    - The first `SAAS_RERENDER_FREE_PER_CLIP`=5 re-renders that haven't failed are `funding: "included"`.
      After that each one reserves `SAAS_RERENDER_CREDIT_COST`=1 paid credit, charged on success and
      released on failure (402 `insufficient_credits`, with `needed` for every format and nothing queued). Each
      format is a clip file of its own and is billed as one: its own free re-renders, then the credit cost.
    - One active re-render per clip, of any of its formats (409 `rerender_in_progress`); 3 edits rendering per
      user, a save of every format counting once (429 `too_many_rerenders`); 30 saves per user per hour.
    - Re-renders don't count against plan concurrency or daily-job caps and aren't in `GET /api/jobs`;
      poll `GET /api/jobs/{job_id}`.
  - **A highlights video** edits its chapters (on its job page; the Shorts editor page draws a 9:16 frame). Its
    bundle is `highlights_manifest.json` (`kind: "highlights"`) with one clean excerpt per chapter in
    `highlights_assets/` (`source_excerpt_path` = the first). `GET /api/clips/{id}/edit` → `{clip_id, kind:
    "highlights", version, duration_s, spec, chapters (as first made: title, start_s, end_s, source_*), current (the
    clip's chapters now), active_job_id, limits (+ max_title_chars 80), aspect, formats}`. `POST .../render {spec:
    {chapters: [{keep: bool, title?: str ≤80}, one per chapter as first made, in order]}}` (at least one kept; any other
    key, or `chapters` on a Short, is 400 `invalid_spec`) queues the same re-render job, billed and limited as any;
    `standalone.rerender_clip` sends a highlights manifest to `app.longform.highlights.rerender`, and the clip's
    `chapters` are replaced by the render's.
  - On success the new file becomes the clip's file (`clip.version` +1, `clip.spec` = that spec);
    earlier versions are kept until the clip's retention ends. Another format's file is written beside the first
    one's bundle as `<stem>_<aspect>_v<n>.mp4`.
  - `GET /api/clips/{id}/versions` → `{clip_id, current, versions: [{version, current, created_at,
    duration_s, size_bytes, spec, credits_charged, job_id, video_url}]}`.
  - `GET /api/clips/{id}/versions/{n}/video` streams a version (`private, max-age=3600`: a numbered
    version never changes).
  - `/api/clips/{id}/video|download|thumbnail` and the signed `/files/clips/{id}/{kind}` always name the
    newest version, so they answer `Cache-Control: private, no-store` (a browser must never hand back a
    copy cached before a re-render). `/api/brand/logo/file` is `private, no-cache`.
  - Every editor route is owner-scoped (404 for anyone else's clip).
- **Brand kit** (per user, under `SAAS_DATA_DIR/<user>/brand/`): `GET /api/brand` → `{logo, memes, limits}`;
  `POST /api/brand/logo` (multipart `file`; PNG/JPEG/WebP, SVG only when a server-side renderer is
  installed else 415 `svg_unsupported`; ≤5 MB, 16-4096 px; decoded and re-encoded to a ≤1024 px PNG);
  `GET /api/brand/logo/file`; `DELETE /api/brand/logo`; `POST /api/brand/memes` (GIF/PNG re-encoded by
  Pillow, MP4/MOV/WebM ffprobe-checked and transcoded by ffmpeg; ≤15 MB, ≤10 s, ≤50 memes; 415
  `meme_too_long` / `unsupported_type`); `GET /api/brand/memes/{id}/file`; `DELETE /api/brand/memes/{id}`.
  The worker passes them to the engine as `logo_path` and `custom_memes`.
- Uploads: `POST /api/uploads` must be multipart with one file field `file`; the body is streamed and
  aborted at `SAAS_MAX_UPLOAD_MB` (413 `upload_too_large`). **The security middleware's request-size
  cap must exempt `POST /api/uploads`** (this route enforces its own, larger cap while streaming).
  `DELETE /api/uploads/{id}` → `{ok}`. An upload is single-use: once its job is final (done, failed or
  canceled) the source file and the job's scratch dir are deleted; unused uploads expire after
  `SAAS_UPLOAD_TTL_HOURS`; clips are kept `SAAS_CLIP_RETENTION_DAYS`.
- **Chunked, resumable uploads** (`saas/jobs/chunked.py`; tables `upload_sessions`, `upload_parts`). Cloudflare's free
  plan refuses request bodies over 100 MB, so behind the edge `SAAS_MAX_UPLOAD_MB` is 95 and every bigger file
  goes up in parts. The new-job page always uploads this way. Same routes under `/api/v1` for API keys (`jobs:write`).
  - `POST /api/uploads/sessions {name, size, part_size?, duration_s?}` → 201 session `{upload_session_id, name,
    size_bytes, part_size, part_count, state, received: [{n, size_bytes, sha256}], received_bytes, max_parallel: 3,
    created_at, expires_at, upload_id, error}`. `part_size` defaults to `SAAS_UPLOAD_PART_MB` (50 MB); a client
    may ask for 5 MB up to that, at most 10,000 parts. Refused before any byte: 415 `unsupported_type` (extension),
    413 `upload_too_large` (the plan's `max_upload_mb`, never above `SAAS_MAX_UPLOAD_GB`, default 5 GB), 400
    `source_too_long` (when `duration_s`, the browser's own reading, is over the plan), 400 `invalid_part_size`,
    429 `too_many_uploads` (unfinished sessions count with unused uploads against the 10), 413 `upload_quota`
    (`SAAS_UPLOAD_QUOTA_GB` per user, default 10: unfinished sessions at their full size plus upload files still
    on disk), 507 `storage_full` (the data disk would drop under `SAAS_UPLOAD_DISK_RESERVE_GB`, default 5, counting
    what every unfinished upload still owes). Session starts share the 20-an-hour `upload` bucket with
    `POST /api/uploads`. Starting the same file again (same name and size) while its session has no part yet
    returns that session, with the new `part_size`; such an empty session lives 2 hours, the first part gives it
    the full TTL.
  - `PUT /api/uploads/sessions/{id}/parts/{n}`, raw body (`application/octet-stream`), header
    `X-Part-SHA256: <hex sha256 of the part>` → `{upload_session_id, n, size_bytes, sha256, duplicate,
    received_count, part_count}`. `n` runs from 0; every part is exactly `part_size` bytes but the last. Any order,
    up to 4 at once per user (429 `too_many_parts`, `Retry-After`; 503 `busy` past 24 for the whole server); parts
    have their own bucket (3,000 an hour per user). Streamed to a temp file while hashed, cut off past its size
    (413 `part_too_large`), then 400 `part_size_mismatch` / `checksum_mismatch` / `checksum_required`; a part
    stalled for 120 s is dropped (408 `upload_interrupted`). A part already held answers at once: the same hash is
    200 with `duplicate: true`, a different one 409 `part_conflict`, and nothing is overwritten. Part 0 must carry
    its extension's magic bytes, or the session fails at once (415). A part being saved by another request: 409
    `part_in_progress` (`Retry-After: 2`).
  - `GET /api/uploads/sessions/{id}` → the session (plus `upload` once complete); `GET /api/uploads/sessions` →
    `{sessions: [...]}`, the caller's unfinished ones, newest first. This is what resuming reads: send only the
    parts not in `received`.
  - `POST /api/uploads/sessions/{id}/complete {parts_sha256?: [hex, ...]}` (the part hashes in order; checked when
    sent) → 201, the same object as `POST /api/uploads` plus `upload_session_id`; `POST /api/jobs {upload_id}` takes
    it. 409 `parts_missing` with `missing: [n, ...]` until every part is in; 400 `checksum_mismatch` with
    `mismatched`. The file then gets the single upload's checks (magic bytes, ffprobe, duration, dimensions,
    bitrate): a refused file fails the session (state `failed`, `error: {code, message}`, its files deleted), while
    a server error (5xx) leaves it open to complete again. ffprobe running out of time (60 s) is 503
    `probe_timeout`, for single uploads too; the third on one session fails it. Parts are written at their offsets as they arrive, so
    completing is a rename and one ffprobe. Repeating a finished complete returns the same upload.
  - `DELETE /api/uploads/sessions/{id}` → `{ok}` (files deleted; a finished session's upload is not touched).
  - States: `open`, `completing`, `complete`, `failed`, `aborted`, `expired`; parts on a closed session get 409
    `upload_complete` / `upload_failed` / `upload_completing` or 410 `upload_expired`. A session no part has
    reached for `SAAS_UPLOAD_SESSION_TTL_HOURS` (default 24) is deleted by the hourly retention sweep, which also
    releases a completion that died (30 min), drops closed rows after 7 days and removes leftover folders.
  - The browser (`saas/web/static/js/chunked-upload.js`) runs 3 parts at once, retries a part with backoff
    (`Retry-After` first) and stalls rather than fails when the connection or the studio is away; it resumes on
    `online`, every 30 s, or on Resume. After a reload, choosing the same file again finds its open session by size
    and the first received part's hash and sends only what is missing.
- `GET/POST/DELETE /api/keys`, `POST /api/keys/{id}/rotate` (API keys; optional expiry; secret shown once).
- Public API: `/api/v1/*` mirrors jobs/clips/balance with Bearer keys. MCP at `/mcp` (streamable HTTP).
  - `GET /api/v1/balance` → `{balance, plan}`; `POST /api/v1/estimate {url}`; `POST /api/v1/jobs`
    `{source_url | upload_id, options}`; uploads (`jobs:write`): `POST /api/v1/uploads` (one request, up to
    `SAAS_MAX_UPLOAD_MB`), `DELETE /api/v1/uploads/{id}` and the chunked session routes above;
    `GET /api/v1/jobs`, `GET /api/v1/jobs/{id}`, `POST /api/v1/jobs/{id}/cancel`; `GET /api/v1/clips`,
    `GET /api/v1/clips/{id}`, `GET /api/v1/clips/{id}/links` → `{video_url, download_url,
    thumbnail_url, expires_at}` (signed, no key needed, `SAAS_SIGNED_URL_TTL_S`),
    `GET /api/v1/clips/{id}/package?tz=` (same JSON as above, signed links), `PATCH/DELETE /api/v1/clips/{id}`.
  - Signed file URLs: `GET /files/clips/{id}/{kind}?exp=&sig=` (`kind` = video|download|thumbnail|package).
  - MCP tools (docs/saas/MCP.md): get_balance, estimate_video, create_clips, estimate_highlights, create_highlights,
    create_motion_video, get_motion_script, update_motion_script, render_motion_video (Prompt to video; listed only with `SAAS_MOTION_ENABLED`), get_job,
    list_jobs, list_clips, get_clip_links, get_publish_package, cancel_job, get_autopilot, set_autopilot,
    list_autopilot_queue (see Autopilot). `POST /api/v1/jobs` takes
    `source_urls` and `/api/v1/estimate` `urls`/`output`/`minutes` as above.
  - Per-key rate limit `SAAS_API_RATE_PER_MINUTE`; 401 `invalid_api_key`, 403 `insufficient_scope` /
    `plan_required`.
- **Customer links never reach this machine's loopback or LAN** (`app/clipper/netguard.py`). `ssrf.validate_url`
  checks only the pasted URL; yt-dlp then follows extractor hand-offs (`facebook.com/flx/warn/?u=<anything>`),
  redirects and fresh DNS. So the estimate runs yt-dlp as `python -m app.clipper.netguard` and
  `app.clipper.standalone` wraps the job's download in `ingest.customer_source()`: every TCP connect is checked
  against the address actually connected to (non-public refused), and only the supported platforms' extractors run
  (`netguard.PLATFORM_MODULES`; a domain added to `SAAS_ALLOWED_SOURCE_DOMAINS` without an entry gets yt-dlp's
  defaults minus generic, still behind the socket guard). A proxy for customer fetches defeats the socket guard.
  At most `probe.MAX_CONCURRENT_PROBES` (4) estimates run yt-dlp at once (503 `busy` past a 5 s wait).
- **Failure text is the worker's, not the engine's.** Engine messages for `fetch_failed`, `media_error`,
  `unreadable_source` and `render_failed` carry paths, ffmpeg stderr and operator hints, so customers get a fixed
  sentence per code (`worker.customer_failure`) and notes go through `worker.customer_note`; the raw text is logged.
- Job objects from `/api/v1/jobs*` and MCP `get_job` include `clips` (with signed links) only for a key with
  `clips:read`. MCP `estimate_video` / `create_clips` share the per-user `estimate` and `job_create` limits.
- Status machine: `queued → fetching → transcribing → selecting → rendering → done | failed | canceled` (Prompt to
  video: `queued → writing → review → queued → rendering → done`). A running
  job whose AI is at capacity goes back to `queued` with stage `waiting_ai` and `resumes_at` (see "AI capacity").
- Engine: `saas.jobs.engine.Engine` protocol; `MockEngine` for tests, `ClipperEngine` wraps
  `app.clipper` in a per-job working directory and wraps the run in `app.clipper.metering.metered()`,
  storing `meter.summary()` on the job (admin shows cost per job). `SAAS_ENGINE=mock|clipper`.
  It passes `cache_dir=<job>/work` (the clipper puts the source download and transcript there, so it
  is private per job and deleted when the job ends), `watermark_text` (free tier), `recent_memes`
  (this customer's), `logo_path` / `custom_memes` (brand kit) and `brand_name=None`.
- Running it: `scripts/saas_serve.py` (uvicorn on `SAAS_HOST:SAAS_PORT` + `--workers N` processes, one
  job each). It forces `DOOMSCROLLER_ENV_FILE=""` before any `app.*` import and exports the non-`SAAS_`
  lines of `SAAS_ENV_FILE` (default `.env.saas`) to the workers: that is where the operator's AI/STT
  keys go (`CLIP_AI_*`, `CLIP_STT_*`, `DEEPGRAM_API_KEY`, `SARVAM_API_KEY`, ...). Never the owner's `.env`.
  `scripts/saas_manage.py`: seed-catalog, make-admin, grant, set-plan, promo, bmc-map, claims, claim, render-status.

### Remote rendering (saas.render) — `SAAS_RENDER_BACKEND=local|gha`
**The owner's decision (2026-11-30), temporary until a VPS:** customer jobs may render on GitHub Actions, in render
repos on a separate GitHub account, despite GitHub's terms (docs/saas/costs-and-pricing.md 9.1). The owner accepted
the risk to that account so that a viral launch does not land on his laptop. Default `local`; setup, operation and the
way back are in docs/saas/gha-render.md. Safeguards that must hold:
- Runs happen only in render repos (`render/gha/render.yml`, pushed by `scripts/gha_render_setup.py`), never in this
  repo's `.github/workflows/`.
- The laptop fetches every link (YouTube blocks runner addresses). Runners only render, and download the fetched
  source from the app.
- A one-link highlights job may render on a runner: the dispatch requires the `highlights` capability
  (`standalone.capabilities()`), so a runner on older code refuses it. A highlights job from several links always
  renders locally (each link is fetched here).
- A "Prompt to video" job renders only on a runner (`dispatcher.offer_motion`): workflow input `mode: motion` (render.yml
  then installs the engine's stack with `app/motion/runner_setup.sh`, cached), required capability `motion`
  (`app.motion.pipeline.ready()`), the confirmed script in the spec (`script`), no source and no secret. With no
  runner, or a hand-off that comes back, it waits in the queue (`waiting_runner`) and never renders here; a failed
  render is `motion_failed`.
- Every failed hand-off renders locally. A job fails only for `no_moments` / `unreadable_source` / `no_highlights` / `motion_failed`; `ai_busy` puts it
  back in the queue for the runner's reported `retry_after_s` (the runner shares the AI key).
- Dispatch inputs carry only a ticket sealed (AES-256-GCM) with the repo's `RENDER_TICKET_KEY`, which is derived per
  repo from `SAAS_SECRET_KEY`.
- No artifacts. Runner logs show stage names, percentages and sizes only.

How it fits the worker:
- `Worker.process` calls `saas.render.dispatcher.offer` after the claim. It always supersedes the job's earlier
  hand-offs. With `gha` it calls `engine.prepare(source=, work_dir=)`, picks a target and dispatches; when that
  succeeds the worker returns without releasing the job's inputs.
- `run_forever` also renders fallen-back hand-offs (`run_fallback`, which calls `process(job_id, local_only=True,
  prepared=...)`). It holds new claims while every healthy target is at its cap (`may_claim`; backpressure, not a
  fallback).
- Engine seam additions (additive):
  - `Engine.prepare(*, source, work_dir) -> dict`: `ClipperEngine` uses `standalone.prepare_source` plus `meter`
    and `capabilities`; `MockEngine` writes a placeholder.
  - `run(..., prepared=None)`.
- Clipper seam additions:
  - `standalone.prepare_source(source, cache_dir) -> {path, title, description, author, author_name, url, source,
    source_id, keywords, title_from_filename, duration_s, size_bytes}` (`ClipError` as a run would raise). It uses
    `ingest.customer_source` when that exists.
  - `clip_to_directory(..., prepared=None)`: a copy of a fetched source keeps that source's title and keywords.
  - `standalone.capabilities() -> {ai, vision, deepgram, whisper, local_whisper, sarvam, stock, giphy}`.

Settings (`saas/render/config.py`, SAAS_ prefix, same env file):
- `RENDER_BACKEND`, `RENDER_APP_URL` (default `PUBLIC_URL`).
- Upload bounds: `RENDER_PART_MB` (90), `RENDER_MAX_FILE_MB`, `RENDER_MAX_JOB_MB`, `RENDER_MAX_FILES`.
- `GHA_TARGETS` (owner/repo list, JSON or commas).
- `GHA_TOKEN` (comma-separated failover: a 401 drops a token for 30 minutes, a 403 or 404 skips it for that repo
  only, and a rate limit rests it until GitHub's reset without switching).
- `GHA_WORKFLOW` (`render.yml`), `GHA_REF` (`main`), `GHA_CODE_REPO`, `GHA_CODE_REF` (a pushed commit; checked
  hourly without a token).
- `GHA_ACCOUNT_CAP` (15), `GHA_OVERFLOW` (`wait`|`local`), `GHA_PICKUP_MINUTES` (15), `GHA_RUN_TIMEOUT_MINUTES`
  (150, equal to render.yml's `timeout-minutes`), `GHA_POLL_S` (30), `GHA_FAILURES_TO_DISABLE` (3),
  `GHA_DISABLE_MINUTES` (30).

Tables: `render_dispatches` (one per hand-off, `origin` saas|owner; states and guarded transitions in
`saas/models/render.py`), `render_requests` (an owner session's clips),
`render_targets` (health, load, GitHub's count), `render_events` (the admin's log) and `render_leases` (one monitor).

Runner endpoints (`saas/render/routes.py`):
- Every route but `/ping` takes `Authorization: Bearer rt1.<dispatch>.<exp>.<sig>`, an HMAC over dispatch, job and
  expiry. The token is accepted only for its own job, only while that job runs and is not canceled, and only while
  the hand-off is live. Anything else gets 401 / 403 `wrong_job` / 410 `job_finished` | `job_canceled` / 409
  `dispatch_inactive`. Failed tokens are limited per IP, and each hand-off is limited to 2,400 requests per
  10 minutes.
- Routes:
  - `GET /_render/v1/jobs/{id}/spec`: options, watermark, recent memes, the source description, assets,
    capabilities, limits, `protocol: 1`.
  - `GET .../source` and `GET .../assets/{asset_id}`: streamed, with Range.
  - `POST .../progress {stage, progress}` -> `{ok, cancel}`.
  - `PUT .../files?path=&offset=&total=&sha256=` (raw body ≤ `RENDER_PART_MB`) -> `{have, complete}`, or 409
    `offset_mismatch` with `have`. Names are allowlisted, and files are staged per hand-off.
  - `POST .../result {result, files}`: the files move to `<job>/out/` and are saved by `Worker._succeed`.
  - `POST .../failure {kind: job|infra, code, message}`.
  - `GET /_render/v1/ping` (a selftest or job token).
- The security middleware caps `/_render/*/files` bodies at `RENDER_PART_MB + 2` MB and every other `/_render/*`
  body at 1 MB.
- The edge: `/_render` is a machine path on the marketing site (`edge/functions/_lib/app.js`, 404 `moved`) and a
  JSON path on the app's Worker.

Owner sessions (`origin="owner"`; `app/clipper/remote.py`, the owner's `CLIP_RENDER_BACKEND=gha`):
- The single-owner app renders its own clips on the same runners. Only `render.render_moment` moves; everything
  else stays in `job.clip_source`.
- It opens the SaaS database's render tables and `SAAS_DATA_DIR/_owner/<session job id>/`, and nothing else of the
  SaaS. The SaaS never touches its database.
- A session is one dispatch (`user_id="_owner"`, no `jobs` row). Its clips are `render_requests` rows
  (`pending -> taken -> done | failed | canceled`, guarded).
- The owner app beats `owner_seen_at`. The monitor abandons a session silent for 10 minutes. Customer workers never
  take an owner fallback (`run_fallback` filters `origin="saas"`), and the owner app renders it itself.
- The spec for an owner session is `{protocol: 2, kind: "owner", owner_protocol: 1, source, session: {latin_font,
  devanagari_font, sfx_pack: [{id, name}]}, assets, limits, poll_s}`. Protocol 2 makes a runner from before
  owner sessions refuse it, so the clip renders here instead of being read as a customer job.
- Routes, owner tokens only:
  - `GET /_render/v1/jobs/{id}/next?wait=` (async long poll, ≤25 s) -> `{request: {id, seq, payload, assets}}`,
    `{request: null, done: false}`, or `{done: true}`;
  - `GET .../requests/{rid}/assets/{aid}`;
  - `PUT .../requests/{rid}/files` (the same resumable, sha256-checked parts);
  - `POST .../requests/{rid}/result {plan, files}`;
  - `POST .../requests/{rid}/failure {kind: media|infra, message}`.
- `payload` = `{format: 1, settings, args}` (`app/clipper/remote_codec.py`: allowlisted dataclasses; absolute paths
  become asset ids). Files are sent only from `content/`, the shared cache, the sound pack and the music folder.
  Customer routes refuse owner tokens and owner routes refuse customer tokens.

Monitor (`saas/render/monitor.py`, started by `saas_serve.py`, one holder by lease):
- Heartbeats held jobs.
- Finishes canceled jobs as canceled.
- Falls back when a run is not picked up, missing, finished without a result, or past its deadline.
- Cancels the runs of hand-offs that ended on our side.
- Refreshes each target's GitHub count once a minute.

Admin: `/admin/render` and `/admin/api/render` (`saas/render/admin.py`). CLI: `saas_manage.py render-status [--json]`.

### Webhooks (API team) — `saas.webhooks`
Per-account endpoints that hear about jobs without polling. Settings are `SAAS_WEBHOOK_*` in `saas/webhooks/config.py`
(same env file). Tables (new only): `webhook_endpoints`, `webhook_events`, `webhook_deliveries`, `webhook_state`.
- **Routes.** The app's are under `/api/webhooks` (session, CSRF on writes). The API's are under `/api/v1/webhooks`
  (`webhooks:read` / `webhooks:write`, opt-in scopes). One implementation (`saas/webhooks/routes.py`) serves both, and a
  test holds them equal:
  - `GET /webhooks` → `{endpoints, api_enabled, disabled, events: [{type, description}], default_events, signature:
    {header, scheme, tolerance_s}, limits}`.
  - `POST /webhooks {url, description?, events?}` → 201 `{endpoint, secret}`; `secret` (`whsec_...`) is shown once.
  - `GET /webhooks/{id}` → `{endpoint}`. `PATCH /webhooks/{id} {url?, description?, events?, enabled?}` → `{endpoint}`.
    `DELETE /webhooks/{id}` → `{ok}`.
  - `POST /webhooks/{id}/rotate {expire_previous_after_hours: 0-24 = 24}` → `{endpoint, secret}`.
  - `POST /webhooks/{id}/test {type = "job.completed"}` → `{delivery}`: sent in the request, one attempt, sample data with
    `job_test_` / `clp_test_` ids and `test: true`.
  - `GET /webhooks/{id}/deliveries?limit=&before=&status=` → `{deliveries, next}`.
  - `POST /webhooks/{id}/deliveries/{delivery_id}/resend` → `{delivery}` (sent now; same event id).
  - Errors: 403 `plan_required` (create, test, resend, enable and url changes need a plan with the API), 400
    `invalid_url` / `invalid_events` / `invalid_overlap`, 409 `endpoint_exists` / `too_many_endpoints` (10) /
    `delivery_pending`, 429 `rate_limited` (10 creations an hour, 10 tests or resends per 10 minutes, per user).
  - Endpoint object: `{id, url, description, events, enabled, status: active|disabled, disabled_reason: failing|owner|null,
    disabled_at, notice, secret_fingerprint, secret_rotated_at, previous_secret_expires_at, consecutive_failures,
    failing_since, last_success_at, last_failure_at, last_error, created_at, updated_at}`.
  - Delivery object: `{id, endpoint_id, event: {id, type, test, created_at}, status: pending|succeeded|failed|canceled,
    attempts, max_attempts, next_attempt_at, last_attempt_at, response_status, response_body (first 1 KB), request_body
    (first 4 KB), error: {code, message}|null, duration_ms, attempt_log: [{at, attempt, status, error, duration_ms}] (last
    10), created_at, completed_at}`.
- **Events.** Defaults are `job.completed`, `job.failed` and `job.canceled` (clip jobs only); `clip.ready` and
  `credits.low` are opt-in. `clip.ready` fires once per Short of a done job (never for its other frames) and once per
  editor version saved. `credits.low` fires when the paid balance falls below `SAAS_WEBHOOK_CREDITS_LOW_THRESHOLD`
  (60). It fires again only after the balance has been back above the line, and never twice within 12 hours.
  - Envelope: `{id: "evt_...", object: "event", type, api_version: "2026-11-30", created (unix s), created_at, test,
    data}`.
  - `data.job` is exactly `GET /api/v1/jobs/{id}` with clips. `data` of `clip.ready` is `{clip (+formats, version),
    job_id}`. `data` of `credits.low` is `{balance, threshold, plan, unit}`.
  - The body is built at send time, so each attempt carries freshly signed links and `links_expire_at`.
- **Signature.** The header is `Webhook-Signature: t=<unix s>,v1=<hex HMAC-SHA256(key = the whole secret, msg =
  "<t>." + raw body)>`, with one `v1` per live secret during a rotation's overlap. Receivers refuse a `t` more than 5
  minutes off. Also sent: `Webhook-Event`, `Webhook-Event-Id`, `Webhook-Delivery-Id`, `Webhook-Attempt`,
  `Idempotency-Key` (the event id) and `User-Agent: <brand>-webhooks/1`. Header names carry no brand, so a rename never
  breaks a receiver. `saas/webhooks/docs.py` holds the Python and Node verification snippets the docs page prints; the
  tests run both against real deliveries.
- **Secrets at rest.** Signing needs the secret in the clear, so it is sealed, never hashed (`saas.auth.crypto.seal`,
  AES-256-GCM). The purpose `webhook:<user>:<endpoint>:secret|previous` is also the AEAD's associated data, so a blob moved
  to another row or field does not open. A secret that no longer opens (`SAAS_SECRET_KEY` changed) fails the delivery
  with `secret_unreadable` and is never sent unsigned.
- **Delivery** (`saas/webhooks/dispatcher.py`; a thread in the web process, started by `saas_serve.py` unless
  `SAAS_WEBHOOK_ENABLED=false`).
  - Nothing is hooked into the job paths. Each tick (3 s) reads the final jobs, since a cursor with a 10-minute overlap,
    of customers with an endpoint and an API plan. Each event is recorded once (`dedupe_key` unique: `job.completed:<job
    id>`, ...) for each subscribed endpoint created before the job finished.
  - A due delivery is claimed with a guarded UPDATE on `lease_until` (120 s), at most one in flight per endpoint, from a
    pool of `SAAS_WEBHOOK_WORKERS` (4). A dead sender's lease runs out and the attempt repeats, so delivery is at least
    once.
  - Retries come after 1 min, 5 min, 30 min, 1 h, 3 h, 6 h and 12 h (±10%): 8 attempts over about 22.6 h, then
    `failed`. A 2xx is success; any other status, a timeout or a 3xx (never followed) is a failure.
  - After `SAAS_WEBHOOK_DISABLE_AFTER_FAILURES` (20) failed attempts in a row, spanning at least
    `SAAS_WEBHOOK_DISABLE_MIN_HOURS` (6), the endpoint goes `disabled`/`failing`, and the Developers page shows the notice.
    Test sends never count.
  - Deliveries to an endpoint that is off wait (not claimed) and go out when it is turned back on, until 72 h old, then
    `failed: expired`.
  - A plan that loses the API holds deliveries for an hour at a time without spending attempts, and records no new
    events. Inactive accounts get theirs canceled.
  - Hourly: expiry; events and deliveries pruned after 30 days; previous secrets past their overlap wiped; endpoints of
    deleted accounts forgotten. `delete_account` calls `saas.webhooks.service.forget_user` at once.
- **SSRF** (`saas/webhooks/transport.py`; the laptop hosts this).
  - URLs are checked at create, at update and before every send: https only, a host name (never an IP literal,
    `localhost`, `.local`, `.internal`, `.lan`, ...), no credentials, port 443 or 1024-65535, an ASCII path, no fragment,
    not this service's own host. Every resolved address must be public (`saas.jobs.ssrf.is_public_address`).
  - The send resolves the name itself (time-limited), drops non-public answers and connects inside
    `app.clipper.netguard.public_only()`, so the address actually connected to is checked at the socket.
  - It is written on a raw socket, so no `HTTP(S)_PROXY` can route it. Redirects are never followed. One wall-clock
    deadline (`SAAS_WEBHOOK_TIMEOUT_S` = 10, connect and TLS within `CONNECT_TIMEOUT_S` = 5) covers every wait, and at
    most 64 KB of the answer is read.
  - Error codes stored are generic (`blocked_address`, `dns_failed`, `connect_failed`, `tls_failed`, `timeout`,
    `redirect`, `http_error`, `invalid_response`, `connection_lost`); a resolved address is never shown.
  - `SAAS_WEBHOOK_ALLOW_INSECURE_LOCALHOST` (ignored in prod) lets tests use `http://127.0.0.1:<port>` without the guard.
- No MCP tool: an assistant polls `get_job`; webhooks are for programs (docs/saas/MCP.md).

### Publishing (publishing agent) — `saas.publish`
Posting a finished clip to the customer's own YouTube channel, Instagram professional account or TikTok account,
now or at a time. Review requirements and owner steps: docs/saas/platform-approvals.md.
- **Flags, all off by default** (`saas/publish/config.py`, its own `SAAS_PUBLISH_*` settings, same env file):
  `SAAS_PUBLISH_YOUTUBE|INSTAGRAM|TIKTOK = off|beta|on`; `beta` = admins and `SAAS_PUBLISH_BETA_EMAILS` only.
  Off for a user: every route below answers 404 `publishing_disabled`, the pages render exactly as before (the
  Jinja global `publish_ui(request)` is falsy), the MCP server registers no posting tools, and `saas_serve.py`
  starts no runner. `SAAS_PUBLISH_PROVIDER=mock` swaps in a network-free provider (refused in prod).
  Credentials: `SAAS_PUBLISH_YOUTUBE_CLIENT_ID/_SECRET` (an OAuth client of its own, never the sign-in client),
  `SAAS_PUBLISH_INSTAGRAM_APP_ID/_APP_SECRET`, `SAAS_PUBLISH_TIKTOK_CLIENT_KEY/_SECRET`.
- **Tables** (new only): `publish_connections` (one per user + platform + platform account; tokens AES-GCM sealed
  with a purpose naming user, row and field, so a copied blob does not decrypt), `publish_posts`,
  `publish_oauth_states`, `publish_quota` (YouTube's project-wide videos.insert count per Pacific day),
  `publish_deletions` (Meta data-deletion confirmations).
- **Connect** (browser): `GET /auth/connect/{platform}/start?next=` → 303 to the platform with a single-use state
  bound to this browser (`pub_state` cookie, path `/auth/connect`) and to the signed-in user; `GET
  /auth/connect/{platform}/callback` → 303 to `next` with `?publish=connected&platform=` or
  `?publish_error=<code>&platform=` (`connect_cancelled`, `connect_failed`, `connect_state_mismatch`,
  `connect_expired`, `connect_other_user`, `scope_missing`, `no_channel`, `not_professional`, `oauth_exchange`,
  `publishing_disabled`, `publishing_not_configured`, `rate_limited`). Redirect URIs to register:
  `<SAAS_PUBLIC_URL>/auth/connect/{youtube|instagram|tiktok}/callback`.
- **Signed-in JSON** (CSRF on writes): `GET /api/publish/platforms`; `GET /api/publish/connections` → `{enabled,
  platforms, connections: [{id, platform, label, status: active|needs_reconnect|mismatch, account: {id, name, handle,
  avatar_url}, scopes, created_at, last_used_at, needs_reconnect, reconnect_url}]}`; `DELETE
  /api/publish/connections/{id}` → `{ok, canceled_posts}` (revokes at the platform where it can, deletes the
  tokens and the account's data, cancels waiting posts); `GET /api/publish/connections/{id}/creator` → TikTok
  `creator_info` (nickname, privacy options, disabled interactions, max duration); `GET /api/publish/clips/{clip_id}`
  → per-platform defaults, connections and this clip's posts; `GET/POST /api/publish/posts`,
  `GET/PATCH /api/publish/posts/{id}`, `POST /api/publish/posts/{id}/cancel|retry`.
  - `POST /api/publish/posts {clip_id, connection_id, at?: ISO with offset | null, title?, caption?, tags?, options,
    mode?: direct|inbox}` → 201 post. Options: YouTube `{privacy: public|unlisted|private, made_for_kids: bool,
    guidelines: true, synthetic_media?, paid_promotion?}` (all sent to YouTube explicitly); Instagram
    `{share_to_feed?}`; TikTok direct `{privacy_level (one of creator_info's), allow_comment|duet|stitch?,
    brand_organic?, brand_content?, is_aigc?, consent: true}`. Errors: 409 `already_posted` (one live or published
    post per clip and account), 409 `reconnect_required`, 400 `invalid_options` / `guidelines_required` /
    `consent_required` / `invalid_text` / `invalid_time` / `time_in_past` / `time_too_far` (28 days) /
    `time_after_retention` / `clip_too_long` / `watermarked` (TikTok refuses free-tier clips), 429 `too_many_posts`.
  - Post object: `{id, clip_id, platform, label, connection_id, status: scheduled|uploading|processing|checking|
    published|failed|canceled, mode, scheduled_for, native_schedule, title, caption, tags, options, remote_id,
    remote_url, notice, error: {code, message}|null, attempts, via, created_at, published_at, finished_at,
    can_cancel, can_retry, connection}`.
- **Runner** (`saas/publish/runner.py`; a thread in the web process, or `python -m saas.publish.runner --once|--loop`):
  claims with `UPDATE ... WHERE status='scheduled' AND lease free AND due` (rowcount decides), one post per connection
  at a time (connection lease), saves the platform's handle (resumable session sealed / container id / publish id)
  before the irreversible step, and settles a dropped upload by asking the platform, never by uploading again
  (`checking` → `published` | back to `scheduled` | `failed: unknown_outcome`). Failure kinds: content → failed;
  account → connection `needs_reconnect`, post held; transient/quota → retried without counting an attempt; all
  inside the post's window (`run_at + SAAS_PUBLISH_LATE_GRACE_HOURS`=6, else `missed_window`; YouTube posts for
  later upload at once with `publishAt` when they are public; unlisted and private ones go out at the time, since
  YouTube turns a `publishAt` video public). Before any token is unsealed the post, clip and connection must share one
  user. Hourly: Instagram tokens renewed, account data rechecked every 7 days, connections broken for 21 days
  forgotten (together under the 30 days YouTube allows for a revoked user's data), posts of deleted clips canceled, tokens of deleted accounts wiped (`delete_account` also calls
  `saas.publish.service.forget_user`; `export_account` adds `connected_accounts` and `posts`, never tokens).
- **Platform callbacks** (CSRF-exempt, signature-checked): `POST /webhooks/instagram/deauthorize` and
  `POST /webhooks/instagram/data-deletion` (Meta `signed_request`, HMAC-SHA256 with the Instagram app secret; the
  latter answers `{url, confirmation_code}`), `GET /webhooks/instagram/deletion/{code}` (the status as a page a
  person can read, as Meta requires), `POST
  /webhooks/tiktok` (`TikTok-Signature: t=..,s=..`; `authorization.removed` forgets the connection).
- **API v1 / MCP**: `GET /api/v1/publish/accounts`, `GET /api/v1/publish/posts[/{id}]` (`publish:read`),
  `POST /api/v1/publish/posts {clip_id, account_id, at?, title?, caption?, tags?, options}`,
  `POST /api/v1/publish/posts/{id}/cancel` (`publish:write`). MCP tools, registered only when a flag is on:
  list_social_accounts, post_clip, get_post, list_posts, cancel_post. From a program, TikTok always goes to the
  creator's TikTok inbox (`mode: inbox`): TikTok's direct-post rules need our posting screen in front of a person.

### Autopilot — `saas.autopilot`
Owner-approved 2026-12-02. A customer adds their YouTube channel and turns Autopilot on; every new upload is then cut
into Shorts by a normal Shorts job (`via="autopilot"`, the channel's saved job options and the brand kit, the same
billing, AI-capacity waits and render backends) and the Shorts are posted on the channel brain's pace. Tables (new
only): `autopilot_channels`, `autopilot_videos` (unique per channel + video id), `autopilot_items` (unique clip).
- **Plans** (features, enforced on every write and every round): `autopilot_channels` (channels at once) and
  `autopilot_daily_posts` (Shorts a day per channel, the ceiling of `daily_posts`). Seeded: `autopilot` (₹999 a month,
  ₹9,990 a year: Pro's minutes and features, 1 channel, 3 a day) and Studio (3 channels, 3 a day each); free, Creator and
  Pro have 0 (`DEFAULT_FEATURES`) and the page shows an upsell naming the plans that have it, from the catalog. The
  marketing pages (home, /pricing, content pages), `public_catalog()` (`/api/billing/catalog`, the billing page, the
  upsell) list the `autopilot` plan, and checkout accepts it (else 404 `not_found`), only while
  `SAAS_AUTOPILOT_ON_SALE` is on (default off; `saas/web/policy.on_sale`, set by `scripts/deploy_site.ps1` once its
  payment link is mapped).
  `seed_catalog` adds a feature key a live plan lacks (never changes one it has), so `saas_manage.py seed-catalog`
  gives a live database the new plan, its prices and Studio's keys. A plan that loses Autopilot (or channels) turns the
  extra channels off at the next round with a notice (`notice_code: "plan"`).
- **Only the customer's own channel** (owner, 2026-12-02: automating other creators' videos gets the app banned).
  Proof is a connected YouTube account (saas.publish): its `account_id` is the channel id YouTube's
  `channels.list(mine=true)` answered at connect time. Adding a channel, and saving one that is on (turning it on,
  resuming, any change while on), needs a YouTube connection (`active` or `needs_reconnect`) whose `account_id` equals
  the Autopilot channel's id; otherwise 400 `channel_not_yours`, "Connect this channel's YouTube account first, so we
  know it's yours." (the app, `/api/v1` and MCP share the check). While YouTube connecting is not live for the user
  (`SAAS_PUBLISH_YOUTUBE` off, or not configured) the same code says Autopilot turns on once it is, before any lookup:
  a pasted channel is never trusted. Turning a channel off never needs it. Each round re-checks: a connection revoked
  (disconnected, forgotten) or `mismatch` (re-authorised as another channel) turns the channel off with the notice
  `notice_code: "not_yours"`. `GET /api/autopilot` carries `youtube: {connectable, channels: [{channel_id, name}],
  message}`; the page prefills the connected channel and links to Settings to connect one.
- **Watching** (`saas/autopilot/feed.py`): the channel's public RSS feed (`/feeds/videos.xml?channel_id=`, no API
  quota), read every 15 minutes by `saas/autopilot/runner.py` (a thread `scripts/saas_serve.py` starts in the web
  process; one round a minute, one query when no channel is on). All of it goes to www.youtube.com at fixed paths. The
  first read is the baseline (`seen`, never clipped); an upload older than 7 days when first seen is not clipped; the
  customer's own Shorts (`/shorts/<id>` answers 200) are skipped. A video row is unique, and claimed `new -> starting`
  by a guarded UPDATE before its job is created; a round that died in between finds the job by its link after 10
  minutes, so a restart never makes a second job.
- **Pace** (`app.growth.brain`, the owner pipeline's own, with per-customer state on the channel row): a Short is judged
  48 h after it posts, with the views the feed reports. `assess_health(judged, daily_posts, resumed_at)` gives the
  state, the daily cap and the gap; `flatlined` sets the cap to 0 (nothing more is posted or made) with a notice, and
  `resume: true` restarts from 1 a day. With 8 judged Shorts, `app.growth.model` (numpy, imported only there) learns
  what worked over posting time and length (`brain.lessons`), and a posting time it benches is skipped while others
  remain.
- **Jobs**: at most one running job per channel, only while the queue holds fewer Shorts than the day's cap and the
  engine's `ai_wait()` is 0, newest upload first. `insufficient_credits` keeps the video waiting and sets the notice
  "You're out of minutes, so Autopilot stopped making Shorts..." (`notice_code: "credits"`), cleared by the next job that
  starts; a job that stops on the balance sets it too. A failed job costs nothing (the jobs' rule) and its video says so.
- **Queue and posting**: each finished Short (the first frame of each moment) gets the next free posting time
  (`post_times`, the account's time zone, at most the cap a day, the brain's gap apart; a customer's own time is
  `pinned`). When it comes due it goes to `saas.publish.service.create_post(via="autopilot")` for every active
  connection on a platform that is on (YouTube public with the channel's `made_for_kids`, TikTok to the inbox as for
  programs). While no platform is on, or none is connected, a due Short becomes `held` with the sentence "Posting turns
  on when YouTube approves us..." and is the customer's to download and post: nothing is ever marked posted that a
  platform did not publish. Item states: `queued`, `posting`, `posted` (with `remote_id` and `views`), `held`, `skipped`,
  `failed`.
- **Routes** (session + CSRF; the same service for the API): `GET /api/autopilot` -> `{plan: {channels, daily_posts,
  included}, upsell: [{slug, name, channels, daily_posts, price}], timezone, posting: {on, code: on|posting_off|no_account,
  platforms, message, accounts?}, default_times, channels: [channel]}`; `POST /api/autopilot/channels {channel (link,
  @handle or UC id), enabled?, options?, daily_posts?, post_times?, made_for_kids?}` -> 201 channel; `PATCH
  /api/autopilot/channels/{id} {enabled?, options?, daily_posts?, post_times?, made_for_kids?, resume?}`; `DELETE
  .../{id}`; `GET /api/autopilot/queue?channel_id=&limit=` -> `{items: [{id, channel_id, clip_id, job_id, title,
  duration_s, thumbnail_url, video_url, download_url, status, slot_at, pinned, posted_at, views, remote_url, message,
  can_skip, can_edit, can_post_now}]}`; `PATCH /api/autopilot/queue/{id} {at?, title?, description?}`; `POST
  .../{id}/skip`; `POST .../{id}/post-now` (409 `posting_off` / `no_account` while it can't). Channel object: `{id,
  channel_id, title, url, enabled, options, daily_posts, post_times, made_for_kids, brain: {state, cap, reason, evidence,
  checked_at}, memory: {works, fails, skipped_times, judged}, status (plain words), notice, notice_code, queue: {status:
  count}, next_post_at, checked_at, created_at}`. Errors: 403 `plan_required` / `plan_limit`, 400 `invalid_channel` /
  `channel_not_found` / `channel_unreachable` / `channel_not_yours` / `invalid_settings` / `invalid_options` (the job options' own validation;
  `output` must be shorts), 409 `channel_exists` / `already_started`, 503 `youtube_unreachable`.
- **API v1** (`jobs:read` to read; `jobs:write` and `publish:write` to change, as MCP `set_autopilot`: Autopilot posts
  by itself, and posting is opt-in for keys): `GET /api/v1/autopilot`, `POST /api/v1/autopilot/channels`, `PATCH
  /api/v1/autopilot/channels/{id}`, `GET /api/v1/autopilot/queue`. **MCP**: `get_autopilot`, `set_autopilot`,
  `list_autopilot_queue`.
- **Page**: `/app/autopilot` (nav "Autopilot"; `app-autopilot.js`, app.css's shared rows, switches and tables).

### Clipper seam (pipeline agent) — `app.clipper.standalone`
The SaaS must not go through `job.clip_source` (it writes the growth DB and reads per-channel state).
The pipeline agent provides:
```python
def clip_to_directory(source: str, out_dir: Path, *, count: int | Literal["auto"] = 3, language: str = "auto",
                      layout: str = "framed", captions: bool = True, broll: bool = True,
                      memes: bool = True, sfx: bool = True, music: bool = False,
                      max_clip_seconds: int = 60, brand_name: str | None = None,
                      watermark_text: str | None = None, recent_memes: Sequence[str] = (),
                      on_stage: Callable[[str, float], None] | None = None,
                      logo_path: str | None = None, custom_memes: Sequence[str] = (),
                      cache_dir: Path | None = None, sfx_pack_dir: Path | None = None,
                      music_dir: Path | None = None, shared_cache_dir: Path | None = None,
                      prepared: dict | None = None,
                      allow_clip: Callable[[int, float], bool] | None = None,
                      prompt: str = "", aspects: Sequence[str] | str = ("9:16",),
                      caption_style: str = "bold", caption_languages: Sequence[str] = ()) -> dict
# -> {"source": {"title", "duration_s", "author"}, "clips": [{"path", "thumbnail_path", "duration_s",
#     "start_s", "end_s", "title", "description", "hashtags", "score", "score_reason", "score_parts",
#     "language", "memes_used", "kind", "hook", "manifest_path", "source_excerpt_path", "aspect",
#     "renditions": [{"aspect", "path", "thumbnail_path", "duration_s",
#                     "language"?, "title"?, "description"?, "hashtags"?}]}],   # the 4 keys: a translated version
#     "warnings": [str], "moments_found": int, "stopped_early": bool, "meter": <metering summary>}
# count: up to that many moments the judge passes, or "auto" for all of them; at most one per 30 s of source.
# allow_clip(index, finished_s) is asked before each render (index counts clips made, 1 for the first); False stops
# the run and keeps the clips made. saas.jobs.engine passes the worker's ClipGate through it.

def rerender_clip(manifest_path: str | Path, spec: dict | None, out_path: str | Path, *,
                  custom_memes: Sequence[str] = (), logo_path: str | None = None,
                  sfx_pack_dir: Path | None = None, music_dir: Path | None = None,
                  cache_dir: Path | None = None,
                  on_stage: Callable[[str, float], None] | None = None, aspect: str | None = None,
                  caption_language: str | None = None) -> dict
# -> the same clip dict (+ "manifest_path", "source_excerpt_path" of the ORIGINAL bundle, + "meter"); with
#    caption_language, that translated version (the manifest's "translations"), its own title/description/hashtags
```
Landed (pipeline agent). No DB writes, no reads of channel/growth state, every file under `out_dir`
(downloads, stock/meme caches and transcripts go to `out_dir/.cache` unless `cache_dir` is given).
Pass `shared_cache_dir` (one folder for every job) so stock-footage and meme searches and downloads are
shared across jobs (Pixabay requires 24h search caching; Giphy's quota is small); the source and its
transcript always stay private under `cache_dir`.
`on_stage(stage, progress)` gets `fetching`, `transcribing`, `selecting`, `rendering`, `done` with
monotonic progress 0-1; an exception raised from it stops the run (use it to cancel). Raises
`app.clipper.standalone.ClipError(code, message)` when no clip is made; codes: `fetch_failed`,
`unreadable_source`, `no_moments`, `render_failed`, `media_error`, `no_match` (a prompt that nothing in the
video matches), `search_unavailable` (a prompt no AI could judge and whose words name nothing to look for),
`ai_busy` (every AI model at its limit; `retry_after_s` says when to run it again) and `ai_unavailable` (the AI gave
no usable answer where picking needed one).
- `prompt` (app/clipper/search.py) steers both pickers: the speech picker's AI gets the request beside the
  numbered sentences and rates each clip's `relevance`, the visual picker's vision model gets it beside the frame
  strips (twice the usual candidates); clips under 60 are dropped and the quality floor eases from 75 to 60. A
  search never falls back to motion-ranked footage no model looked at. With no AI answer the request's own words
  are searched in the transcript.
- `aspects` (app/clipper/canvas.py, setting `clip_aspect`): the first frame is each clip's own; every other one
  re-renders the same edit (`produce.prepare_edit` once, `produce.render_edit` per frame: one AI edit pass, one
  stock judgement, one set of memes) and is listed in `renditions`. 9:16 renders exactly as before. Feed frames
  place every line of text inside a 5% title-safe margin (centre lines; a line too long for the width shrinks to
  fit it as on 9:16, so only an unusually long one comes nearer the edge); framed letterboxes a wider source and puts a much taller one between
  side bands; fill crops (a deep crop of a tall source keeps its upper part). Stock is judged in the shape it
  plays, and on feed frames Pexels is asked for that orientation. The manifest's `render_settings` carry
  `clip_aspect`, so a re-render keeps the frame. Anything that builds the call from job options (the SaaS
  engine, a remote renderer) passes `saas.jobs.engine.search_and_format_kwargs(options)`. `capabilities()` names
  `prompt_search` and `formats`; a hand-off requires them only for a job that uses them
  (`saas.render.dispatcher.needed_capabilities`), so a runner whose clipper predates them refuses that job (it
  renders on the laptop) and still takes the others. render/gha/run_job.py forwards both options and uploads each
  clip's `renditions`, which the result route checks and files beside the clip.
- `caption_languages` (app/clipper/translate.py; at most `translate.MAX_EXTRA` = 3, unknown codes and the speech's
  own skipped): after a clip is made, one AI call translates its caption lines (`translate.phrases` of the edit's
  words, on the source clock), hook, title, reveal, description, hashtags and graphics into every language asked;
  each complete translation is rendered on every frame (`render_edit(..., phrases=, text_language=)`: the renderer
  maps each line onto the cut with `render.phrase_cues` and draws it whole with `captions._phrase_events`, in the
  clip's caption look) and listed in `renditions` with its `language` and words. The translations are kept in the
  manifest (`translations`, excerpt seconds) for `rerender_clip(caption_language=)`. A language not translated
  completely gets the warning "Clip N has no <Language> version: the AI could not translate it." `capabilities()`
  names `translated_captions`.
- `score` is the shown 0-100 (app/clipper/scoring.py), or None when nothing about the clip could be measured;
  the picker's own number (`Moment.score`, floored at 75 for AI picks) stays in the manifest's `moment.score`. One run at a time per process (the
clipper's options are process-wide settings applied under a lock). Uses the active `metering` meter when
the caller opened one, else its own; `meter` is its summary.
- `memes_used` is a list of opaque meme identity keys (canonical ids and content hashes). Store them per
  customer and pass the recent ones back as `recent_memes`: those memes are never offered again.
- `brand_name=None` means no on-screen handle (never the owner's `BRAND_NAME`). `logo_path` shows an
  image (≤220x88) where the handle would be and replaces it. `watermark_text` is a small 36px line above
  the handle, inside the safe band. The source's creator is not credited on screen (the customer owns it).
- `custom_memes`: the customer's GIF/MP4/WebM/MOV/PNG/JPG/WebP files, offered before the meme library on
  each reaction beat, deduped and given a sound like library memes. Not credited in the description.
- `language`: `"auto"` or a code of the language registry, `app/clipper/languages.py` (the one list: the API and
  MCP `language` field, the new-job picker, STT routing, caption fonts, the AI's writing language, the language shown
  on jobs, clips and in the editor, hashtags and the site's language count all read it). A code is a hint: its
  speech-to-text routes run first, told the language (`Language.stt`: Sarvam, then Deepgram, then Whisper, then
  local Whisper for Indian languages; Whisper, then Deepgram, then local Whisper elsewhere; Odia has no Whisper
  route; Urdu is Sarvam then Deepgram; Hindi Sarvam-only as before); clips follow the detected speech, and
  a detected language another engine ranks higher is transcribed again by it (Tamil heard by Whisper goes to
  Sarvam). Speech detected as Urdu is transcribed as Hindi (engines hear Hindi as Urdu; only the script differs):
  Urdu captions are drawn when the job asks for `ur`. Gemini is not a route: it returns text with model-written MM:SS segment times, never word timings.
  **Local Whisper** (`local_whisper`) is faster-whisper on the render machine's CPU (int8,
  `app/clipper/whisper_stt.py` with `local=True`: the same 10-minute windows, punctuation and fit-to-speech as the
  hosted Whisper). It spends no quota, so it runs only after every hosted route failed (out of quota, down, no key);
  it is on where `CLIP_LOCAL_STT_MODEL` names a model and `requirements-local-stt.txt` is installed (the render
  runners: `render/gha/render.yml`, model cached with `actions/cache`; not the owner's laptop) and advertised as the
  `local_whisper` capability. One source may spend at most 40 minutes in it (`whisper_stt._LOCAL_MAX_SEC`); past
  that it gives up like any failed route. A job it transcribed gets the note "every hosted speech-to-text service
  was out of quota or unavailable, so the speech was transcribed on the render machine (local Whisper)". When
  routes ran and every one failed, `transcribe` raises `TranscribeError` naming each route's failure, and the job
  gets "transcription failed, so no captions: ..." instead of silently shipping uncaptioned clips. Its meter key is
  `local:<model>` (costed at 0).
  Captions are drawn word by word only where the engine timed each word itself and its timings are proven for that
  language (`Language.proven`: English on Whisper/Deepgram, Hindi on Sarvam; local Whisper for no language, since
  its English word starts measured ~270ms early, so its transcripts always get line captions); every other listed
  language, and any route not proven for it, gets
  the hook and summary lines (the clean-vlog path below) until the `stt-eval` workflow (by hand, one language at a
  time, FLEURS) proves a route. Indic scripts draw with the bundled OFL Noto Sans Bold faces
  (`app/clipper/fonts/`), Urdu and Arabic with the bundled Noto Sans Arabic Bold, right to left (libass orders
  and joins them; an English word or number inside stays in place), Chinese, Japanese and Korean with the bundled
  Noto Sans CJK Bold (cut to GB 2312, JIS X 0208 and every Hangul syllable; a line with any other Han or kana letter
  is not drawn; Japanese in its own glyph forms; Chinese and Japanese lines break only between the engine's words or
  after a clause mark, never inside a run of characters), Latin and Cyrillic with the system font; Thai is not
  listed (its word error rate is not shown under 15). Chinese is Simplified and posts to YouTube as `zh-Hans`.
  Whenever a language is not served word by word (timings unproven, no service could transcribe it, or
  speech in a language not listed) the job gets exactly one plain note (`languages.caption_note`) and the clips
  still come out. The title, hook and description are written in the speech's language (Hinglish in Latin script
  for Hindi, as before); tags stay lowercase English. Captions and metadata are keyed by these codes and the
  renderer picks its font from the caption text's own script, so translated captions need no second list. Hindi gets word-by-word captions in Devanagari when Sarvam times each word
  (`saaras:v4` with `timestamp_granularity=word`; `Transcript.word_timed`): such clips are `timed`, cut by
  sentence (a danda followed by a pause ends one) and edited like English, B-roll included. The stock library
  reads English tags, so a Hindi candidate's `subject` stays the speaker's own Devanagari words (found in the
  sentence by `edit.grounded_subject`), the AI adds an English `gloss` that the `query` must contain, and a blind
  second reading of the line (`edit._confirm_glosses`, one call per clip, never shown the gloss) must name the same
  physical thing before anything is searched. The judge and the confirm see `"<gloss> (<subject>)"`, and the
  subject-only retry searches the gloss. No answer at any step means no cutaway. When Sarvam returns only phrase timing for any part of the
  source, the clip keeps the old behaviour: not `timed`, the hook and short summary lines only, and an
  empty manifest `captions` list.
- `caption_style`: the captions' look (see the job options above); unknown names get `"bold"`. It is
  stored with the clip (`render_settings.clip_caption_style`), so a re-render keeps it, and a spec's
  `captions.style` changes it. `music_dir` defaults to an
  empty folder, i.e. the zero-copyright synthesised bed.
- Sound licensing: `sfx_pack_dir` defaults to the **CC0-only pack** (`CLIP_CC0_SFX_DIR`, default
  `CONTENT_DIR/sfx_cc0`), never the owner's meme-sound pack. It is synthesised on first use if missing;
  rebuild it with `python scripts/fetch_sfx.py --cc0` (CC0 Freesound sounds per reaction mood when
  `FREESOUND_API_KEY` is set, else synthesised; `--source synth` forces synthesis). Its `MANIFEST.json`
  names every file's source URL, author and licence; `content/` is gitignored, so a deployment builds it.
- AI calls in a SaaS process should use `CLIP_AI_BACKEND=api` with `CLIP_AI_API_PROVIDER=anthropic`
  (`ANTHROPIC_API_KEY`) or `openai_compatible` (`CLIP_AI_API_BASE_URL`, `CLIP_AI_API_KEY`,
  `CLIP_AI_API_MODEL`, plus `CLIP_AI_API_VISION_MODEL` for a model that takes images). Optional STT:
  `CLIP_STT_PROVIDER=openai_compatible` with `CLIP_STT_BASE_URL`/`CLIP_STT_API_KEY`/`CLIP_STT_MODEL`.
  On `openai_compatible` an empty `CLIP_AI_API_VISION_MODEL` means no vision: pictures are never sent to
  the text model, B-roll is off (warning per clip), burned-in captions are not checked, and visual moments
  are ranked by rules (one job warning).
- **Groq free preset** (Groq's model list checked 2026-11-27: `openai/gpt-oss-120b` and
  `whisper-large-v3-turbo` are production models; its image models are under "AI capacity" below; base-tier limits for
  gpt-oss-120b are 30 RPM / 1K RPD / 8K TPM / 200K TPD, whisper 7,200 audio-seconds per hour, 28,800 per day):
  ```
  CLIP_AI_BACKEND=api
  CLIP_AI_API_PROVIDER=openai_compatible
  CLIP_AI_API_BASE_URL=https://api.groq.com/openai/v1
  CLIP_AI_API_KEY=<groq key>
  CLIP_AI_API_MODEL=openai/gpt-oss-120b
  CLIP_AI_API_EFFORT=low
  CLIP_AI_API_MAX_TOKENS=8192
  CLIP_STT_PROVIDER=openai_compatible
  CLIP_STT_BASE_URL=https://api.groq.com/openai/v1
  CLIP_STT_API_KEY=<groq key>
  CLIP_STT_MODEL=whisper-large-v3-turbo
  ```
  Groq reserves the reply budget (`max_tokens`) against the 8K tokens-per-minute limit: the configured
  8192 exceeds it, so the first request is refused "too large" and retried once with a budget that fits
  (the fit is per-call, not remembered) — costing one refused request per Groq call in exchange for
  replies that are not cut off mid-JSON at 2048 (97 such cut-offs in the 2026-12-26 logs). A long source's
  moment-picking prompt can still exceed 8K on its own; that call then fails and moments are picked by
  rules. Not yet run against the live API (waits for the owner's key).
- **AI capacity: model rotation and waiting** (`app/clipper/ai.py`). A free tier's limits are per model: Groq's
  rate-limit table (console.groq.com/docs/rate-limits, Developer-plan base, read 2026-11-30) gives each model ID its
  own row (`openai/gpt-oss-120b`, `openai/gpt-oss-20b`, `qwen/qwen3.8-27b`: 30 RPM, 1K RPD, 8K TPM, 200K TPD each),
  its 429 names the model ("Rate limit reached for model `qwen/qwen3.8-27b` ... on tokens per day (TPD)"), and limits
  are per organization, so every key of one account shares them. One job (10-minute talk, three clips, stock and memes
  on) makes 13 calls, 15.5K tokens in, 3 of them (6.1K tokens) on gpt-oss-120b (`tests/test_ai_budget.py`; it was 15
  calls, 18.7K tokens, 8 calls and 11K tokens on gpt-oss-120b): the edit pass decides three clips per request
  (`edit.EditPass`, a clip the reply leaves out is asked about alone), the payoff check lists each sentence once and is
  not asked about a clip nothing can follow, and simple judgements go to small models. Each call walks a chain of
  routes:
  - `CLIP_AI_API_MODELS` (text) and `CLIP_AI_API_VISION_MODELS` (pictures): comma-separated model names on
    `CLIP_AI_API_BASE_URL` with `CLIP_AI_API_KEY`, or a JSON list mixing names and objects
    `{"model", "base_url", "key_env", "effort", "size"}`. An object with its own https `base_url` is another
    OpenAI-compatible provider whose key is in `key_env` (a `*_API_KEY` variable, never a `SAAS_*` one); an entry
    whose key is empty is skipped. `effort` is that model's `reasoning_effort` (otherwise only the configured
    `CLIP_AI_API_MODEL`/`CLIP_AI_API_VISION_MODEL` get `CLIP_AI_API_EFFORT`/`_VISION_EFFORT`, and others start at
    their own default and step down if they reason themselves out). `"size": "small"` marks a model a small task tries
    first on its provider. `{cloudflare_account_id}` in a `base_url` is `CLIP_AI_CLOUDFLARE_ACCOUNT_ID` (32 hex
    characters; unset or malformed skips the entry). Example:
    ```
    CLIP_AI_API_MODELS=["openai/gpt-oss-120b",{"model":"gemini-3.6-flash","base_url":"https://generativelanguage.googleapis.com/v1beta/openai","key_env":"GEMINI_API_KEY"}]
    ```
  - Unset, the chain is the configured model, then (only on `api.groq.com`) Groq's other current free models of that
    kind (text `openai/gpt-oss-120b`, `openai/gpt-oss-20b` (small); vision `qwen/qwen3.8-27b`; Groq's Llama models and
    `muse-spark-open` are Enterprise-only since 2026-12), then the free providers (`ai.FREE_TEXT_ROUTES` /
    `FREE_VISION_ROUTES`, each skipped until its key is set; sign-up, keys and limits in `docs/saas/ai-providers.md`):
    text Gemini `gemini-3.6-flash`, `gemini-3.5-flash-lite` (small), Cloudflare
    `@cf/openai/gpt-oss-120b`, `@cf/google/gemma-4-26b-a4b-it` (small), OpenRouter
    `nvidia/nemotron-3-ultra-550b-a55b:free`; vision Gemini `gemini-3.6-flash`, `gemini-3.5-flash-lite` (small),
    Cloudflare `@cf/google/gemma-4-26b-a4b-it`, OpenRouter `google/gemma-4-31b-it:free`. `qwen/qwen3.8-27b` stays out
    of the text chain: it is the vision budget.
  - Task size: `ai.ask_json(..., size=ai.SMALL)` (the hook rewrite, the reaction check, the caption check, the stock
    confirm) sorts each provider's small routes before its large ones. Callers never name a model; the CLI backend
    ignores the hint.
  - Routes are load-balanced (`app/balance.py`, pools `ai-text`/`ai-vision`, docs/balancing.md): an answer costs a
    route its place in the size-sorted chain (1, 2, 3 ...), so the chain's quality order is a weight, not a sequence.
    Full-size calls are balanced over the large models only; a small model serves one only when every large route
    rests. `SMALL` calls are balanced over the small models first.
    Each model's keys are a pool `ai:<model>`, spread the same way.
  - A 429 asking to wait up to ~65 s (a per-minute limit) is waited out on the same model, twice at most. A longer
    wait, or a named daily limit, rests that key until its retry-after (header, OpenRouter's `X-RateLimit-Reset`,
    else "try again in 9m38s"; a daily limit that names no wait rests it 1 h); the call moves to another key of that
    model, else the next route. 5xx or no connection after retries rests every key of the route 60 s; a missing model,
    one the account cannot use, or a 402 (paid plan only) rests the route 6 h; a refused key is tried last from then
    on, and never makes a route busy. Rate-limited requests are metered as `rate_limited`, not as failed calls.
    `BALANCE_STATE_FILE` shares the rests across processes (the SaaS engine sets it to
    `<SAAS_DATA_DIR>/_shared_cache/balance.json`, holding hashed keys, never a key).
  - When every route is busy, `ai.AIBusy(retry_after_s)` is raised; a reply the AI could not give where picking needs
    one is `ai.AIUnavailable`, never "no moments". `clip_to_directory` raises `ClipError("ai_busy", retry_after_s=)` /
    `ClipError("ai_unavailable")`, and checks capacity before fetching anything. Picking, the edit pass and the
    caption check wait for the AI; optional passes (stock-shot judging, the Hindi gloss check, the reaction-meme check)
    leave their decoration out with a job note instead. A busy AI after at least one Short is made ends the run there
    with `stopped_by: "ai_busy"` (the Shorts made are kept and paid for).
  - SaaS: an `ai_busy` job goes back to `queued` with stage `waiting_ai` and `resumes_at` (job API, MCP summary),
    keeping its credit hold (one settlement when it finishes), its fetched source and its attempts count. It runs again
    after the retry-after (at least 2 min, doubling per wait, at most `SAAS_JOB_AI_RETRY_MAX_MINUTES`=60); past
    `SAAS_JOB_AI_WAIT_MAX_HOURS`=6 since the first wait it fails as `ai_busy_timeout` and is refunded. A runner
    reports `ai_busy` with `retry_after_s` (`/_render/v1/jobs/{id}/failure`) and the app defers the job the same way.
    The owner's clip queue does the same (`ClipJob.not_before`, `CLIP_AI_WAIT_MAX_HOURS`).

**Editing (re-render) seam.** Clips stay burned-in; an edit is a server-side re-render. For every clip,
`clip_to_directory` also writes, beside it:
- `<clip>_source.mp4`: the source from 2s before the cut to 2s after (starting on a whole second), and for a
  speech clip from 2s before up to two whole sentences either side of it (none reaching more than 15s from the cut),
  so an edit can add the sentence before or after; re-encoded near-losslessly (x264 CRF 16, AAC 192k) so its first
  frame is exactly `excerpt_offset_s`;
- `<clip>_assets/`: the stock windows, meme files and sounds, music bed, ending sting and logo it used, and
  `preview.mp4`, a light copy of the excerpt for the editor (at most 720 high, x264 CRF 28, a keyframe every 15 frames
  so a cut seeks fast; none if it could not be made);
- `<clip>_manifest.json` (`version: 1`): `duration_s`, `excerpt`, `excerpt_offset_s`, `moment`
  (start/end in excerpt seconds, `hook`, `title`, ...), the per-second `signals` slice, `language`, `timed`,
  `layout`, `options`, `brand`, `watermark_text`, `logo`, `music`, `render_settings`, the full `edit` plan
  (segments, words, beats, reactions, memes, cutaways in excerpt seconds) and the clip-timeline view an
  editor shows, every time in seconds from the clip's first frame:
  `captions: [{i, text, start_s, end_s}]`, `memes: [{id, start_s, duration_s, sound}]`,
  `cutaways: [{stock_id, start_s, duration_s, query}]`, `beats: [{start_s, style, text}]`,
  `memes_available: [{id, title, provider, mood, ...}]`. `words` is every word of the excerpt, `sentences` its
  sentences as `[first, last]` word numbers, `edit_gap_s` the pause a transcript cut keeps. Asset paths are relative
  to the manifest's folder and a re-render refuses any that resolve outside it.
A failed bundle costs only later editing (a warning; the clip still ships, with `manifest_path: null`).

`rerender_clip` applies `spec` to the ORIGINAL manifest: the spec is the whole desired edit, not a delta
on the last re-render, and a re-render writes no new manifest. Every key is optional; an omitted key means
"as the original". Times are on the timeline of the spec's cut (the original clip's when it has no `cut`), whatever
the trim. `rerender_clip(..., aspect=)` renders the same edit on another canvas ("9:16", "1:1", "4:5", "16:9").
```
{"cut": {"keep": [[first, last], ...]},                # the words the clip plays: ascending ranges of manifest
                                                       # word numbers; rebuilt as the pipeline cuts speech
 "trim": {"start_s", "end_s"},                         # >= 3s kept; clamped to the clip
 "captions": {"enabled": bool, "edits": [{"i" | "w", "text"}],  # i: a caption number, w: a word number; <= 40 chars
              "style": "bold"|"minimal"|"karaoke"|"pop"|"boxed"|"twotone"},  # omitted: the clip's own
 "hook": {"enabled": bool, "text": str},               # <= 80 chars
 "logo": {"enabled": bool, "position": "top-left"|"top-right"|"bottom-left"|"bottom-right",
          "scale": 0.06-0.25},                         # share of the 1080px width; top-right moves memes left
 "memes": [{"id", "start_s", "duration_s": 0.5-4.0, "sound": bool}],  # the full list; [] removes all
 "sfx": {"enabled": bool},                             # off also drops the ending sting and its held frame
 "music": {"enabled": bool, "volume_db": -30..-6},
 "broll": {"enabled": bool},                           # false drops the cutaways; true keeps the original ones
 "watermark_text": str | null}                         # <= 40 chars; null or "" removes it
```
A `cut` is rebuilt exactly as the pipeline cuts speech (`timeline.edit_segments` over the excerpt's words: every
boundary on a word edge on the 30 fps grid, the pause before a removed word always cut), so words and sentences can
be deleted, what the first edit dropped taken back, and the sentences around the clip added. A cut equal to the
clip's own is no cut (its segments stay as rendered). Beats, cutaways, reactions and memes anchored on words the cut
no longer plays go with them; the ending sting and its held frame stay only while the clip ends on its first last
word. Phrase-timed speech (`timed: false`) is cut only at whole sentences (`invalid_spec` otherwise), each edge moved
into the pause beside it (read from the excerpt). A cut must play 3-`max(first length, min(90, max_clip_seconds))`
seconds at the clip's speed (2 s of tolerance for a kept sting). A fix by `w` stays on its word through any cut.
Unknown keys, wrong types, unknown caption indexes, text a font cannot draw and memes whose id is neither
in `memes_available` nor one of the passed `custom_memes` raise `ClipError("invalid_spec")`; numbers are
clamped; control characters are removed and ASS override braces neutralised. Memes overlapping in time are
shortened to end where the next begins (two starting <0.5s apart is an error). Memes can only be placed
on speech clips (a visual clip's manifest has `edit: null`). A missing or tampered bundle raises
`invalid_manifest`; an ffmpeg failure `render_failed`. A trim that cuts the end also drops the ending sting
(it belonged to the original last line). Logo corners: top corners sit under the progress bar; in the
framed layout the bottom corners are the picture's own lower corners (captions sit under the picture), in
fill they sit under the captions and above the Shorts title; bottom-right keeps clear of the Shorts button
column. A top-right logo moves memes to the left. `logo_path` is the customer's current logo: it
replaces the clip's own logo file, and is what a spec that turns a logo on uses for a clip made without
one; it never adds a logo the spec did not ask for. `custom_memes` are the customer's files whose ids
(`custom-<sha1>`) the spec may name. A re-render makes no network call and no AI call,
renders the same output for the same manifest and spec, and is metered (`meter` in the result, or the
caller's active meter). Whether a plan may clear `watermark_text` is the core's decision.

### Customer pages (web agent) — `saas.web`
`/` landing · `/pricing` · `/waitlist/thanks` · `/login` · `/signup` · `/verify-email` · `/forgot` ·
`/reset/{token}` · `/privacy` · `/terms` · `/refunds` · `/cookies` · `/developers` (API + MCP docs) ·
`/app` · `/app/new` · `/app/jobs/{id}` · `/app/clips` · `/app/billing` · `/app/settings` ·
`/app/developers` (API keys, webhook endpoints, MCP connect). Pages call the JSON endpoints above with `fetch`, sending
`X-CSRF-Token` read from the `csrf` cookie. Design tokens live in `saas/web/static/css/tokens.css`;
the admin panel imports them.
- **Content pages** (`saas/web/content.py`, templates in `saas/web/templates/pages/`, `content-d.css`): `/alternatives/
  {opus-clip,vizard,klap,submagic,quso,2short,capcut}/`, `/long-video-to-shorts/`, `/youtube-shorts-maker/`,
  `/translate-shorts-captions/`, `/hi/`, `/use-cases/{podcasts,hindi-podcasts,gaming,cricket-highlights,education,
  hindi-creators}/`, `/docs/api/`, `/docs/mcp/`. Our prices come from the
  seed catalog; competitor figures only from `docs/saas/competitive-analysis-2026-11.md` with its source tags, and
  competitor prices only where the analysis read them on the vendor's own page; Hindi word captions are claimed only
  once the owner sets `content.HINDI_WORD_CAPTIONS_VERIFIED` (after the stt-eval workflow (language hi) confirms Sarvam's
  per-word timings), and until then the pages promise the hook and summary lines, with word captions where the speech
  engine times each word. `tests/saas/test_web_content.py` holds all of it, and fails when a job option or an MCP tool
  argument is left out of the docs pages. A new page goes in `content.PAGES` and `site_pages.json`; the export, the
  sitemap, `llms.txt` and the footers pick it up. Deploy the site before the app's edge, which redirects these paths.

## Pricing (owner-approved, in rupees)

Seeded data, admin-editable; details and the competitor comparison in docs/saas/pricing.md.
- Free: 10 shorts OR 10 source minutes, whichever comes first, once per verified identity (not per
  email), watermark on output (seeded in the free plan's features; see Billing).
- Packs (never expire): ₹99 = 250 min, ₹349 = 1,000 min, ₹1,499 = 5,000 min.
- Plans: Creator ₹299 (1,000 min/mo), Pro ₹799 (3,000), Autopilot ₹999 (3,000: Pro plus Autopilot on 1 channel,
  3 Shorts a day), Studio ₹2,499 (10,000, Autopilot on 3 channels, 3 a day each); yearly = 10x monthly;
  1-month rollover cap; API + MCP on every paid plan; priority queue on Studio.
- A job costs max(ceil(source minutes), 3 x ceil(finished minutes)).
