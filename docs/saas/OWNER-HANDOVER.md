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
| The waitlist (and everything else you manage) | https://doomscroller-app.pages.dev/admin/waitlist (Google sign-in + your authenticator app) |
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

Many from the waitlist: in the app's admin panel (below, "Waitlist: in the app admin").

Open the doors for everyone instead: set `SAAS_LAUNCH_MODE=live` in `doomscroller-live\.env.saas`, then restart.

## Waitlist: in the app admin

The waitlist lives in the app's admin panel: https://doomscroller-app.pages.dev/admin/waitlist (Google sign-in,
then your authenticator app). There is no website dashboard and no website password any more: the old
`doomscroller-studio.pages.dev/waitlist-admin/` page is switched off and answers "Not found".

- **New sign-ups arrive by themselves.** People still join on the website (`/#join`); the app pulls them in every
  5 minutes, and again whenever you open the waitlist page (at most once a minute). The line under the counters
  says when it last checked, or why it failed (it retries by itself).
- **Invite people:** "Invite the next batch" (how many, then "Create invite links"), or a row's own invite button.
  Each link works only for that person's Google account, for 14 days. Nothing is emailed: copy each link from the row
  (status `invited`) and send it yourself. Within 5 minutes the website knows too: their status page
  (`/waitlist/thanks/?code=...`, the page they land on after joining) says "You're in" with the sign-up button.
- **Auto-invite** (the card under "Invite the next batch"): off until you switch it. "Dry run" only records whom it
  would invite; "On" invites the next people in line every 20 minutes, at most "Per run" at a time and "Per 24 h" a
  day, and waits while that many jobs are queued or running ("Hold at jobs") or the AI is failing ("Hold at AI
  failures / h"). Every run is listed on the card with its reason. Nothing is emailed, so people find out only when
  they open their status page again.
- **Remove, restore, flag, unflag** a person with the buttons on their row. Your decisions stick: the sync never
  changes a status, a flag or an invite you set here. It only refreshes what the website knows (referral counts and
  place in line, role, channel, country, source).
- **Flagged** people (VPN or datacenter networks, scripted sign-ups, bursts from one address) come in marked
  `flagged` and stay out of invite batches until you unflag them, or tick "include flagged".
- **Export:** "Export CSV" on the same page.

Set up once (already done if the page says "Website sign-ups sync in by themselves"). Normal PowerShell, from the
live folder after it has the latest code:

```powershell
cd "D:\Sarthak\Coding\My Codes\Vibe-coding\doomscroller-live"
powershell -ExecutionPolicy Bypass -File scripts\waitlist_sync_setup.ps1
```

It makes a new secret token, stores it in Cloudflare and in `.env.saas` (it never shows it), redeploys the website
(which also switches the old dashboard off) and checks both. Then restart the app (above). Running it again just
replaces the token. If the waitlist page says the sync failed with `401`, run it again and restart.

Old way, if you ever have a CSV of the website waitlist: `saas_manage.py import-waitlist <file.csv>` still imports it.

## Backups

Every 6 hours, and at the start of every update, the app's database (users, credits, payments) and its settings file
are encrypted on the laptop and stored on the website. The newest 12 are kept there. The admin panel's Overview has a
**Backups** card: when the last one was stored, its size, how many are kept, and any failure. After a day without a
good one you get a phone alert, if `SAAS_ALERT_NTFY_TOPIC` is set in `.env.saas` (subscribe to that topic in the ntfy
app).

**Download the recovery kit** from that card once, and again if the card asks: it holds the key that opens the
backups. Keep it on your phone or Drive, not only on this laptop.

If the laptop dies: on any Windows machine, get the code, set up `.venv-saas` (see `CLAUDE.md`), save the kit as
`recovery-kit.txt` in the code folder, and run the two commands written in the kit. They write `saas.db` and
`.env.saas`; then start the app as usual.

## Deploy the website (after changing its pages)

Normal PowerShell:

```powershell
cd "D:\Sarthak\Coding\My Codes\Vibe-coding\doomscroller-live"
powershell -ExecutionPolicy Bypass -File scripts\deploy_site.ps1
```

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
