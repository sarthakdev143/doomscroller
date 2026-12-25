# CRITIQUE — Production-readiness audit (2026-12-25)

Product: Doomscroller SaaS (multi-tenant: Google sign-in, credits/billing via
Razorpay/Dodo/Buy-Me-a-Coffee, long-video → Shorts jobs, render dispatch to GitHub
Actions, publish to YouTube/TikTok/Instagram, Autopilot, MCP/API) + legacy
single-owner control panel (`app/`, ports 8000/8600) + marketing site and beta
Worker on Cloudflare (`edge/`, `edge-app/`). Assumed production load: public
internet, many untrusted users, real money. Canonical checkout for this audit:
`doomscroller-live` on branch `live` @ `ffd2a9a`.

Method: repo recon + baseline gate + 3 read-only specialist sub-agent lanes
(A: saas auth/billing/security · B: saas jobs/publish/render/autopilot + legacy
panel · C: edge/Workers/CI/deps/hygiene) + lead-agent grep/log sweeps. Every
finding below has a concrete failure case. Findings are verified against source
during the fix phase (RED test first where a test harness exists); checkboxes
are ticked only with evidence.

## Baseline gate (before fixes)

- `python scripts/final_audit.py --offline` — PASS (all surface checks OK).
- `python scripts/doctor.py` — PASS (warnings only: no `.env` in this checkout,
  optional keys unset, `content/inbox/` missing).
- `node --check` on `app.review_ui.PAGE` inline JS — PASS (1 script block).
- `python -m compileall saas app scripts tasks` — PASS.
- `edge-app` npm test — 75/75 PASS. `edge` npm test — 42/43 (see finding E0).
- Fast pytest (`-m "not slow"`) baseline: non-SaaS **2,925 passed**, 6 skipped;
  SaaS 1,464 collected (baseline run during fix phase). Final gates after all fixes:
  non-SaaS **2,925 passed** (identical), SaaS **1,494 passed** (+30 net new tests),
  edge **43/43**, edge-app **75/75**, panel/qa2/hygiene **148 passed**.
- Git hygiene: no `.env`/secret/`.db`/`channels.json` ever committed on any
  branch (`git log --all` checked); `channels.json`, `.env*`, `*.db*`,
  `secrets/` correctly gitignored.

## Launch notes (corrected 2026-12-25 — NOT code blockers)

These were initially framed as hard blockers; that was wrong (owner is an 18yo solo
builder; no lawyer is required to ship a small SaaS). The truth:

- **L1 — Legal pages are launch-risk notes, not a gate.** The pages already render with
  real operator/support values (`deploy_site.ps1:13-17`: proton support email, operator
  name/country/LinkedIn, effective date set). Remaining gaps (postal address, governing
  law, named processors, per-region wording — full list `docs/saas/LEGAL_TODO.md`) are
  residual legal risk to accept consciously and improve later, not a reason to delay.
  A lawyer review is a nice-to-have, never a launch prerequisite at this scale.
- **L2 — RESOLVED in code.** The root `*.ps1` files are now gitignored (`/*.ps1` with
  start/stop negations, C1), so `git add -A` cannot publish them. Moving them into
  `secrets/` is tidiness only. Rotate only if a value was ever shared outside your machine.
- **L3 — Go-live needs YOUR accounts, once.** Anything requiring your Cloudflare/Google/
  BMC/payment logins and secrets cannot be done by an agent. The runbook
  (`docs/saas/go-live.md`, ~40 min first time) is the path; the marketing site is already
  live (`doomscroller-studio.pages.dev`, deploy_site.ps1), so the remaining steps are the
  app origin/Worker/Google cutover. Config mistakes now fail loudly (A-M8/S6 validators).
- **L4 — Housekeeping only.** The workspace-root OAuth client-secret copy is outside every
  repo (not git-publishable). Keep it out of zips/shares; moving it is optional.

Verdict up front: the codebase is unusually well-built (guarded transitions,
idempotent ledgers, SSRF transport, fail-closed edge auth all verified clean).
Nothing here is a rewrite. The must-fixes are concentrated in money paths
(refund/referral/promo edges), a few auth edges, and repo/deploy hygiene.
Fix those, re-run the gate, and launch — the notes above are risks to accept, not gates.

---

## A. SaaS identity, security, money (Lane A)

