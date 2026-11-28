# Go live: one address for the site and the app

After this runbook, **https://doomscroller-studio.pages.dev** is the only public address. It serves the marketing
site, the waitlist and the product app (`saas.main:app` on the laptop, `127.0.0.1:8700`). Visitors, Google
sign-in, Buy Me a Coffee and API/MCP clients all use it. The Worker in `edge-app/` has no address of its own.

```
browser, API/MCP client, Buy Me a Coffee
        |  https://doomscroller-studio.pages.dev
        v
Pages project "doomscroller-studio" (edge/)
  /, /pricing/, /privacy/, /static/* ...   static files from the export (app CSS/JS included)
  /api/waitlist, /api/waitlist/me          waitlist Functions + D1 "doomscroller-waitlist"   (unchanged)
  /waitlist-admin, /waitlist-admin/export.csv   waitlist dashboard (was /admin)
  every app path  -- env.APP.fetch() -->  Worker "doomscroller-app" (edge-app/, no public URL)
        /app*, /auth/*, /login, /signup,      /webhooks/bmc, /_relay/*   BMC relay, D1 "doomscroller-relay"
        /api/* (not the waitlist), /admin*,   everything else  + X-DS-Edge-Auth / Client-IP / Client-Sig
        /mcp, /files/*, /webhooks/*, ...            |  env.STUDIO.fetch()   (Workers VPC)
                                                    v
                         cloudflared (Windows service) -> 127.0.0.1:8700 (saas_serve.py, SAAS_TRUST_PROXY=edge)
```

The full list of app paths is `edge/functions/_lib/app.js`. A test fails if the app grows a route nobody routed.

**Time:** about 30 minutes the first time, most of it waiting for Cloudflare's dashboard and Google's sign-in.

**Two rules the order below keeps.**

1. The Worker must exist before the Pages project is deployed with its `APP` binding (step 7 before step 8).
2. The app is never public outside edge mode. The laptop switches to `SAAS_TRUST_PROXY=edge` in step 3, before
   anything can reach it.

Run commands in **PowerShell** from the folder each step names. `<...>` is a value you paste in. Steps 2 and 4 to 7
are also what `edge-app\scripts\setup.ps1` walks through, one confirmation at a time. Its step 8 stops and sends you
back here for the Pages deploy.

