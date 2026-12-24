<#
.SYNOPSIS
  Create two per-user scheduled tasks (no admin): start the bot at logon, and a watchdog every 5 minutes.
.DESCRIPTION
  Prints exactly what it will create and asks you to type YES. Nothing is created before that.
  Tasks run only when you are logged on, with normal (limited) rights.
  Re-running replaces tasks of the same name. Undo with scripts\uninstall_autostart.ps1.
.PARAMETER Yes     Skip the confirmation question.
.PARAMETER DryRun  Print what would be created and stop.
#>
[CmdletBinding()]
param([switch]$Yes, [switch]$DryRun, [string]$Repo = "",
      [string]$StartName = "ZevBot-Start", [string]$WatchName = "ZevBot-Watchdog")
$ErrorActionPreference = "Stop"
if (-not $Repo) { $Repo = Split-Path -Parent $PSScriptRoot }
$Repo = (Resolve-Path -LiteralPath $Repo).Path.TrimEnd('\')
$user = "$env:USERDOMAIN\$env:USERNAME"
$startScript = Join-Path $Repo "scripts\start_all.ps1"
$watchScript = Join-Path $Repo "scripts\watchdog.ps1"
foreach ($s in @($startScript, $watchScript)) { if (-not (Test-Path -LiteralPath $s)) { throw "missing $s" } }
$psArgs = { param($f) "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$f`"" }

Write-Host ""
Write-Host "This will create 2 scheduled tasks for user $user (no admin, run only when logged on):" -ForegroundColor Yellow
Write-Host "  1. $StartName"
Write-Host "       trigger: at logon of $user (30 s delay)"
Write-Host "       action : powershell.exe $(& $psArgs $startScript)"
Write-Host "  2. $WatchName"
Write-Host "       trigger: every 5 minutes, starting 1 minute from now, indefinitely"
Write-Host "       action : powershell.exe $(& $psArgs $watchScript)"
Write-Host "  Settings: runs on battery, start when available after a missed run, never run two copies at once,"
Write-Host "            no time limit for the start task, 10 min limit for the watchdog."
Write-Host "  It changes no power setting, service, registry key or other task."
Write-Host ""
if ($DryRun) { Write-Host "DRY RUN: nothing created." -ForegroundColor Cyan; exit 0 }
if (-not $Yes) {
    $a = Read-Host "Type YES to create them"
    if ($a -cne "YES") { Write-Host "Cancelled. Nothing created."; exit 1 }
}

$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$common = @{ AllowStartIfOnBatteries = $true; DontStopIfGoingOnBatteries = $true; StartWhenAvailable = $true; MultipleInstances = "IgnoreNew" }

$t1 = New-ScheduledTaskTrigger -AtLogOn -User $user; $t1.Delay = "PT30S"
$s1 = New-ScheduledTaskSettingsSet @common -ExecutionTimeLimit ([TimeSpan]::Zero)
$a1 = New-ScheduledTaskAction -Execute "powershell.exe" -Argument (& $psArgs $startScript) -WorkingDirectory $Repo
Register-ScheduledTask -TaskName $StartName -Trigger $t1 -Action $a1 -Settings $s1 -Principal $principal -Force | Out-Null

$t2 = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 5) -RepetitionDuration ([TimeSpan]::FromDays(3650))
# every step of a round has its own limit (zevbot/watchdog.py STEP_LIMITS_S, panel step in watchdog.ps1): well under this
$s2 = New-ScheduledTaskSettingsSet @common -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
$a2 = New-ScheduledTaskAction -Execute "powershell.exe" -Argument (& $psArgs $watchScript) -WorkingDirectory $Repo
Register-ScheduledTask -TaskName $WatchName -Trigger $t2 -Action $a2 -Settings $s2 -Principal $principal -Force | Out-Null

Write-Host "Created $StartName and $WatchName." -ForegroundColor Green
Write-Host "Check: Get-ScheduledTask -TaskName ZevBot-*    Remove: scripts\uninstall_autostart.ps1"
