<#
.SYNOPSIS
  Start the Zev Bot control panel detached on 127.0.0.1 (default port 8095, config panel.port).

.DESCRIPTION
  Runs "python -u -m zevbot.panel" hidden from the repo root, output to logs\panel.log (errors to
  logs\panel.err.log), and records its PID as "panel" in state\pids.json without touching the other
  entries (bridge, pilot, ...). Does nothing if the recorded panel PID is still a running python.
  The panel itself refuses any host other than 127.0.0.1. See docs\PANEL.md.

.PARAMETER Python  Python executable (default: .venv\Scripts\python.exe, else python on PATH).
.PARAMETER Port    Override the port from config.local.json panel.port.
.PARAMETER Config  Config file (default: config.local.json in the repo root).
#>
[CmdletBinding()]
param([string]$Python = "", [int]$Port = 0, [string]$Config = "", [string]$Repo = "")
$ErrorActionPreference = "Stop"

if (-not $Repo) { $Repo = Split-Path -Parent $PSScriptRoot }
$Logs  = Join-Path $Repo "logs"
$State = Join-Path $Repo "state"
$Pids  = Join-Path $State "pids.json"

if (-not $Python) {
    $venv = Join-Path $Repo ".venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $venv) { $Python = $venv }
    else {
        $c = Get-Command python -ErrorAction SilentlyContinue
        if (-not $c) { Write-Error "python not found"; exit 2 }
        $Python = $c.Source
    }
}

function Read-PidTable {
    $t = [ordered]@{}
    if (Test-Path -LiteralPath $Pids) {
        try {
            $j = Get-Content -LiteralPath $Pids -Raw | ConvertFrom-Json
            foreach ($p in $j.PSObject.Properties) { $t[$p.Name] = $p.Value }
        } catch { Write-Warning "state\pids.json is not valid JSON; it will be rewritten with the panel entry only" }
    }
    return $t
}

$table = Read-PidTable
if ($table.Contains("panel") -and $table["panel"]) {
    $old = Get-Process -Id ([int]$table["panel"]) -ErrorAction SilentlyContinue
    # the process name alone is not proof (a reused PID): its command line must be OUR panel, "-m zevbot.panel"
    $cmd = ""
    if ($old) { try { $cmd = [string](Get-CimInstance Win32_Process -Filter "ProcessId=$($old.Id)" -ErrorAction Stop).CommandLine } catch { $cmd = "" } }
    if ($old -and $old.ProcessName -match '^pythonw?$' -and $cmd -match '-m\s+zevbot\.panel') {
        Write-Output "panel already running (pid $($old.Id))"
        exit 0
    }
}

# An untracked panel (started by hand, or its PID entry lost): if something already LISTENS on the panel port and it is
# our panel ("-m zevbot.panel"), record its PID instead of launching a copy that would fail to bind every 5 minutes.
$listenPort = $Port
if ($listenPort -le 0) {
    $listenPort = 8095
    $cfgFile = if ($Config) { $Config } else { Join-Path $Repo "config.local.json" }
    try { $pp = (Get-Content -LiteralPath $cfgFile -Raw | ConvertFrom-Json).panel.port; if ($pp) { $listenPort = [int]$pp } } catch { }
}
$conn = Get-NetTCPConnection -LocalPort $listenPort -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($conn) {
    $owner = [int]$conn.OwningProcess
    $ocmd = ""
    try { $ocmd = [string](Get-CimInstance Win32_Process -Filter "ProcessId=$owner" -ErrorAction Stop).CommandLine } catch { }
    if ($ocmd -match '-m\s+zevbot\.panel') {
        New-Item -ItemType Directory -Force -Path $State | Out-Null
        $table = Read-PidTable
        $table["panel"] = $owner
        $table["panel_written"] = (Get-Date).ToString("o")
        $tmp = "$Pids.tmp"
        ($table | ConvertTo-Json) | Set-Content -LiteralPath $tmp -Encoding ASCII
        Move-Item -LiteralPath $tmp -Destination $Pids -Force
        Write-Output "panel already running (pid $owner, found on port $listenPort); PID recorded"
        exit 0
    }
    Write-Output "panel NOT started: port $listenPort is in use by another program (pid $owner), not the panel; not starting a second one"
    exit 4
}

New-Item -ItemType Directory -Force -Path $Logs, $State | Out-Null
$pyArgs = @("-u", "-m", "zevbot.panel")
if ($Port -gt 0) { $pyArgs += @("--port", "$Port") }
if ($Config) { $pyArgs += @("--config", "`"$Config`"") }

$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"
$proc = Start-Process -FilePath $Python -ArgumentList $pyArgs -WorkingDirectory $Repo -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $Logs "panel.log") -RedirectStandardError (Join-Path $Logs "panel.err.log") `
    -PassThru

Start-Sleep -Seconds 2
if ($proc.HasExited) {
    Write-Error "panel exited at once (code $($proc.ExitCode)); see logs\panel.err.log"
    exit 3
}

# re-read just before writing so a concurrent boot-script write is not lost
$table = Read-PidTable
$table["panel"] = $proc.Id
$table["panel_written"] = (Get-Date).ToString("o")
$tmp = "$Pids.tmp"
($table | ConvertTo-Json) | Set-Content -LiteralPath $tmp -Encoding ASCII
Move-Item -LiteralPath $tmp -Destination $Pids -Force

$shown = if ($Port -gt 0) { $Port } else { "port from config (default 8095)" }
Write-Output "panel started (pid $($proc.Id)) on http://127.0.0.1 - $shown; log: logs\panel.log"
