<#
.SYNOPSIS
  Read-only probe for zevbot.watchdog: prints one JSON line about the bot's processes and flags.
.DESCRIPTION
  Uses the same exact PID + path/command checks as start_all (state\pids.json, never a name pattern).
  Starts, stops and writes nothing.
  bridge_alive / pilot_alive are null when the process query failed (unknown, never "down").
  Output: {"bridge_alive":..,"pilot_alive":..,"stop_bot":..,"needs_qr":..,"logged_out":..,"port":..}
  logged_out = bridge_data\store\LOGGED_OUT exists (the patched bridge's own logout marker).
  port is 0 when config.local.json is missing or invalid (the watchdog then treats health as unreachable).
#>
[CmdletBinding()]
param([string]$Repo = "")
$ErrorActionPreference = "Stop"
if (-not $Repo) { $Repo = Split-Path -Parent $PSScriptRoot }
. (Join-Path $PSScriptRoot "_boot_common.ps1")
$P = Get-BootPaths $Repo
$ids = Read-Pids $P
$port = 0
try { $port = Get-BridgePort $P } catch { $port = 0 }
$bAlive = Test-BridgeAlive $P $ids.bridge        # true / false / null = unknown
$since = $null       # with a running bridge, only a marker written by THAT process counts (older = stale)
if ($bAlive) { try { $since = (Get-Process -Id $ids.bridge -ErrorAction Stop).StartTime } catch { $since = $null } }
$o = [ordered]@{
    bridge_alive = $bAlive
    pilot_alive  = Test-PilotAlive  $P $ids.pilot
    stop_bot     = [bool](Test-Path -LiteralPath $P.Stop)
    needs_qr     = [bool](Test-Path -LiteralPath $P.NeedsQr)
    logged_out   = [bool](Test-LoggedOutMarker $P $since)
    port         = [int]$port
}
Write-Output ($o | ConvertTo-Json -Compress)
exit 0
