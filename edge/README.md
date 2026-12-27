# Edge: static marketing site + off-site backup store on Cloudflare Pages (free tier)

The marketing site, https://doomscroller-studio.pages.dev. The product app is **not** here: it has its own origin,
https://doomscroller-app.pages.dev (the Pages project in `edge-app/pages/`, name in `edge-app/app-origin.json`), so the
site's Google Analytics and Clarity never share an origin with it. This project has no binding to the app.

The stack: the static site in `public/` (exported by `scripts/saas_export_static.py`), Pages Functions in
`functions/` for the encrypted off-site backup store and the middleware, and one D1 (SQLite) database. Everything
here runs on Cloudflare's free plan. No Python runs on Cloudflare.

## What is here

### Off-site backup store (`/api/backup*`, `functions/_lib/backup.js`)

Encrypted copies of the app's database, uploaded by the laptop (`saas/jobs/offsite.py`) and read back by
`scripts/saas_manage.py restore-offsite`. The app compresses and encrypts every copy (AES-256-GCM) before upload:
this site stores and returns ciphertext and never sees the key.

| Request | What |
|---|---|
| `POST /api/backup` | begin or resume: `{id, created_at, size, sha256, chunk_size, chunks, key_id, format}` -> `201`/`200 {ok, id, complete, have: [chunk index]}`. Same id with other facts: `409 conflict` |
| `PUT /api/backup/<id>/<n>` | the raw bytes of chunk `n`, with `X-Content-SHA256` (hex of those bytes) -> `200 {ok, idx, stored}`. Sending the same bytes again changes nothing (after `complete`: `stored: false`); a chunk cannot change a completed backup (`409 complete`); a wrong hash or size is refused (`400`) |
| `POST /api/backup/<id>/complete` | checks every chunk is in, then in one transaction marks the backup complete and deletes completed backups beyond the newest `BACKUP_KEEP` (default 12) -> `200 {ok, id, complete, kept, keep, pruned}` |
| `GET /api/backup[?pending=1]` | completed backups (or all with `?pending=1`), newest first: `{ok, keep, backups: [...]}` |
| `GET /api/backup/<id>` | one backup with its chunk list (index, sha256, size) |
| `GET /api/backup/<id>/<n>` | chunk `n` of a completed backup, raw bytes, `X-Content-SHA256` |

`Authorization: Bearer <BACKUP_TOKEN>` on every method, checked by `functions/_lib/machine.js`:

- `BACKUP_TOKEN` is a Pages secret of its own, 32+ characters; unset or shorter answers `503 not_configured`.
- A request carrying Fetch Metadata (`Sec-Fetch-Site`, which page scripts cannot remove) is refused with `403`
  before the token is looked at: no browser ever needs this, and nothing here sends CORS headers.
- The token is compared in constant time. Ten wrong tokens from one network host lock that host out for 15 minutes
  (checked before the compare), counted in D1's `rate_limits` table. Requests without a token cost no D1 write.
- Uploads are two-phase and resumable: a backup in progress has `completed_at NULL`, is never listed for restore,
  never readable, never counted against the keep limit. A failed upload therefore never pushes out a good backup.
  Unfinished uploads older than a day are cleared at the next begin. "Newest" is this server's `seq` (upload order),
  never the laptop's clock. A chunk write is conditioned on the backup still being incomplete, so a PUT that races
  `complete` cannot land in a sealed backup. Chunks are base64 text under D1's 2 MB row and 100 KB statement limits
  (the app chooses the chunk size, up to `MAX_CHUNK` 512 KB; a whole backup is at most `MAX_SIZE` 24 MB).

### Middleware (`functions/_middleware.js`, run in this order)

