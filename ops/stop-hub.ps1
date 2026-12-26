<#
.SYNOPSIS
  Stop the Claude Hub: graceful shutdown through the local API, then make sure this hub's
  supervisor (start-hub.ps1) and server process are gone.

.DESCRIPTION
  1. Drops a stop flag so the supervisor won't restart the hub.
  2. Asks what listens on the hub's port what it is (GET /api/health, which needs no token). Only
     a Claude Hub then gets POST /api/admin/shutdown with the bearer api_token (lets DuckDB close
     cleanly). Another program on that port is left alone and never sees the token.
  3. Waits up to 90 s until the hub's own processes are gone. A closed port is not enough: a hub
     closes its port first, and its database last.
  4. Ends what is left of it then: the cmd.exe this data dir's supervisor started (found by the
     log file it writes to), the `python -m hub serve` under it, and one on this hub's port that
     accepted the shutdown request (it knew this data dir's token). Nothing else the hub started
     is ended: a Claude session goes on. A hub that refuses the token belongs to another data dir
     and is never touched.
  5. Waits for the supervisor to leave.
  Only this hub is touched (the one of -HubDir / %CLAUDE_HUB_DATA_DIR% / %USERPROFILE%\.claude-hub);
  another checkout or a trial hub with its own data dir keeps running.
  A data dir without config.json has no hub: then no port is asked at all (not the standard one
  either, which may be another hub's), and only steps 1, 4 (by log file) and 5 run.
  The hub's scheduled task stays registered; it starts the hub again at next logon
  (or now: Start-ScheduledTask <its name>, ClaudeHub unless config.json names another).

.PARAMETER Supervisor
  The start-hub.ps1 that supervises the hub, when it is not the one next to this script
  (ops\over-ssh\install.ps1 runs the new copy's stop-hub.ps1 for the installed hub).
.PARAMETER IncludeRC
  Also stop the Remote Control servers (same as ops\start-rc.ps1 -Stop).
.PARAMETER DryRun
  Only say what would be stopped.
#>
[CmdletBinding()]
param(
    [string]$HubDir = '',
    [int]$Port = 0,
    [string]$Supervisor = '',
    [switch]$IncludeRC,
    [switch]$DryRun
)

$ErrorActionPreference = 'Continue'
. (Join-Path $PSScriptRoot 'hub-common.ps1')
$hub = Get-HubSettings -DataDir $HubDir
if (-not $Port) { $Port = $hub.Port }
if (-not $Supervisor) { $Supervisor = Join-Path $PSScriptRoot 'start-hub.ps1' }
$hubLog = Join-Path $hub.LogDir 'hub.log'
$stopFlag = Join-Path $hub.DataDir 'hub.stop'
$mutexName = Get-HubMutexName $hub 'Hub'
# Without config.json no hub was set up for this data dir: no port is its own, so none is asked.
$haveConfig = Test-Path -LiteralPath $hub.ConfigPath -PathType Leaf
$noConfig = "config.json in $($hub.DataDir): no hub is set up for this data dir, so there is nothing to stop on any port."

if ($DryRun) {
    if ($haveConfig) {
        Write-Output "DRY RUN: would stop the hub on 127.0.0.1:$Port (data dir $($hub.DataDir)):"
        Write-Output '  ask it to shut down, end what is left of it, wait for its supervisor (ops\start-hub.ps1) to leave.'
        Write-Output "  The scheduled task $($hub.TaskName) stays registered."
    } else {
        Write-Output "DRY RUN: no $noConfig"
    }
    if ($IncludeRC) { & (Join-Path $PSScriptRoot 'start-rc.ps1') -Stop -DryRun -HubDir $hub.DataDir }
    return
}

function Test-HubHealth([int]$p) {
    # True when what listens on the port answers GET /api/health as a Claude Hub does. The
    # request carries no token.
    try {
        $h = Invoke-RestMethod -Method Get -Uri "http://127.0.0.1:$p/api/health" -TimeoutSec 5
        return [bool]($h -and $h.ok -eq $true -and $h.service -eq 'claude-hub')
    } catch {}
    return $false
}

function Get-PortOwner([int]$p) {
    # The `python -m hub serve` process listening on the port, if that is what listens there.
    try {
        $conn = Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction Stop | Select-Object -First 1
        if (-not $conn) { return $null }
        $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$($conn.OwningProcess)"
        if ($proc -and $proc.CommandLine -match '-m\s+hub\s+serve') { return $proc }
    } catch {}
    return $null
}

function Get-HubLeft([int]$Listener) {
    # The process numbers of what is still there of this data dir's hub: the cmd.exe its supervisor
    # started, every `python -m hub serve` under it (there are two: the .venv's python.exe starts
    # the real one), and the one that listened on the port ($Listener; 0: none).
    $py = @(Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" | Where-Object { $_.CommandLine -match '-m\s+hub\s+serve' })
    $found = @(Get-HubWrapperProcs $hubLog | ForEach-Object { [int]$_.ProcessId })
    $next = $found
    while ($next.Count) {
        $next = @($py | Where-Object { $next -contains [int]$_.ParentProcessId -and $found -notcontains [int]$_.ProcessId } | ForEach-Object { [int]$_.ProcessId })
        $found += $next
    }
    if ($Listener -and $found -notcontains $Listener -and @($py | Where-Object { [int]$_.ProcessId -eq $Listener }).Count) { $found += $Listener }
    return $found
}

if (Test-Path -LiteralPath $hub.DataDir) { New-Item -ItemType File -Force -Path $stopFlag | Out-Null }

# 1) graceful. The request carries this data dir's api_token, so it only goes to a Claude Hub
#    (asked first, without the token). A hub that accepts it is this hub; one that refuses it
#    (401/403) belongs to another data dir and is left alone, like any other program on the port.
$accepted = $false
$foreign = $false
$listener = 0
$listening = [bool]($haveConfig -and (Test-HubPort $Port))
$notHub = [bool]($listening -and -not (Test-HubHealth $Port))
if ($notHub) {
    Write-Output "What listens on 127.0.0.1:$Port is not a Claude Hub (it does not answer /api/health as one): it is left alone, and this data dir's token was not sent to it."
} elseif ($listening -and $hub.ApiToken) {
    $owner = Get-PortOwner $Port
    try {
        Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:$Port/api/admin/shutdown" `
            -Headers @{ Authorization = "Bearer $($hub.ApiToken)" } -TimeoutSec 5 | Out-Null
        $accepted = $true
        Write-Output 'Asked the hub to shut down.'
    } catch {
        $code = 0
        try { $code = [int]$_.Exception.Response.StatusCode } catch {}
        if ($code -eq 401 -or $code -eq 403) {
            $foreign = $true
            Write-Output "The hub on 127.0.0.1:$Port did not accept this data dir's token: it is another hub, left alone."
        } else {
            Write-Output "Graceful shutdown request failed ($($_.Exception.Message)); ending the process instead."
        }
    }
    if ($accepted) {
        if ($owner) { $listener = [int]$owner.ProcessId }
        $deadline = (Get-Date).AddSeconds(90)
        $sayAt = (Get-Date).AddSeconds(3)
        while ((Get-Date) -lt $deadline -and ((Test-HubPort $Port) -or @(Get-HubLeft $listener).Count)) {
            if ($sayAt -and (Get-Date) -ge $sayAt) { Write-Output 'It is still closing (this can take up to 90 s) ...'; $sayAt = $null }
            Start-Sleep -Milliseconds 500
        }
    }
}

# 2) end whatever is left of this hub, one process at a time: not as a tree, because a Claude session
#    it started is in that tree and must go on.
$left = @(Get-HubLeft $listener)
foreach ($id in $left) { Stop-Process -Id $id -Force -ErrorAction SilentlyContinue }
if ($left.Count) { Write-Output "Ended $($left.Count) leftover hub process(es)." }

# 3) the supervisor sees the stop flag as soon as the hub is gone
if (-not (Wait-HubMutexFree $mutexName 10)) {
    $sup = @(Get-HubScriptProcs $Supervisor $hub)
    foreach ($p in $sup) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
    if ($sup.Count) { Write-Output "Stopped $($sup.Count) supervisor process(es)." }
    if (-not (Wait-HubMutexFree $mutexName 3)) { Write-Output 'WARNING: a hub supervisor for this data dir is still running.' }
}
Remove-Item -LiteralPath $stopFlag -ErrorAction SilentlyContinue

if ($IncludeRC) { & (Join-Path $PSScriptRoot 'start-rc.ps1') -Stop -HubDir $hub.DataDir }

if (-not $haveConfig) { Write-Output "No $noConfig Nothing was contacted." }
elseif ($foreign) { Write-Output "Nothing of this data dir's hub is running; 127.0.0.1:$Port belongs to another hub." }
elseif (-not (Test-HubPort $Port)) { Write-Output 'Claude Hub is stopped.' }
elseif ($notHub) { Write-Output "Nothing of this data dir's hub is running; 127.0.0.1:$Port belongs to another program." }
else { Write-Output "WARNING: something still listens on 127.0.0.1:$Port." }
