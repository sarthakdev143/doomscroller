# Go live: the app on its own origin, the marketing site beside it

After this runbook there are two public addresses, both free `*.pages.dev` hosts:

| Address | What it serves | Pages project |
|---|---|---|
| **https://doomscroller-app.pages.dev** | the product app (`saas.main:app` on the laptop, `127.0.0.1:8700`): every page, its CSS/JS, the API, MCP, files, Google sign-in, the BMC webhook | `doomscroller-app` (`edge-app/pages/`) |
| **https://doomscroller-studio.pages.dev** | the marketing site, Google Analytics and Clarity (after consent), the waitlist, `/waitlist-admin/` | `doomscroller-studio` (`edge/`) |

The app has its own origin so that no third-party script ever shares one with it (see [Owner decisions](#owner-decisions)).
The app origin is set in one place, `edge-app/app-origin.json` (`"pages_project": "doomscroller-app"`). The Worker in
`edge-app/` has no address of its own.

```
browser, API/MCP client, Buy Me a Coffee
        |  https://doomscroller-app.pages.dev
        v
Pages project "doomscroller-app" (edge-app/pages/): one Function
  /, /pricing, the legal pages, /waitlist/thanks   302 to the same path on the marketing site
  /api/waitlist*                                   404 {"error":"moved"} naming the marketing site
  every other path -- env.APP.fetch() -->
        Worker "doomscroller-app-edge" (edge-app/, no public URL)
          /webhooks/bmc, /_relay/*    BMC relay, D1 "doomscroller-relay"
          everything else             + X-DS-Edge-Auth / Client-IP / Client-Sig
                |  env.STUDIO.fetch()   (Workers VPC)
                v
        cloudflared (Windows service) -> 127.0.0.1:8700 (saas_serve.py, SAAS_TRUST_PROXY=edge)

https://doomscroller-studio.pages.dev   Pages project "doomscroller-studio" (edge/), no binding to the app:
  /, /pricing/, /privacy/, /static/* ...      static files from the export
  /api/waitlist, /api/waitlist/me             waitlist Functions + D1 "doomscroller-waitlist"
  /waitlist-admin/                            waitlist dashboard (was /admin)
  /login, /signup, /app*, /auth/*, /admin* .. 302 to the same path on the app origin (GET/HEAD)
  /api/*, /mcp, /webhooks/*, /_relay/* ...    404 {"error":"moved"} naming the app origin
```

**Time:** about 40 minutes the first time, most of it waiting for Cloudflare's dashboard and Google's settings.

**Three rules the order below keeps.**

1. The Worker exists before the app's Pages project is deployed with its `APP` binding (step 7 before step 8).
2. The app is never public outside edge mode: the laptop switches to `SAAS_TRUST_PROXY=edge` in step 3.
3. Cloudflare Access covers `/waitlist-admin` before the marketing deploy publishes it (step 10 before step 11).

Run commands in **PowerShell** from the folder each step names. `<...>` is a value you paste in. Steps 1, 2, 4 to 8
and 12, and step 3's `.env.saas` lines, are also what `edge-app\scripts\setup.ps1` walks through, one confirmation at
a time.

Already running the old workers.dev beta Worker? Follow
[Moving from the workers.dev beta](#moving-from-the-workersdev-beta) instead.

---

## Step 1. Tools, sign-in, and claim the app's address

> **The claim is done (2026-11-29).** The Pages project `doomscroller-app` exists on the account, and
> `wrangler pages project list` shows it at exactly `doomscroller-app.pages.dev`. Nothing is deployed to it yet. Run
> only the tools part of this step, plus the `list --json` check below. Creating the project again is needed only if
> its name ever changes.

**Does:** installs the pinned wrangler for both folders and signs it in to the Cloudflare account that owns
`doomscroller-studio`. Then it checks that the Pages project `doomscroller-app` answers at exactly
`doomscroller-app.pages.dev`. For a new name it first creates that empty project, which reserves the address.
**Do this first.** This repo is public, so anyone can read the name and take it. Claiming it before anything else is
configured with it leaves nobody that chance.

```powershell
cd edge-app
npm ci
npx wrangler login       # browser, once
npx wrangler whoami
cd pages                 # edge-app\pages (a Pages config; see "Wrangler and Pages" below)
npx wrangler pages project list --json
# only for a name that is not claimed yet:
#   npx wrangler pages project create <name> --production-branch main
cd ..\..\edge
npm ci
cd ..
```

**Wrangler and Pages.** Wrangler 4.161 can turn a Pages command into a Workers deploy ("Cloudflare Pages, now part of
Cloudflare Workers"), using whatever `wrangler.toml` is in the folder. It does this only when it detects that an AI
agent is running it, only for a project that does not exist yet, and never in a folder that has `functions/`,
`_worker.js` or `_routes.json`. This is why the claim's first attempt from `edge-app\` failed: wrangler tried to deploy
the Worker config there.
- Run Pages commands from `edge-app\pages` (its `functions\` folder rules the delegation out), or from an empty
  folder. Never run them from `edge-app\`, which holds the Worker's config.
- Use `--force` only to create a new project from an empty folder (`pages project create <name> --force`). Once the
  project exists, wrangler stops delegating, and no command needs `--force`.

**The check that must pass.** When a name is taken, `pages project create` does not fail: it quietly gives your
project a suffixed address (this repo's site once became `doomscroller-epy.pages.dev` that way). In the `list --json`
output, the entry whose `"Project Name"` is `doomscroller-app` must have `doomscroller-app.pages.dev` in its
`"Project Domains"`, exactly. The create command's own "It will be available at https://..." line should say the same.

- **It matches:** go on to step 2.
- **It does not** (for example `doomscroller-app-xyz.pages.dev`): **stop.** Everything below would point at
  `doomscroller-app.pages.dev`: `SAAS_PUBLIC_URL`, the Google sign-in client, the BMC webhook, the marketing site's
  redirects. That host would be someone else's. Delete the project
  (`npx wrangler pages project delete doomscroller-app`), pick another name and put it in both
  `edge-app\app-origin.json` and `edge-app\pages\wrangler.toml` (a test checks they agree), then run this step
  again. Use `https://<name>.pages.dev` wherever this runbook says `doomscroller-app.pages.dev`.

Even if this check is skipped, the app's project refuses to serve or redirect on any host but the configured one and
its own previews; it shows "This address is not set up" instead. Steps 3, 9 and 12, which give the address to the
app, Google and BMC, come only after this check.

`edge-app\scripts\setup.ps1` runs the same check (its step 1b): an existing project with the exact address
passes, an existing one with another address stops it, and a missing one is created first, then checked.

The local test suites (`npm test` in each folder) run on GitHub Actions for every push. On a laptop short of memory,
skip them and check that the branch's CI run is green. The dry run in step 7 is the check that has to pass here.

**Verify:** `whoami` names the account that has the Pages project `doomscroller-studio`, and the address check above
passed.

**Roll back:** `npx wrangler pages project delete doomscroller-app` (from `edge-app\pages`) releases the name.

## Step 2. Shared secrets

**Does:** makes two random values the laptop and the Worker must share. `SAAS_EDGE_SECRET` lets the Worker sign
requests and `SAAS_BMC_RELAY_TOKEN` lets the laptop pull payments. They go in `.env.saas` at the repo root (the SaaS
env file; never the owner's `.env`).

```powershell
node -e "console.log(require('crypto').randomBytes(32).toString('hex'))"   # run twice
```

Add to `.env.saas`:

```
SAAS_EDGE_SECRET=<first value>
SAAS_BMC_RELAY_TOKEN=<second value>
```

**Verify:** `Select-String -Path .env.saas -Pattern '^SAAS_(EDGE_SECRET|BMC_RELAY_TOKEN)=[0-9a-f]{64}$'` prints two lines.

**Roll back:** delete the two lines.

## Step 3. The app on the laptop: edge mode, and start at boot

**Does:** points the app at its own origin, makes it refuse anything that did not come through the Worker, and
installs a Scheduled Task. The task starts the app 1 minute after Windows boots, before anyone signs in, and restarts
it within 5 minutes if it dies.

Add to `.env.saas`. If an older value is there (a workers.dev or `doomscroller-studio` address), replace it:

```
SAAS_ENV=prod
SAAS_TRUST_PROXY=edge
SAAS_PUBLIC_URL=https://doomscroller-app.pages.dev
SAAS_BMC_RELAY_URL=https://doomscroller-app.pages.dev
SAAS_SITE_URL=https://doomscroller-studio.pages.dev
SAAS_MAX_UPLOAD_MB=95
```

- `SAAS_ENV=prod` turns on Secure cookies, HSTS and the strict checks, and removes the dev-only instant-credit
  endpoint (`/billing/dev/complete/...`). `saas_serve.py --check` must print `env=prod`.
- `SAAS_PUBLIC_URL` must be exactly the app origin, the one in `edge-app/app-origin.json`. Google's redirect URI is
  built from it (step 9), the app's CSRF check compares each form's `Origin` with it, and the session cookies
  belong to this host.
- `SAAS_SITE_URL` is the marketing site's origin. With it, the app's own `robots.txt` disallows everything, it
  serves no `sitemap.xml`, marketing pages it still renders name the site as canonical, and the site header and
  footer on its sign-in pages link there.
- `SAAS_MAX_UPLOAD_MB=95`: Cloudflare's free plan refuses request bodies over 100 MB with its own 413 page, so one
  request stays under it. Bigger files go up in 50 MB parts (`saas/jobs/chunked.py`, the new-job page always does),
  up to `SAAS_MAX_UPLOAD_GB` (default 5) and each plan's `max_upload_mb` under it, with `SAAS_UPLOAD_QUOTA_GB` per
  user and `SAAS_UPLOAD_DISK_RESERVE_GB` kept free on this disk. The defaults need no line here.
- Google sign-in (`SAAS_GOOGLE_CLIENT_ID`, `SAAS_GOOGLE_CLIENT_SECRET`) is set up as in `docs/saas/google-sign-in.md`.
- Only if `.env.saas` sets Turnstile keys (`SAAS_TURNSTILE_SITE_KEY`, `SAAS_TURNSTILE_SECRET_KEY`): add
  `doomscroller-app.pages.dev` to that widget's hostnames in the Cloudflare dashboard (Turnstile → the widget →
  Hostname management). The app checks each token's hostname against `SAAS_PUBLIC_URL`.

Stop any copy of `saas_serve.py` running in a console (Ctrl+C), then in an **Administrator** PowerShell at the repo root:

```powershell
.venv-saas\Scripts\python.exe scripts\saas_serve.py --check        # env=prod ... sign-in=google
powershell -ExecutionPolicy Bypass -File edge-app\scripts\studio-autostart.ps1 install
```

The task runs as you without storing a password (S4U). Output goes to `logs\saas_serve.log`, which turns over at
10 MB (`saas_serve.log.1` to `.5` are kept; `edge-app\scripts\rotate_log.py`). If the app needs something that is
only on your own user `PATH` (ffmpeg, deno) and the log shows it missing, reinstall with
`... studio-autostart.ps1 install -AtLogOn`, which starts the app when you sign in instead.

A sleeping laptop is an offline studio. On mains power, stop it sleeping, and stop it sleeping when the lid closes:

```powershell
powercfg /change standby-timeout-ac 0
powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0; powercfg /setactive SCHEME_CURRENT
```

**Verify:**

```powershell
powershell -ExecutionPolicy Bypass -File edge-app\scripts\studio-autostart.ps1 status
#  App: up on 127.0.0.1:8700, edge mode (403 edge_only to direct requests).
```

Reboot once and run `status` again before signing in to anything else.

**Roll back:** `studio-autostart.ps1 uninstall` removes the task and stops the app. To reach the app directly on
`http://127.0.0.1:8700` again, delete the `SAAS_TRUST_PROXY=edge` line and restart it. After any `.env.saas` change,
run `studio-autostart.ps1 restart`. Its other actions are `status`, `stop` and `start`.

## Step 4. Cloudflare Tunnel (the laptop's outbound connection)

**Does:** installs `cloudflared` as a Windows service that starts at boot and holds an outbound connection to
Cloudflare. It opens no inbound port and needs no domain.

1. Install cloudflared 2025.7.0 or later:
   `https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.msi`. It does not
   update itself on Windows. The firewall must allow outbound UDP 7844 (QUIC).
2. Cloudflare dashboard → **Workers VPC** → **Tunnels** → **Create**. Name it `doomscroller-laptop`, then save.
   Copy the token from the install command it shows.
3. In an **Administrator** Command Prompt:

   ```bat
   cloudflared.exe service install <TUNNEL_TOKEN>
   ```

**Verify:** the tunnel shows **Healthy** in the dashboard. `Get-Service cloudflared` shows `Running`, and its
`StartType` is `Automatic`. Copy the **Tunnel ID** (a UUID) for step 5.

**Roll back:** `cloudflared.exe service uninstall` (Administrator), then delete the tunnel in the dashboard.

## Step 5. VPC service (where the tunnel delivers)

**Does:** registers `127.0.0.1:8700` on the laptop as a Workers VPC service, so the Worker can reach it. Run it
from `edge-app\`. It needs the **Connectivity Directory Admin** role.

```powershell
cd edge-app
npx wrangler vpc service create doomscroller-laptop --type http --tunnel-id <TUNNEL_ID> --ipv4 127.0.0.1 --http-port 8700
```

Paste the printed service id into `edge-app\wrangler.toml` under `[[vpc_services]]`, replacing the zero placeholder.

**Verify:** `npx wrangler vpc service get <SERVICE_ID>` shows type http, your tunnel, 127.0.0.1 and port 8700.
`--ipv4 127.0.0.1` is untested on Cloudflare. If step 8's checks show the offline page and `npx wrangler tail` says
`destination_ip_prohibited`, use the `--hostname localhost` form in `docs/saas/beta-edge.md` step 4c.

**Roll back:** `npx wrangler vpc service delete <SERVICE_ID>`.

## Step 6. D1 database for the BMC relay

**Does:** creates a new, empty database for Buy Me a Coffee deliveries. It is never the waitlist's.

```powershell
npx wrangler d1 create doomscroller-relay          # still in edge-app\
```

Paste the printed `database_id` into `edge-app\wrangler.toml` under `[[d1_databases]]`, then:

```powershell
npx wrangler d1 migrations apply DB --remote       # edge-app\migrations\0001_bmc_relay.sql
```

**Verify:** `npx wrangler d1 execute DB --remote --command "SELECT COUNT(*) AS n FROM bmc_events"` prints `n = 0`.

**Roll back:** `npx wrangler d1 delete doomscroller-relay`. Never name `doomscroller-waitlist` here.

## Step 7. Deploy the Worker with its secrets

**Does:** uploads the Worker `doomscroller-app-edge` with `EDGE_SECRET` and `RELAY_TOKEN`. It gets no public URL
(`workers_dev = false`, `preview_urls = false`), so nothing can reach it until step 8.

```powershell
npm test
npx wrangler deploy --dry-run --outdir .wrangler\dry-run
#  must list:  env.STUDIO (<service id>)  VPC Service   and   env.DB (doomscroller-relay)
```

Write `%TEMP%\edge-secrets.json` **outside the repo**, with the values from step 2:

```json
{"EDGE_SECRET": "<SAAS_EDGE_SECRET>", "RELAY_TOKEN": "<SAAS_BMC_RELAY_TOKEN>"}
```

```powershell
npx wrangler deploy --secrets-file $env:TEMP\edge-secrets.json
Remove-Item $env:TEMP\edge-secrets.json
```

**Verify:** `npx wrangler deployments list` shows one deployment. `npx wrangler secret list` names `EDGE_SECRET` and
`RELAY_TOKEN`. The deploy prints no workers.dev URL.

**Roll back:** `npx wrangler rollback` returns to the previous version. `npx wrangler delete` removes the Worker; the
app origin then shows the offline page.

## Step 8. Deploy the app's Pages project

**Does:** deploys the project claimed in step 1: its one Function hands every request on the app origin to the
Worker. It serves no files of its own: the app's CSS and JS come from the laptop, with `Cache-Control: no-cache` and
validators, so a page and the modules it loads always belong to the running app.

```powershell
cd pages                                                    # edge-app\pages
npx wrangler pages project list --json                      # once more: doomscroller-app -> doomscroller-app.pages.dev
npx wrangler pages deploy public --project-name doomscroller-app --branch main
cd ..\..
```

The Worker is `doomscroller-app-edge` and the Pages project is `doomscroller-app`, different on purpose. Wrangler now
treats Pages as part of Workers, so a Worker with the project's name would collide with it.

**Verify**, in this order. The first check is the one the local tests could not show:

```powershell
$A = "https://doomscroller-app.pages.dev"
curl.exe -s $A/api/me
#   {"error":"unauthenticated",...}   the app answered through both hops with the visitor's IP
#   {"error":"bad_client",...}        the visitor's IP did not cross the Pages -> Worker binding: roll back, see Troubleshooting
curl.exe -s -o NUL -w "%{http_code}\n" $A/healthz                         # 200: app liveness
curl.exe -s -o NUL -w "%{http_code}\n" $A/signup                          # 200: app signup page
curl.exe -s -o NUL -w "%{http_code}\n" $A/login                           # 200 (503: tunnel or VPC service, see Troubleshooting)
curl.exe -sI $A/static/js/app-shell.js | findstr /i "cache-control etag"  # no-cache, and an ETag: from the app
curl.exe -sI $A/login | findstr /i "content-security-policy"              # the app's own policy: no googletagmanager, no clarity
curl.exe -sI $A/pricing | findstr /i "^HTTP location"                     # 302 to https://doomscroller-studio.pages.dev/pricing
curl.exe -s $A/robots.txt                                                 # User-agent: * / Disallow: /
```

**Roll back:** Cloudflare dashboard → **Workers & Pages** → `doomscroller-app` → **Deployments** → the previous
deployment's **⋯** menu → **Rollback to this deployment**. To take the app origin down entirely:
`npx wrangler pages project delete doomscroller-app` (from `edge-app\pages`).

## Step 9. Google sign-in on the app origin

**Does:** registers the app origin with the Google OAuth client, so sign-in starts and finishes on
`doomscroller-app.pages.dev`. Details and the rest of the client's settings: `docs/saas/google-sign-in.md`.

In <https://console.cloud.google.com/auth/overview> (the project that holds the `doomscroller web` client):

1. **Branding → Authorized domains:** add `doomscroller-app.pages.dev`. Keep `doomscroller-studio.pages.dev` if the
   consent screen links the home page or privacy policy there. `pages.dev` is a public suffix, so each project's host
   is its own domain.
2. **Clients → doomscroller web → Authorized JavaScript origins:** add `https://doomscroller-app.pages.dev`. Keep
   `http://127.0.0.1:8700` for local use.
3. Same client, **Authorized redirect URIs:** add `https://doomscroller-app.pages.dev/auth/google/callback`
   (exactly: https, no port, no trailing slash). Keep `http://127.0.0.1:8700/auth/google/callback` for local use.
4. **Save.** It can take a few minutes, occasionally longer, to apply.

**Verify:** in a browser, open `https://doomscroller-app.pages.dev/login`, sign in with Google and land on `/app`.
Then **check that the app sees your real address.** Open `https://one.one.one.one/cdn-cgi/trace` in the **same**
browser and note its `ip=` line. Open `/app/settings`: the session you are using must show that same IP. A
`127.0.0.1`, a Cloudflare address or someone else's IP means the edge is not signing the visitor's own address. Per-IP
limits and bans would then hit everyone at once, so roll back step 8 and report it.

**Roll back:** nothing breaks by leaving the entries. Once the app works here, remove any older redirect URI for
`doomscroller-studio.pages.dev` or `*.workers.dev`: those hosts no longer serve the app.

## Step 10. Cloudflare Access on the waitlist dashboard, before the marketing deploy

> **Current state (2026-11-30): the website dashboard is off and has no password.** `/waitlist-admin/*` answers 404
> (`WAITLIST_ADMIN_ENABLED = "false"` in `edge/wrangler.toml`), the `ADMIN_PASSWORD` secret is deleted, and the
> waitlist lives in the app's admin panel (`/admin/waitlist`: Google sign-in + authenticator), which pulls new
> sign-ups from `GET /api/waitlist/sync` every 5 minutes (`scripts/waitlist_sync_setup.ps1`). Cloudflare Access
> (step 10) is needed only if the dashboard is ever switched back on.


**Does:** puts Cloudflare Access (free Zero Trust, emailed one-time code) in front of the waitlist dashboard's new
path **before** step 11 publishes it. After step 11 the dashboard is `/waitlist-admin/` (CSV at
`/waitlist-admin/export.csv`) on the marketing site, and `/admin` there only redirects to the app. Until step 11 the
old dashboard is still at `/admin`, so keep that covered too.

Zero Trust → **Access** → **Applications** → the application for `doomscroller-studio.pages.dev` (or create it as in
`edge/README.md` step 8). Make sure these paths are covered:

- `waitlist-admin`
- `waitlist-admin/*`
- `admin` and `admin/*` (until step 11 is verified; then they only redirect, and may go)

Policy **Allow**, *Include → Emails →* your address, login method **One-time PIN**. Optional: a second application
on `doomscroller-app.pages.dev` with paths `admin` and `admin/*` puts the same lock in front of the app's admin panel,
before its Google sign-in and TOTP.

**Verify:** `curl.exe -sI https://doomscroller-studio.pages.dev/waitlist-admin/ | findstr /i location` names
`*.cloudflareaccess.com`, even before step 11.

**Roll back:** remove the paths you added.

## Step 11. Deploy the marketing site, stripped back to marketing

**Does:** exports the site and deploys it. The site no longer has any binding to the app. App pages a browser opens
there are redirected to the same path on the app origin, programs get a 404 naming it, and the waitlist dashboard
moves to `/waitlist-admin/`. The deploy republishes the **current** home page (`landing.html`); it does not change
which design is live (see [Switching the live page to direction D](#switching-the-live-page-to-direction-d)).

> **Incident (wrong-project deploy):** a studio deploy once ran against the app's Pages project (`doomscroller-app`)
> by mistake, replacing the app origin with the marketing site. `/healthz` stopped answering 200, and the app's
> `/signup`, `/login` and `/app` looped with a 302 back to themselves, so always confirm both origins after deploying.
> `scripts/deploy_site.ps1` now refuses unless `edge-app/app-origin.json` names `doomscroller-app`, deploys with
> `--project-name doomscroller-studio`, and smoke-checks `https://doomscroller-studio.pages.dev/`,
> `https://doomscroller-app.pages.dev/healthz` and `https://doomscroller-app.pages.dev/signup` (each must be 200).
> **Never deploy from the wrong directory:** the studio comes only from `edge/` via `scripts/deploy_site.ps1`; the
> app comes only from `edge-app/pages`. Do not run either project's deploy command against the other project.

Before deploying:

- [ ] Running `scripts\deploy_site.ps1` from the repo root (not from `edge-app/`), with `edge-app/app-origin.json` naming `doomscroller-app` and the deploy output naming `doomscroller-studio`.
- [ ] After deploying, `deploy_site.ps1`'s smoke check passed: studio `/`, app `/healthz` and app `/signup` all 200.
- [ ] If the app origin changed instead, roll back step 8 and redeploy the app before changing anything else.

```powershell
powershell -ExecutionPolicy Bypass -File scripts\deploy_site.ps1     # repo root: export, then wrangler pages deploy
```

**Wrong-project guard (December 2026 incident).** A studio deploy once left the app origin
(`https://doomscroller-app.pages.dev`) serving the studio project's files: `/signup`, `/login` and `/app` redirected
to themselves, `/` showed the studio home page, and `/healthz` returned a 404 moved-envelope pointing at itself.
Redeploying `edge-app/pages` to `doomscroller-app` restored proxying. To make that failure loud, `deploy_site.ps1`
refuses to run unless `edge-app/app-origin.json` names `doomscroller-app`, and after `wrangler pages deploy` it
checks that the studio home page and the app origin's `/healthz` and `/signup` all answer **200**, throwing a
non-zero exit if any does not. The two Pages projects are never interchangeable: deploy `edge/` only to
`doomscroller-studio`, and `edge-app/pages/` only to `doomscroller-app`. If the smoke check fails, do not rerun the
studio deploy: redeploy the app project from its own folder:

```powershell
cd edge-app\pages
npx wrangler pages deploy public --project-name doomscroller-app --branch main
```

**Verify:**

```powershell
$S = "https://doomscroller-studio.pages.dev"
$A = "https://doomscroller-app.pages.dev"
curl.exe -s -o NUL -w "%{http_code}\n" $S/            # 200: studio home
curl.exe -s -o NUL -w "%{http_code}\n" $A/healthz     # 200: app liveness (not the studio export)
curl.exe -s -o NUL -w "%{http_code}\n" $A/signup      # 200: app signup (302 means the wrong project was deployed)
curl.exe -sI $S/ | findstr /i "content-security-policy"      # one line, with 'nonce-: the site middleware runs
curl.exe -s $S/api/waitlist                                  # {"ok":false,"error":"method_not_allowed",...}: the waitlist
curl.exe -sI "$S/login?next=%2Fapp" | findstr /i "^HTTP location"    # 302 to https://doomscroller-app.pages.dev/login?next=%2Fapp
curl.exe -s $S/api/me                                        # {"error":"moved","message":"... https://doomscroller-app.pages.dev/api/me"}
curl.exe -s $S/ | findstr /c:"https://doomscroller-app.pages.dev/api/v1"   # the landing page's API examples name the app
curl.exe -s -o NUL -w "%{http_code}\n" $S/static/js/app-shell.js            # 404: the site ships no app assets
```

Access must hold for every spelling of the dashboard's path, not only the plain one. Each of these must answer with
a redirect to `*.cloudflareaccess.com`, or with a redirect to a spelling that then does, or a 404. A `401` with a Basic
challenge, or the dashboard itself, means that spelling gets past Access: roll back, or add an Access path for it,
before you share the address.

```powershell
foreach ($p in "/waitlist-admin", "/waitlist-admin/", "/waitlist%2Dadmin/", "/Waitlist-admin/", "//waitlist-admin/",
               "/waitlist-admin/export.csv", "/admin", "/%61dmin") {
  "{0,-28} {1}" -f $p, ((curl.exe -sI "$S$p" | findstr /i "^location: ^www-authenticate: ^HTTP/") -join " | ")
}
```

(`/admin` and `/%61dmin` on the marketing site only redirect to the app now, so a 302 to the app origin is right for
them. The same list against `https://doomscroller-app.pages.dev` checks the optional Access application from step 10.)

**Roll back:** Cloudflare dashboard → **Workers & Pages** → `doomscroller-studio` → **Deployments** → the previous
production deployment's **⋯** menu → **Rollback to this deployment**. It takes effect at once. If no rollback is
offered, redeploy the previous commit: `git switch --detach <previous commit>`, `scripts\deploy_site.ps1`,
`git switch -`.

## Step 12. Buy Me a Coffee webhook

**Does:** BMC sends payments to the app origin. The Worker stores them in D1 even while the laptop is off, and the
laptop pulls them every 30 s.

1. In BMC's webhooks settings, add a webhook with the URL `https://doomscroller-app.pages.dev/webhooks/bmc` and the
   events `membership.*`, `extra_purchase.*` and `donation.*`. Copy the **Signing Secret**.
2. Write `%TEMP%\bmc-secret.json` = `{"BMC_WEBHOOK_SECRET": "<signing secret>"}`, then:

   ```powershell
   cd edge-app
   npx wrangler secret bulk $env:TEMP\bmc-secret.json
   Remove-Item $env:TEMP\bmc-secret.json
   cd ..
   ```

3. Add `SAAS_BMC_WEBHOOK_SECRET=<the same secret>` to `.env.saas`, then
   `powershell -ExecutionPolicy Bypass -File edge-app\scripts\studio-autostart.ps1 restart`.
4. In BMC, click **Send test event**.

Do 1 to 3 back to back. BMC disables a webhook after 10 failed deliveries in a row.

**Verify:**

```powershell
cd edge-app
npx wrangler d1 execute DB --remote --command "SELECT seq, type, live_mode, result, failures, last_error FROM bmc_events ORDER BY seq DESC LIMIT 5"
cd ..
.venv-saas\Scripts\python.exe -m saas.billing.bmc_relay --once        # the test event is acked as ignored
```

**Roll back:** disable the webhook in BMC. Prefer fixing it: while it is off, payments are not recorded anywhere.

## Step 13. Check from a phone (5 minutes)

- `https://doomscroller-studio.pages.dev` loads, and joining the waitlist works.
- `https://doomscroller-app.pages.dev/login` → Google → `/app`. Start a job from a link, watch it finish, play and
  download a clip.
- `/app/settings` and `/app/billing` load. As an admin with TOTP, `/admin` loads.
- API: `curl.exe -s -H "Authorization: Bearer <dsk_ key>" https://doomscroller-app.pages.dev/api/v1/balance`.
- Run `studio-autostart.ps1 stop`. The app origin shows "The studio is offline" and rechecks every 30 s, while the
  marketing site and waitlist keep working. Then run `studio-autostart.ps1 start`.

---

## Owner decisions

### Google Analytics and Clarity next to the app: decided, the app has its own origin

**The risk.** The marketing pages load Google Analytics 4 and Microsoft Clarity after the visitor accepts. Any script
on the app's origin can read the app's `csrf` cookie, which is not HttpOnly by design because the app's own JS reads
it to send `X-CSRF-Token`. With it, the script can call any app API as the signed-in visitor (the session cookie rides
along on same-origin requests) and read the answers: create an API key, change settings, start jobs, read clips. No
header or token check inside one origin can stop a same-origin script. The exposure is a compromise of Google's or
Microsoft's script, or of how it is delivered.

**The options that were on the table.**

1. **A separate origin for the app.** The only complete fix.
2. **No third-party scripts on a shared origin:** drop GA4 and Clarity, perhaps for Cloudflare Web Analytics.
3. **Accept the risk** with both consent-gated.

**Decided (2026-11-29): option 1, built.** GA4 and Clarity stay on `doomscroller-studio.pages.dev`. The app moved to
`doomscroller-app.pages.dev`, a second free Pages project that serves nothing but the app, and the marketing project
lost its binding to it. Cookies are host-only, so the marketing site's scripts can neither read the app's cookies nor
make credentialed same-origin calls to it.

### Microsoft Clarity form masking: decided, no extra configuration (#134)

Microsoft's masking guide says input fields and drop-down menus are masked in all masking modes, and that this cannot
be customised. Clarity is only loaded by the marketing pages after the visitor accepts analytics (`consent.js`); the
app origin never loads it. The secrets the app shows in inputs (new API key, webhook signing secret, MFA secret) are
marked `data-track-mask` for the site's own replay tracker as well. **Decided (2026-12-27): no code change** — a
masking switch would be a no-op, and revisiting only makes sense if Microsoft changes that behaviour or a sensitive
value is rendered outside a form control. Source: Microsoft Learn, "Mask content" (Clarity).

### The app origin and the marketing pages: decided, sent to the site

The laptop's app still renders its own `/`, `/pricing`, legal pages and `/waitlist/thanks`, and runs a waitlist of its
own that is not the live one. **Decided (2026-11-29) and built:**
- The app origin's Function sends those pages to the same path and query on the marketing site (302), and answers
  `/api/waitlist*` with a 404 naming it. Nobody joins the wrong waitlist, and the site's own pages work there even
  when the laptop is off.
- `/waitlist-admin` and everything under it, in any case or encoded spelling, is sent the same way (302 to the same
  raw path and query on the site, never off it), so the dashboard opens from either address.
- With `SAAS_SITE_URL` set (step 3), the app's `robots.txt` says `Disallow: /` and its `sitemap.xml` is a 404, so
  search engines index only the marketing site. Any marketing page the app still renders names the site as its
  canonical URL, and the site header and footer on the app's sign-in pages link to the site.

### The waitlist dashboard shares its origin with the analytics: script reads closed, option 1 still open

`/waitlist-admin/` (every email on the waitlist, and its CSV export) is on `doomscroller-studio.pages.dev`, the origin
that loads GA4 and Clarity after consent. A compromised analytics script running on a marketing page in **your**
browser could `fetch("/waitlist-admin/export.csv")`. Same-origin requests carry your Cloudflare Access cookie and the
Basic credentials the browser keeps for that directory, so it would get the whole list. Visitors' browsers hold
neither, so this is about the owner's own browser.

**Options.**

1. **Move the dashboard behind the app origin.** The app's Pages project would bind the waitlist's D1 database and
   serve `/waitlist-admin/` itself, before the proxy, with the same handler. The origin that runs third-party
   scripts would then hold no admin page.
2. **Keep it, and open it only in a browser profile that has declined the cookie banner.** GA4 and Clarity load only
   after consent, so in that profile no third-party script ever runs on the marketing origin. This costs nothing
   today.
3. **Accept it as is.**

**Recommendation: option 2 now, option 1 before the waitlist grows past a few hundred people.** Option 2 closes the
path at once. Option 1 removes it for good, and it is small: one Function and one D1 binding in `edge-app/pages`,
with the handler unchanged. Not built.

**Built since (2026-11-30): a script on the site can no longer read the dashboard.** `/waitlist-admin/*` answers only
a top-level navigation: a request whose Fetch Metadata says `fetch()`, XHR, an iframe, an image, a script or a
prefetch gets a 403 before the password is checked (`scriptRead` in `edge/functions/_lib/admin.js`). Every response
there carries `Cross-Origin-Opener-Policy: same-origin`, so a window a marketing page opens on the dashboard is cut off
from that page (checked in Chrome: the opener's handle reads as closed, `window.opener` is null). Programs that send no
Fetch Metadata (curl, `saas_manage.py`) still just need the password. Option 1 remains the clean end state.

### Every deployment keeps its own address

A Pages deployment also answers at `https://<id>.doomscroller-studio.pages.dev` for as long as it exists, with the code
and secrets it was deployed with and the production D1, and an Access application on `doomscroller-studio.pages.dev`
does not cover that host. From 2026-11-30 the site's middleware sends every request on such a host to the same path on
`PUBLIC_URL` (307), so deployments made from now on serve nothing there. Deployments made before that still serve
their own code (the old `/admin` dashboard, the waitlist without the Turnstile hostname/action check):

```powershell
cd edge
npx wrangler pages deployment list --project-name doomscroller-studio
# for every Id except the newest production deployment:
npx wrangler pages deployment delete <Id> --project-name doomscroller-studio
```

Also turn on Pages → `doomscroller-studio` → Settings → **Access policy for preview deployments** (an Access
application on `*.doomscroller-studio.pages.dev`). **Verify:** for each Id still listed,
`curl.exe -sI https://<Id-prefix>.doomscroller-studio.pages.dev/waitlist-admin/ | findstr /i "^HTTP location www-auth"`
shows a 307 to `doomscroller-studio.pages.dev` or a redirect to `*.cloudflareaccess.com`, never a Basic challenge.

### `robots.txt` on the app origin: a trade-off kept on purpose

With `SAAS_SITE_URL` set, the app origin's `robots.txt` is `Disallow: /`. Crawlers that obey it never fetch the app's
pages, so they never see those pages' `noindex`. A page linked from elsewhere can then still be listed as a bare URL,
without its content. That is kept: everything worth indexing is on the marketing site, the app's pages are sign-in
and account screens, and a crawler fetching them would cost requests from the free daily limit. To have such URLs
dropped from results instead, the app would allow crawling and rely on `noindex` alone.

### Later: your own domain

**Left for later.** A domain of your own, with the app on `app.<domain>` (a custom domain on the `doomscroller-app`
project) and the site on the apex, keeps the same separation. It also lets Google verify the brand (logo on the consent
screen, `docs/saas/google-sign-in.md`). Changing the app's address then means `edge-app/app-origin.json`, `.env.saas`,
the Google client and the BMC webhook.

## Day to day

- **Updating the app:** `git pull`, then `studio-autostart.ps1 restart`. The app serves its own CSS and JS, so there is
  no site deploy to keep in step.
- **Updating the marketing site:** `scripts\deploy_site.ps1`. It asserts `edge-app\app-origin.json` names
  `doomscroller-app` and smoke-checks studio `/` plus app `/healthz` and `/signup` (all 200); if it throws, redeploy
  `edge-app\pages` to `doomscroller-app` and never the studio project.
- **Updating the Worker:** `cd edge-app; npm test; npx wrangler deploy`.
- **Updating the app's Pages project** (only when `edge-app/pages/` or the code it imports changes):
  `cd edge-app\pages; npx wrangler pages deploy public --project-name doomscroller-app --branch main`.
- **Logs:** app `logs\saas_serve.log`. Worker `cd edge-app; npx wrangler tail`. The app origin's Function
  `npx wrangler pages deployment tail --project-name doomscroller-app`. The marketing site's Functions
  `npx wrangler pages deployment tail --project-name doomscroller-studio`.
- **Taking the studio down:** `studio-autostart.ps1 stop`, which also keeps the watchdog and reboots from starting it
  until `studio-autostart.ps1 start`. Visitors get the offline page and BMC still queues.
- **Load check (read-only, safe against production):** `python scripts/load_test.py --seconds 20 --workers 10`.
  It GETs only, and prints requests a second, p50/p95/p99 and the error rate; it fails past 1% errors or 2 s p95.
  The 2026-12-14 run at 10 concurrent users through Cloudflare, the tunnel and the app: 21 rps, 0 errors,
  p50 394 ms, p95 875 ms, p99 1.5 s. Raise `--workers` to find where the laptop or the tunnel bends.
- **Rotating `EDGE_SECRET` or `RELAY_TOKEN`:** change `.env.saas`, run `npx wrangler secret bulk <file>` in
  `edge-app\`, then `studio-autostart.ps1 restart`. In between, requests get 403 `edge_only`; nothing is lost.

## Switching the live page to direction D

**Live since 2026-11-29.** `scripts/deploy_site.ps1` sets `SAAS_LANDING=e` (C16, 2026-12-25 audit: the runbook said "d"; direction E — a product page in D's dark look — is what actually deploys), so every site deploy publishes direction E
(the MrBeast film, its Shorts and the two extra screens) as the home page, with its media under `/static/media/d/`.
The footage text comes from `static/media/d/film.json` and `shorts.json`; swapping footage is a data change.

- Verify: `curl.exe -s https://doomscroller-studio.pages.dev/ | findstr /c:"/static/js/d/main.js"` prints a line, and
  `/static/media/d/film.json` answers 200.
- Back to the old page: set `$env:SAAS_LANDING = "classic"` in `deploy_site.ps1` and deploy, or use the dashboard
  rollback in step 11.
- The waitlist dashboard is off (404 on every spelling) and has no password; the waitlist is in the app admin
  (`/admin/waitlist`). See the note at step 10.

## Moving from the workers.dev beta

Use this only if the old beta Worker (then named `doomscroller-app`) is deployed on `*.workers.dev`, with the laptop
and BMC pointing at it. The edge Worker is now `doomscroller-app-edge`, a new Worker beside the old one. The tunnel,
VPC service, relay database and the two shared secrets already exist, so **skip steps 2, 4, 5 and 6**. Keep the
`service_id` and `database_id` that `setup.ps1` wrote into `edge-app\wrangler.toml`: the new Worker binds the same
service and the same queue, so payments the old Worker stored are still there.

1. **Tools and the boot task.** Do step 1. In step 3, install the start-at-boot task, but leave `SAAS_PUBLIC_URL` and
   `SAAS_BMC_RELAY_URL` on the workers.dev address for now. The app is in edge mode already.
2. **New Worker.** Do step 7 with the same `EDGE_SECRET` and `RELAY_TOKEN`, then put `BMC_WEBHOOK_SECRET` on it as in
   step 12, item 2. The old Worker keeps serving the beta meanwhile.
3. **App origin.** Do step 8. Until item 5, sign-in on the app origin is refused `bad_origin`.
4. **Google.** Do step 9's console changes (not yet its browser check).
5. **Laptop.** In `.env.saas`, set `SAAS_PUBLIC_URL` and `SAAS_BMC_RELAY_URL` to `https://doomscroller-app.pages.dev`
   (`setup.ps1` step 7 replaces them), then `studio-autostart.ps1 restart`. Now do step 9's browser check. From here
   sign-in through workers.dev fails `bad_origin`, which is intended.
6. **BMC.** Edit the webhook URL to `https://doomscroller-app.pages.dev/webhooks/bmc`. The secret is unchanged.
7. **Old Worker last.** After a BMC test event has arrived through the new address, delete the old Worker in the
   dashboard: **Workers & Pages** → the entry `doomscroller-app` whose type is **Worker** (not the Pages project of
   the same name) → **Settings** → **Delete**. Do not use `wrangler delete` for it: that name now also belongs to the
   Pages project.
8. Do steps 10, 11 and 13.

**Verify:** step 8's checks, then a BMC test event (step 12). **Roll back:** until item 7, put the BMC URL and
`.env.saas` back. The old Worker is still running and takes over again.

## Rollback, all in one place

| What | Undo |
|---|---|
| Marketing deploy | `doomscroller-studio` → Deployments → previous → **Rollback to this deployment** (step 11) |
| App origin | `doomscroller-app` → Deployments → previous → **Rollback to this deployment**, or `npx wrangler pages project delete doomscroller-app` (step 8) |
| Worker | `npx wrangler rollback`, or `npx wrangler delete` (the app origin then shows the offline page) |
| Laptop edge mode | delete `SAAS_TRUST_PROXY=edge`, `studio-autostart.ps1 restart` |
| Start at boot | `studio-autostart.ps1 uninstall` |
| Tunnel | `cloudflared.exe service uninstall` (Administrator), delete the tunnel in the dashboard |
| VPC service | `npx wrangler vpc service delete <SERVICE_ID>` |
| Relay database | `npx wrangler d1 delete doomscroller-relay` |
| Google client | leave the entries; remove ones for hosts that no longer serve the app |
| BMC webhook | edit its URL back, or disable it |
| Access paths | remove the paths step 10 added |

## Troubleshooting

| You see | Cause | Do |
|---|---|---|
| `/api/me` on the app origin → 400 `bad_client` | The visitor's `CF-Connecting-IP` did not reach the Worker across the Pages → Worker binding. Cloudflare's docs do not say whether it does, and local tests cannot show it. | Roll back step 8 and report it. The fix is a code change: the Pages hop would pass the IP in its own header, which is safe only because the Worker has no public URL. |
| Offline page while the app runs | tunnel or VPC service | `cd edge-app; npx wrangler tail` shows `studio unreachable: <reason>`. The reasons are on the Workers VPC troubleshooting page. Also see step 5's `--hostname` note. |
| "Something went wrong on our side" on every app page | the Worker crashed, or the binding names a Worker that does not exist | `npx wrangler pages deployment tail --project-name doomscroller-app` shows `app worker call failed` or `APP service binding ... missing`. Check step 7. |
| 403 `edge_only` | `EDGE_SECRET` on the Worker differs from `SAAS_EDGE_SECRET` | step 7 secrets file, then `studio-autostart.ps1 restart` |
| 403 `bad_client_ip` | the laptop clock is more than 10 minutes off (the app log has `edge clock skew` / `skew_minutes`; accepted ±10, warns over ±2) | turn Windows time sync on (`w32time` service running and set to automatic) |
| 403 `bad_origin` on sign-in or a form | `SAAS_PUBLIC_URL` is not exactly `https://doomscroller-app.pages.dev` | step 3 |
| Google says `redirect_uri_mismatch` | the OAuth client lacks `https://doomscroller-app.pages.dev/auth/google/callback`, or the change has not applied yet | step 9; wait a few minutes |
| `/waitlist-admin/` 404 on the marketing site | it is still on a deploy from before this change | step 11 |
| "This address is not set up" (503) on the app origin | the app's project answers on a host that is not the one in `edge-app/app-origin.json` (the name was suffixed, or a custom domain was added) | step 1's check; for a custom domain, give `app-origin.json` that origin first |
| Cloudflare error 1027 | the free plan's daily request limit | see Budget |
| The studio is offline after the project folder was moved | the scheduled task still runs the old path (Last Result `0x8007010B`) | from the new folder: `powershell -ExecutionPolicy Bypass -File edge-app\scripts\studio-autostart.ps1 install` in an Administrator PowerShell; until then the app can be run by hand (`\.venv-saas\Scripts\python.exe scripts\saas_serve.py`) but will not survive a reboot |

## Budget (free plan)

- **Requests.** Every request to the app origin runs one Pages Function, and that Function calls the Worker. That
  includes each CSS, JS, font and image file of an app page, because the app serves them itself, and each relay poll
  (2,880 a day at 30 s). Cloudflare's pricing page says service-binding requests "do not incur additional request
  fees". It does not say whether they count separately against the free plan's 100,000 requests a day, so plan for
  two per app request until the dashboard's Workers metrics show otherwise. Repeat visits mostly get `304`s, which
  still count. If the limit ever bites, the app's static files could be exported into the `doomscroller-app` project
  instead, which serves them free, at the price of a deploy to keep in step with the app.
- **The marketing site** is unchanged: static files are free, and each HTML page and waitlist call runs one Function.
- **Request bodies:** 100 MB (hence `SAAS_MAX_UPLOAD_MB=95`). Files above it go up as 50 MB parts, one request
  each: a 5 GB file is about 100 parts, so about 200 requests against the daily budget. Response bodies stream with
  no limit.
- **Workers VPC** is a beta, free on all plans while in beta. Details: `docs/saas/beta-edge.md`.

## What was tested before this runbook, and what only your account can show

Tested locally on the real runtime (workerd through Miniflare: each Pages project's Functions bundle, the Worker
bundle, and a stand-in or the real app).

- **App origin** (`edge-app/test/pages.test.mjs`, `pages-e2e.test.mjs`):
  - every app path is proxied, static files included, with the app's own CSP and no analytics hosts;
  - the site's own pages 302 to the site and `/api/waitlist*` is a 404, even with the laptop off;
  - with `SAAS_SITE_URL`, `robots.txt` disallows everything, no sitemap, and the sign-in pages link home to the
    site (also `tests/saas/test_web_site_url.py`: canonical URLs, header and footer);
  - the Google start-to-callback cookie round trip through both hops, with the real app too;
  - header stripping and signing, and Basic credentials dropped;
  - streaming uploads and downloads (a chunked upload's `PUT` part included, with its `X-Part-SHA256`), Range,
    manual redirects and every `Set-Cookie`;
  - the offline page in three cases: laptop off, binding missing, Worker crash;
  - BMC delivery while the laptop is off;
  - CSRF with the app origin, and the app's static files revalidating (`no-cache`, ETag, `304`);
  - the preview and branch-alias redirect, and that any other host (a suffixed `doomscroller-app-xyz.pages.dev`,
    a look-alike, a custom domain) gets "This address is not set up" with nothing forwarded or redirected;
  - that the one config value agrees with `pages/wrangler.toml`, and that the four lists of the site's pages
    agree (`saas/web/site_pages.json`, `tests/saas/test_web_site_url.py`);
- **Marketing origin** (`edge/test/site-routing.test.mjs`, `run.mjs`):
  - no binding;
  - app pages 302 to the app origin with path and query, and programs and writes get a 404 naming it;
  - every FastAPI route is either recognised or the site's own;
  - the waitlist and `/waitlist-admin/`, which challenges only under its own path;
  - the export's links into the app (`tests/saas/test_export_app_links.py`), and that it ships no app pages or
    app-only assets (`tests/saas/test_web_export.py`).

Only your Cloudflare account can show:

- the tunnel and the VPC service, and whether a `--ipv4 127.0.0.1` VPC service is accepted;
- whether `CF-Connecting-IP` crosses the binding (step 8's first check, and step 9's IP comparison);
- whether `wrangler deploy` accepts a Worker with `workers_dev = false` and no routes (the dry run does);
- whether a Functions-only Pages deploy (no static files) is accepted;
- how Access treats encoded spellings of a path (step 11's list);
- dashboard rollback for direct-upload Pages projects;
- how binding calls count against the daily limit.

The start-at-boot task was checked only as far as this machine allowed: the script parses, `status` runs, and the
command line it registers (app piped through `rotate_log.py`) was run once by hand, quoting and all. Installing it
(S4U, at startup) and a reboot are yours.

## Sources (read 2026-11-29)

- Pages Functions service bindings https://developers.cloudflare.com/pages/functions/bindings/ ·
  routing and `_routes.json` https://developers.cloudflare.com/pages/functions/routing/ ·
  middleware https://developers.cloudflare.com/pages/functions/middleware/ ·
  Wrangler config for Pages https://developers.cloudflare.com/pages/functions/wrangler-configuration/ ·
  `_headers` (not applied to Functions; overlapping rules are joined) https://developers.cloudflare.com/pages/configuration/headers/ ·
  rollbacks https://developers.cloudflare.com/pages/configuration/rollbacks/
- Service bindings https://developers.cloudflare.com/workers/runtime-apis/bindings/service-bindings/ ·
  pricing https://developers.cloudflare.com/workers/platform/pricing/ ·
  workers.dev https://developers.cloudflare.com/workers/configuration/routing/workers-dev/ ·
  Version (preview) URLs https://developers.cloudflare.com/workers/configuration/previews/ ·
  Wrangler configuration https://developers.cloudflare.com/workers/wrangler/configuration/ ·
  Pages and Workers converging (why the Worker has a name of its own)
  https://developers.cloudflare.com/workers/static-assets/migrate-from-pages/
- The installed wrangler's Pages-to-Workers delegation (`src/pages/delegate-to-workers.ts` in `wrangler-dist/cli.js`):
  agent-only, new projects only, skipped for `functions/`, `_worker.js` and `_routes.json`, and for `--force`.
- HTTP Basic credentials' protection space: RFC 7617 section 2.2.
- Workers VPC, Tunnel, limits, BMC: the list in `docs/saas/beta-edge.md`.
- The installed `wrangler 4.161.0`: `wrangler pages functions build --help`, `wrangler pages deployment --help`,
  `wrangler rollback --help`, `wrangler vpc service --help`.
