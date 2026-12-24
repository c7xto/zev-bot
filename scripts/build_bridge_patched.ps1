<#
.SYNOPSIS
  Build the pinned upstream bridge with a newer whatsmeow library, without touching the submodule.

.DESCRIPTION
  WhatsApp rejects old client versions ("Client outdated (405)"). The pinned upstream commit ships
  whatsmeow v0.0.0-20260622185415-5f04eac6dbbb, which WhatsApp now refuses. This script copies the
  pinned bridge source to bin\bridge-src (gitignored), sets whatsmeow to one exact newer version,
  and builds bin\whatsapp-bridge.exe with the same flags as start_bridge.ps1. The submodule in
  third_party\ is never modified. Afterwards start the bridge with: scripts\start_bridge.ps1 -NoBuild

  It also adds the logout marker (scripts\bridge_patch\zevbot_logged_out.go): store\LOGGED_OUT is written
  ONLY by whatsmeow's *events.LoggedOut handler and by a QR pairing request, and removed on a successful pairing
  and on *events.Connected. The watchdog and start_all trust nothing else as a logout (docs\WATCHDOG.md).
  Media (I1, scripts\bridge_patch\whatsmeow\zevbot_media.go): /api/download uses the message's real DirectPath from
  its stored raw_proto (the URL-derived path only when there is none), so /o1/ media no longer fails with 403.
  The patched package's Go tests run before the build. The binary carries the patch id zevbot-bridge-patch-v3;
  start_bridge.ps1 and start_all refuse any binary without it (an unpatched or an older patched build).
.PARAMETER PatchOnly  Copy and patch into -Work, then stop (no gcc / go needed). Used by the tests.
#>
[CmdletBinding()]
param(
    [string]$WhatsmeowVersion = "v0.0.0-20261107160454-79dc2a8c33df",
    [string]$Src = "", [string]$Work = "", [string]$Exe = "",
    [switch]$PatchOnly
)
$ErrorActionPreference = "Stop"

$Repo = Split-Path -Parent $PSScriptRoot
$Bin  = Join-Path $Repo "bin"
if (-not $Src)  { $Src  = Join-Path $Repo "third_party\whatsapp-mcp-server\whatsapp-bridge" }
if (-not $Work) { $Work = Join-Path $Bin "bridge-src" }
if (-not $Exe)  { $Exe  = Join-Path $Bin "whatsapp-bridge.exe" }
$PatchDir = Join-Path $PSScriptRoot "bridge_patch"

function Refuse([string]$Why, [int]$Code = 2) {
    Write-Host "REFUSED: $Why" -ForegroundColor Red
    exit $Code
}

if ($WhatsmeowVersion -notmatch '^v\d+\.\d+\.\d+(-[0-9]{14}-[0-9a-f]{12})?$') { Refuse "whatsmeow version must be one exact version, not a range or 'latest'" }
if (-not (Test-Path (Join-Path $Src "go.mod"))) { Refuse "pinned bridge source not found; run: git submodule update --init" }

# Fresh copy of the pinned source (never edit the submodule), plus the Zev Bot patch files.
if (Test-Path $Work) { Remove-Item $Work -Recurse -Force }
New-Item -ItemType Directory -Path $Work | Out-Null
Get-ChildItem $Src -File | Where-Object { $_.Name -match '\.(go|mod|sum)$' } | Copy-Item -Destination $Work
Get-ChildItem $PatchDir -File -Filter "*.go" | Copy-Item -Destination $Work
Get-ChildItem (Join-Path $PatchDir "whatsmeow") -File -Filter "*.go" -ErrorAction SilentlyContinue | Copy-Item -Destination $Work

