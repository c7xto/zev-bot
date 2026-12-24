<#
.SYNOPSIS
  One supervision round, run every 5 minutes by the ZevBot-Watchdog scheduled task. See docs\WATCHDOG.md.
.DESCRIPTION
  Thin wrapper: runs  python -m zevbot.watchdog --repo <repo>  from the code folder. The Python side probes
  (scripts\probe.ps1 + /api/health), restarts through scripts\start_all.ps1 (never a second copy, boot lock),
  backs off (5, 10, 20 min), gives up after 4 restarts in 2 h (writes logs\watchdog_alert.txt; delete it after
  fixing the cause) and sends the owner ONE WhatsApp line per event per incident through the normal outbox.
  Does nothing while STOP_BOT exists; never restarts a logged-out session (state\needs_qr).
  Log: logs\watchdog.log (numbers masked). State: state\watchdog.json. Heartbeat: state\watchdog_heartbeat.txt.
.PARAMETER DryRun  Probe and decide only: log what it would do; restart nothing, send nothing, write nothing.
#>
[CmdletBinding()]
param([switch]$DryRun, [string]$Repo = "", [string]$Python = "", [int]$PanelLimitSec = 30)
$ErrorActionPreference = "Stop"
$Code = Split-Path -Parent $PSScriptRoot
if (-not $Repo) { $Repo = $Code }
. (Join-Path $PSScriptRoot "_boot_common.ps1")
$P = Get-BootPaths $Repo
if (-not $Python) { $Python = Get-DefaultPython (Get-BootPaths $Code) }
$argv = @("-u", "-m", "zevbot.watchdog", "--repo", $P.Repo)
if ($DryRun) { $argv += "--dry-run" }
$env:PYTHONIOENCODING = "utf-8"; $env:PYTHONUTF8 = "1"
Push-Location $Code
try { & $Python @argv; $rc = $LASTEXITCODE } finally { Pop-Location }
# the control panel is not supervised by the Python side: start_panel is idempotent, so a dead panel returns here
# (also under STOP_BOT: the panel is the tool that clears it)
if (-not $DryRun -and ($Repo -eq $Code)) {
    try { Invoke-PanelStart (Join-Path $PSScriptRoot "start_panel.ps1") $Python $PanelLimitSec | Out-Null } catch { }
}
exit $rc