### Must fix

- [x] **A-M1 — Security-event logging commits/rolls back the caller's transaction.**
  `saas/security/events.py:50-57` (`db.commit()`/`db.rollback()` inside `log()`),
  reached via `saas/auth/compat.py:160-169` and `saas/security/risk.py:171`.
  Failure: flagged-IP invitee starts signup in waitlist mode → invite redemption
  flushed (`saas/waitlist/service.py:568-571`) → blocked-signup log commits it →
  signup refused but invite permanently consumed. Same shape in billing:
  `_amount_ok` logging (`saas/billing/service.py:278`) can commit half-applied
  handler state; an event-insert failure rolls back the caller's whole txn.
  Fix: write events in their own session/savepoint (pattern exists:
  `middleware._note` via `session_scope`); never commit/rollback caller's session.

- [x] **A-M2 — Refunded/charged-back subscription payments never end the subscription.**
  `saas/billing/service.py:478-514` (`reverse_payment` never touches
  `Subscription`, `next_grant_at`, or `user.plan_slug`).
  Failure: annual plan paid → fully refunded (credits unspent, no hold) →
  subscription stays active, monthly credits keep granting forever.
  Fix: on full refund/chargeback of a subscription payment, end the subscription
  (reuse `end_subscription`); partial refund leaves it running.

- [x] **A-M3 — Referral reward never clawed back on refund (free-credit farm).**
  Reward at `saas/billing/service.py:303-306` → `reward_referral` `:519-542`;
  `reverse_payment` has no referral handling.
  Failure: A refers disposable B → B buys cheapest pack, A gets 30 credits →
  B refunded → A keeps 30. Repeat fresh Bs up to 50 cap = 1,500 free credits.
  Fix: in `reverse_payment`, if `Referral.payment_id == payment.id` and status
  `rewarded`, debit referrer (clamped, idempotency key `reverse:referral:<id>`),
  void referral.

- [x] **A-M4 — Percent-promo pending hold can be spent twice.**
  `saas/billing/service.py:217-241,298-301`. Failure: checkout A with HALF →
  abandon → checkout B re-points same redemption, no new slot → pay both while
  both provider sessions valid → two discounted packs, one redemption counted.
  Fix: cancel user's other open payments for that promo when re-holding/releasing;
  apply promo only when `redemption.payment_id == payment.id`.

- [x] **A-M5 — Free-tier "once per device" is check-then-grant, no uniqueness guard.**
  `saas/auth/service.py:282-296`. Failure: two accounts sharing one fingerprint
  verify concurrently → both pass SELECT → both granted.
  Fix: unique marker row (`free_grant_fingerprints.fingerprint` UNIQUE) in same
  txn; `IntegrityError` = withheld.

- [x] **A-M6 — Google `link=1` account-linking never checks email matches.**
  `saas/auth/routes.py:589-592,617`. Failure: victim browser completes link flow
  consenting with attacker's Google account → attacker's `sub` bound to victim's
  row → attacker signs in as victim forever. No test for `link=1`.
  Fix: require canonical email equality (or recent-auth + explicit confirm)
  before inserting `Identity`.

- [x] **A-M7 — TOTP disable unthrottled; recovery-code regen needs no factor proof.**
  `saas/auth/routes.py:798-820`. Failure: stolen `sid` + fetchable `csrf` cookie →
  unlimited offline-speed guessing against disable (removes 2FA), or one call
  mints attacker-known recovery codes that survive session revocation.
  Fix: per-user rate limit on disable (10/900 like `totp_confirm`); require valid
  TOTP/recovery code to regenerate.

- [x] **A-M8 — `SAAS_ENV` unvalidated; a typo silently disables prod protections.**
  `saas/config.py:251-253` (`is_prod` exact-match `"prod"`), gating Secure
  cookies, HSTS, 32-char secret minimum, Turnstile hostname check.
  Failure: `SAAS_ENV=production` → no Secure cookies, no HSTS, empty secret
  accepted (per-process ephemeral key breaks sessions across workers/restarts).
  Fix: `Literal["dev","prod"]` validator so boot fails loudly.

### Should fix

- [x] **A-S1 — Admin MFA proof never expires within a session.** `saas/auth/deps.py:90`;
  `mfa_at` never aged out (session life 30 days). Stolen active admin `sid` stays
  admin-capable. Fix: freshness window on `mfa_at` for admin.