# Source patch for the newer whatsmeow API (blocklist + status text only; neither is used by the pilot).
# Each target must occur exactly once, or the build stops.
$mainGo = Join-Path $Work "main.go"
$code = [System.IO.File]::ReadAllText($mainGo)
$patches = [ordered]@{
    'client.GetBlocklist(r.Context())'                 = 'client.GetBlocklist(r.Context(), "")'
    'len(bl.JIDs)'                                     = 'len(bl.Items)'
    'for _, j := range bl.JIDs {'                      = 'for _, it := range bl.Items { j := it.PN; if j.IsEmpty() { j = it.LID }'
    'events.BlocklistChangeActionBlock)'               = 'events.BlocklistChangeActionBlock, "")'
    'events.BlocklistChangeActionUnblock)'             = 'events.BlocklistChangeActionUnblock, "")'
    'client.SetStatusMessage(r.Context(), req.Message)' = 'client.SetStatusMessage(r.Context(), types.SetStatusInput{Text: &req.Message})'
    # Media download: keep the URL's query in the direct path. whatsmeow's Download uses ONLY the direct path
    # (+ "&hash=..."); /o1/ media (e.g. sent by another whatsmeow client) needs the signed oh/oe/_nc_sid
    # parameters, else the CDN answers 403 and the bridge falls back to a media retry that never comes.
    'pathPart = strings.SplitN(pathPart, "?", 2)[0]'   = '// query kept: the CDN needs the signed oh/oe parameters (403 without them)'
    # logout marker (zevbot_logged_out.go): the only logout signal. Not the "not logged in" startup notice:
    # that also prints on a paired device when a stream error hits right after start.
    'logger.Warnf("Device logged out, please scan QR code to log in again")' = 'logger.Warnf("Device logged out, please scan QR code to log in again"); markLoggedOut("events.LoggedOut")'
    'if evt.Event == "code" {'                         = 'if evt.Event == "code" { markLoggedOut("qr_pairing")'
    '} else if evt.Event == "success" {'               = '} else if evt.Event == "success" { clearLoggedOut()'
    'logger.Infof("Connected to WhatsApp")'            = 'logger.Infof("Connected to WhatsApp"); if client.Store.ID != nil { clearLoggedOut() }'
    # a marker left from an old process while the store has a device ID again is stale: clear it at startup
    'if client.Store.ID == nil {'                      = 'if client.Store.ID != nil { clearLoggedOut() }; if client.Store.ID == nil {'
    # I1: the message's real DirectPath (zevbot_media.go) wins over the one rebuilt from the URL
    'directPath := extractDirectPathFromURL(url)'      = 'directPath := extractDirectPathFromURL(url); if dp := zevbotDirectPath(messageStore.db, messageID, chatJID); dp != "" { directPath = dp }'
    # M3 (zevbot_stream.go): no whole-response write limit on the event stream; every other endpoint keeps it
    'flusher, ok := w.(http.Flusher)'                  = 'w = zevbotStream(w); flusher, ok := w.(http.Flusher)'
    # M5 (zevbot_auth.go): token, loopback Host and no browser Origin on every endpoint; no account name without token
    'Handler:           mux,'                           = 'Handler:           zevbotGuard(mux),'
    'resp.PushName = client.Store.PushName'            = 'resp.PushName = zevbotPushName(r, client.Store.PushName)'
}
foreach ($k in $patches.Keys) {
    $n = ([regex]::Matches($code, [regex]::Escape($k))).Count
    if ($n -ne 1) { Refuse "patch target found $n times (expected 1): $k" 5 }
    $code = $code.Replace($k, $patches[$k])
}
[System.IO.File]::WriteAllText($mainGo, $code)
foreach ($f in @("zevbot_logged_out.go", "zevbot_logged_out_test.go", "zevbot_media.go", "zevbot_media_test.go", "zevbot_stream.go", "zevbot_stream_test.go", "zevbot_auth.go", "zevbot_auth_test.go")) {
    if (-not (Test-Path (Join-Path $Work $f))) { Refuse "Zev Bot patch file missing: scripts\bridge_patch\[whatsmeow\]$f" 5 }
}
Write-Host "patched main.go: newer whatsmeow API + media direct path (7) + logout marker (5) + real DirectPath (1) + event stream deadline (1) + API auth (2) = $($patches.Count) changes"
if ($PatchOnly) { Write-Host "patch only: $Work"; exit 0 }

# Project-local MinGW-w64 for cgo (go-sqlite3), this process only.
$localGcc = Join-Path $Repo "bin\mingw-x\mingw64\bin"
if (Test-Path (Join-Path $localGcc "gcc.exe")) { $env:PATH = "$localGcc;$env:PATH" }
if (-not (Get-Command gcc -ErrorAction SilentlyContinue)) { Refuse "gcc not found (expected bin\mingw-x\mingw64\bin)" 3 }

Push-Location $Work
# go writes progress lines (e.g. "go: upgraded go ...") to stderr; Windows PowerShell 5.1 turns
# those into terminating errors under "Stop". Every go call below checks $LASTEXITCODE instead.
$prevEAP = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
    $env:CGO_ENABLED = "1"
    & go get "go.mau.fi/whatsmeow@$WhatsmeowVersion"
    if ($LASTEXITCODE -ne 0) { Refuse "go get whatsmeow failed" 4 }
    & go mod tidy
    if ($LASTEXITCODE -ne 0) { Refuse "go mod tidy failed" 4 }
    & go test -tags "sqlite_fts5" -run "TestLoggedOutMarker|TestZevbotDirectPath|TestZevbotStream|TestZevbotAuth" -count=1 .
    if ($LASTEXITCODE -ne 0) { Refuse "Zev Bot patch tests failed (logout marker / media direct path)" 4 }
    & go build -tags "sqlite_fts5" -trimpath -o $Exe .
    if ($LASTEXITCODE -ne 0) { Refuse "go build failed (the newer whatsmeow may have changed its API; send this output to Claude)" 4 }
    $used = (& go list -m go.mau.fi/whatsmeow)
} finally {
    $ErrorActionPreference = $prevEAP
    Pop-Location
}
. (Join-Path $PSScriptRoot "_boot_common.ps1")
if (-not (Test-BridgePatched $Exe)) { Refuse "built binary does not contain the Zev Bot patch id; do not use it" 6 }
Write-Host "built $Exe (Zev Bot patch id present: logout marker + media direct path)"
Write-Host "using $used"
Write-Host "next: powershell -ExecutionPolicy Bypass -File scripts\start_bridge.ps1 -NoBuild"