Already running the old workers.dev beta Worker? Follow
[Moving from the workers.dev beta](#moving-from-the-workersdev-beta) instead. It reuses your tunnel, VPC service and
database, and it changes the public URLs in a different order.

---

## Step 1. Tools and sign-in

**Does:** installs the pinned wrangler for both projects, then signs it in to the Cloudflare account that owns
`doomscroller-studio`. Nothing changes on Cloudflare.

```powershell
cd edge-app
npm ci
npx wrangler login       # browser, once
npx wrangler whoami
cd ..\edge
npm ci
cd ..
```

The local test suites (`npm test` in each folder: 39 tests in `edge-app\`, and in `edge\` the waitlist suite, 22
routing tests and 6 real-app tests) run on GitHub Actions for every push. On a laptop short of memory, skip them and
check that the branch's CI run is green. The dry run in step 7 is the check that has to pass on this machine.

**Verify:** `whoami` names the account that has the Pages project `doomscroller-studio`.

**Roll back:** nothing to undo.

## Step 2. Shared secrets

**Does:** makes two random values the laptop and the Worker must share. `SAAS_EDGE_SECRET` lets the Worker sign
requests and `SAAS_BMC_RELAY_TOKEN` lets the laptop pull payments. They go in `.env.saas` at the repo root (the SaaS env
file; never the owner's `.env`).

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

**Does:** points the app at its public address, makes it refuse anything that did not come through the Worker, and
installs a Scheduled Task. The task starts the app 1 minute after Windows boots, before anyone signs in, and restarts
it within 5 minutes if it dies.

Add to `.env.saas`. If an old workers.dev value is there, replace it:

```
SAAS_TRUST_PROXY=edge
SAAS_PUBLIC_URL=https://doomscroller-studio.pages.dev
SAAS_BMC_RELAY_URL=https://doomscroller-studio.pages.dev
SAAS_MAX_UPLOAD_MB=95
```

- `SAAS_PUBLIC_URL` must be exactly this origin. Google's registered redirect is
  `https://doomscroller-studio.pages.dev/auth/google/callback`, built from it. The app's CSRF check compares each
  form's `Origin` with it, and the session cookies belong to this host.
- `SAAS_MAX_UPLOAD_MB=95`: Cloudflare's free plan refuses request bodies over 100 MB with its own 413 page, so the
  app's cap stays under it. Long videos go in as links.
- Google sign-in (`SAAS_GOOGLE_CLIENT_ID`, `SAAS_GOOGLE_CLIENT_SECRET`) is already set up as described in
  `docs/saas/google-sign-in.md`.

Stop any copy of `saas_serve.py` running in a console (Ctrl+C), then in an **Administrator** PowerShell at the repo root:

```powershell
.venv-saas\Scripts\python.exe scripts\saas_serve.py --check        # env=prod ... sign-in=google
powershell -ExecutionPolicy Bypass -File edge-app\scripts\studio-autostart.ps1 install
```

The task runs as you without storing a password (S4U). Output goes to `logs\saas_serve.log`. If the app needs
something that is only on your own user `PATH` (ffmpeg, deno) and the log shows it missing, reinstall with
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

**Does:** uploads the Worker `doomscroller-app` with `EDGE_SECRET` and `RELAY_TOKEN`. It gets no public URL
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
cd ..
```

**Verify:** `npx wrangler deployments list` (in `edge-app\`) shows one deployment. `npx wrangler secret list` names
`EDGE_SECRET` and `RELAY_TOKEN`. The deploy prints no workers.dev URL.

**Roll back:** `npx wrangler rollback` returns to the previous version. `npx wrangler delete` removes the Worker; the
site's app paths then show the offline page, and the rest of the site is unaffected.

## Step 8. Deploy the Pages project: the single public address

**Does:** exports the site and deploys it with the new routing and the `APP` binding to the Worker. The export
includes the app's own CSS, JS and Google button images under `/static/`, which Pages serves straight from its
files. The deploy republishes the **current** home page (`landing.html`); it does not change which design is live
(see [Switching the live page to direction D](#switching-the-live-page-to-direction-d)).

```powershell
powershell -ExecutionPolicy Bypass -File scripts\deploy_site.ps1     # repo root: export, then wrangler pages deploy
```

**Verify**, in this order. The first app check is the one this setup could not test locally:

```powershell
$S = "https://doomscroller-studio.pages.dev"
curl.exe -s $S/api/me
#   {"error":"unauthenticated",...}   the app answered through both hops with the visitor's IP
#   {"error":"bad_client",...}        the visitor's IP did not cross the Pages -> Worker binding: roll back, see Troubleshooting
curl.exe -s -o NUL -w "%{http_code}\n" $S/login                     # 200 (503: tunnel or VPC service, see Troubleshooting)
curl.exe -s -o NUL -w "%{http_code}\n" $S/static/js/app-shell.js    # 200: the app's JS is in the export
curl.exe -sI $S/ | findstr /i "content-security-policy"             # one line, with 'nonce-: the site middleware runs
curl.exe -s $S/api/waitlist                                         # {"ok":false,"error":"method_not_allowed",...}: the waitlist Function
curl.exe -s -o NUL -w "%{http_code}\n" $S/waitlist-admin            # 401 (or Access's login if step 9 is done)
```

Then in a browser, open `$S/login`, sign in with Google and land on `/app`.

**Roll back:** Cloudflare dashboard → **Workers & Pages** → `doomscroller-studio` → **Deployments**. Find the
previous production deployment, open its **⋯** menu and choose **Rollback to this deployment**. It takes effect at
once: the site is back as it was, and app paths answer 404 again. If no rollback is offered, redeploy the previous
commit: `git switch --detach <previous commit>`, `scripts\deploy_site.ps1`, `git switch -`.

## Step 9. Cloudflare Access: follow the waitlist dashboard to its new path

**Does:** `/admin*` is now the app's admin panel (Google + TOTP). The read-only waitlist dashboard moved to
`/waitlist-admin`, and its CSV export to `/waitlist-admin/export.csv`. Skip this step if you never put Access in
front of `/admin`.

Zero Trust → **Access** → **Applications**, then edit the waitlist application. Change its paths from `admin` and
`admin/*` to `waitlist-admin` and `waitlist-admin/*`. To keep a second lock in front of the app's admin, add another
application for `admin` and `admin/*`.

**Verify:** `curl.exe -sI https://doomscroller-studio.pages.dev/waitlist-admin` answers with a redirect to
`*.cloudflareaccess.com`. `saas_manage.py import-waitlist` reads the CSV from the new address unchanged.

**Roll back:** put the paths back.

## Step 10. Buy Me a Coffee webhook

**Does:** BMC sends payments to the public address. The Worker stores them in D1 even while the laptop is off, and
the laptop pulls them every 30 s.

1. In BMC's webhooks settings, add a webhook with the URL `https://doomscroller-studio.pages.dev/webhooks/bmc` and
   the events `membership.*`, `extra_purchase.*` and `donation.*`. Copy the **Signing Secret**.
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

## Step 11. Check from a phone (5 minutes)

- `https://doomscroller-studio.pages.dev` loads, and joining the waitlist works.
- **Sign in** → Google → `/app`. Start a job from a link, watch it finish, play and download a clip.
- `/app/settings` and `/app/billing` load. As an admin with TOTP, `/admin` loads.
- API: `curl.exe -s -H "Authorization: Bearer <dsk_ key>" https://doomscroller-studio.pages.dev/api/v1/balance`.
- Run `studio-autostart.ps1 stop`. `/app` shows "The studio is offline" and rechecks every 30 s, while the home page
  and waitlist keep working. Then run `studio-autostart.ps1 start`.

---

## Day to day

- **Updating the app.** When a change touches `saas/web/static` (CSS, JS, images), keep the app stopped from the
  moment the new files land until Pages has them:

  ```powershell
  powershell -ExecutionPolicy Bypass -File edge-app\scripts\studio-autostart.ps1 stop
  git pull
  powershell -ExecutionPolicy Bypass -File scripts\deploy_site.ps1
  powershell -ExecutionPolicy Bypass -File edge-app\scripts\studio-autostart.ps1 start
  ```

  Pages serves `/static/*` from the export with a one-year immutable cache, keyed by the `?v=<hash>` the app prints.
  The app hashes the file on disk each time it renders a page, so a running app prints the new hash the moment
  `git pull` changes the file, before any restart. If Pages did not yet have the new file, browsers would cache the
  old one under the new address for a year. Visitors see the offline page for the minute or two this takes. A
  Python-only change needs only `git pull` and `studio-autostart.ps1 restart`.
- **Updating the Worker:** `cd edge-app; npm test; npx wrangler deploy`.
- **Logs:** app `logs\saas_serve.log`. Worker `cd edge-app; npx wrangler tail`. Pages Functions
  `cd edge; npx wrangler pages deployment tail --project-name doomscroller-studio`.
- **Taking the studio down:** `studio-autostart.ps1 stop`, which also keeps the watchdog and reboots from starting it,
  until `studio-autostart.ps1 start`. Visitors get the offline page and BMC still queues.
- **Rotating `EDGE_SECRET` or `RELAY_TOKEN`:** change `.env.saas`, run `npx wrangler secret bulk <file>` in
  `edge-app\`, then `studio-autostart.ps1 restart`. In between, requests get 403 `edge_only`; nothing is lost.

## Switching the live page to direction D

There is no switch yet. The export renders `landing.html` as the home page. Direction D (`redesign/d.html`) is
exported only with `--previews`, only to `/preview/d/` in a scratch folder (never `edge/public`), and its media
(`static/media/d/`, about 13 MB) is copied only with `--previews`. Making D the home page is a code change to
`scripts/saas_export_static.py` and the templates, which is the main thread's decision.

Once that change is merged, going live with D is a normal site deploy:

1. `powershell -ExecutionPolicy Bypass -File scripts\deploy_site.ps1`. It exports the home page and D's media and
   deploys. App paths are unaffected.
2. Verify: `curl.exe -s https://doomscroller-studio.pages.dev/ | findstr /c:"/static/js/d/main.js"` prints a line.
   `curl.exe -s -o NUL -w "%{http_code}\n" https://doomscroller-studio.pages.dev/static/media/d/film.json` prints 200.
   Load the page on a phone and join the waitlist from it.
3. Roll back: the dashboard rollback in step 8.

D's media are static files, so they are free and do not run Functions.

## Moving from the workers.dev beta

Use this order only if `doomscroller-app` is already deployed on `*.workers.dev`, with the laptop and BMC pointing at
it. The tunnel, VPC service, relay database and secrets already exist, so **skip steps 2, 4, 5 and 6**. Keep the
`service_id` and `database_id` that `setup.ps1` wrote into `edge-app\wrangler.toml`: item 5 below redeploys with
them. The binding works whether workers.dev is on or off, so the old address is switched off last:

1. **Tools and the boot task.** Do step 1. In step 3, install the start-at-boot task, but leave `SAAS_PUBLIC_URL` and
   `SAAS_BMC_RELAY_URL` on the workers.dev address for now. The app is in edge mode already.
2. **Pages.** Do step 8 with the Worker as it is now. Until the next item, sign-in through pages.dev is refused
   `bad_origin`. The workers.dev beta keeps working.
3. **Laptop.** In `.env.saas`, set `SAAS_PUBLIC_URL` and `SAAS_BMC_RELAY_URL` to `https://doomscroller-studio.pages.dev`
   (`setup.ps1` step 7 replaces them), then `studio-autostart.ps1 restart`. From here sign-in through workers.dev
   fails `bad_origin`, which is intended.
4. **BMC.** Edit the webhook URL to `https://doomscroller-studio.pages.dev/webhooks/bmc`. The secret is unchanged.
5. **Worker last.** `cd edge-app; npx wrangler deploy` from this branch (`workers_dev = false`, `preview_urls = false`).
   The workers.dev address stops answering with the app.
6. Do steps 9 and 11.

**Verify:** step 8's checks, then a BMC test event (step 10). **Roll back:** reverse the order. Set
`workers_dev = true` and deploy the Worker, put the BMC URL and `.env.saas` back, then roll back Pages.

## Rollback, all in one place

| What | Undo |
|---|---|
| Pages deploy (the public routing) | dashboard → Deployments → previous → **Rollback to this deployment** (step 8) |
| Worker | `npx wrangler rollback`, or `npx wrangler delete` (app paths then show the offline page) |
| Laptop edge mode | delete `SAAS_TRUST_PROXY=edge`, `studio-autostart.ps1 restart` |
| Start at boot | `studio-autostart.ps1 uninstall` |
| Tunnel | `cloudflared.exe service uninstall` (Administrator), delete the tunnel in the dashboard |
| VPC service | `npx wrangler vpc service delete <SERVICE_ID>` |
| Relay database | `npx wrangler d1 delete doomscroller-relay` |
| BMC webhook | edit its URL back, or disable it |
| Access paths | put `admin` / `admin/*` back |

## Troubleshooting

| You see | Cause | Do |
|---|---|---|
| `/api/me` → 400 `bad_client` | The visitor's `CF-Connecting-IP` did not reach the Worker across the Pages → Worker binding. Cloudflare's docs do not say whether it does, and local tests cannot show it. | Roll back Pages (step 8) and report it. The fix is a code change: the Pages hop would pass the IP in its own header, which is safe only because the Worker has no public URL. |
| Offline page while the app runs | tunnel or VPC service | `cd edge-app; npx wrangler tail` shows `studio unreachable: <reason>`. The reasons are on the Workers VPC troubleshooting page. Also see step 5's `--hostname` note. |
| "Something went wrong on our side" on every app page | the Worker crashed, or the binding names a Worker that does not exist | `cd edge; npx wrangler pages deployment tail --project-name doomscroller-studio` shows `app worker call failed` or `APP service binding ... missing`. Check step 7. |
| 403 `edge_only` | `EDGE_SECRET` on the Worker differs from `SAAS_EDGE_SECRET` | step 7 secrets file, then `studio-autostart.ps1 restart` |
| 403 `bad_client_ip` | the laptop clock is more than 2 minutes off | turn Windows time sync on |
| 403 `bad_origin` on sign-in or a form | `SAAS_PUBLIC_URL` is not exactly `https://doomscroller-studio.pages.dev` | step 3 |
| Google says `redirect_uri_mismatch` | the OAuth client lacks `https://doomscroller-studio.pages.dev/auth/google/callback` | Google Cloud console → the OAuth client → Authorized redirect URIs |
| App pages unstyled or a JS 404 | the Pages deploy is older than the app's static files | `scripts\deploy_site.ps1` |
| `/waitlist-admin` 404 | Pages is still on a deploy from before this change | step 8 |
| Cloudflare error 1027 | the free plan's daily request limit | see Budget |

## Budget (free plan)

- **Requests.** Each app request runs one Pages Function, and that Function calls the Worker. Cloudflare's pricing
  page says service-binding requests "do not incur additional request fees". It does not say whether they count
  separately against the free plan's 100,000 requests a day, so plan for up to two per app request until the
  dashboard's Workers metrics show otherwise. Static files, the app's CSS, JS and fonts included, are free and run no
  Function (`_routes.json` excludes `/static/*`). So an app page costs fewer requests than it did through the
  workers.dev beta. Each relay poll counts too: 2,880 a day at 30 s.
- **Request bodies:** 100 MB (hence `SAAS_MAX_UPLOAD_MB=95`). Response bodies stream with no limit.
- **Workers VPC** is a beta, free on all plans while in beta. Details: `docs/saas/beta-edge.md`.

## What was tested before this runbook, and what only your account can show

Tested locally on the real runtime (workerd through Miniflare: the Pages Functions bundle, the edge-app bundle and a
stand-in or the real app). Covered: routing app vs static, the Google start-to-callback cookie round trip through
both hops (with the real app too), header stripping and signing, streaming uploads and downloads, Range, manual
redirects and every `Set-Cookie`, the offline page (laptop off, binding missing, Worker crash), BMC delivery while
the laptop is off, CSRF with the pages.dev origin, and the unchanged waitlist suite under `wrangler pages dev`.

Only your Cloudflare account can show: the tunnel, the VPC service, whether `CF-Connecting-IP` crosses the
binding (step 8's first check), whether a `--ipv4 127.0.0.1` VPC service is accepted, whether `wrangler deploy`
accepts a Worker with `workers_dev = false` and no routes (the dry run does), whether the Pages deploy accepts the
`APP` binding, dashboard rollback for a direct-upload Pages project, and how binding calls count against the daily
limit. The start-at-boot task was checked only as far as this machine allowed: the script parses, `status` runs,
and the command line it registers was run once by hand, quoting and all. Installing it (S4U, at startup) and a
reboot are yours.

## Sources (read 2026-11-29)

- Pages Functions service bindings https://developers.cloudflare.com/pages/functions/bindings/ ·
  routing and `_routes.json` https://developers.cloudflare.com/pages/functions/routing/ ·
  middleware https://developers.cloudflare.com/pages/functions/middleware/ ·
  Wrangler config for Pages https://developers.cloudflare.com/pages/functions/wrangler-configuration/ ·
  `_headers` does not apply to Functions https://developers.cloudflare.com/pages/configuration/headers/ ·
  rollbacks https://developers.cloudflare.com/pages/configuration/rollbacks/
- Service bindings https://developers.cloudflare.com/workers/runtime-apis/bindings/service-bindings/ ·
  pricing https://developers.cloudflare.com/workers/platform/pricing/ ·
  workers.dev https://developers.cloudflare.com/workers/configuration/routing/workers-dev/ ·
  Version (preview) URLs https://developers.cloudflare.com/workers/configuration/previews/ ·
  Wrangler configuration https://developers.cloudflare.com/workers/wrangler/configuration/
- Workers VPC, Tunnel, limits, BMC: the list in `docs/saas/beta-edge.md`.
- The installed `wrangler 4.161.0`: `wrangler pages functions build --help`, `wrangler pages deployment --help`,
  `wrangler rollback --help`, `wrangler vpc service --help`.
