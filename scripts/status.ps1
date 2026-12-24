<#
.SYNOPSIS  Show bridge health, process state, STOP_BOT, masked log tails and pilot delivery status.
.PARAMETER DryRun  Print what would be checked without contacting the bridge or running python.
#>
[CmdletBinding()]
param([switch]$DryRun, [int]$Tail = 5, [string]$Repo = "", [string]$Python = "")
$ErrorActionPreference = "Continue"
if (-not $Repo) { $Repo = Split-Path -Parent $PSScriptRoot }
. (Join-Path $PSScriptRoot "_boot_common.ps1")
$P = Get-BootPaths $Repo
if (-not $Python) { $Python = Get-DefaultPython $P }
$ids = Read-Pids $P
Write-Host "== Zev Bot status ==" -ForegroundColor Green
Write-Host ("STOP_BOT:       " + $(if (Test-Path -LiteralPath $P.Stop) { "PRESENT (bot will not start)" } else { "absent" }))
Write-Host ("needs QR flag:  " + $(if (Test-Path -LiteralPath $P.NeedsQr) { "YES - session logged out, re-pair" } else { "no" }))
$bAlive = Test-BridgeAlive $P $ids.bridge; $pAlive = Test-PilotAlive $P $ids.pilot
Write-Host ("bridge process: " + $(if ($null -eq $bAlive) { "unknown (the process query failed)" } elseif ($bAlive) { "running (pid $($ids.bridge))" } else { "NOT running" }))
Write-Host ("pilot process:  " + $(if ($null -eq $pAlive) { "unknown (the process query failed)" } elseif ($pAlive) { "running (pid $($ids.pilot))" } else { "NOT running" }))
Write-AutostartState
if (Test-Path -LiteralPath $P.Beat) { Write-Host ("watchdog beat:  " + (Get-Content -LiteralPath $P.Beat -TotalCount 1)) } else { Write-Host "watchdog beat:  none yet" }
$claude = "not checked yet"
try {
    $c = (Get-Content -LiteralPath (Join-Path $P.Repo "state\watchdog.json") -Raw -ErrorAction Stop | ConvertFrom-Json).claude
    if ($c.state -eq "out") { $claude = "SIGNED OUT - run: claude auth login" }
    elseif ($c.state -eq "ok") { $claude = "signed in" }
    elseif ($c.state) { $claude = "unknown (the check failed)" }
} catch { }
Write-Host ("claude login:   " + $claude)
if (Test-Path -LiteralPath $P.Alert) {
    Write-Host "WATCHDOG ALERT present: logs\watchdog_alert.txt" -ForegroundColor Red
    Get-Content -LiteralPath $P.Alert -TotalCount 3 | ForEach-Object { Write-Host ("  " + (Hide-Ids $_)) }
}
if ($DryRun) {
    Write-Plan "GET http://127.0.0.1:<bridge.port>/api/health"
    Write-Plan "tail $Tail lines of logs\bridge.log and logs\pilot.log (ids masked)"
    Write-Plan "run: $Python -m zevbot.pilot --status (output masked)"
    exit 0
}
try {
    $port = Get-BridgePort $P; $h = Get-Health $port
    if ($h) { Write-Host ("bridge health:  connected=$($h.connected) logged_in=$($h.logged_in)") } else { Write-Host "bridge health:  unreachable on 127.0.0.1:$port" }
} catch { Write-Host "bridge health:  $($_.Exception.Message)" }
foreach ($n in @("bridge.log", "pilot.log")) {
    $f = Join-Path $P.Logs $n
    Write-Host "-- last $Tail lines of $n (masked)"
    if (Test-Path -LiteralPath $f) { Get-Content -LiteralPath $f -Tail $Tail -ErrorAction SilentlyContinue | ForEach-Object { Write-Host ("   " + (Hide-Ids $_)) } } else { Write-Host "   (no log yet)" }
}
Write-Host "-- pilot --status (pending / unknown deliveries)"
Push-Location $P.Repo
try { $env:PYTHONIOENCODING = "utf-8"; & $Python -m zevbot.pilot --status 2>&1 | ForEach-Object { Write-Host ("   " + (Hide-Ids ([string]$_))) } }
catch { Write-Host "   could not run: $($_.Exception.Message)" } finally { Pop-Location }
exit 0
