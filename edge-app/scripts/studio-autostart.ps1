<#
.SYNOPSIS
  Start the product app (scripts\saas_serve.py, 127.0.0.1:8700) when Windows boots, and restart it if it stops.

.DESCRIPTION
  install registers one Scheduled Task, "doomscroller-studio-app":
    * trigger 1: at startup (1 minute delay), before anyone signs in, so a reboot (Windows Update at night)
      brings the studio back on its own. -AtLogOn uses "when I sign in" instead.
    * trigger 2: every 5 minutes, a watchdog. The task allows one instance, so while the app it started is
      running the watchdog does nothing; after a crash it starts it again. (An app you started by hand in a
      console is not the task's: stop it before install, or the task's copy cannot bind port 8700.)
    * runs as you (S4U: no password is stored; the task cannot open network shares, which the app never needs),
      from the repo root, output appended to logs\saas_serve.log through rotate_log.py (rotated at 10 MB,
      saas_serve.log.1 to .5 kept).
  The cloudflared tunnel is a Windows service already (go-live.md step 4); this covers the app.

  status   is the task installed, and does 127.0.0.1:8700 answer 403 edge_only (up, edge mode)?
  restart  ends the task's app and its job workers and starts it again (after editing .env.saas or new code).
  stop     turns the task off, so the watchdog stays quiet, and ends the app: the studio is offline on purpose.
  start    turns the task back on and starts the app.
  Ending the app is a hard stop (taskkill /T /F), like a power cut; queued jobs survive in the database.
  install and uninstall need an Administrator PowerShell (a startup trigger is a machine-wide setting); the
  others may too, depending on who installed the task.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File edge-app\scripts\studio-autostart.ps1 install
  powershell -ExecutionPolicy Bypass -File edge-app\scripts\studio-autostart.ps1 status
  powershell -ExecutionPolicy Bypass -File edge-app\scripts\studio-autostart.ps1 restart
  powershell -ExecutionPolicy Bypass -File edge-app\scripts\studio-autostart.ps1 stop
  powershell -ExecutionPolicy Bypass -File edge-app\scripts\studio-autostart.ps1 uninstall
#>
[CmdletBinding()]
param(
  [ValidateSet("install", "uninstall", "status", "start", "stop", "restart")][string]$Action = "status",
  [switch]$AtLogOn
)

$ErrorActionPreference = "Stop"
$TaskName = "doomscroller-studio-app"
$Repo = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$Python = Join-Path $Repo ".venv-saas\Scripts\python.exe"
$Serve = Join-Path $Repo "scripts\saas_serve.py"
$Rotate = Join-Path $PSScriptRoot "rotate_log.py"
$LogDir = Join-Path $Repo "logs"
$Log = Join-Path $LogDir "saas_serve.log"

