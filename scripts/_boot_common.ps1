# Shared helpers for start_all / stop_all / status / watchdog. Dot-source only. PowerShell 5.1.
# Rules: processes are found ONLY through state\pids.json (exact PID + exact path/command check),
# never by a name or command-line pattern; nothing here kills by pattern.

function Get-BootPaths([string]$Repo) {
    $Repo = (Resolve-Path -LiteralPath $Repo).Path.TrimEnd('\')
    [pscustomobject]@{
        Repo     = $Repo
        Exe      = Join-Path $Repo "bin\whatsapp-bridge.exe"
        Data     = Join-Path $Repo "bridge_data"
        Cfg      = Join-Path $Repo "config.local.json"
        Stop     = Join-Path $Repo "STOP_BOT"
        Logs     = Join-Path $Repo "logs"
        State    = Join-Path $Repo "state"
        Pids     = Join-Path $Repo "state\pids.json"
        NeedsQr  = Join-Path $Repo "state\needs_qr"
        LoggedOut = Join-Path $Repo "bridge_data\store\LOGGED_OUT"
        Restarts = Join-Path $Repo "state\watchdog_restarts.json"
        Beat     = Join-Path $Repo "state\watchdog_heartbeat.txt"
        Alert    = Join-Path $Repo "logs\watchdog_alert.txt"
    }
}

function Write-Plan([string]$Text) { Write-Host "PLAN: $Text" -ForegroundColor Cyan }
function Write-Log([string]$Text)  { Write-Host ("{0} {1}" -f (Get-Date -Format "yyyy-MM-dd HH:mm:ss"), $Text) }

# Never print phone numbers or JIDs.
function Hide-Ids([string]$Text) {
    if ($null -eq $Text) { return "" }
    $stamp = ""                                   # a log line's own date and time is not a phone number
    if ($Text -match '^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d ') { $stamp = $Matches[0]; $Text = $Text.Substring($stamp.Length) }
    $t = [regex]::Replace($Text, '\+?\d{5,}(:\d+)?@[A-Za-z0-9.\-]+', '<jid>')
    $t = [regex]::Replace($t, '[A-Za-z0-9_\-]{8,}@(lid|g\.us|s\.whatsapp\.net|broadcast|newsletter)', '<jid>')
    $t = [regex]::Replace($t, '\+?\d[\d \-]{7,}\d', '<num>')
    return $stamp + $t
}

function Get-BridgePort($P) {
    if (-not (Test-Path -LiteralPath $P.Cfg)) { throw "config.local.json not found" }
    $conf = Get-Content -LiteralPath $P.Cfg -Raw | ConvertFrom-Json
    if ([string]$conf.bridge.host -ne "127.0.0.1") { throw "config bridge.host must be 127.0.0.1" }
    $port = 0
    if (-not [int]::TryParse([string]$conf.bridge.port, [ref]$port) -or $port -lt 1 -or $port -gt 65535) {
        throw "config bridge.port is not a valid port"
    }
    return $port
}

function Read-Pids($P) {
    $o = @{ bridge = $null; pilot = $null }
    if (Test-Path -LiteralPath $P.Pids) {
        try {
            $j = Get-Content -LiteralPath $P.Pids -Raw | ConvertFrom-Json
            if ($j.bridge) { $o.bridge = [int]$j.bridge }
            if ($j.pilot)  { $o.pilot  = [int]$j.pilot }
        } catch { }
    }
    return $o
}
# The control panel is NOT part of the bot: its pid entry survives start_all / stop_all rewrites of this file.
function Get-PanelEntry($P) {
    $o = @{}
    if (Test-Path -LiteralPath $P.Pids) {
        try {
            $j = Get-Content -LiteralPath $P.Pids -Raw | ConvertFrom-Json
            if ($j.panel) { $o.panel = $j.panel; if ($j.panel_written) { $o.panel_written = $j.panel_written } }
        } catch { }
    }
    return $o
}
function Save-Pids($P, $bridge, $pilot) {
    New-Item -ItemType Directory -Force -Path $P.State | Out-Null
    $tmp = "$($P.Pids).tmp"
    $rec = @{ bridge = $bridge; pilot = $pilot; written = (Get-Date).ToString("o") }
    foreach ($k in (Get-PanelEntry $P).GetEnumerator()) { $rec[$k.Key] = $k.Value }
    ($rec | ConvertTo-Json) |
        Set-Content -LiteralPath $tmp -Encoding ASCII
    Move-Item -LiteralPath $tmp -Destination $P.Pids -Force
}

# "" = no such process; $null = the query failed (unknown).
function Get-CmdLine([int]$ProcId) {
    try { $c = Get-CimInstance Win32_Process -Filter "ProcessId=$ProcId" -ErrorAction Stop } catch { return $null }
    if (-not $c) { return "" }
    if ($null -eq $c.CommandLine) { return $null }
    return [string]$c.CommandLine
}

# $true: the PID is alive AND is the expected program. $false: it is not. $null: UNKNOWN (the query failed, e.g. on a
# very busy PC); callers must never start a second copy or call the program down on $null (M30).
function Test-BridgeAlive($P, $ProcId) {
    if (-not $ProcId) { return $false }
    try { $pr = Get-Process -Id $ProcId -ErrorAction Stop }
    catch { if ($_.FullyQualifiedErrorId -like "NoProcessFoundForGivenId*") { return $false }; return $null }
    if ($pr.ProcessName -ne [IO.Path]::GetFileNameWithoutExtension($P.Exe)) { return $false }
    try { $path = [string]$pr.Path } catch { return $null }
    if (-not $path) { return $null }
    return ([string]::Equals($path, $P.Exe, [StringComparison]::OrdinalIgnoreCase))
}
function Test-PilotAlive($P, $ProcId) {
    if (-not $ProcId) { return $false }
    try { $pr = Get-Process -Id $ProcId -ErrorAction Stop }
    catch { if ($_.FullyQualifiedErrorId -like "NoProcessFoundForGivenId*") { return $false }; return $null }
    if ($pr.ProcessName -notmatch '^pythonw?$') { return $false }
    $cmd = Get-CmdLine $ProcId
    if ($null -eq $cmd) { return $null }
    return ($cmd -match '-m\s+zevbot\.pilot')
}

# start_panel.ps1 in its own hidden PowerShell with a time limit (M29): a hung panel step never blocks the caller.
# Only that PowerShell is ended on a timeout, never a panel it already started.
function Invoke-PanelStart([string]$Script, [string]$Python = "", [int]$LimitSec = 30) {
    $out = [IO.Path]::GetTempFileName()
    $a = "-NoProfile -ExecutionPolicy Bypass -File `"$Script`""
    if ($Python) { $a += " -Python `"$Python`"" }
    $p = Start-Process powershell.exe -ArgumentList $a -WindowStyle Hidden -RedirectStandardOutput $out -PassThru
    if (-not $p.WaitForExit($LimitSec * 1000)) {
        try { $p.Kill() } catch { }
        "panel step still running after $LimitSec s; given up"
    }
    Get-Content -LiteralPath $out -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $out -ErrorAction SilentlyContinue
}

# Health with no proxy and a short timeout. Returns $null when unreachable.
function Get-Health([int]$Port) {
    try {
        $req = [System.Net.HttpWebRequest]::Create("http://127.0.0.1:$Port/api/health")
        $req.Proxy = $null; $req.Timeout = 3000; $req.ReadWriteTimeout = 3000
        $resp = $req.GetResponse()
        $sr = New-Object System.IO.StreamReader($resp.GetResponseStream())
        $txt = $sr.ReadToEnd(); $sr.Close(); $resp.Close()
        $j = $txt | ConvertFrom-Json
        return [pscustomobject]@{ connected = [bool]$j.connected; logged_in = [bool]$j.logged_in }
    } catch { return $null }
}

function Get-DefaultPython($P) {
    $v = Join-Path $P.Repo ".venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $v) { return $v }
    $c = Get-Command python -ErrorAction SilentlyContinue
    if ($c) { return $c.Source }
    return "python"
}

# Start a command fully detached from the caller (Win32_Process.Create), hidden, output appended to $LogFile.
# Detached matters: a scheduled task keeps running (and blocks the next run) while children of its job live.
# $SetEnv: name->value ("" removes the variable). Returns the PID of the wrapper cmd.exe.
function Start-Detached([string]$Exe, [string]$ArgText, [string]$WorkDir, [string]$LogFile, [hashtable]$SetEnv) {
    $pre = ""
    foreach ($k in $SetEnv.Keys) { $pre += ('set "{0}={1}"&& ' -f $k, $SetEnv[$k]) }
    $inner = '{0}"{1}" {2} >> "{3}" 2>&1' -f $pre, $Exe, $ArgText, $LogFile
    $cmdLine = 'cmd.exe /d /s /c "' + $inner + '"'
    $si = New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{ ShowWindow = [uint16]0 }
    $r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
        CommandLine = $cmdLine; CurrentDirectory = $WorkDir; ProcessStartupInformation = $si }
    if ($r.ReturnValue -ne 0) { throw "Win32_Process.Create failed (code $($r.ReturnValue))" }
    return [int]$r.ProcessId
}

