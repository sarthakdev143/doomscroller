<#
.SYNOPSIS
  Guided, one-step-at-a-time setup of the edge Worker (docs/saas/go-live.md has the whole order; details in
  docs/saas/beta-edge.md).

.DESCRIPTION
  Every step says what it does and shows the exact command, then asks before running it. Answer anything but
  "y" to skip a step. Safe to run again: steps whose result is already in place say so.

  It works only on:
    edge-app\wrangler.toml      (fills in the D1 database id and the VPC service id)
    the SaaS env file           ($env:SAAS_ENV_FILE, default .env.saas at the repo root; never the owner's .env)
    the Cloudflare account      (new D1 database "doomscroller-relay", new VPC service, new Worker "doomscroller-app-edge",
                                 new Pages project named in edge-app\app-origin.json)

  The Worker has no public URL (workers_dev = false). Visitors, BMC and the laptop reach it only through the app's
  own Pages project (edge-app\pages, https://<pages_project>.pages.dev from edge-app\app-origin.json), whose APP
  service binding hands it every request; step 8 creates and deploys that project. This script never deploys the
  marketing site (edge\, https://doomscroller-studio.pages.dev) and never touches the site backup database
  "doomscroller-waitlist" (the backup store). Secrets are never printed; they reach wrangler through a temporary JSON file that is
  deleted straight after.

.PARAMETER ShowOnly
  Print every step and command without running anything.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File edge-app\scripts\setup.ps1 -ShowOnly
  powershell -ExecutionPolicy Bypass -File edge-app\scripts\setup.ps1
#>
[CmdletBinding()]
param([switch]$ShowOnly)

$ErrorActionPreference = "Stop"
$EdgeApp = Split-Path -Parent $PSScriptRoot
$Repo = Split-Path -Parent $EdgeApp
$Toml = Join-Path $EdgeApp "wrangler.toml"
$EnvName = if ($env:SAAS_ENV_FILE) { $env:SAAS_ENV_FILE } else { ".env.saas" }
$EnvSaas = if ([IO.Path]::IsPathRooted($EnvName)) { $EnvName } else { Join-Path $Repo $EnvName }
$Zero = "00000000-0000-0000-0000-000000000000"
$UuidRe = "[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
$Utf8 = New-Object System.Text.UTF8Encoding $false
# The app's own origin, from the one place it is set (edge-app\app-origin.json; edge-app\pages\wrangler.toml agrees).
$AppProject = ([IO.File]::ReadAllText((Join-Path $EdgeApp "app-origin.json")) | ConvertFrom-Json).pages_project
if ($AppProject -notmatch "^[a-z0-9][a-z0-9-]{0,56}[a-z0-9]$") { throw "edge-app\app-origin.json: not a Pages project name: $AppProject" }
$Public = "https://$AppProject.pages.dev"
$Site = "https://doomscroller-studio.pages.dev"      # the marketing site (edge\wrangler.toml PUBLIC_URL)

if ([IO.Path]::GetFileName($EnvSaas) -eq ".env") { throw "Refusing to use the owner's .env as the SaaS env file." }

# ---- helpers ---------------------------------------------------------------------------------------
function Write-Step([string]$Number, [string]$Title, [string]$What) {
  Write-Host ""
  Write-Host "== Step $Number. $Title" -ForegroundColor Cyan
  Write-Host $What
}

function Confirm-Run([string]$Command) {
  Write-Host "   > $Command" -ForegroundColor Yellow
  if ($ShowOnly) { return $false }
  return ((Read-Host "   Run it? [y/N]") -eq "y")
}

function Invoke-Native([string]$Exe, [string[]]$Arguments, [string]$Dir = $EdgeApp) {
  # Interactive: output goes straight to the console so wrangler's own prompts work.
  Push-Location $Dir
  try {
    & $Exe @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Exe $($Arguments -join ' ') failed (exit $LASTEXITCODE)" }
  } finally { Pop-Location }
}

function Invoke-Captured([string]$Exe, [string[]]$Arguments, [string]$Dir = $EdgeApp) {
  # For commands whose output carries an id we need. Not for anything that may prompt.
  Push-Location $Dir
  $previous = $ErrorActionPreference
  $ErrorActionPreference = "Continue"  # wrangler writes notices to stderr; that is not a failure
  try {
    $out = (& $Exe @Arguments 2>&1 | ForEach-Object { "$_" }) -join "`n"
    $code = $LASTEXITCODE
  } finally {
    $ErrorActionPreference = $previous
    Pop-Location
  }
  Write-Host $out
  if ($code -ne 0) { throw "$Exe $($Arguments -join ' ') failed (exit $code)" }
  return $out
}

# Pages gives a project a suffixed subdomain (<name>-xyz.pages.dev) when its name is taken, without failing. Then
# https://<name>.pages.dev, which everything else is configured with, belongs to someone else. So the address the
# project really got is read back, and nothing goes on unless it is exactly the configured one.
function Get-AppProject {
  # This account's Pages project named $AppProject, or $null. Run from edge-app\pages, which holds a Pages config.
  $out = Invoke-Captured "npx" @("wrangler", "pages", "project", "list", "--json") (Join-Path $EdgeApp "pages")
  $m = [regex]::Match($out, "(?s)\[\s*(\{.*\})?\s*\]")
  if (-not $m.Success) { throw "Could not read 'wrangler pages project list --json'." }
  $list = $m.Value | ConvertFrom-Json  # assigned first: Windows PowerShell passes a parsed array down a pipe as one object
  return $list | Where-Object { $_."Project Name" -eq $AppProject } | Select-Object -First 1
}

function Assert-AppHost([object]$Project = $null) {
  $project = if ($Project) { $Project } else { Get-AppProject }
  if (-not $project) { throw "This account has no Pages project named $AppProject yet: run step 1b." }
  $domains = @(("" + $project."Project Domains") -split ",\s*" | Where-Object { $_ })
  if ($domains -notcontains "$AppProject.pages.dev") {
    throw ("Cloudflare gave the project '$AppProject' the address $($domains -join ', '), not $AppProject.pages.dev: " +
      "that name is taken by someone else. Stop here. Delete the project (npx wrangler pages project delete $AppProject), " +
      "pick another name in edge-app\app-origin.json and edge-app\pages\wrangler.toml, and run this script again. " +
      "Going on would point SAAS_PUBLIC_URL, Google sign-in, BMC and the marketing site at a stranger's host.")
  }
  Write-Host "   $AppProject.pages.dev is this account's project." -ForegroundColor Green
}

function Get-TomlId([string]$Key) {
  $m = [regex]::Match([IO.File]::ReadAllText($Toml), "(?m)^\s*$Key\s*=\s*""([^""]*)""")
  if ($m.Success) { return $m.Groups[1].Value }
  return ""
}

function Set-TomlId([string]$Key, [string]$Value) {
  $text = [IO.File]::ReadAllText($Toml)
  $new = [regex]::Replace($text, "(?m)^(\s*$Key\s*=\s*"")$Zero("")", "`${1}$Value`${2}")
  if ($new -eq $text) { throw "Could not find a placeholder $Key in $Toml" }
  [IO.File]::WriteAllText($Toml, $new, $Utf8)
  Write-Host "   wrote $Key = $Value into edge-app\wrangler.toml" -ForegroundColor Green
}

function Get-EnvValue([string]$Name) {
  if (-not (Test-Path $EnvSaas)) { return "" }
  foreach ($line in [IO.File]::ReadAllLines($EnvSaas)) {
    if ($line -match "^\s*$Name\s*=\s*(.*)$") { return $Matches[1].Trim().Trim('"').Trim("'") }
  }
  return ""
}

function Add-EnvValue([string]$Name, [string]$Value, [switch]$Secret, [switch]$Replace) {
  $current = Get-EnvValue $Name
  if ($current) {
    if ($current -eq $Value) { Write-Host "   $Name already set"; return }
    if (-not $Replace) { Write-Warning "$Name is already set in $EnvName to something else; left as it is. Check it."; return }
    # -Replace: an address from the old workers.dev beta setup is rewritten to the public address.
    $lines = [IO.File]::ReadAllLines($EnvSaas) | ForEach-Object { if ($_ -match "^\s*$Name\s*=") { "$Name=$Value" } else { $_ } }
    [IO.File]::WriteAllText($EnvSaas, (($lines -join "`r`n") + "`r`n"), $Utf8)
    Write-Host "   changed $Name from $current to $Value in $EnvName" -ForegroundColor Green
    return
  }
  $prefix = ""
  if ((Test-Path $EnvSaas) -and (Get-Item $EnvSaas).Length -gt 0) {
    if (-not [IO.File]::ReadAllText($EnvSaas).EndsWith("`n")) { $prefix = "`r`n" }
  }
  [IO.File]::AppendAllText($EnvSaas, "$prefix$Name=$Value`r`n", $Utf8)
  if ($Secret) { Write-Host "   added $Name (value not shown) to $EnvName" -ForegroundColor Green }
  else { Write-Host "   added $Name=$Value to $EnvName" -ForegroundColor Green }
}

function New-HexSecret {
  $bytes = New-Object byte[] 32
  $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
  try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
  return (($bytes | ForEach-Object { $_.ToString("x2") }) -join "")
}

function Invoke-WithSecretsFile([hashtable]$Secrets, [scriptblock]$Action) {
  $tmp = Join-Path ([IO.Path]::GetTempPath()) ("doomscroller-edge-" + [guid]::NewGuid().ToString("N") + ".json")
  try {
    [IO.File]::WriteAllText($tmp, ($Secrets | ConvertTo-Json -Compress), $Utf8)
    & $Action $tmp
  } finally {
    if (Test-Path $tmp) { Remove-Item $tmp -Force }
  }
}

function Read-Secret([string]$Prompt) {
  $secure = Read-Host $Prompt -AsSecureString
  $ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
  try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr).Trim() }
  finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
}

Write-Host "Beta edge setup. Worker dir: $EdgeApp"
Write-Host "SaaS env file: $EnvSaas"
Write-Host "App origin: $Public. Nothing here deploys edge\ (the marketing site) or touches its backup database."
if ($ShowOnly) { Write-Host "-ShowOnly: printing steps, running nothing." -ForegroundColor Yellow }

# ---- 1. tools ------------------------------------------------------------------------------------
Write-Step "1" "Tools and login" "Installs wrangler + miniflare into edge-app\node_modules (pinned versions), runs the local tests, then signs wrangler in to your Cloudflare account (browser, once)."
if (Confirm-Run "npm install") { Invoke-Native "npm" @("install", "--no-audit", "--no-fund") }
if (Confirm-Run "npm test") { Invoke-Native "npm" @("test") }
if (Confirm-Run "npx wrangler login") { Invoke-Native "npx" @("wrangler", "login") }
if (Confirm-Run "npx wrangler whoami") { Invoke-Native "npx" @("wrangler", "whoami") }

# ---- 1b. claim the app's address ---------------------------------------------------------------------
Write-Step "1b" "Claim the app's address ($Public)" "Makes sure the Pages project '$AppProject' (name from edge-app\app-origin.json) is this account's and answers at exactly $Public. Already claimed with that address: nothing to do. Claimed with another address: stop. Not there yet: create it (run in edge-app\pages, whose functions\ folder keeps wrangler from turning the command into a Workers deploy), then check the address it really got."
if ($ShowOnly) {
  Write-Host "   > npx wrangler pages project list --json   (must list $AppProject.pages.dev for $AppProject)" -ForegroundColor Yellow
  Write-Host "   > npx wrangler pages project create $AppProject --production-branch main   (only if it is not listed)" -ForegroundColor Yellow
} else {
  $existing = Get-AppProject
  if ($existing) {
    Assert-AppHost $existing
    Write-Host "   Already claimed; nothing to create."
  } elseif (Confirm-Run "npx wrangler pages project create $AppProject --production-branch main   (in edge-app\pages)") {
    Invoke-Native "npx" @("wrangler", "pages", "project", "create", $AppProject, "--production-branch", "main") (Join-Path $EdgeApp "pages")
    Assert-AppHost
  } else {
    throw "The app's address is not claimed yet. Nothing below may use $Public until it is: run step 1b again."
  }
}

# ---- 2. laptop secrets ---------------------------------------------------------------------------
Write-Step "2" "Shared secrets" "Generates SAAS_EDGE_SECRET (the Worker signs every request with it) and SAAS_BMC_RELAY_TOKEN (the laptop's key to the relay), 64 random hex characters each, and appends them to $EnvName unless already set. Step 6 uploads the same values to the Worker."
if (Confirm-Run "append SAAS_EDGE_SECRET and SAAS_BMC_RELAY_TOKEN to $EnvName") {
  if (-not (Get-EnvValue "SAAS_EDGE_SECRET")) { Add-EnvValue "SAAS_EDGE_SECRET" (New-HexSecret) -Secret } else { Write-Host "   SAAS_EDGE_SECRET already set" }
  if (-not (Get-EnvValue "SAAS_BMC_RELAY_TOKEN")) { Add-EnvValue "SAAS_BMC_RELAY_TOKEN" (New-HexSecret) -Secret } else { Write-Host "   SAAS_BMC_RELAY_TOKEN already set" }
}

# ---- 3. D1 ---------------------------------------------------------------------------------------
Write-Step "3" "Relay database (D1)" "Creates a NEW D1 database 'doomscroller-relay' (never the site backup one), writes its id into wrangler.toml, then creates the bmc_events table from edge-app\migrations."
if ((Get-TomlId "database_id") -eq $Zero) {
  if (Confirm-Run "npx wrangler d1 create doomscroller-relay") {
    $out = Invoke-Captured "npx" @("wrangler", "d1", "create", "doomscroller-relay")
    $m = [regex]::Match($out, "database_id[""']?\s*[:=]\s*[""']($UuidRe)")
    if (-not $m.Success) { $m = [regex]::Match($out, $UuidRe) }
    $id = if ($m.Success) { $m.Groups[$m.Groups.Count - 1].Value } else { Read-Host "   Paste the database_id it printed" }
    if ($id -notmatch "^$UuidRe$") { throw "Not a database id: $id" }
    Set-TomlId "database_id" $id
  }
} else { Write-Host "   wrangler.toml already has a database_id ($(Get-TomlId 'database_id'))." }
if (Confirm-Run "npx wrangler d1 migrations apply DB --remote") { Invoke-Native "npx" @("wrangler", "d1", "migrations", "apply", "DB", "--remote") }

# ---- 4. tunnel + VPC service ---------------------------------------------------------------------
Write-Step "4" "Tunnel and VPC service" @"
4a. Install cloudflared 2025.7.0 or later (it does not update itself on Windows):
    https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.msi
    The firewall must allow outbound UDP 7844 (QUIC).
4b. Cloudflare dashboard -> Workers VPC -> Tunnels -> Create. Name it doomscroller-laptop and save.
    Copy the token from the install command it shows, then in an ADMINISTRATOR Command Prompt run:
        cloudflared.exe service install <TUNNEL_TOKEN>
    Wait for the tunnel to show Healthy, then copy its Tunnel ID. No public hostname or domain is needed.
4c. This script then registers the laptop app (127.0.0.1:8700, plain HTTP over loopback) as a VPC service
    and writes the service id into wrangler.toml. --ipv4 127.0.0.1 is untested on Cloudflare: if
    'npx wrangler tail' later shows destination_ip_prohibited, see docs\saas\beta-edge.md step 4c for the
    --hostname localhost alternative.
"@
if ((Get-TomlId "service_id") -eq $Zero) {
  if (-not $ShowOnly) { $tunnel = (Read-Host "   Tunnel ID (Enter to skip this step)").Trim() } else { $tunnel = "<TUNNEL_ID>" }
  if ($tunnel) {
    if (-not $ShowOnly -and $tunnel -notmatch "^$UuidRe$") { throw "Not a tunnel id: $tunnel" }
    $vpcArgs = @("wrangler", "vpc", "service", "create", "doomscroller-laptop", "--type", "http", "--tunnel-id", $tunnel,
                 "--ipv4", "127.0.0.1", "--http-port", "8700")
    if (Confirm-Run ("npx " + ($vpcArgs -join " "))) {
      $out = Invoke-Captured "npx" $vpcArgs
      $ids = [regex]::Matches($out, $UuidRe) | ForEach-Object { $_.Value } | Where-Object { $_ -ne $tunnel } | Select-Object -Unique
      $id = if (@($ids).Count -eq 1) { @($ids)[0] } else { Read-Host "   Paste the VPC service id it printed" }
      if ($id -notmatch "^$UuidRe$") { throw "Not a service id: $id" }
      Set-TomlId "service_id" $id
    }
  }
} else { Write-Host "   wrangler.toml already has a VPC service_id ($(Get-TomlId 'service_id'))." }

# ---- 5. check ------------------------------------------------------------------------------------
Write-Step "5" "Check before deploying" "Runs the tests and a dry-run bundle (uploads nothing). The dry run must list env.STUDIO as a VPC Service with your service id and env.DB (doomscroller-relay)."
if (Confirm-Run "npm test") { Invoke-Native "npm" @("test") }
if (Confirm-Run "npx wrangler deploy --dry-run --outdir .wrangler\dry-run") { Invoke-Native "npx" @("wrangler", "deploy", "--dry-run", "--outdir", ".wrangler\dry-run") }

# ---- 6. deploy -----------------------------------------------------------------------------------
Write-Step "6" "Deploy the Worker with its secrets" "Uploads Worker 'doomscroller-app-edge' with EDGE_SECRET and RELAY_TOKEN taken from $EnvName (through a temporary file, deleted afterwards). It gets no public URL (workers_dev = false), so nobody can reach it until the app's Pages project is deployed with its APP binding (step 8). /webhooks/bmc answers 503 until step 9."
if ((Get-TomlId "service_id") -eq $Zero -or (Get-TomlId "database_id") -eq $Zero) {
  Write-Warning "wrangler.toml still has a placeholder id: finish steps 3 and 4 first."
} elseif (Confirm-Run "npx wrangler deploy --secrets-file <temporary file>") {
  $edge = Get-EnvValue "SAAS_EDGE_SECRET"
  $token = Get-EnvValue "SAAS_BMC_RELAY_TOKEN"
  if ($edge.Length -lt 32 -or $token.Length -lt 32) { throw "SAAS_EDGE_SECRET and SAAS_BMC_RELAY_TOKEN must be set (32+ characters) in ${EnvName}: run step 2." }
  Invoke-WithSecretsFile @{ EDGE_SECRET = $edge; RELAY_TOKEN = $token } { param($file) Invoke-Native "npx" @("wrangler", "deploy", "--secrets-file", $file) }
}

# ---- 7. laptop env -------------------------------------------------------------------------------
Write-Step "7" "Point the laptop app at the public address" "Sets SAAS_TRUST_PROXY=edge, SAAS_PUBLIC_URL and SAAS_BMC_RELAY_URL (= $Public, the app origin; an older workers.dev or doomscroller-studio value is replaced), SAAS_SITE_URL (= $Site, the marketing site) and SAAS_MAX_UPLOAD_MB=95 (Cloudflare's free plan refuses request bodies over 100 MB, so one request stays under it; bigger files go up in 50 MB parts, up to SAAS_MAX_UPLOAD_GB) in $EnvName. Restart scripts\saas_serve.py afterwards (go-live.md step 3 has the start-at-boot task). From then on the app answers only through $Public, /admin included. Done before step 8, so the app is never public outside edge mode."
if (Confirm-Run "set the five settings in $EnvName") {
  Add-EnvValue "SAAS_TRUST_PROXY" "edge"
  Add-EnvValue "SAAS_PUBLIC_URL" $Public -Replace
  Add-EnvValue "SAAS_BMC_RELAY_URL" $Public -Replace
  Add-EnvValue "SAAS_SITE_URL" $Site -Replace
  Add-EnvValue "SAAS_MAX_UPLOAD_MB" "95"
}

# ---- 8. the app's Pages project ------------------------------------------------------------------------
Write-Step "8" "Deploy the app's Pages project ($AppProject)" "Checks again that the project claimed in step 1b answers at $Public, then deploys edge-app\pages: one Function that hands every request on $Public to the Worker over its APP binding. No files, no third-party scripts."
if (-not $ShowOnly) { Assert-AppHost }
if (Confirm-Run "npx wrangler pages deploy public --project-name $AppProject --branch main   (in edge-app\pages)") {
  Invoke-Native "npx" @("wrangler", "pages", "deploy", "public", "--project-name", $AppProject, "--branch", "main") (Join-Path $EdgeApp "pages")
}
Write-Host "   Then: Google sign-in on $Public (go-live.md step 9). The marketing site (go-live.md steps 10 and 11) is deployed separately."

# ---- 9. BMC --------------------------------------------------------------------------------------
$hookUrl = "$Public/webhooks/bmc"
Write-Step "9" "Buy Me a Coffee webhook" @"
In Buy Me a Coffee, add a webhook:
    URL:    $hookUrl
    Events: membership.*, extra_purchase.*, donation.*
Copy its Signing Secret, then paste it below. This uploads it to the Worker as BMC_WEBHOOK_SECRET and adds
SAAS_BMC_WEBHOOK_SECRET to $EnvName (the two must be equal). Do this right after creating the webhook:
BMC disables a webhook after 10 failed deliveries in a row.
"@
if (Confirm-Run "npx wrangler secret bulk <temporary file with BMC_WEBHOOK_SECRET>") {
  $bmc = Read-Secret "   BMC Signing Secret (input hidden)"
  if (-not $bmc) { throw "Empty secret." }
  Invoke-WithSecretsFile @{ BMC_WEBHOOK_SECRET = $bmc } { param($file) Invoke-Native "npx" @("wrangler", "secret", "bulk", $file) }
  Add-EnvValue "SAAS_BMC_WEBHOOK_SECRET" $bmc -Secret
  Write-Host "   Restart scripts\saas_serve.py, then use 'Send test event' in BMC (it is stored, pulled, and acked as ignored)."
}

# ---- 10. verify ----------------------------------------------------------------------------------
$base = $Public
Write-Step "10" "Verify (read-only)" @"
    curl.exe -s -o NUL -w "%{http_code}\n" $base/login        200 with the laptop on, 503 with it off
    curl.exe -s $base/api/me                                  the app's 401 JSON (400 bad_client: see go-live.md)
    curl.exe -s -H "Authorization: Bearer <SAAS_BMC_RELAY_TOKEN>" $base/_relay/bmc/events
    npx wrangler d1 execute DB --remote --command "SELECT seq, type, live_mode, result, failures, last_error FROM bmc_events ORDER BY seq DESC LIMIT 10"
    npx wrangler tail
    (repo root) .venv-saas\Scripts\python.exe -m saas.billing.bmc_relay --once
"@
Write-Host ""
Write-Host "Done. Order and rollback: docs\saas\go-live.md; details: docs\saas\beta-edge.md" -ForegroundColor Green