function Test-Admin {
  $id = [Security.Principal.WindowsIdentity]::GetCurrent()
  return (New-Object Security.Principal.WindowsPrincipal $id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-Task { Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue }

function Assert-Task {
  if (-not (Get-Task)) { throw "Task '$TaskName' is not installed: run install first." }
}

function Show-Status {
  $task = Get-Task
  if (-not $task) { Write-Host "Task '$TaskName' is not installed." }
  else {
    $info = Get-ScheduledTaskInfo -TaskName $TaskName
    Write-Host "Task '$TaskName': $($task.State); last run $($info.LastRunTime), result $($info.LastTaskResult); next $($info.NextRunTime)"
  }
  # In edge mode the app refuses direct requests with 403 edge_only: that answer means it is up and locked down.
  $code = & curl.exe -s -o NUL -w "%{http_code}" --max-time 5 "http://127.0.0.1:8700/api/me"
  switch ($code) {
    "403" { Write-Host "App: up on 127.0.0.1:8700, edge mode (403 edge_only to direct requests)." -ForegroundColor Green }
    "000" { Write-Host "App: not answering on 127.0.0.1:8700 (it takes ~30 s to start). Last log lines:" -ForegroundColor Yellow
            if (Test-Path $Log) { Get-Content $Log -Tail 15 } }
    default { Write-Host "App: answered $code on 127.0.0.1:8700. Expected 403 in edge mode: check SAAS_TRUST_PROXY=edge in .env.saas." -ForegroundColor Yellow }
  }
}

# The app this repo runs: python processes whose command line names this repo's scripts\saas_serve.py.
function Stop-App {
  # End the task's own instance first (cmd and its pipe into rotate_log.py). Killing only the server left that
  # instance alive, so the task stayed "Running": Start-ScheduledTask and the 5-minute watchdog were then ignored
  # (MultipleInstances IgnoreNew) and the app never came back (2026-11-30).
  Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
  $procs = @(Get-CimInstance Win32_Process -Filter "Name = 'python.exe'" |
    Where-Object { $_.CommandLine -and ($_.CommandLine.Contains($Serve) -or $_.CommandLine.Contains($Rotate)) })
  $previous = $ErrorActionPreference
  $ErrorActionPreference = "Continue"  # taskkill's stderr (a pid already gone with its parent) is not a failure
  try {
    foreach ($proc in $procs) {
      & taskkill.exe /PID $proc.ProcessId /T /F 2>&1 | Out-Null  # /T: the job workers it started go too
    }
  } finally { $ErrorActionPreference = $previous }
  if ($procs.Count) { Write-Host "Stopped saas_serve.py and its workers." } else { Write-Host "saas_serve.py was not running." }
}

function Start-Task {
  Start-ScheduledTask -TaskName $TaskName
  Write-Host "Started '$TaskName'. Log: $Log" -ForegroundColor Green
  Start-Sleep -Seconds 30  # the app takes ~25 s to import on a laptop
  Show-Status
}

switch ($Action) {
  "status" { Show-Status }

  "restart" { Assert-Task; Stop-App; Start-Sleep -Seconds 2; Start-Task }

  "stop" {
    Assert-Task
    Disable-ScheduledTask -TaskName $TaskName | Out-Null
    Stop-App
    Write-Host "Task '$TaskName' is off until 'start' (also across reboots). Visitors see the offline page."
  }

  "start" { Assert-Task; Enable-ScheduledTask -TaskName $TaskName | Out-Null; Start-Task }

  "uninstall" {
    if (Get-Task) {
      Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
      Stop-App
      Write-Host "Removed '$TaskName'. Run the app by hand from now on: .venv-saas\Scripts\python.exe scripts\saas_serve.py"
    } else { Write-Host "Task '$TaskName' is not installed." }
  }

  "install" {
    if (-not (Test-Path $Python)) { throw "No SaaS venv at $Python (python -m venv .venv-saas; pip install -r requirements-saas.txt)." }
    if (-not (Test-Path $Rotate)) { throw "Missing $Rotate (it rotates the log)." }
    if (-not (Test-Admin)) { throw "Run this from an Administrator PowerShell." }
    New-Item -ItemType Directory -Force $LogDir | Out-Null
    # cmd strips the outer quotes and keeps the inner ones, so paths with spaces survive; -u keeps the log live.
    # The output goes through rotate_log.py: the log turns over at 10 MB and the last 5 are kept.
    $arg = "/d /c `"`"$Python`" -u `"$Serve`" 2>&1 | `"$Python`" -u `"$Rotate`" `"$Log`" --max-mb 10 --keep 5`""
    $taskAction = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\cmd.exe" -Argument $arg -WorkingDirectory $Repo
    if ($AtLogOn) {
      $boot = New-ScheduledTaskTrigger -AtLogOn -User "$env:USERDOMAIN\$env:USERNAME"
      $principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
    } else {
      $boot = New-ScheduledTaskTrigger -AtStartup
      $principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType S4U -RunLevel Limited
    }
    $boot.Delay = "PT1M"
    $watchdog = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(5) -RepetitionInterval (New-TimeSpan -Minutes 5) `
      -RepetitionDuration (New-TimeSpan -Days 3650)
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
      -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskName $TaskName -Description "doomscroller product app (saas_serve.py) at boot, with a 5-minute watchdog" `
      -Action $taskAction -Trigger @($boot, $watchdog) -Principal $principal -Settings $settings -Force | Out-Null
    Write-Host "Installed '$TaskName' ($(if ($AtLogOn) { 'at sign-in' } else { 'at startup' }), watchdog every 5 minutes)."
    Start-Task
  }
}
