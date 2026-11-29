<#
.SYNOPSIS
  Create the per-user scheduled task ZevBot-Nightly (no admin): the offline brain check every day at 01:30.
.DESCRIPTION
  Prints exactly what it will create and asks you to type YES. Nothing is created before that.
  The task runs scripts\brain_nightly.py from the MAIN checkout (never a git worktree) with the python found on PATH:
  incremental vault build, recall bench, offline benches, brain snapshot, one counts-only history line, a regression
  check against the last 7 nights. No Claude calls. It skips itself on battery, while a unit-test run or a release is
  running, and runs at below-normal priority. Normal (limited) rights, only while you are logged on, hidden window.
  It changes no other task, service, power setting or registry key. Re-running replaces the task.
  Remove it with:  .\scripts\install_brain_nightly.ps1 -Uninstall
.PARAMETER Yes        Skip the confirmation question.
.PARAMETER DryRun     Print what would be created and stop.
.PARAMETER Uninstall  Remove the task (asks YES unless -Yes) and stop.
.PARAMETER Repo       The checkout the task runs from (default: the main checkout).
.PARAMETER Python     The python executable (default: the first python on PATH).
#>
[CmdletBinding()]
param([switch]$Yes, [switch]$DryRun, [switch]$Uninstall, [string]$Repo = "", [string]$Python = "",
      [string]$TaskName = "ZevBot-Nightly")
$ErrorActionPreference = "Stop"
function Get-MainCheckout([string]$Dir) {
    $git = Get-Command git -ErrorAction SilentlyContinue
    if (-not $git) { return $null }
    $common = & $git.Source -C $Dir rev-parse --path-format=absolute --git-common-dir 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $common) { return $null }
    return (Split-Path -Parent ($common.Trim() -replace '/', '\'))
}

if ($Uninstall) {
    $t = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if (-not $t) { Write-Host "$TaskName is not installed. Nothing to do."; exit 0 }
    if ($DryRun) { Write-Host "DRY RUN: would remove $TaskName." -ForegroundColor Cyan; exit 0 }
    if (-not $Yes) {
        $a = Read-Host "Type YES to remove $TaskName"
        if ($a -cne "YES") { Write-Host "Cancelled. Nothing removed."; exit 1 }
    }
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed $TaskName." -ForegroundColor Green
    exit 0
}

if (-not $Repo) {
    $Repo = Split-Path -Parent $PSScriptRoot
    $main = Get-MainCheckout $Repo
    if ($main) { $Repo = $main }
}
$Repo = (Resolve-Path -LiteralPath $Repo).Path.TrimEnd('\')
if (Test-Path -LiteralPath (Join-Path $Repo ".git") -PathType Leaf) {
    throw "refusing a git worktree: $Repo (.git is a file; pass -Repo <main checkout>)"
}
if ($Repo -match '\\\.claude\\worktrees\\') { throw "refusing a worktree path: $Repo (pass -Repo <main checkout>)" }
$script = Join-Path $Repo "scripts\brain_nightly.py"
if (-not (Test-Path -LiteralPath $script)) { throw "missing $script (merge the brain-nightly branch first)" }
if (-not $Python) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if (-not $cmd) { throw "python not found on PATH (pass -Python <python.exe>)" }
    $Python = $cmd.Source
}
if (-not (Test-Path -LiteralPath $Python)) { throw "missing $Python" }
$user = "$env:USERDOMAIN\$env:USERNAME"
$argsRun = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -Command `"& '$Python' '$script'`""

Write-Host ""
Write-Host "This will create 1 scheduled task for user $user (no admin, runs only when logged on):" -ForegroundColor Yellow
Write-Host "  $TaskName"
Write-Host "    trigger : every day at 01:30"
Write-Host "    action  : powershell.exe $argsRun"
Write-Host "    folder  : $Repo"
Write-Host "  Settings: hidden window, runs on battery (the script skips itself), starts when available after a missed run (PC was asleep), never two copies at"
Write-Host "            once, 60 min time limit. The script itself skips on battery or while tests / a release run."
Write-Host "  Output: $Repo\logs\brain_nightly.log and <state>\brain\nightly_history.jsonl (counts only)."
Write-Host ""
if ($DryRun) { Write-Host "DRY RUN: nothing created." -ForegroundColor Cyan; exit 0 }
if (-not $Yes) {
    $a = Read-Host "Type YES to create it"
    if ($a -cne "YES") { Write-Host "Cancelled. Nothing created."; exit 1 }
}

$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 60) -Hidden
$trigger = New-ScheduledTaskTrigger -Daily -At "01:30"
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $argsRun -WorkingDirectory $Repo
Register-ScheduledTask -TaskName $TaskName -Trigger $trigger -Action $action -Settings $settings `
    -Principal $principal -Force | Out-Null
Write-Host "Created $TaskName." -ForegroundColor Green
Write-Host "Check: Get-ScheduledTask -TaskName $TaskName    Log: $Repo\logs\brain_nightly.log"
