# Connect the website's waitlist to the app's admin panel (saas/waitlist/edge_sync.py), once.
#
#   powershell -ExecutionPolicy Bypass -File scripts\waitlist_sync_setup.ps1 [-EnvFile <path to .env.saas>] [-NoDeploy]
#
# Run it from a checkout that already has this code (the live folder after update-live.ps1), in normal PowerShell.
# What it does:
#   1. makes a random 64-hex-character token here, on this machine;
#   2. stores it in Cloudflare as the website's WAITLIST_SYNC_TOKEN secret (wrangler pages secret bulk, from a
#      temporary file that is deleted straight after);
#   3. writes SAAS_WAITLIST_SYNC_URL and SAAS_WAITLIST_SYNC_TOKEN into the app's .env.saas (other lines untouched);
#   4. redeploys the website (scripts\deploy_site.ps1), because a Pages secret only applies from the next deploy, and
#      that deploy also switches the old password-protected /waitlist-admin/ dashboard OFF (wrangler.toml
#      WAITLIST_ADMIN_ENABLED = "false");
#   5. puts edge\public back as committed (git checkout -- edge/public), and checks the result.
# The token is never printed. Running it again makes a new token and replaces both copies.
# Afterwards restart the app (Admin PowerShell: edge-app\scripts\studio-autostart.ps1 restart) so it reads .env.saas.
param(
  [string]$EnvFile = "D:\Sarthak\Coding\My Codes\Vibe-coding\doomscroller-live\.env.saas",
  [switch]$NoDeploy
)
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
$root = Split-Path -Parent $PSScriptRoot
$edge = Join-Path $root "edge"
$project = "doomscroller-studio"
$site = "https://$project.pages.dev"
$syncUrl = "$site/api/waitlist/sync"
$utf8 = New-Object System.Text.UTF8Encoding($false)  # no BOM: a BOM would corrupt the first key of either file

# ---- preflight: change nothing until everything needed is here -------------------------------------------------
$missing = @()
if (-not (Test-Path (Join-Path $edge "functions\api\waitlist\sync.js"))) { $missing += "edge\functions\api\waitlist\sync.js (this checkout predates the sync: update it first)" }
if (-not (Test-Path (Join-Path $edge "node_modules\wrangler\bin\wrangler.js"))) { $missing += "edge\node_modules\wrangler (run: cd edge; npm ci)" }
if (-not $NoDeploy -and -not (Test-Path (Join-Path $root ".venv-saas\Scripts\python.exe"))) { $missing += ".venv-saas (deploy_site.ps1 needs it)" }
if (-not (Test-Path -LiteralPath $EnvFile -PathType Leaf)) { $missing += "the app's env file $EnvFile (pass -EnvFile <path>)" }
elseif ((Split-Path -Leaf $EnvFile) -ieq ".env") { $missing += "the app's own env file (.env.saas), not the owner's .env: $EnvFile" }
if (-not (Select-String -LiteralPath (Join-Path $edge "wrangler.toml") -Pattern '^\s*WAITLIST_ADMIN_ENABLED\s*=\s*"false"' -Quiet)) {
  $missing += 'edge\wrangler.toml with WAITLIST_ADMIN_ENABLED = "false"'
}
if ($missing.Count) {
  Write-Host "Nothing was changed. Missing:" -ForegroundColor Red
  $missing | ForEach-Object { Write-Host "  - $_" -ForegroundColor Red }
  exit 1
}

# ---- 1. the token ------------------------------------------------------------------------------------------------
$bytes = New-Object byte[] 32
$rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
$rng.GetBytes($bytes)
$rng.Dispose()
$token = -join ($bytes | ForEach-Object { $_.ToString("x2") })
if ($token.Length -ne 64) { throw "token generation failed" }

# ---- 2. the website's secret -------------------------------------------------------------------------------------
Write-Host "[1/4] Storing the sync token as the website's WAITLIST_SYNC_TOKEN secret" -ForegroundColor Cyan
$tmp = Join-Path ([IO.Path]::GetTempPath()) ("wlsync-" + [guid]::NewGuid().ToString("N") + ".json")
try {
  [IO.File]::WriteAllText($tmp, "{`"WAITLIST_SYNC_TOKEN`":`"$token`"}", $utf8)
  Push-Location $edge
  try {
    npx --no-install wrangler pages secret bulk $tmp --project-name $project
    $code = $LASTEXITCODE
  } finally {
    Pop-Location
  }
} finally {
  if (Test-Path -LiteralPath $tmp) { Remove-Item -LiteralPath $tmp -Force }
}
if ($code -ne 0) { throw "wrangler could not set the secret (exit $code). Nothing else was changed; is wrangler logged in (npx wrangler login)?" }

