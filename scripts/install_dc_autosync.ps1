<#
.SYNOPSIS
  Create the per-user scheduled task ZevBot-DCSync (no admin): a Document Control sync every 30 minutes and at logon.
.DESCRIPTION
  Prints exactly what it will create and asks you to type YES. Nothing is created before that.
  The task runs scripts\dc_autosync.ps1 from the MAIN checkout (default: the main checkout folder next to this
  script's repo, never a .claude\worktrees copy), only while you are logged on, with normal (limited) rights,
  in a hidden window. It changes no other task, service, power setting or registry key.
  What it does each run: MASTER LOGS + indexes (free, local); mail through claude -p at most every 4 h in the day
  (see docs\DC_DATA.md). Re-running replaces the task. Remove it with:
    Unregister-ScheduledTask -TaskName ZevBot-DCSync -Confirm:$false
.PARAMETER Yes     Skip the confirmation question.
.PARAMETER DryRun  Print what would be created and stop.
.PARAMETER Repo    The checkout the task runs from (default: the main checkout).
#>
[CmdletBinding()]
param([switch]$Yes, [switch]$DryRun, [string]$Repo = "", [string]$TaskName = "ZevBot-DCSync")
$ErrorActionPreference = "Stop"
function Get-MainCheckout([string]$Dir) {
    # git's own answer: the common .git directory of a worktree is <main>\.git
    $git = Get-Command git -ErrorAction SilentlyContinue
    if (-not $git) { return $null }
    $common = & $git.Source -C $Dir rev-parse --path-format=absolute --git-common-dir 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $common) { return $null }
    return (Split-Path -Parent ($common.Trim() -replace '/', '\'))
}
if (-not $Repo) {
    $Repo = Split-Path -Parent $PSScriptRoot
    $main = Get-MainCheckout $Repo                  # run from a worktree: the task must point at the main checkout
    if ($main) { $Repo = $main }
}
$Repo = (Resolve-Path -LiteralPath $Repo).Path.TrimEnd('\')
# a git worktree has a .git FILE (pointing at the main repository); the main checkout has a .git folder
if (Test-Path -LiteralPath (Join-Path $Repo ".git") -PathType Leaf) {
    throw "refusing a git worktree: $Repo (.git is a file; pass -Repo <main checkout>)"
}
if ($Repo -match '\\\.claude\\worktrees\\') { throw "refusing a worktree path: $Repo (pass -Repo <main checkout>)" }
$user = "$env:USERDOMAIN\$env:USERNAME"
$script = Join-Path $Repo "scripts\dc_autosync.ps1"
if (-not (Test-Path -LiteralPath $script)) { throw "missing $script (merge the dc-autosync branch first)" }
$argsRun   = "-NoProfile -ExecutionPolicy Bypass -NonInteractive -WindowStyle Hidden -File `"$script`""

Write-Host ""
Write-Host "This will create 1 scheduled task for user $user (no admin, runs only when logged on):" -ForegroundColor Yellow
Write-Host "  $TaskName"
Write-Host "    trigger 1: every 30 minutes, starting 2 minutes from now, indefinitely"
Write-Host "    trigger 2: at logon of $user (1 minute delay)"
Write-Host "    action   : powershell.exe $argsRun"
Write-Host "    folder   : $Repo"
Write-Host "  Settings: hidden window, runs on battery, starts when available after a missed run (PC was off),"
Write-Host "            never two copies at once, 30 min time limit."
Write-Host "  Mail is fetched with claude -p on your subscription at most every 4 h (07:00-19:00 Dubai, or after the PC"
Write-Host "  wakes); every other run only re-reads MASTER LOGS when it changed."
Write-Host ""
if ($DryRun) { Write-Host "DRY RUN: nothing created." -ForegroundColor Cyan; exit 0 }
if (-not $Yes) {
    $a = Read-Host "Type YES to create it"
    if ($a -cne "YES") { Write-Host "Cancelled. Nothing created."; exit 1 }
}

$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 30) -Hidden
$t1 = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) -RepetitionInterval (New-TimeSpan -Minutes 30) `
    -RepetitionDuration ([TimeSpan]::FromDays(3650))
$t2 = New-ScheduledTaskTrigger -AtLogOn -User $user; $t2.Delay = "PT1M"
# one action per trigger is not possible in one task: the logon run is told apart by the wake-gap rule
# (zevbot.dc.autosync: a gap of 45 min since the last run counts as a wake-up), so both triggers share one action
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $argsRun -WorkingDirectory $Repo
Register-ScheduledTask -TaskName $TaskName -Trigger @($t1, $t2) -Action $action -Settings $settings `
    -Principal $principal -Force | Out-Null
Write-Host "Created $TaskName." -ForegroundColor Green
Write-Host "Check: Get-ScheduledTask -TaskName $TaskName    Log: $Repo\logs\dc_sync.log"