- [x] **A-S2 — MFA challenge cap is read-then-increment (parallel bypass).**
  `saas/auth/service.py:383-389`. N concurrent guesses all read `attempts=4`.
  Fix: atomic guarded UPDATE like `totp.py:73-79`.
- [x] **A-S3 — Account export needs only any valid session, no re-auth.**
  `saas/auth/routes.py:823-827` (delete `:830` and key creation require recent
  auth; export doesn't). Fix: `Depends(require_recent_auth)`.
- [x] **A-S4 — BMC fulfilment mutates rows before amount validation, persists on
  rejection.** `saas/billing/bmc.py:202-214,270-278`. Reused pending Payment gets
  amount/promo overwritten; rejected events still commit. Fix: validate before
  mutating; don't reuse pending rows not created by this intent.
- [x] **A-S5 — Library code commits mid-request in 3 more places.**
  `saas/auth/keys.py:122-125`, `saas/auth/sessions.py:81-84`,
  `saas/billing/catalog.py:116-119`. Same class as A-M1. Fix: flush-only in
  libraries; commit at boundaries.
- [x] **A-S6 — Turnstile fails open when secret not configured (incl. prod).**
  `saas/security/turnstile.py:26-27`. Prod without `SAAS_TURNSTILE_SECRET_KEY`
  silently passes all captchas. Fix: require secret when `is_prod` (startup/doctor).
- [x] **A-S7 — Customer webhooks can probe arbitrary public host:ports.**
  `saas/webhooks/transport.py:123-124` (ports 1024–65535); per-delivery error
  detail shown to customer. Paying customer gets a port/service oracle from the
  owner's IP. Fix: restrict deliveries to port 443.
- [x] **A-S8 — Pricing country forgeable if origin directly reachable.**
  `saas/common.py:43-63` trusts `CF-IPCountry`/`CF-Connecting-IP` in
  `trust_proxy=cloudflare` mode from any caller → INR tier (~5× cheaper) via
  forged header. Fix: prod prefers `trust_proxy=edge` (already the go-live
  design); warn/refuse `cloudflare` mode without the edge gate in prod.

### Nice to have

- [x] **A-N1 — CSRF cookie lacks `__Host-` prefix.** `saas/security/middleware.py:301-303`.
  Defense-in-depth (Origin check currently blocks exploitation). Fix: `__Host-` + Secure.
- [x] **A-N2 — BMC future-dated events pass age check.** `saas/billing/bmc.py:347-352`,
  `bmc_relay.py:129-133`. Negative age accepted. Fix: also reject `age < -tolerance`.
- [x] **A-N3 — Partial-refund reversal uses float math.** `saas/billing/service.py:490-491`.
  Off-by-one credit at .5 boundaries. Fix: integer arithmetic.
- [x] **A-N4 — `GET /billing/return` triggers provider calls unthrottled.**
  `saas/billing/routes.py:103-117`. Fix: per-user rate limit.

Missing tests (Lane A): link=1 mismatch, TOTP-disable throttle, stale admin
`mfa_at`, concurrent MFA guessing, export re-auth, promo abandon-pay-both,
subscription refund ends sub, referral clawback, concurrent free-grant,
invite-not-consumed-on-block, CSRF tossing, webhook port policy.

---

## B. SaaS jobs / publish / render / autopilot + legacy panel (Lane B)

### Must fix

- [x] **B-M1 — Legacy API `:8000` (`app/main.py`) is unauthenticated; safe only on loopback.**
  `app/main.py:79-708` no auth on any route (`/publish`, `/scrape`,
  `/scheduler/run/*`, `/storage/cleanup`, `/config/publish` rewrites `.env`
  cadence). `scripts/serve_slim.py:44` binds `127.0.0.1` by default but
  `DOOMSCROLLER_HOST` is an unvalidated override. One env change or tunnel to
  :8000 = full control, zero credentials. Fix: refuse non-loopback bind at
  startup (or require REVIEW_TOKEN when non-loopback).
- [x] **B-M2 — Chunked/single uploads have no total deadline (slow-drip slot exhaustion).**
  `saas/jobs/chunked.py:311-366` (idle timeout per chunk only), `uploads.py:170-176`
  (no timeout). 1 byte/119s holds a per-user/global slot forever; 6 users exhaust
  the server. Fix: total deadline ∝ expected bytes around the whole stream.
- [x] **B-M3 — `create_job` caps are check-then-insert races.** `saas/jobs/service.py:487-571`
  (`_check_caps` `:468-484`). Concurrent POSTs bypass concurrency + daily caps
  (ledger stops overdraw, not cap bypass). Fix: serialize on user row lock or
  guarded counter in-transaction.
- [x] **B-M4 — TikTok interrupted uploads don't count attempts; infinite re-init loop.**
  `saas/publish/providers/tiktok.py:275-299` + `runner.py:591-595`. Repeated 500s
  loop init→fail until the 6h grace deadline, burning the daily post slot.
  Fix: count interrupted uploads toward attempts; fail after N fresh inits.

### Should fix

- [x] **B-S1 — API-key/MCP auth never re-checks verified/billing-hold.**
  `saas/auth/keys.py:100-127`, `saas/mcp/server.py:123-158`. Key keeps creating
  jobs after verification revoked / billing hold. Fix centrally in `authenticate`
  or at `create_job` choke point (all entry paths).
- [x] **B-S2 — Autopilot item can stick in `posting` forever.** `saas/autopilot/runner.py:292-327`;
  crash between claim commit and final commit leaves no `post_ids`; `sync_posts`
  never re-queues it. Fix: `posting` timeout sweep → requeue/fail.
- [x] **B-S3 — No idempotency key on job creation.** `saas/jobs/service.py:487-571`.
  Lost-response retry = second job + second reservation (URL jobs; upload path
  protected). Fix: optional `Idempotency-Key` stored unique per user.
- [x] **B-S4 — Panel (`app/review.py`) has no CSP header.** `app/review.py:42-51`.
  Inline-script PAGE has no defense-in-depth. Fix: CSP with `frame-ancestors 'none'`
  (keep `unsafe-inline` while PAGE is one inline script).
- [x] **B-S5 — Panel trusts any `X-Forwarded-Proto`.** `app/review.py:54-69,175-194`.
 Spoofed header over plain HTTP sets the 90-day cookie without `Secure`.
  Fix: trust only when proxy-trust explicitly configured.
- [x] **B-S6 — Panel upload lacks magic/ffprobe validation + blocks event loop.**
  `app/review.py:690-737` (extension allowlist only) vs SaaS `uploads.inspect`.
  Fix: reuse sniff+ffprobe gate before enqueue; write in thread.
- [x] **B-S7 — DNS resolver pool can be permanently exhausted.** `saas/jobs/ssrf.py:64-80`
  (+ webhooks transport same shape). Timed-out futures keep threads in
  `getaddrinfo` forever; attacker-controlled slow zones brick job creation.
  Fix: saturation-shed fast (semaphore) and/or subprocess resolver; log saturation.
- [x] **B-S8 — Offsite backup client honors proxy env with bearer token.**
  `saas/jobs/offsite.py:340-343`. `HTTPS_PROXY` poisoned → token sent to proxy.
  Fix: `trust_env=False`. (Same nit: `saas/autopilot/feed.py:37-46`.)
- [x] **B-S9 — Worker timeout `os._exit` orphans engine child processes.**
  `saas/jobs/worker.py:531-574`. Fix: process-group kill on timeout; document
  `SAAS_WORKER_EXIT_ON_TIMEOUT=0` compute leak.
- [x] **B-S10 — Instagram scope check skipped when Meta omits `permissions`.**
  `saas/publish/providers/instagram.py:150-153` stores all scopes unproven.
  Fix: require publish scope explicitly (match YouTube/TikTok behavior).
- [x] **B-S11 — YouTube 308 resume-incomplete → slow full retry.** `providers/youtube.py:335-337`
  → reconcile waits ~90 min, fresh upload burns another quota unit. Fix: query
  `Range`/resume same session before escalating to `unknown`.
- [x] **B-S12 — Render dispatch: unquoted workflow/ref in GitHub URL.**
  `saas/render/github.py:215-217`. `../` in operator env could reach other API
  endpoints with dispatch token. Fix: `quote(..., safe='')` + startup regex.
- [x] **B-S13 — Render dispatch 500-after-accept → double GitHub run.** `github.py:166-211`,
  `dispatcher.py:484-497`. Fix: treat post-POST server error as dispatched-unknown;
  let monitor reconcile by correlation id.
- [x] **B-S14 — MCP `post_clip` surfaces dedupe 409 as failure.** `saas/publish/mcp_tools.py:59-90`.
  User told "failed" when it posted. Fix: return existing post on `already_posted`.
- [x] **B-S15 — Legacy `/health` leaks `db_url`; `/stats`/`/quota` disclose config.**
  `app/main.py:94-104,240-242,592-613` (loopback-only today; see B-M1). Fix: drop
  `db_url` from `/health` response.
- [x] **B-S16 — Orphan `.part` upload temps only swept by render worker.**
  `saas/jobs/uploads.py:195-202`, `chunked.py:628-634`. Saturated workers → silent
  disk fill. Fix: opportunistic sweep in `receive()`/hourly web-side timer.
- [x] **B-S17 — In-flight upload counters are per-process (cap ×N workers).**
  `saas/jobs/uploads.py:54-55,227-239`, `chunked.py:93-94`. Fix: DB-backed
  receiving state or document single-process web as hard requirement.

### Nice to have

- [x] **B-N1 — Logo decode mutates global Pillow limits unlocked.** `saas/jobs/brand.py:93-110`.
  Fix: lock around decode or set once at startup.
- [x] **B-N2 — Offsite bundle built fully in memory.** `saas/jobs/offsite.py:255-268`.
  Multi-GB DB OOMs web process. Fix: stream zip→temp→chunked seal.
- [x] **B-N3 — Render result budget snapshot race.** `saas/render/routes.py:365-399`.
  Parallel files overshoot `render_max_job_mb`. Fix: re-read inside lock.
- [x] **B-N4 — Panel login POST has no rate limit.** `app/review.py:203-206`. Fix: 30/min/IP.
- [x] **B-N5 — `netguard` socket patch bypass surface** (subprocess network stacks).
  Document residual; audit engine subprocess launches.
- [x] **B-N6 — MCP DNS-rebinding protection off** (`saas/mcp/server.py:636-641`).
  Correct for Bearer-only today; add invariant test so cookie auth can never mount there.

Verified clean in this lane: `_guard` on all ~65 panel routes (AST-checked +
tests), no `innerHTML` sinks in PAGE, no module-level numpy/cv2 on idle chain,
SSRF allowlist+socket guard layering, upload magic/ffprobe/dimension gates,
ledger/budget guards, publish token sealing + account-mismatch + dedupe,
render ticket sealing + guarded dispatch, autopilot ownership proof.

---

## C. Edge, Workers, CI, deps, hygiene, docs (Lane C)

### Must fix

- [x] **C1 — Secret-named root scripts untracked AND unignored.** `bmc-secret.ps1`,
  `go-live-admin.ps1`, `set-dashboard-password.ps1`, `update-live.ps1` (+ `GOAL.md`
  from this audit). One `git add -A` publishes them. Fix: `/*.ps1` ignore with
  `!start.ps1`/`!stop.ps1`; owner moves files out (L2).
- [x] **C2 — Generated site output committed + currently dirty (85 files).**
  224 tracked files in `edge/public/` (~17.4 MB) generated by
  `scripts/saas_export_static.py`; CI tests serve the committed copy, no CI
  re-export+diff gate → template edits pass tests green, deploy stale. Media
  duplicated in both trees. Fix: gitignore `edge/public/` (deploy script already
  exports first: `scripts/deploy_site.ps1:42-47`) and/or CI export-diff gate.
- [x] **C3 — Waitlist invite/referral disclosure keyed only on IP.**
  `edge/functions/_lib/waitlist.js:323-332,351-357`. Behind CGNAT/shared /64, a
  stranger who knows victim's email/public referral code can claim invite link.
  Fix: return `inviteView` only with a join-time token/cookie.
- [x] **C4 — Every GitHub Action is a floating tag; jobs hold live secrets.**
  115 `uses:` lines all `@v4/@v5` style; `showcase.yml`/`release-acceptance.yml`/
  `stt-eval.yml` map API keys; `sound-mirror.yml` has `contents: write`. Fix:
  SHA-pin actions with `# vX` comments; add Dependabot.
- [x] **C5 — Pushes to `live` never trigger CI.** `.github/workflows/ci.yml:8-10`
  (push only `master`/`worktree-saas-launch`). The production branch gets no
  automatic test run. Fix: add `live` to push branches.

### Should fix

- [x] **C6 — Waitlist rate limiter fails open.** `edge/functions/_lib/http.js:165-168`
  returns `{ok:true}` on any D1 error. Fix: fail closed (503) for joins.
- [x] **C7 — Concurrency group split breaks one-run rule.** `serial-cartoon` vs
  `serial-${{ github.repository }}` in `cartoon-render.yml:20`, `cartoon-short.yml:30`,
  `sound-mirror.yml:19`. Fix: unify group.
- [x] **C8 — No Python lockfile; CI floats deps.** No constraints; CI installs bare
  unpinned `pytest` over pinned, upgrades pip unpinned, `landing-film.yml` bare
  `pillow`. Fix: constraints file generated from requirements; install only that.
- [x] **C9 — Documented Node floor wrong.** `edge/package.json:7-9`,
  `edge-app/package.json:7-9`, READMEs say Node ≥20; wrangler 4.161 needs ≥22.12;
  CI test job provisions Node 20 (`ci.yml:46-49`). Fix: engines/docs ≥22, CI node 22.
- [x] **C10 — `doctor.py`/`final_audit.py` can pass while prod broken.** Exit code
  ignores missing token/dirs; never probes SaaS :8700 or `saas.db`; e2e tests
  silently skip without `.venv-saas` (false-green local `npm test`).
  Fix: fail on missing token/dirs, probe 8700 + `saas.db quick_check`, loud skips.
- [x] **C11 — SaaS app has no `/health` endpoint.** `saas/main.py` (whole file).
  Hung uvicorn indistinguishable from offline; edge burns 60s timeout per request.
  Fix: dependency-free `GET /healthz`.
- [x] **C12 — Referral anti-farm is check-then-insert (raceable).**
  `edge/functions/_lib/waitlist.js:251-260,300-301`. Fix: partial unique index on
  counted `(referred_by_seq, net_hash)`.
- [x] **C13 — BMC webhook receiver has no flood brake.** `edge-app/src/relay.js:60-74`
  HMAC-verifies every POST, no per-IP limit (unlike `/_relay/*`). Invalid-sig
  flood burns free-tier quota. Fix: reuse counters table (`bmc_fail` bucket).
- [x] **C14 — `start.bat`/`start.ps1` never reinstall deps after first run.**
  Static `venv\.installed` marker ignores `requirements.txt` changes. Fix: hash
  requirements into marker.
- [x] **C15 — Windows SaaS path untested in main CI** (`ci.yml:131` ubuntu-only saas
  job; production runs Windows). Fix: add Windows leg.
- [x] **C16 — Docs drift.** `README.md:389` claims CI on every push (false, C5);
  README never mentions `saas/`/`edge/`/port 8700; `CONTRIBUTING.md:73` gate omits
  CI's `--ignore=tests/saas`; `docs/saas/go-live.md:589` says `SAAS_LANDING=d`,
  `deploy_site.ps1:20` sets `"e"`. Fix: one alignment pass.

### Nice to have

- [x] **C17 — D1 backup retention can exceed size budget if `BACKUP_KEEP` raised.**
  `edge/functions/_lib/backup.js:31,40-43`. Fix: clamp by bytes too.
- [x] **C18 — `rate_limits` rows never expire.** `edge/functions/_lib/http.js:153-156`
  (2% sweep only); lockout buckets + relay counters insert forever. Fix: delete
  stale windows in failure paths; counters table via migration.
- [x] **C19 — Relay `ack()` parses unbounded JSON.** `edge-app/src/relay.js:204-207`.
  Fix: capped reader.
- [x] **C20 — `channels*.json` ignore is exact-name only.** `.gitignore:33`. A
  `channels.json.bak` would be committable. (File itself holds no secrets; export
  sanitizes.) Fix: `channels*.json` + `!channels.example.json`.
- [x] **C21 — `.claude/settings.json` tracked despite gitignore.** `git rm --cached`.
- [x] **C22 — `sound-mirror` republishes unverified MP3s.** No sha verification on
  foley downloads. Fix: commit expected hashes, verify before upload.
- [x] **C23 — Beta miniflare is the only test runtime.** `edge/package.json:20`,
  `edge-app/package.json:15`. Lockfiles committed (good); track stable channel.
- [x] **C24 — No docs index.** Add `docs/README.md` pointing at go-live as canonical.

Verified clean in this lane: machine/admin endpoint auth fail-closed, no CORS,
CSV injection escaped, proxy-trust boundary in `edge-app/src/proxy.js` (headers
dropped, signed edge auth), secrets only via env, CI `contents: read` nearly
everywhere + timeouts, `.gitignore` core coverage, render workflow input
validation, offsite backup verification + log rotation.

---

## D. Lead-agent findings (own sweeps)

- [x] **D1 (should) — `edge` npm test fails 1/43 locally: rupee-pages unknown-country case.**
  Reproduced twice. Root cause is the TEST, not prod: omitting `cf` entirely makes
  local miniflare default `cf.country` to `IN` → rupee copy returned. Production
  Cloudflare always sets `cf.country` (`"XX"` = unknown → dollars; verified:
  `cf:{country:"XX"}` → dollars). Fix: test uses explicit `"XX"` for unknown.
  (`edge/functions/_middleware.js:171-181` logic itself is correct.)
- [x] **D2 (checked, clean) — Subprocess invariants.** All `subprocess.run/Popen`
  in `app`/`saas`/`tasks` pass `stdin=DEVNULL` (or `input=`) +
  `background_subprocess_kwargs` — verified by grep + spot reads
  (`ai.py:1486`, `audio_qa.py:71`, `lightning_mix.py:142`, `tasks/pipeline.py:777`).
  Only `shell=True` hits are constant strings in `scripts/colab/*` (operator-run).
- [x] **D3 (checked, clean) — `_guard` coverage.** 64 routes in `app/review.py`
  checked mechanically: every non-root route calls `_guard(request)`.
- [x] **D4 (checked, clean) — Dangerous calls.** No `shell=True`/`verify=False`/
  `eval`/`pickle.loads`/`os.system` in `saas/` or `app/`.
- [x] **D5 (checked, clean) — Secret history.** No secret-bearing file ever
  committed (see baseline). Tracked-biggest files are a font + site media (~18 MB);
  media duplication is C2.

## What was NOT checked

- No live/dynamic probing (no OAuth apps, payment keys, or deployed instance in
  scope); provider findings are static + existing mock-transport test shapes.
- `saas/web/**` templates/JS/CSS bodies (structure only), `saas/tracking/**`
  internals, `app/clipper/**` internals beyond named invariants,
  `app/growth/**`, `app/motion/**`, `app/longform/**`, most `scripts/**` bodies,
  `edge/public/**` contents (generated; see C2), `render/gha/run_job.py`,
  test bodies beyond inventories/spot reads, `docs/**` bodies beyond index/targeted.
- Slow ffmpeg tier (`pytest -m slow`) not run locally (owner laptop rule; CI only).
- Load/performance testing, real browser E2E (playwright-mcp dir exists but not
  exercised), accessibility audit of SaaS web UI, mobile viewport QA.

## Fix log

- 2026-12-25 Wave 1 (A-M1..M8, A-S1..S8, A-N1..N4, B-M1, B-S4, B-S5, B-S15, C11, D1): RED→GREEN in
  `tests/saas/test_audit_wave1.py` (29 tests). `events.log` rewritten (savepoint / own-session);
  `SAAS_ENV` + `SAAS_TRUST_PROXY` validators; Turnstile prod fail-closed; `reverse_payment`
  ends subscription + claws referral + integer half-up; promo hold cancels superseded payments;
  free-grant fingerprint atomic claim; Google link email check; TOTP disable throttle +
  recovery regen factor proof; export re-auth; admin MFA freshness (12h); MFA challenge atomic
  attempts; flush-only library commits (keys/sessions/catalog); BMC validate-before-mutate +
  future-event rejection; webhook port-443 policy (moved before DNS); `__Host-csrf` in prod;
  billing/return throttle; `/healthz`; panel CSP; forwarded-proto trust (proxy flag or loopback);
  panel login failed-guess throttle; `/health` db_url removed; non-loopback bind refused
  (serve_slim + run.py); rupee test uses explicit "XX". Neighbour suites green: billing 85,
  auth 91, BMC 30, security-middleware, publish-flow 34 (incl. new B-M4 test).
- 2026-12-25 Wave 2 (B-M2..M4, B-S1..S3, B-S6..S14, B-S16, B-N1..N4): upload total deadlines
  (chunked + single); create_job cap re-check in-txn + Idempotency-Key (model column + partial
  unique index + header on web/API); API-key verified/billing-hold gate; autopilot stuck-posting
  sweep; panel upload threaded bounded-queue + magic/ffprobe gate; DNS semaphore saturation-shed;
  offsite/feed `trust_env=False`; worker timeout process-group kill attempt; Instagram
  scope-missing on absent permissions; YouTube 308 resume-in-session; GitHub dispatch URL quoting;
  dispatch-500 → dispatched-unknown (monitor reconciles); MCP post_clip returns existing post on
  dedupe; `.part` orphan sweep on receive; brand.py decode lock; offsite bundle/seal streaming to
  disk (B-N2, see reviewer note); render budget re-read in per-dispatch lock.
- 2026-12-25 Wave 3 (C1..C24 + D): root `/*.ps1` ignore (+`channels*.json`), `edge/public/`
  untracked (224 files staged removal; `_headers`/`_routes.json` kept tracked), waitlist
  join-cookie (`wl_seen`) gating invite disclosure + `me()` private view, rate limiter
  fail-closed (503 on joins), `0004_counted_referral_unique.sql` partial unique index +
  downgrade-retry, BMC relay `bmc_fail` flood brake + ack body cap, backup keep-by-bytes,
  engines Node ≥22.12, CI: `live` push trigger, Node 22, Windows SaaS leg, pillow pin,
  constraints.txt installs (pip freeze of verified venv), serial-group unification,
  `scripts/doctor.py` strict overall + SaaS DB/8700 probe, start.bat/ps1 requirements-hash
  reinstall, README/CONTRIBUTING/go-live drift fixes, `.claude/settings.json` untracked,
  foley SHA-1 pins recorded + verified in sound-mirror, dependabot config, `docs/README.md`,
  edge-app counters migration. Edge suites: 43/43 + 75/75 green.
- 2026-12-25 Final gates: core fast pytest **2,925 passed** (== baseline) — see baseline note;
  `final_audit --offline` OK; `node --check` PAGE OK; `compileall` OK. `doctor.py` now FAILs
  (exit 1) on this unbootstrapped checkout by design (C10) — run `--fix` to bootstrap.
- 2026-12-25 Fresh reviewer (independent sub-agent on the full diff): 1 HIGH, 9 MEDIUM, 9 LOW —
  all fixed same-day: `__Host-csrf` JS readers (HIGH); `add_missing_indexes` migration path +
  IntegrityError→return-existing + post-insert cap recount (idempotency/caps); fingerprint
  marker TABLE (UNIQUE insert, PG-safe); recovery-code UI prompt; event-loss paths
  (rollback-then-log commit=True, webhook routes log-before-commit, waitlist/tracking
  commit=True, compat.commit passthrough); session/key touches in own transactions;
  post-insert cap recount EXCLUDING the new row (a plain recount tripped first jobs at
  concurrency=1 — caught by the final SaaS gate, fixed same-day);
  proportional referral clawback (new `reward_clawed` column; A-M2 scoped to kind="plan");
  DNS slot release on future completion; panel writer drain-on-error (no deadlock);
  dispatch "network" treated as ambiguous; Turnstile gate removal on waitlist (A-S6 bypass);
  BMC mismatch logging; taskkill /T on Windows timeouts; migration 0004 dedupe pre-step;
  gitignore /edge/public/* pattern (negations verified); panel ffprobe threaded + 415 mapping;
  wl_seen Secure on https. Targeted re-runs green (audit/billing/publish/webhooks 138 passed).
- Open (honest residuals): C15 windows leg (in CI config; first run will tell), C23 miniflare
  beta (lockfile-pinned; track stable), B-M3 residual race window on Postgres READ COMMITTED
  (row-lock serialization is the upgrade path), L1/L2/L3/L4 owner actions.
- 2026-12-25 C4 closed: all 115 `uses:` pinned to full SHAs (6 actions resolved via GitHub API:
  checkout/cache/download-artifact/upload-artifact/setup-node @v4, setup-python @v5, each with a
  `# vX` comment; dependabot keeps them current). All workflow YAML re-parsed OK, zero floating tags.
