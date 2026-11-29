# Running doomscroller yourself

Everything here works without Claude. The live app runs from
`D:\Sarthak\Coding\My Codes\Vibe-coding\doomscroller-live` (branch `live`). Never run production from
`.claude\worktrees\...`: those folders can be deleted.

"Admin PowerShell" = Start menu, type PowerShell, right-click, **Run as administrator**. Paths have spaces, so keep
the quotes.

## The addresses

| What | Where |
|---|---|
| The app (users sign in here) | https://doomscroller-app.pages.dev |
| The website + waitlist sign-up | https://doomscroller-studio.pages.dev (send people to `/#join`) |
| Waitlist dashboard | https://doomscroller-studio.pages.dev/waitlist-admin/ (user `admin`, your password) |
| Payments | your Buy Me a Coffee dashboard |
| Code | https://github.com/sarthakdev143-lite/doomscroller, branch `worktree-saas-launch` |

## Is it up?

Open https://doomscroller-app.pages.dev/api/me
- `"unauthenticated"` = up.
- `"studio_offline"` = the laptop app is down: restart it (below).

## Restart the app

Admin PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File "D:\Sarthak\Coding\My Codes\Vibe-coding\doomscroller-live\edge-app\scripts\studio-autostart.ps1" restart
```

Then check `/api/me` again after 30 seconds. `status` instead of `restart` shows the state; `stop` takes the app
offline (users see "studio offline") until `start`.

The app starts by itself 1 minute after Windows boots and is restarted within 5 minutes if it dies. Logs:
`doomscroller-live\logs\saas_serve.log`.

## Update to the latest code

Admin PowerShell (pulls the launch branch, stops the app, upgrades packages, starts it, checks it):

```powershell
powershell -ExecutionPolicy Bypass -File "D:\Sarthak\Coding\My Codes\Vibe-coding\doomscroller-live\scripts\update-live.ps1"
```

## Let people in

One person (normal PowerShell):

```powershell
cd "D:\Sarthak\Coding\My Codes\Vibe-coding\doomscroller-live"
$env:DOOMSCROLLER_ENV_FILE=""; .venv-saas\Scripts\python.exe scripts\saas_manage.py invite their@gmail.com --add
```

It prints the link to send them. It works only with that Google account, for 14 days.

Many from the waitlist: on the waitlist dashboard, download the CSV, then:

```powershell
$env:DOOMSCROLLER_ENV_FILE=""; .venv-saas\Scripts\python.exe scripts\saas_manage.py import-waitlist waitlist.csv --invite 50 --out invites.csv
```

`invites.csv` has one link per person. Open the doors for everyone instead: set `SAAS_LAUNCH_MODE=live` in
`doomscroller-live\.env.saas`, then restart.

## Deploy the website (after changing its pages)

Normal PowerShell:

```powershell
cd "D:\Sarthak\Coding\My Codes\Vibe-coding\doomscroller-live"
powershell -ExecutionPolicy Bypass -File scripts\deploy_site.ps1
```

## Change the waitlist dashboard password

```powershell
cd "D:\Sarthak\Coding\My Codes\Vibe-coding\doomscroller-live\edge"
npx --no-install wrangler pages secret put ADMIN_PASSWORD --project-name doomscroller-studio
```

Then deploy the website (above): a new password applies from the next deploy.

## Payments

Buy Me a Coffee sends each payment to the app; credits appear within a minute. If the laptop is off, payments wait
safely and are credited when it is back. To see the last deliveries:

```powershell
cd "D:\Sarthak\Coding\My Codes\Vibe-coding\doomscroller-live\edge-app"
npx --no-install wrangler d1 execute DB --remote --command "SELECT seq, type, live_mode, result, failures FROM bmc_events ORDER BY seq DESC LIMIT 10"
```

## Keep the laptop serving

- Plugged in, it does not sleep (lid closed too). On battery it sleeps as before; the app is offline while it sleeps.
- Heavy work on the same laptop slows the app. Close what you don't need when users are active.

## When you can afford a server

The app runs anywhere Python runs. Copy `doomscroller-live` (with `.env.saas`, `saas.db`, `saas_data`) to the
server, install the tunnel there (`go-live-admin.ps1` steps 1-2, or the Linux `cloudflared service install`), and
stop it on the laptop. Nothing in Cloudflare changes. Details: `docs/saas/go-live.md`.

## Where the plans are

- `docs/saas/competitive-analysis-2026-11.md`: rivals, prices, what we lack, the 30/60/90-day roadmap.
- `docs/saas/go-live.md`: how the whole setup was built, and how to roll anything back.
- `docs/saas/CONTRACT.md`: what the product does, route by route.
