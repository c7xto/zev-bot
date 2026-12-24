<#
.SYNOPSIS
  Stop the pilot, then the bridge, using the exact PIDs in state\pids.json (path/command verified).
.DESCRIPTION
  Never stops the control panel (it must stay up to restart the bot); its PID entry is kept. Creates nothing (no STOP_BOT). Graceful first (Ctrl+C to the hidden console, 20 s). If a process is
  still alive it is left running and reported, unless -Hard is given (then killed with its children).
  To keep the watchdog from restarting things afterwards, also create STOP_BOT yourself.
#>
[CmdletBinding()]
param([switch]$Hard, [switch]$DryRun, [string]$Repo = "")
$ErrorActionPreference = "Stop"
if (-not $Repo) { $Repo = Split-Path -Parent $PSScriptRoot }
. (Join-Path $PSScriptRoot "_boot_common.ps1")
$P = Get-BootPaths $Repo
$ids = Read-Pids $P
$lock = $null
if (-not $DryRun) { $lock = Enter-BootLock $P; if (-not $lock) { Write-Log "another start/stop is in progress; exiting"; exit 6 } }
try {
    $left = 0; $stopped = @()
    foreach ($item in @(@("pilot", $ids.pilot), @("bridge", $ids.bridge))) {
        $name = $item[0]; $id = $item[1]
        if (-not $id) { Write-Log "${name}: no PID recorded"; continue }
        $alive = if ($name -eq "pilot") { Test-PilotAlive $P $id } else { Test-BridgeAlive $P $id }
        if ($null -eq $alive) { Write-Log "${name}: pid $id state unknown (the process query failed); left alone"; $left++; continue }
        if (-not $alive) { Write-Log "${name}: pid $id not running (or not our process); nothing to stop"; continue }
        if ($DryRun) { Write-Plan "stop $name pid $id gracefully$(if ($Hard) { ', then force (-Hard)' })"; continue }
        if (Stop-Graceful $id 20) { Write-Log "$name stopped gracefully"; $stopped += "$name (pid $id)" }
        elseif ($Hard) { Stop-ByPid $id -Tree; Write-Log "$name force-stopped (-Hard)"; $stopped += "$name (pid $id, forced)" }
        else { Write-Log "$name (pid $id) did not stop in 20 s; left running. Re-run with -Hard to force."; $left++ }
    }
    if (-not $DryRun) {
        $cur = Read-Pids $P
        $keepB = if ($false -ne (Test-BridgeAlive $P $cur.bridge)) { $cur.bridge } else { $null }
        $keepP = if ($false -ne (Test-PilotAlive $P $cur.pilot)) { $cur.pilot } else { $null }
        $hasPanel = (Get-PanelEntry $P).ContainsKey("panel")
        if ($keepB -or $keepP -or $hasPanel) { Save-Pids $P $keepB $keepP } elseif (Test-Path -LiteralPath $P.Pids) { Remove-Item -LiteralPath $P.Pids }
    } else { Write-Plan "nothing was stopped (dry run)" }
    if (-not $DryRun) { Write-Log ("stopped: " + $(if ($stopped.Count) { $stopped -join ", " } else { "nothing (no running bot processes found)" })) }
    if ($left -gt 0) { exit 1 }
    exit 0
} finally { if ($lock) { $lock.ReleaseMutex(); $lock.Dispose() } }