# First descendant of $ParentPid whose name matches $NameRx (waits briefly).
function Find-Child([int]$ParentPid, [string]$NameRx, [int]$WaitSec = 10) {
    $end = (Get-Date).AddSeconds($WaitSec)
    do {
        $kids = @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$ParentPid" -ErrorAction SilentlyContinue |
                  Where-Object { $_.Name -match $NameRx })
        if ($kids.Count -gt 0) { return [int]$kids[0].ProcessId }
        Start-Sleep -Milliseconds 300
    } while ((Get-Date) -lt $end)
    return 0
}

function Rotate-Log([string]$File) {
    if ((Test-Path -LiteralPath $File) -and ((Get-Item -LiteralPath $File).Length -gt 5MB)) {
        Move-Item -LiteralPath $File -Destination "$File.1" -Force
    }
}

function Test-LoopbackOnly([int]$Port) {
    $l = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
    if ($l.Count -eq 0) { return $true }   # not listening yet: nothing to object to
    return (@($l | Where-Object { $_.LocalAddress -ne "127.0.0.1" }).Count -eq 0)
}

# bridge_data\store\LOGGED_OUT: written only by the patched bridge (scripts\bridge_patch\zevbot_logged_out.go) on
# whatsmeow's events.LoggedOut or a QR pairing request; removed on pairing success / events.Connected.
# A marker counts only when written by the CURRENT bridge process (not before $Since, its start). A leftover from
# an older process (e.g. one run by an unpatched binary that never cleared it) is stale and ignored.
function Test-LoggedOutMarker($P, $Since = $null) {
    if (-not (Test-Path -LiteralPath $P.LoggedOut)) { return $false }
    if ($null -eq $Since) { return $true }
    # unreadable time: not a logout (only an explicit, current signal is; a missed one is still bounded by the
    # watchdog's backoff and give-up, a false one would leave the bot down until a human looks)
    try { return ((Get-Item -LiteralPath $P.LoggedOut).LastWriteTime -ge ([datetime]$Since).AddSeconds(-2)) } catch { return $false }
}

