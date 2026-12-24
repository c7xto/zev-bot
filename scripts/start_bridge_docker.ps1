<#
.SYNOPSIS
  Alternative to start_bridge.ps1 for machines without a C compiler: build the pinned bridge image
  with its own Dockerfile and run it with the port published on 127.0.0.1 ONLY.

.DESCRIPTION
  Image: built from third_party\whatsapp-mcp-server\whatsapp-bridge (build context = that folder;
  the Dockerfile compiles with CGO_ENABLED=1 and -tags sqlite_fts5, runtime distroless, user 10001,
  workdir /app, session + databases in /app/store).
  Run: container "zevbot-bridge", --restart no, -p 127.0.0.1:<port>:8080 (never 0.0.0.0),
  WA_BRIDGE_BIND=0.0.0.0 INSIDE the container only (needed for the port mapping; the host side is
  loopback-only), no webhook variables, /app/store mounted from bridge_data\store (gitignored), so the
  linked-account check reads bridge_data\store\whatsapp.db exactly as with the native build.
  After start it confirms (docker port + Get-NetTCPConnection) that the host port listens on
  127.0.0.1 only, and removes the container otherwise.

.PARAMETER Publish  Host address to publish on. Anything other than 127.0.0.1 is refused.
.PARAMETER NoBuild  Reuse the existing zevbot-bridge:pinned image.
#>
[CmdletBinding()]
param(
    [string]$Publish = "127.0.0.1",
    [switch]$NoBuild
)
$ErrorActionPreference = "Stop"

$Repo  = Split-Path -Parent $PSScriptRoot
$Ctx   = Join-Path $Repo "third_party\whatsapp-mcp-server\whatsapp-bridge"
$Store = Join-Path $Repo "bridge_data\store"
$Cfg   = Join-Path $Repo "config.local.json"
$Name  = "zevbot-bridge"
$Image = "zevbot-bridge:pinned"

function Refuse([string]$Why, [int]$Code = 2) {
    Write-Host "REFUSED: $Why" -ForegroundColor Red
    exit $Code
}

# Disabled: the image is built from the UNPATCHED upstream source, which never writes or clears the zevbot logout
# marker (bridge_data\store\LOGGED_OUT) in the shared store. Use scripts\start_bridge.ps1 (patched build).
Refuse "the Docker bridge is an unpatched build (no logout marker); use scripts\start_bridge.ps1" 7
if ($Publish -ne "127.0.0.1") { Refuse "publish address must be 127.0.0.1 (the bridge API has no auth)" }
if (-not (Test-Path $Cfg)) { Refuse "config.local.json not found (copy config.example.json)" }
$conf = Get-Content $Cfg -Raw | ConvertFrom-Json
if ([string]$conf.bridge.host -ne "127.0.0.1") { Refuse "config bridge.host must be 127.0.0.1" }
$port = 0
if (-not [int]::TryParse([string]$conf.bridge.port, [ref]$port) -or $port -lt 1 -or $port -gt 65535) {
    Refuse "config bridge.port is not a valid port"
}

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { Refuse "docker CLI not found" 3 }
& docker info --format "{{.ServerVersion}}" *> $null
if ($LASTEXITCODE -ne 0) { Refuse "Docker daemon not running: start Docker Desktop first" 3 }
$existing = & docker ps -a --filter "name=^/$Name$" --format "{{.Names}}"
if ($existing) { Refuse "container $Name already exists. Stop/remove it first: docker stop $Name; docker rm $Name" }
$listening = Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue
if ($listening) { Refuse "port $port is already in use" }

if (-not $NoBuild) {
    & docker build -t $Image $Ctx
    if ($LASTEXITCODE -ne 0) { Refuse "docker build failed" 4 }
}

New-Item -ItemType Directory -Force -Path $Store | Out-Null
$mapping = "127.0.0.1:${port}:8080"
if (-not $mapping.StartsWith("127.0.0.1:")) { Refuse "internal error: publish mapping is not loopback" }

# No env file and no host environment pass-through: only these variables reach the container.
& docker run -d --name $Name --restart no `
    -p $mapping `
    -e WA_BRIDGE_BIND=0.0.0.0 `
    -e WHATSAPP_BRIDGE_PORT=8080 `
    -v "${Store}:/app/store" `
    $Image | Out-Null
if ($LASTEXITCODE -ne 0) { Refuse "docker run failed" 4 }

# Confirm the host side listens on 127.0.0.1 only; otherwise remove the container.
$ports = @(& docker port $Name 8080/tcp)
$badMap = @($ports | Where-Object { $_ -and ($_ -notmatch "^127\.0\.0\.1:$port$") })
Start-Sleep -Seconds 2
$listen = @(Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue)
$badListen = @($listen | Where-Object { $_.LocalAddress -ne "127.0.0.1" })
if ($ports.Count -eq 0 -or $badMap.Count -gt 0 -or $badListen.Count -gt 0) {
    & docker rm -f $Name | Out-Null
    Refuse "port $port is not loopback-only (docker port / listener check); container removed" 5
}
Write-Host "bind check OK: host port $port published on 127.0.0.1 only" -ForegroundColor Green

Write-Host ""
Write-Host "Pairing (first run): the QR expires after about 3 minutes; the REST API starts only after pairing."
Write-Host "  terminal QR : docker logs -f $Name"
Write-Host "  image file  : bridge_data\store\qr.png"
Write-Host "  scan from the bot phone: WhatsApp > Linked devices > Link a device"
Write-Host "Stop:   docker stop $Name"
Write-Host "Remove: docker rm $Name   (the session stays in bridge_data\store)"