| Step | What |
|---|---|
| `appRoute` (`functions/_lib/app.js`) | The product app's paths (`/app*`, `/login`, `/signup`, `/auth/*`, `/admin*`, `/files/*`, `/mcp`, `/webhooks/*`, `/_relay/*`, `/_render/*`, other `/api/*`, ...) do not live here. A browser page (GET/HEAD) is `302`-ed to the same path and query on the app origin; machine endpoints and other methods get `404 {"error":"moved","message":"... <app origin><path>"}`. `/api/backup*` is the one `/api/` exception that stays here |
| `canonicalHost` | Every deployment also answers on its own `<id>.doomscroller-studio.pages.dev` address and each branch alias, with the same D1. Any host under the configured `PUBLIC_URL` address (and the trailing-dot spelling) is `307`-ed to the same path on `PUBLIC_URL`; the configured host and local hosts pass |
| `securityHeaders` | `/.static-export.json` and `/.sitemap-lastmod.json` are answered `404` (the export writes them into `public/` for the app's tools, so they are kept out of `_routes.json`'s exclude list and hidden here instead). Every other response gets security headers (nosniff, `X-Frame-Options: DENY`, HSTS on https, strict referrer policy, Permissions-Policy). HTML pages get a strict CSP with a fresh per-response nonce, stamped by HTMLRewriter on the page's own inline scripts so the Google Analytics / Clarity snippets run while injected scripts do not; Turnstile, Google Analytics and Clarity hosts are allowed. HTML is served without validators (nonce-safe); `/api/*` responses are `Cache-Control: no-store` with `X-Robots-Tag: noindex, nofollow` |
| `rupeePages` | The export writes every page twice: in US dollars at its path and in rupees under `/inr/`. A visitor Cloudflare places in India gets the rupee copy at the same URL when that copy is a 200; everyone else, and an unknown country, gets the dollar page. Static files, `/og/`, `/api/` and `/inr/` are skipped |

## Deploy (first time)

All commands run from `edge/`. You need Node 22.12+ (`package.json` engines) and a free Cloudflare account.

1. **Install the tools**

   ```sh
   cd edge
   npm install
   npx wrangler login          # opens the browser once
   ```

2. **Database.** The existing production project already has its D1 database and its id in `wrangler.toml`. Its
   `database_name` is still the legacy `doomscroller-waitlist` (it used to hold the since-deleted waitlist; the same
   D1 now stores only backups). Leave the name and id alone: renaming the binding would point Wrangler at a different
   database. For a new project from scratch:

   ```sh
   npx wrangler d1 create doomscroller-waitlist   # must match database_name in wrangler.toml
   ```

   Copy the printed `database_id` into `wrangler.toml` (replace the old one). Local dev and tests ignore it.

3. **Create the tables**

   ```sh
   npm run db:migrate:remote
   ```

   This applies `migrations/0002_backups.sql` (`backups`, `backup_chunks`) and `migrations/0003_rate_limits.sql`
   (lockout counter for the token gate). `0003` is `CREATE TABLE IF NOT EXISTS`: production already has
   `rate_limits` from the deleted waitlist migration, where it is a no-op, and a fresh database gets the table the
   token gate needs.

4. **Create the Pages project** (name must match `wrangler.toml`)

   ```sh
   npx wrangler pages project create doomscroller-studio --production-branch main
   ```

5. **Set the secrets** (never put these in `wrangler.toml` or git)

   ```sh
   # 64 random hex characters for the backup store; the same value goes into the live app's .env.saas as
   # SAAS_OFFSITE_BACKUP_TOKEN
   node -e "console.log(require('crypto').randomBytes(32).toString('hex'))"
   npx wrangler pages secret put BACKUP_TOKEN --project-name doomscroller-studio

   # optional: salts the lockout counter's host key (32+ random hex); without it the token keys the hash
   npx wrangler pages secret put IP_HASH_SALT --project-name doomscroller-studio
   ```

   Without `BACKUP_TOKEN` (or with one under 32 characters) every `/api/backup*` request answers
   `503 not_configured`. A new secret applies from the next deploy.