# The patched bridge carries this id (scripts\bridge_patch\zevbot_logged_out.go). An unpatched build never writes or
# clears store\LOGGED_OUT, a v1 build lacks the media DirectPath fix and a v2 build has no password, so every start
# path refuses them all.
# Keep in sync with zevbotPatchID.
$script:ZevbotPatchId = "zevbot-bridge-patch-v3"
function Test-BridgePatched([string]$Exe) {
    if (-not (Test-Path -LiteralPath $Exe)) { return $false }
    try {
        $bytes = [System.IO.File]::ReadAllBytes($Exe)
        $text = [System.Text.Encoding]::GetEncoding(28591).GetString($bytes)   # Latin-1: one char per byte
        return ($text.IndexOf($script:ZevbotPatchId, [StringComparison]::Ordinal) -ge 0)
    } catch { return $false }
}

function Stop-ByPid([int]$ProcId, [switch]$Tree) {
    if ($Tree) { & taskkill.exe /PID $ProcId /T /F | Out-Null } else { Stop-Process -Id $ProcId -Force -ErrorAction SilentlyContinue }
}

# Graceful stop: send Ctrl+C to the (hidden) console of $ProcId, wait. Returns $true if it exited.
function Stop-Graceful([int]$ProcId, [int]$WaitSec = 20) {
    if (-not ("BootCtl" -as [type])) {
        Add-Type -Namespace "" -Name BootCtl -MemberDefinition @'
[DllImport("kernel32.dll", SetLastError=true)] public static extern bool FreeConsole();
[DllImport("kernel32.dll", SetLastError=true)] public static extern bool AttachConsole(uint pid);
[DllImport("kernel32.dll", SetLastError=true)] public static extern bool SetConsoleCtrlHandler(IntPtr h, bool add);
[DllImport("kernel32.dll", SetLastError=true)] public static extern bool GenerateConsoleCtrlEvent(uint ev, uint grp);
'@
    }
    [void][BootCtl]::FreeConsole()
    if ([BootCtl]::AttachConsole([uint32]$ProcId)) {
        [void][BootCtl]::SetConsoleCtrlHandler([IntPtr]::Zero, $true)
        [void][BootCtl]::GenerateConsoleCtrlEvent(0, 0)
        Start-Sleep -Milliseconds 500
        [void][BootCtl]::FreeConsole()
        [void][BootCtl]::SetConsoleCtrlHandler([IntPtr]::Zero, $false)
    }
    $end = (Get-Date).AddSeconds($WaitSec)
    while ((Get-Date) -lt $end) {
        if (-not (Get-Process -Id $ProcId -ErrorAction SilentlyContinue)) { return $true }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

# ---- start logic shared by start_all and watchdog -------------------------------------------------
# Each returns $true when the process is (or, in DryRun, would be) running.

function Start-BridgeProc($P, [int]$Port, [int]$WaitTimeoutSec, [switch]$DryRun) {
    if (-not (Test-Path -LiteralPath $P.Exe)) { Write-Log "FAIL: bridge binary missing ($($P.Exe)); build with scripts\start_bridge.ps1 -BuildOnly"; return $false }
    if (-not (Test-Path -LiteralPath (Join-Path $P.Data "store"))) { Write-Log "FAIL: bridge_data\store missing: never paired; run scripts\start_bridge.ps1 once and scan the QR"; return $false }
    $env127 = @{ WA_BRIDGE_BIND = "127.0.0.1"; WHATSAPP_BRIDGE_PORT = "$Port"; WHATSAPP_WEBHOOK_URL = ""; WHATSAPP_WEBHOOK_SECRET = ""; BRIDGE_LOG_MESSAGES = "" }
    if ($DryRun) {
        Write-Plan "start bridge hidden: $($P.Exe) (workdir bridge_data, env WA_BRIDGE_BIND=127.0.0.1 port $Port, webhook vars removed) -> logs\bridge.log"
        Write-Plan "wait for /api/health connected+logged_in (backoff 1,2,4,8,15s, give up after $WaitTimeoutSec s; 'QR needed' only on the bridge's logout marker store\LOGGED_OUT)"
        Write-Plan "check port $Port listens on 127.0.0.1 only"
        Write-Plan ("binary carries the Zev Bot logout marker: " + $(if (Test-BridgePatched $P.Exe) { "yes" } else { "NO - a real start would refuse (rebuild with scripts\build_bridge_patched.ps1)" }))
        return $true
    }
    if (-not (Test-BridgePatched $P.Exe)) { Write-Log "FAIL: bin\whatsapp-bridge.exe is an UNPATCHED or OLDER build (needs $script:ZevbotPatchId); bridge not started. Run: powershell -ExecutionPolicy Bypass -File scripts\build_bridge_patched.ps1  then scripts\start_all.ps1"; return $false }
    $busy = @(Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue)
    if ($busy.Count -gt 0) { Write-Log "FAIL: port $Port is in use by a process that is not our recorded bridge; not starting"; return $false }
    New-Item -ItemType Directory -Force -Path $P.Logs | Out-Null
    $log = Join-Path $P.Logs "bridge.log"
    Rotate-Log $log
    $startedAt = Get-Date
    $wrap = Start-Detached $P.Exe "" $P.Data $log $env127
    $kid = Find-Child $wrap '^whatsapp-bridge\.exe$' 15
    if (-not $kid) { Write-Log "FAIL: bridge process did not appear (see logs\bridge.log)"; return $false }
    $cur = Read-Pids $P
    Save-Pids $P $kid $cur.pilot
    Write-Log "bridge started (pid $kid), waiting for health"
    # wait with backoff
    $delay = 1; $deadline = (Get-Date).AddSeconds($WaitTimeoutSec)
    while ((Get-Date) -lt $deadline) {
        if ($false -eq (Test-BridgeAlive $P $kid)) { Write-Log "FAIL: bridge exited right after start (see logs\bridge.log)"; return $false }
        $h = Get-Health $Port
        if ($h -and $h.logged_in -and $h.connected) {
            if (-not (Test-LoopbackOnly $Port)) { Stop-ByPid $kid -Tree; Write-Log "FAIL: port $Port listens on a non-loopback address; bridge stopped"; return $false }
            Remove-Item -LiteralPath $P.NeedsQr -ErrorAction SilentlyContinue
            Write-Log "bridge healthy: connected and logged in, loopback only"
            return $true
        }
        # A logout is ONLY the bridge's own marker (whatsmeow events.LoggedOut / a QR pairing request).
        # logged_in=false is not: whatsmeow clears it on any stream error (503 included) until it reconnects,
        # so it just means "keep waiting" here, and a timeout below is a failed start the watchdog backs off from.
        if (Test-LoggedOutMarker $P $startedAt) {
            Stop-ByPid $kid -Tree
            New-Item -ItemType Directory -Force -Path $P.State | Out-Null
            Set-Content -LiteralPath $P.NeedsQr -Value (Get-Date).ToString("o") -Encoding ASCII
            Write-Log "FAIL: session logged out: QR needed. Run scripts\start_bridge.ps1 and scan the QR (see docs\RUNNING.md)"
            return $false
        }
        Start-Sleep -Seconds $delay
        $delay = [Math]::Min($delay * 2, 15)
    }
    Write-Log "FAIL: bridge did not report connected within $WaitTimeoutSec s (process still running; will not start the pilot). Check logs\bridge.log"
    return $false
}

function Start-PilotProc($P, [string]$Python, [switch]$DryRun) {
    if ($DryRun) {
        Write-Plan "start pilot detached/hidden: $Python -m zevbot.pilot (workdir repo, PYTHONIOENCODING=utf-8) -> logs\pilot.log"
        return $true
    }
    New-Item -ItemType Directory -Force -Path $P.Logs | Out-Null
    $log = Join-Path $P.Logs "pilot.log"
    Rotate-Log $log
    $wrap = Start-Detached $Python "-u -m zevbot.pilot" $P.Repo $log @{ PYTHONIOENCODING = "utf-8"; PYTHONUTF8 = "1" }
    $kid = Find-Child $wrap '^pythonw?\.exe$' 15
    if (-not $kid) { Write-Log "FAIL: pilot process did not appear (see logs\pilot.log)"; return $false }
    Start-Sleep -Seconds 2
    if ($false -eq (Test-PilotAlive $P $kid)) { Write-Log "FAIL: pilot exited right after start (see logs\pilot.log)"; return $false }
    $cur = Read-Pids $P
    Save-Pids $P $cur.bridge $kid
    Write-Log "pilot started (pid $kid)"
    return $true
}

# Which of the autostart tasks (install_autostart.ps1) are missing. 13 Nov 2026: they had never been installed,
# so a PC restart left the bot down for an hour and nobody noticed. start_all and status say it out loud.
# The tasks are named ZevBot-* (scripts\install_autostart.ps1).
function Get-MissingAutostart([string[]]$Names = @("ZevBot-Start", "ZevBot-Watchdog")) {
    $missing = @()
    foreach ($n in $Names) {
        $ok = $false
        $t = $null
        try { $t = Get-ScheduledTask -TaskName $n -ErrorAction Stop } catch { $t = $null }
        if ($t -and [string]$t.State -ne "Disabled") { $ok = $true }
        if (-not $ok) { $missing += $n }
    }
    return ,$missing
}
function Write-AutostartState {
    $m = Get-MissingAutostart
    if ($m.Count -eq 0) {
        Write-Log "autostart: ZevBot-Start and ZevBot-Watchdog tasks installed"
    }
    else { Write-Log ("autostart: WARNING missing or disabled: " + ($m -join ", ") + ". The bot will NOT come back by itself after a restart or crash. Install: scripts\install_autostart.ps1 (docs\WATCHDOG.md)") }
}

# Mutex so start_all, watchdog and stop_all never run their start/stop logic at the same time.
function Enter-BootLock($P) {
    $h = [BitConverter]::ToString((New-Object Security.Cryptography.SHA1Managed).ComputeHash([Text.Encoding]::UTF8.GetBytes($P.Repo.ToLower()))).Replace("-", "").Substring(0, 12)
    $m = New-Object System.Threading.Mutex($false, "Local\zevbot-boot-$h")
    $got = $false
    try { $got = $m.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $got = $true }
    if (-not $got) { return $null }
    return $m
}

# Network gate for boot: DNS + TCP connect, short timeout, nothing sent. True when the host is reachable.
function Test-Network([string]$HostName = "web.whatsapp.com", [int]$Port = 443, [int]$TimeoutMs = 4000) {
    $c = New-Object System.Net.Sockets.TcpClient
    try {
        $ar = $c.BeginConnect($HostName, $Port, $null, $null)
        if ($ar.AsyncWaitHandle.WaitOne($TimeoutMs) -and $c.Connected) { return $true }
        return $false
    } catch { return $false } finally { $c.Close() }
}

# Waits up to $Minutes for the network. True = up (or came up); False = still down at the deadline (caller starts anyway).
function Wait-Network([string]$HostName, [int]$Port, [double]$Minutes, [int]$PollSec = 5) {
    if (Test-Network $HostName $Port) { return $true }
    Write-Log ("waiting for network ({0}:{1}) for up to {2} min" -f $HostName, $Port, $Minutes)
    $deadline = (Get-Date).AddMinutes($Minutes); $lastNote = Get-Date
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds $PollSec
        if (Test-Network $HostName $Port) { Write-Log "network is up"; return $true }
        if (((Get-Date) - $lastNote).TotalSeconds -ge 60) { Write-Log "waiting for network"; $lastNote = Get-Date }
    }
    Write-Log "network still down after $Minutes min; starting anyway (the watchdog handles recovery)"
    return $false
}
