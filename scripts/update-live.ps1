# Update the live doomscroller app to the latest launch-branch code, then restart it. Run as Administrator:
#   powershell -ExecutionPolicy Bypass -File "D:\Sarthak\Coding\My Codes\Vibe-coding\doomscroller-live\update-live.ps1"
# It pulls origin/worktree-saas-launch (fast-forward only), stops the app, upgrades its Python packages, starts it,
# and checks it answers through Cloudflare.
$ErrorActionPreference = "Stop"
$Live = Split-Path -Parent $PSScriptRoot
$Auto = Join-Path $Live "edge-app\scripts\studio-autostart.ps1"
$me = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
if (-not $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw "Run this from an Administrator PowerShell." }

Write-Host "[1/4] Latest code" -ForegroundColor Cyan
# A site deploy from this folder rewrites edge\public; the committed copy comes back so the update fast-forwards.
git -C $Live checkout -- edge/public 2>$null
git -C $Live fetch origin worktree-saas-launch
git -C $Live merge --ff-only origin/worktree-saas-launch
if ($LASTEXITCODE -ne 0) { throw "Could not fast-forward the live folder. Nothing was changed." }
git -C $Live log --oneline -1

Write-Host "`n[backup] Database snapshot before anything changes" -ForegroundColor Cyan
# New code may add columns at startup (saas/db.py); a snapshot first makes any update reversible. --offsite also sends
# it, encrypted, to the website (saas/jobs/offsite.py). Exit 3 = the local copy is fine but the upload was not: warn
# and carry on, because an unreachable site must not block an update.
Push-Location $Live
$env:DOOMSCROLLER_ENV_FILE = ""
& (Join-Path $Live ".venv-saas\Scripts\python.exe") scripts\saas_manage.py backup --keep 10 --offsite
$backupCode = $LASTEXITCODE
Pop-Location
if ($backupCode -eq 3) { Write-Host "The off-site copy was not stored (see above). The local backup is fine; continuing." -ForegroundColor Yellow }
elseif ($backupCode -ne 0) { throw "The database backup failed, so nothing was updated." }

Write-Host "`n[2/4] Stopping the app" -ForegroundColor Cyan
& powershell -NoProfile -ExecutionPolicy Bypass -File $Auto stop

Write-Host "`n[3/4] Python packages" -ForegroundColor Cyan
& (Join-Path $Live ".venv-saas\Scripts\python.exe") -m pip install -q --disable-pip-version-check -r (Join-Path $Live "requirements-saas.txt")
$pipOk = ($LASTEXITCODE -eq 0)

Write-Host "`n[4/4] Starting the app" -ForegroundColor Cyan
& powershell -NoProfile -ExecutionPolicy Bypass -File $Auto start
if (-not $pipOk) { Write-Host "pip reported a problem (see above). The app was started anyway." -ForegroundColor Yellow }

$ok = $false
foreach ($i in 1..12) {
  # curl.exe (built into Windows 10+) returns the body of the app's normal 401 "sign in" answer; Invoke-WebRequest
  # throws on a 401 and its error object hid the body, which made a healthy app read as "not answering".
  $body = ""
  try { $body = (& curl.exe -s -m 20 "https://doomscroller-app.pages.dev/api/me") -join "" } catch {}
  if ($body -match "unauthenticated") { $ok = $true; break }
  Start-Sleep -Seconds 10
}
if ($ok) { Write-Host "`nLive and answering. Done." -ForegroundColor Green } else { Write-Host "`nNot answering yet. Run: $Auto status" -ForegroundColor Red }