6. **Build the site and deploy**

   From the repo root:

   ```sh
   .venv-saas/Scripts/python.exe scripts/saas_export_static.py
   # or, with the public production settings (GA4, Clarity, Turnstile site key, app origin):
   powershell -ExecutionPolicy Bypass -File scripts\deploy_site.ps1
   ```

   The export writes the pages (dollars + `/inr/` rupees), `sitemap.xml`, `robots.txt`, `_headers`, `_routes.json`
   and the app's bookkeeping manifests into `edge/public/`. To deploy by hand afterwards:

   ```sh
   cd edge
   npm run deploy
   ```

   `npm run deploy` passes `--branch main`, so it is a **production** deploy whatever git branch you are on (secrets
   are per environment: a preview deploy would not see them).

   Then check the live site:

   ```sh
   curl.exe -sI https://doomscroller-studio.pages.dev/ | findstr /i "content-security-policy"   # one CSP line
   curl.exe -sI https://doomscroller-studio.pages.dev/.static-export.json                     # HTTP/2 404
   curl.exe -s -o NUL -w "%{http_code}\n" https://doomscroller-studio.pages.dev/api/backup    # 401 (503 = no token)
   ```

   Open `https://doomscroller-studio.pages.dev`; `/app`, `/login` and `/signup` redirect to the app origin.

7. **Preview deployments and deployment addresses.** Every deployment, production ones included, keeps its own
   `https://<id>.doomscroller-studio.pages.dev` address for as long as it exists, and every non-`main` branch deploy
   gets a `*.doomscroller-studio.pages.dev` alias; all of them use the **same D1 database**. `canonicalHost` sends
   every request on such a host to the same path on `PUBLIC_URL`, so a deployment made with this code serves nothing
   there. Older deployments still serve their own code: delete them (`npx wrangler pages deployment list` /
   `npx wrangler pages deployment delete <id> --project-name doomscroller-studio`). Check:
   `curl.exe -sI https://<id>.doomscroller-studio.pages.dev/` must be a `307` to `https://doomscroller-studio.pages.dev/`.

## Off-site backups and the app's push (once)

From `edge/`, after this code is deployed:

```sh
npm run db:migrate:remote        # 0002_backups.sql + 0003_rate_limits.sql (idempotent)
npx wrangler pages secret put BACKUP_TOKEN --project-name doomscroller-studio
# ^ 64 random hex characters, piped in, never typed or echoed; the same value goes into the live app's
#   .env.saas as SAAS_OFFSITE_BACKUP_TOKEN (see docs/saas/go-live.md)
npm run deploy                   # or ..\scripts\deploy_site.ps1; a secret applies from the next deploy
curl.exe -s -o NUL -w "%{http_code}\n" https://doomscroller-studio.pages.dev/api/backup   # 401 (503 = no secret)
```

The app uploads a fresh encrypted copy on its schedule (`saas/jobs/offsite.py`); restore with
`scripts/saas_manage.py restore-offsite`. The encryption key never leaves the app, and the edge cannot decrypt or
browse a backup's contents.

## Free-tier budget

- Pages Functions share the Workers free quota: **100,000 requests/day**. The root middleware runs for every
  request it routes, including HTML pages. `public/_routes.json` excludes `/static/*`, `/og/*` and the root
  non-HTML files (`robots.txt`, `sitemap.xml`, favicons, `llms*.txt`, ...) so CSS/JS/fonts/images are served
  directly (they keep the headers from `public/_headers`) and cost no Function request. The two export manifests are
  **not** excluded, because the middleware must answer them with 404. A page view costs one Function request, not
  ~10.
- D1 free: 5 GB, 5 million rows read and 100k rows written per day. The backup store keeps at most 12 completed
  copies (`BACKUP_KEEP`), also capped by total bytes (`KEEP_BUDGET_BYTES` 400 MB / `MAX_SIZE` 24 MB), well inside
  the 5 GB / 500 MB-per-database free budget. Each upload costs one request per chunk plus three, a few times a
  day. If the store ever outgrows D1, move it to R2 (10 GB free).
- The app origin shares the same daily quota (its Functions and the Worker); see `docs/saas/go-live.md` "Budget".

## Day-to-day

