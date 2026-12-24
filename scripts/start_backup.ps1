<#
.SYNOPSIS
  Start scripts\backup_private.py detached (outside the watchdog task, so it never blocks a round). Called once a day
  by zevbot.watchdog, only when backup.enabled is true. Log: logs\backup.log (counts only). Result: state\backup_status.json.
#>
[CmdletBinding()]
param([string]$Repo = "", [string]$Python = "", [string]$Config = "")
$ErrorActionPreference = "Stop"
$Code = Split-Path -Parent $PSScriptRoot
if (-not $Repo) { $Repo = $Code }
. (Join-Path $PSScriptRoot "_boot_common.ps1")
$P = Get-BootPaths $Repo
if (-not $Python) { $Python = Get-DefaultPython $P }
if (-not $Config) { $Config = $P.Cfg }
New-Item -ItemType Directory -Force -Path $P.Logs, $P.State | Out-Null
$log = Join-Path $P.Logs "backup.log"
Rotate-Log $log
$a = '-u "{0}" --config "{1}" --status-file "{2}"' -f (Join-Path $Code "scripts\backup_private.py"), $Config, (Join-Path $P.State "backup_status.json")
[void](Start-Detached $Python $a $Code $log @{ PYTHONIOENCODING = "utf-8"; PYTHONUTF8 = "1" })
Write-Output "backup started"
