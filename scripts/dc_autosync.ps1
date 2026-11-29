<#
.SYNOPSIS
  One Document Control sync round, run every 30 minutes and at logon by the ZevBot-DCSync task. See docs\DC_DATA.md.
.DESCRIPTION
  Thin wrapper: runs  python -m zevbot.dc.autosync --repo <repo>  from the code folder.
  - MASTER LOGS + indexes on every run (local, free; only a file check when the workbook did not change).
  - Mail (claude -p with the Gmail connector's read tools, on the owner's subscription) at most every 4 h during
    07:00-19:00 Dubai, or on the first run after the PC was off / asleep / logged off when mail is over 4 h old.
  - Never two rounds at once (state\dc_autosync.lock); hard timeouts on both child processes.
  Log: logs\dc_sync.log (one JSON line of counts per run, never subjects, senders or addresses).
  Does nothing while STOP_BOT exists (like the watchdog).
.PARAMETER Logon   Set by the logon trigger: counts as a wake-up.
.PARAMETER NoMail  MASTER LOGS + indexes only (no claude -p).
.PARAMETER Plan    Print whether mail would be fetched now, run nothing.
#>
[CmdletBinding()]
param([switch]$Logon, [switch]$NoMail, [switch]$Plan, [string]$Repo = "", [string]$Python = "")
$ErrorActionPreference = "Stop"
$Code = Split-Path -Parent $PSScriptRoot
if (-not $Repo) { $Repo = $Code }
. (Join-Path $PSScriptRoot "_boot_common.ps1")
$P = Get-BootPaths $Repo
if (-not $Python) { $Python = Get-DefaultPython (Get-BootPaths $Code) }
$argv = @("-u", "-m", "zevbot.dc.autosync", "--repo", $P.Repo)
if ($Logon)  { $argv += "--logon" }
if ($NoMail) { $argv += "--no-mail" }
if ($Plan)   { $argv += "--plan" }
$env:PYTHONIOENCODING = "utf-8"; $env:PYTHONUTF8 = "1"
Push-Location $Code
try { & $Python @argv; $rc = $LASTEXITCODE } finally { Pop-Location }
exit $rc
