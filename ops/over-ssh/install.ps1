# Installs or updates the hub on this PC. Safe to run again. -Force: also while jobs are running.
param([switch]$Force)
. (Join-Path $PSScriptRoot 'common.ps1')
if (-not (Test-Admin)) { Stop-Pack 'this needs an administrator window (an SSH session of an administrator is one).' }
if (-not (Find-Claude)) { Stop-Pack 'claude.exe was not found. Run check.ps1.' }
$src = $Source
if (-not (Test-Path (Join-Path $src 'hub\push.py'))) { Stop-Pack "not a complete copy of the repository: $src" }
if ($src -eq $Target) { Stop-Pack "run this from the copy, not from $Target" }
$h = Get-Health
if ((Test-Port $Port) -and -not ($h -and $h.service -eq 'claude-hub')) { Stop-Pack "port $Port is used by another program." }
$other = @(Get-OtherServe)
if ($other.Count) { Stop-Pack "Tailscale serves $($other -join ', ') on https port $HttpsPort already, and the hub needs that port. Nothing was changed." }
if ($h) {
    $jobs = @(Get-RunningJobs)
    foreach ($j in $jobs) { Say "running: $j" }
    if ($jobs.Count -and -not $Force) { Stop-Pack "$($jobs.Count) job(s) running. Nothing was changed. Run this again when they are done, or now with -Force: they go on, but nobody watches them until the hub is back." }
}
$task = Get-ScheduledTask -TaskName ClaudeHub -ErrorAction SilentlyContinue      # there: this is an update
$before = (& $Ts serve status | Out-String)

function Stop-Install([string]$t) {
    # For a failure after the hub was stopped: start it again if there was one, and say how it stands.
    if (-not $task) { Stop-Pack "$t The hub is not running and not shared." }
    Say "--- $t Starting the hub again"
    Enable-ScheduledTask -TaskName ClaudeHub -ErrorAction SilentlyContinue | Out-Null
    $until = (Get-Date).AddSeconds(90)
    while (-not (Get-Health) -and (Get-Date) -lt $until) {
        # (a task that is just ending ignores a start)
        if ("$((Get-ScheduledTask -TaskName ClaudeHub -ErrorAction SilentlyContinue).State)" -ne 'Running') { Start-ScheduledTask -TaskName ClaudeHub -ErrorAction SilentlyContinue }
        Start-Sleep 3
    }
    if (Get-Health) { Stop-Pack "$t The update is not finished, but the hub is running again. Run install.ps1 again." }
    Stop-Pack "$t THE HUB IS OFF and does not start: no notifications and no night jobs until install.ps1 ends with INSTALLED."
}

function Test-SameVersion {
    # Is what is installed this copy already? (Then an update that failed is repeated: what was kept stays.)
    foreach ($f in Get-ChildItem -LiteralPath (Join-Path $src 'hub'), (Join-Path $src 'ops'), (Join-Path $src 'hooks') -Recurse -File) {
        if ($f.FullName -match '__pycache__') { continue }
        $there = Join-Path $Target $f.FullName.Substring($src.Length + 1)
        if (-not (Test-Path -LiteralPath $there) -or (Get-FileHash -LiteralPath $there).Hash -ne (Get-FileHash -LiteralPath $f.FullName).Hash) { return $false }
    }
    return $true
}

Say "--- Files: $Target"
if (Test-Path $Target) {
    if (-not (Test-Path (Join-Path $Target 'hub\setup.py'))) { Stop-Pack "$Target exists and is not a Claude Hub." }
    # The new copy's script: this window is an administrator's, and the installed files could have been changed by a job.
    # Its task is switched off meanwhile: so nothing starts the hub in the middle.
    if ($task) { $taskXml = $task | Export-ScheduledTask; Disable-ScheduledTask -TaskName ClaudeHub | Out-Null }
    & (Join-Path $src 'ops\stop-hub.ps1') -Supervisor (Join-Path $Target 'ops\start-hub.ps1')
}
if ($task -and (Test-Path $Target) -and -not (Test-SameVersion)) {
    # The version there is now, for undo.ps1: where only an administrator can change it.
    try {
        New-Item -ItemType Directory -Force $Kept | Out-Null
        robocopy $Target (Join-Path $Kept 'hub') /MIR /XD .venv .git __pycache__ /NFL /NDL /NJH /NJS /NP | Out-Null
        if ($LASTEXITCODE -ge 8) { throw "robocopy $LASTEXITCODE" }
        [IO.File]::WriteAllText((Join-Path $Kept 'task.xml'), $taskXml, [Text.Encoding]::Unicode)
        Say "The version before this one is kept in $Kept (to go back: undo.ps1)."
    } catch { Stop-Install "The version before this one could not be kept ($($_.Exception.Message)), so nothing was replaced." }
}
robocopy $src $Target /MIR /XD .venv .git __pycache__ /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { Stop-Install "Copying failed (robocopy $LASTEXITCODE)." }

Invoke-Limited "The hub's own setup (careful preset, Duet connection off, no start)" @"
Set-Location '$Target'
& powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File '$Target\setup.ps1' -Preset careful -Duet none -Chrome none -DriveReports off -Port $Port -NoTasks -NoStart -Yes
exit `$LASTEXITCODE
"@ 20
if ($script:LimitedCode -ne 0) { Stop-Install "Setup ended with $($script:LimitedCode) (see above)." }

Say '--- Start with the PC, for whoever is signed in or nobody'
$py = Join-Path $Target '.venv\Scripts\python.exe'
Push-Location $Target
try { & $py -m hub.setup tasks install --at-boot; $rc = $LASTEXITCODE } finally { Pop-Location }
if ($rc -ne 0) { Stop-Install 'The scheduled task could not be registered.' }
Enable-ScheduledTask -TaskName ClaudeHub | Out-Null
Start-ScheduledTask -TaskName ClaudeHub
$until = (Get-Date).AddSeconds(120)      # the first start also fetches the search extension (47 MB)
while (-not ($h = Get-Health) -and (Get-Date) -lt $until) { Start-Sleep 2 }
if (-not $h) { Get-Content (Join-Path $DataDir 'logs\hub.log'), (Join-Path $env:ProgramFiles 'ClaudeHub\start.log') -Tail 20 -ErrorAction SilentlyContinue; Stop-Pack 'the hub does not answer.' }
$t = Get-ScheduledTask -TaskName ClaudeHub
Say "ClaudeHub: $($t.State), $($t.Principal.LogonType), $($t.Principal.RunLevel), trigger $($t.Triggers[0].CimClass.CimClassName)"
Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -match '-m hub serve' } | ForEach-Object { "process $($_.ProcessId) in Windows session $($_.SessionId)" }

Say "--- Your own devices only: Tailscale, https port $HttpsPort"
& (Join-Path $Target 'ops\tailscale-serve.ps1') -Ports $HttpsPort
$after = (& $Ts serve status | Out-String)
foreach ($line in ($before -split "`r?`n" | Where-Object { $_.Trim() -and $_ -notmatch 'No serve config' })) {
    if (-not $after.Contains($line.Trim())) { Say "WARNING: this line of tailscale serve status is gone: $line" }
}
& $Ts serve status
$dns = ((& $Ts status --json | Out-String | ConvertFrom-Json).Self.DNSName).TrimEnd('.')
$url = "https://${dns}:$HttpsPort"

Say ''
Say "INSTALLED  $url"
if (-not $h.login_configured) { Say 'No passcode yet: only you set it (see README.md, step 4).' }
exit 0
