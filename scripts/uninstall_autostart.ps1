<#
.SYNOPSIS  Remove the two scheduled tasks created by install_autostart.ps1 (asks first). Does not stop running processes.
#>
[CmdletBinding()]
param([switch]$Yes, [switch]$DryRun, [string]$StartName = "ZevBot-Start", [string]$WatchName = "ZevBot-Watchdog")
$ErrorActionPreference = "Stop"
$found = @(@($StartName, $WatchName) | Where-Object { Get-ScheduledTask -TaskName $_ -ErrorAction SilentlyContinue })
if ($found.Count -eq 0) { Write-Host "No Zev Bot scheduled tasks found. Nothing to do."; exit 0 }
Write-Host "Will remove scheduled task(s): $($found -join ', ')"
Write-Host "Running bot processes are NOT stopped (use scripts\stop_all.ps1)."
if ($DryRun) { Write-Host "DRY RUN: nothing removed." -ForegroundColor Cyan; exit 0 }
if (-not $Yes) { if ((Read-Host "Type YES to remove") -cne "YES") { Write-Host "Cancelled."; exit 1 } }
foreach ($n in $found) { Unregister-ScheduledTask -TaskName $n -Confirm:$false; Write-Host "removed $n" }
