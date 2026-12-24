<#
.SYNOPSIS
  One command: start the WhatsApp bridge (saved session), wait until it is connected, then start the pilot.
.DESCRIPTION
  Refuses if STOP_BOT exists. Safe to run twice: running processes are recognised by state\pids.json
  plus an exact path/command check, never by a loose name pattern. Bridge binds 127.0.0.1 only,
  webhook variables removed. Logs: logs\bridge.log, logs\pilot.log. Also starts the control panel (start_panel.ps1, idempotent). Exit: 0 ok, 2 STOP_BOT,
  3 setup problem, 4 bridge not ready, 5 pilot failed, 6 another start/stop in progress.
.PARAMETER DryRun  Print the plan, start nothing, write nothing.
.PARAMETER WaitTimeoutSec  How long to wait for the bridge to be connected (default 180).
.PARAMETER NetWaitMinutes  Before starting the bridge, wait up to this long for the network (DNS + TCP to NetHost:NetPort;
  default 10, or boot.net_wait_min in config.local.json). If it never comes up, start anyway: the watchdog handles recovery.
  With -DryRun the wait only runs when this is given explicitly (tests).
.PARAMETER Repo    Override the repo root (used by tests).
#>
[CmdletBinding()]
param([switch]$DryRun, [int]$WaitTimeoutSec = 180, [string]$Repo = "", [string]$Python = "",
       [double]$NetWaitMinutes = 10, [string]$NetHost = "web.whatsapp.com", [int]$NetPort = 443)
$ErrorActionPreference = "Stop"
if (-not $Repo) { $Repo = Split-Path -Parent $PSScriptRoot }
. (Join-Path $PSScriptRoot "_boot_common.ps1")
$P = Get-BootPaths $Repo

# The control panel is not the bot: it is the tool that clears STOP_BOT, so it starts FIRST, before any refusal or exit
# below (STOP_BOT, bad config, bridge or pilot failing). start_panel.ps1 is idempotent and never blocks the bot.
if ($DryRun) { Write-Plan "start the control panel via start_panel.ps1 (first; idempotent; stop_all never stops it)" }
else {
    try {
        Invoke-PanelStart (Join-Path $PSScriptRoot "start_panel.ps1") $Python | ForEach-Object { Write-Log "$_" }
    } catch { Write-Log "panel not started: $($_.Exception.Message)" }
}
if (Test-Path -LiteralPath $P.Stop) { Write-Log "REFUSED: STOP_BOT exists. Delete it (Remove-Item STOP_BOT) to allow starting."; exit 2 }
try { $port = Get-BridgePort $P } catch { Write-Log "REFUSED: $($_.Exception.Message)"; exit 3 }
if (-not $Python) { $Python = Get-DefaultPython $P }

# Boot can run before the network is up (25 Nov: the bridge could not dial and the pilot never started).
if (-not $PSBoundParameters.ContainsKey('NetWaitMinutes')) {
    try { $cn = (Get-Content -LiteralPath $P.Cfg -Raw | ConvertFrom-Json).boot.net_wait_min; if ($null -ne $cn) { $NetWaitMinutes = [double]$cn } } catch { }
}
if ($DryRun -and -not $PSBoundParameters.ContainsKey('NetWaitMinutes')) {
    Write-Plan "wait for the network (DNS + TCP $NetHost`:$NetPort) up to $NetWaitMinutes min before the bridge; start anyway if it never comes up"
} elseif ($NetWaitMinutes -gt 0) {
    [void](Wait-Network $NetHost $NetPort $NetWaitMinutes)
}

$lock = $null
if (-not $DryRun) {
    $lock = Enter-BootLock $P
    if (-not $lock) { Write-Log "another start/stop is in progress; exiting"; exit 6 }
}
try {
    # STOP_BOT may have appeared while waiting for the network (or for the lock): honour it before starting anything
    if (Test-Path -LiteralPath $P.Stop) { Write-Log "REFUSED: STOP_BOT appeared while waiting. Not starting."; exit 2 }
    $ids = Read-Pids $P
    $bridgeUp = Test-BridgeAlive $P $ids.bridge
    if ($null -eq $bridgeUp) { Write-Log "bridge state unknown (the process query failed); starting nothing"; exit 6 }
    if ($bridgeUp) {
        Write-Log "bridge already running (pid $($ids.bridge)); not starting a second copy"
    } else {
        if ($ids.bridge) { Write-Log "recorded bridge pid $($ids.bridge) is not running (stale)" }
        if (-not $DryRun) { Remove-Item -LiteralPath $P.NeedsQr -ErrorAction SilentlyContinue }
        if (-not (Start-BridgeProc $P $port $WaitTimeoutSec -DryRun:$DryRun)) { exit 4 }
    }
    $ids = Read-Pids $P
    $pilotUp = Test-PilotAlive $P $ids.pilot
    if ($null -eq $pilotUp) { Write-Log "pilot state unknown (the process query failed); not starting another copy"; exit 6 }
    if ($pilotUp) {
        Write-Log "pilot already running (pid $($ids.pilot)); not starting a second copy"
    } else {
        if (-not (Start-PilotProc $P $Python -DryRun:$DryRun)) { exit 5 }
    }
    if ($DryRun) { Write-Plan "write PIDs to state\pids.json"; Write-Plan "nothing was started (dry run)" } else { Write-Log "all up" }
    Write-AutostartState
    exit 0
} finally {
    if ($lock) { $lock.ReleaseMutex(); $lock.Dispose() }
}
