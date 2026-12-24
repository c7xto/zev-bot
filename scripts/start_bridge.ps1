<#
.SYNOPSIS
  Build the pinned upstream whatsapp-bridge into bin\ and run it bound to 127.0.0.1 only.

.DESCRIPTION
  Upstream binds 0.0.0.0 by default and has no auth (the patched build adds a token: zevbot_auth.go). This script always sets
  WA_BRIDGE_BIND=127.0.0.1, removes WHATSAPP_WEBHOOK_URL / WHATSAPP_WEBHOOK_SECRET, and refuses to
  start if the bind or the configured host is anything else. The bridge runs with working directory
  bridge_data\ (gitignored), so its session (store\whatsapp.db), message db and qr.png live there.
  The REST API (port from config.local.json bridge.port) only comes up AFTER pairing succeeds.

  Builds only through scripts\build_bridge_patched.ps1 (newer whatsmeow + logout marker) and refuses a
  binary without the Zev Bot patch id, so no path can run an unpatched bridge (docs\WATCHDOG.md).

.PARAMETER BuildOnly  Build bin\whatsapp-bridge.exe (patched) and exit.
.PARAMETER NoBuild    Skip the build and start the existing binary (refused if it is unpatched).
#>
[CmdletBinding()]
param(
    [string]$Bind = "127.0.0.1",
    [switch]$BuildOnly,
    [switch]$NoBuild,
    [string]$Repo = ""
)
$ErrorActionPreference = "Stop"

if (-not $Repo) { $Repo = Split-Path -Parent $PSScriptRoot }
$Bin  = Join-Path $Repo "bin"
$Exe  = Join-Path $Bin "whatsapp-bridge.exe"
$Data = Join-Path $Repo "bridge_data"
$Cfg  = Join-Path $Repo "config.local.json"

function Refuse([string]$Why, [int]$Code = 2) {
    Write-Host "REFUSED: $Why" -ForegroundColor Red
    exit $Code
}

if ($Bind -ne "127.0.0.1") { Refuse "bind must be 127.0.0.1 (the bridge API has no auth)" }
if (-not (Test-Path $Cfg)) { Refuse "config.local.json not found (copy config.example.json)" }
$conf = Get-Content $Cfg -Raw | ConvertFrom-Json
if ([string]$conf.bridge.host -ne "127.0.0.1") { Refuse "config bridge.host must be 127.0.0.1" }
$port = 0
if (-not [int]::TryParse([string]$conf.bridge.port, [ref]$port) -or $port -lt 1 -or $port -gt 65535) {
    Refuse "config bridge.port is not a valid port"
}

. (Join-Path $PSScriptRoot "_boot_common.ps1")
if (-not $NoBuild) {
    # The ONLY build path: the patched build (newer whatsmeow + the logout marker). A plain build of the
    # submodule would never write or clear bridge_data\store\LOGGED_OUT (stale marker -> false "QR needed").
    New-Item -ItemType Directory -Force -Path $Bin | Out-Null
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "build_bridge_patched.ps1") -Exe $Exe
    if ($LASTEXITCODE -ne 0) { Refuse "patched bridge build failed (exit $LASTEXITCODE); not starting" 4 }
}
if (-not (Test-Path $Exe)) { Refuse "bin\whatsapp-bridge.exe missing; run without -NoBuild" }
if (-not (Test-BridgePatched $Exe)) { Refuse "bin\whatsapp-bridge.exe is an UNPATCHED build (no logout marker); run without -NoBuild" 6 }
if ($BuildOnly) { exit 0 }

# A logout marker left over while whatsmeow's store still holds the paired device is stale: clear it (and
# state\needs_qr). The patched bridge does the same at startup; this covers the time before it gets there.
$py = Get-DefaultPython (Get-BootPaths $Repo)
Push-Location $Repo
try { & $py -m zevbot.watchdog --repo $Repo --clear-stale-marker } catch { Write-Host "stale-marker check skipped: $($_.Exception.Message)" } finally { Pop-Location }

# Child environment: loopback bind always, no webhook, no message bodies in logs.
$env:WA_BRIDGE_BIND = "127.0.0.1"
$env:WHATSAPP_BRIDGE_PORT = "$port"
foreach ($v in @("WHATSAPP_WEBHOOK_URL", "WHATSAPP_WEBHOOK_SECRET", "BRIDGE_LOG_MESSAGES")) {
    Remove-Item "Env:$v" -ErrorAction SilentlyContinue
}
if ($env:WA_BRIDGE_BIND -ne "127.0.0.1") { Refuse "WA_BRIDGE_BIND is not 127.0.0.1" }
if ($env:WHATSAPP_WEBHOOK_URL) { Refuse "WHATSAPP_WEBHOOK_URL is still set" }

$listening = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
if ($listening) { Refuse "port $port is already in use" }

New-Item -ItemType Directory -Force -Path (Join-Path $Data "store") | Out-Null
Write-Host "starting bridge: bind 127.0.0.1:$port, workdir bridge_data\ (Ctrl+C to stop)"
Write-Host "first run: scan the QR shown below (or open bridge_data\store\qr.png) within 3 minutes"
$proc = Start-Process -FilePath $Exe -WorkingDirectory $Data -NoNewWindow -PassThru

# The REST API listens only after pairing. Once it does, confirm it listens on 127.0.0.1 ONLY.
$checked = $false
try {
    while (-not $proc.HasExited) {
        $listen = @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)
        if ($listen.Count -gt 0 -and -not $checked) {
            $bad = @($listen | Where-Object { $_.LocalAddress -ne "127.0.0.1" })
            if ($bad.Count -gt 0) {
                Stop-Process -Id $proc.Id -Force
                Refuse "port $port is listening on a non-loopback address; bridge stopped" 5
            }
            Write-Host "bind check OK: port $port listens on 127.0.0.1 only" -ForegroundColor Green
            $checked = $true
        }
        Start-Sleep -Seconds 2
    }
} finally {
    if (-not $proc.HasExited) { Stop-Process -Id $proc.Id -Force }
}
Write-Host "bridge exited (code $($proc.ExitCode))"