# ---- 3. the app's .env.saas --------------------------------------------------------------------------------------
Write-Host "[2/4] Writing SAAS_WAITLIST_SYNC_URL and SAAS_WAITLIST_SYNC_TOKEN into $EnvFile" -ForegroundColor Cyan
$text = [IO.File]::ReadAllText($EnvFile)
if ($text.Length -gt 0 -and $text[0] -eq [char]0xFEFF) { $text = $text.Substring(1) }
$nl = if ($text -match "`r`n") { "`r`n" } else { "`n" }
$kept = @($text -split "\r?\n" | Where-Object { $_ -notmatch '^\s*(export\s+)?SAAS_WAITLIST_SYNC_(URL|TOKEN)\s*=' })
while ($kept.Count -gt 0 -and $kept[-1] -eq "") { $kept = @($kept | Select-Object -First ($kept.Count - 1)) }
$kept += "# The website's waitlist syncs into the admin panel (scripts/waitlist_sync_setup.ps1 wrote these two)."
$kept += "SAAS_WAITLIST_SYNC_URL=$syncUrl"
$kept += "SAAS_WAITLIST_SYNC_TOKEN=$token"
$out = ($kept -join $nl) + $nl
$envTmp = "$EnvFile.wlsync-tmp"
[IO.File]::WriteAllText($envTmp, $out, $utf8)
Move-Item -LiteralPath $envTmp -Destination $EnvFile -Force
$out = $null; $text = $null; $kept = $null

# ---- 4. redeploy the website (the secret applies from this deploy; the dashboard goes off) ------------------------
if ($NoDeploy) {
  Write-Host "[3/4] Skipped the deploy (-NoDeploy). Run scripts\deploy_site.ps1 before the sync can work." -ForegroundColor Yellow
} else {
  Write-Host "[3/4] Redeploying the website" -ForegroundColor Cyan
  & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $root "scripts\deploy_site.ps1")
  $deployCode = $LASTEXITCODE
  git -C $root checkout -- edge/public
  if ($deployCode -ne 0) {
    throw "The deploy failed (exit $deployCode). The secret and .env.saas are set; run scripts\deploy_site.ps1 again, then restart the app."
  }
}

# ---- 5. check -----------------------------------------------------------------------------------------------------
Write-Host "[4/4] Checking the website" -ForegroundColor Cyan
function Get-Status([string]$url, [hashtable]$headers) {
  try {
    $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 20 -MaximumRedirection 0 -Uri $url -Headers $headers
    return [int]$r.StatusCode
  } catch {
    if ($_.Exception.Response) { return [int]$_.Exception.Response.StatusCode }
    return 0
  }
}
if (-not $NoDeploy) {
  $syncStatus = 0
  foreach ($i in 1..6) {
    $syncStatus = Get-Status "$($syncUrl)?limit=1" @{ Authorization = "Bearer $token" }
    if ($syncStatus -eq 200) { break }
    Start-Sleep -Seconds 10
  }
  $dashStatus = Get-Status "$site/waitlist-admin/" @{}
  if ($syncStatus -eq 200) { Write-Host "  sync endpoint answers the app's token: OK" -ForegroundColor Green }
  else { Write-Host "  sync endpoint answered $syncStatus (expected 200). Wait a minute and open the app's admin waitlist page." -ForegroundColor Yellow }
  if ($dashStatus -eq 404) { Write-Host "  the old /waitlist-admin/ dashboard is OFF (404): no website password any more" -ForegroundColor Green }
  else { Write-Host "  /waitlist-admin/ answered $dashStatus (expected 404 once the new deploy is live)" -ForegroundColor Yellow }
}
$token = $null

Write-Host ""
Write-Host "Done. The website's password-protected waitlist dashboard is switched off; the waitlist lives in the app's" -ForegroundColor Green
Write-Host "admin panel (https://doomscroller-app.pages.dev/admin/waitlist), which pulls new sign-ups every 5 minutes." -ForegroundColor Green
Write-Host "Last step, in Admin PowerShell, so the app reads the new settings:"
Write-Host "  powershell -ExecutionPolicy Bypass -File `"$root\edge-app\scripts\studio-autostart.ps1`" restart"
