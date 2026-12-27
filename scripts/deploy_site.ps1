# Export the marketing site and deploy it to Cloudflare Pages (production).
# Every value below is public (it is printed on the website), so this file is safe to commit.
# Secrets (BACKUP_TOKEN; optional IP_HASH_SALT) live in Cloudflare, set with
#   cd edge; npx wrangler pages secret put <NAME> --project-name doomscroller-studio
# Usage (from the repo root):  powershell -ExecutionPolicy Bypass -File scripts\deploy_site.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

# Fail the deploy loudly if the site origin stops answering with the right project (#121). A wrong-project
# deploy once left the app origin serving the studio's files, redirecting every app path to itself.
function Assert-Status([string]$Url, [int]$Want) {
  $code = ""
  for ($i = 0; $i -lt 5; $i++) {
    $code = ((& curl.exe -s -o NUL -w "%{http_code}" --max-time 20 $Url) -join "").Trim()
    if ($LASTEXITCODE -eq 0 -and $code -eq "$Want") { return }
    Start-Sleep -Seconds 2
  }
  throw "deploy smoke failed: $Url answered $code, expected $Want"
}

$env:SAAS_ENV_FILE = ""
$env:SAAS_BRAND_NAME = "doomscroller"
$env:SAAS_PUBLIC_URL = "https://doomscroller-studio.pages.dev"
$env:SAAS_SUPPORT_EMAIL = "doomscroller.ops@proton.me"
$env:SAAS_OPERATOR_NAME = "Sarthak Parulekar"
$env:SAAS_OPERATOR_COUNTRY = "India"
$env:SAAS_OPERATOR_URL = "https://www.linkedin.com/in/sarthak-parulekar"  # the name links here wherever the site shows it
$env:SAAS_LEGAL_EFFECTIVE_DATE = "2 December 2026"  # posting to your accounts section (docs/saas/platform-approvals.md)
# The home page is direction E (a product page in D's dark look), approved by the owner on 2026-12-01. "d" brings back
# the MrBeast film page; "classic" brings back landing.html.
$env:SAAS_LANDING = "e"
# Every page is exported twice from the same catalog: in US dollars at its own path (every country, and an unknown
# one) and in rupees under /inr/, which edge/functions/_middleware.js serves to visitors in India (owner, 2026-12-04).
$env:SAAS_DEFAULT_CURRENCY = "USD"
# The Autopilot plan (Rs 999) is listed on the home page, /pricing and the app's billing, and sold, only once it can be
# bought: set "true" after its payment link is mapped (saas/web/policy.on_sale).
$env:SAAS_AUTOPILOT_ON_SALE = "false"
# Files go up in parts (saas/jobs/chunked.py), so Cloudflare's 100 MB request limit caps no file: the page quotes each
# plan's own cap under SAAS_MAX_UPLOAD_GB, the app's default 5 GB (docs/saas/go-live.md step 3).
$env:SAAS_MAX_UPLOAD_GB = "5"
# The app has its own origin, set in one place (edge-app\app-origin.json; docs/saas/go-live.md). The landing page's
# API and MCP examples name it, and the export points every link into the app (sign in, start, Google) at it.
$appProject = ([IO.File]::ReadAllText("$root\edge-app\app-origin.json") | ConvertFrom-Json).pages_project
$studioProject = "doomscroller-studio"  # this script deploys only the marketing site (edge/), never the app project
if ($appProject -ne "doomscroller-app") { throw "edge-app\app-origin.json names '$appProject'; expected doomscroller-app (docs/saas/go-live.md)" }
if ($appProject -eq $studioProject) {
  throw "Refusing to deploy: edge-app\app-origin.json names the studio project '$appProject' instead of the app"
}
$env:SAAS_APP_URL = "https://$appProject.pages.dev"
$env:SAAS_API_BASE_URL = "$env:SAAS_APP_URL/api/v1"
# Fill these in when you have them (empty = that script is left out of the pages).
$env:GA4_MEASUREMENT_ID = "G-DGES64SC1M"       # Google Analytics 4 (direct; GTM container GTM-W4Q688DF not used)
$env:CLARITY_PROJECT_ID = "zk56f31gue"         # Microsoft Clarity
$env:SAAS_TURNSTILE_SITE_KEY = "0x4AAAAAAGVf0nGY2QShsUK_"  # Cloudflare Turnstile (public site key; the secret lives in Cloudflare)
# Google Search Console, "URL prefix" property, "HTML tag" method: paste only the content="..." value.
$env:SAAS_GOOGLE_SITE_VERIFICATION = "pCas-aoLdpoks7V1Z8nkGpDl1DVfrvjf5oYqBFAwfsE,4De2f8d4EdF5ggTzff_vUCktYe9GNQ6whufcuBemfaQ"  # one per Search Console owner

& "$root\.venv-saas\Scripts\python.exe" scripts\saas_export_static.py
if ($LASTEXITCODE -ne 0) { throw "export failed" }

Set-Location "$root\edge"
npx --no-install wrangler pages deploy public --project-name $studioProject --branch main --commit-dirty=true
if ($LASTEXITCODE -ne 0) { throw "deploy failed" }

# Post-deploy smoke (#166/#121): the studio home and the app's liveness + signup pages must all answer 200. A studio
# deploy aimed at the wrong project once replaced the app origin with the marketing site.
Set-Location $root
Assert-Status "https://$studioProject.pages.dev/" 200
Assert-Status "$env:SAAS_APP_URL/healthz" 200
Assert-Status "$env:SAAS_APP_URL/signup" 200
Write-Host "deploy smoke ok: studio / and app /healthz, /signup answer 200"