```sh
npx wrangler d1 execute DB --remote --command "SELECT id, created_at, completed_at, size FROM backups ORDER BY seq DESC LIMIT 20"
npx wrangler d1 execute DB --remote --command "SELECT COUNT(*) FROM backup_chunks"
npx wrangler d1 export DB --remote --output backup-$(date +%F).sql     # full D1 export
npx wrangler pages deployment tail --project-name doomscroller-studio  # live logs
```

D1 Time Travel can restore the database to any minute in the last 7 days on the free plan
(`npx wrangler d1 time-travel restore DB --timestamp=...`). That is the store itself; the app's encrypted copies
are read back with `scripts/saas_manage.py restore-offsite`.

## How the edge defends itself

- **App separation:** the site has no binding to the app and never proxies its API. App paths redirect browsers to the
  app origin; app machine paths get a 404 naming that origin; this project's own origin serves only static pages, the
  middleware and `/api/backup*`.
- **Backup gate:** own 32+ character secret, constant-time compare, tenant-isolated lockout in D1 (10 wrong tokens
  per host per 15 minutes), Fetch Metadata refusal (no browser), no CORS, every response `no-store`. The store holds
  ciphertext only; chunk hashes and the manifest hash make a corrupted copy fail at restore instead of restoring
  bad data. A guarded conditional upsert prevents a late chunk from altering a sealed backup; pruning runs in one
  D1 transaction and only keeps the newest completed copies.
- **Hidden build bookkeeping:** `/.static-export.json` and `/.sitemap-lastmod.json` are refused `404` by the
  middleware instead of being published as static files.
- **Headers:** per-response CSP nonce on the page's own inline scripts, Turnstile / Google Analytics / Clarity hosts
  allowed, `frame-ancestors 'none'`, HSTS (2 years, subdomains), nosniff, strict referrer policy, Permissions-Policy.
  A second CSP from `public/_headers` is avoided on purpose; the export's `_headers` carries only the plain headers
  and cache rules for static files.
- **Origin aliases:** every deployment/branch host under `PUBLIC_URL` redirects to `PUBLIC_URL` before any content
  is served (`canonicalHost`), so an older deployment cannot be reached around this code.

## Privacy

This edge stores no visitor or user database. The only data here is the app's encrypted backup copies (ciphertext,
with their id, timestamps, size, hashes, key fingerprint and format) and, in `rate_limits`, 15-minute windowed
counters for failed backup-token attempts keyed by a keyed hash of the caller's network host (no raw IP; the key
comes from `IP_HASH_SALT` when set, otherwise the backup token). No data is shared with third parties by these functions. The
marketing site's analytics (Google Analytics / Clarity) run in the browser as described in the privacy policy; they
do not pass through this project's database.

## Not verifiable without a Cloudflare account

The local runtime (workerd + D1 via miniflare) covers the code paths, but these were not exercised here: the remote
deploy itself, production secrets, custom-domain behaviour of `canonicalHost`, Cloudflare's handling of preview
deployment addresses, and real-browser analytics/Clarity loading under the CSP. The local tests cover the middleware,
routing, headers, backup store and D1 transactions against a real workerd runtime and a fresh local D1.

## Tests

```sh
npm test
```

`npm test` runs two parts:

- `node test/run.mjs` starts `wrangler pages dev` (real workerd runtime + local D1), applies the migrations to a
  fresh local database, then checks over plain HTTP: the site's CSP nonce and security headers, missing validators on
  HTML, API response headers, that the waitlist/admin paths are gone, the app-origin redirects and the 404s for app
  machine paths.
- `npm run test:site` runs `test/site-routing.test.mjs`, `test/rupee-pages.test.mjs` and `test/backup.test.mjs` in
  Miniflare. It checks the route table against `saas.main:app`, the 404s for the export manifests, the app redirects,
  canonical host redirects, rupee page selection, and the backup gate/store (including a guarded-write race and a
  full encrypted round trip through `saas_manage.py backup --offsite` / `restore-offsite`, which needs the repo's
  `.venv-saas`).

No Cloudflare account is needed. The app origin's own tests (proxying, Google round trip, streaming, offline, BMC
relay) are in `edge-app/test/`.
