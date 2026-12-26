# Goes back to the version before the last update, with the scheduled task it had. The hub's data stays:
# passcode, keys of other PCs, jobs, devices. -Force: also while jobs are running (they go on).
param([switch]$Force)
. (Join-Path $PSScriptRoot 'common.ps1')
if (-not (Test-Admin)) { Stop-Pack 'this needs an administrator window (an SSH session of an administrator is one).' }
$old = Join-Path $Kept 'hub'; $xml = Join-Path $Kept 'task.xml'
if (-not (Test-Path (Join-Path $old 'hub\setup.py')) -or -not (Test-Path $xml)) { Stop-Pack "no version from before an update in $Kept. Nothing was changed." }
$jobs = @(Get-RunningJobs)
foreach ($j in $jobs) { Say "running: $j" }
if ($jobs.Count -and -not $Force) { Stop-Pack "$($jobs.Count) job(s) running. Nothing was changed. Run this again when they are done, or now with -Force." }
$packages = (Get-FileHash (Join-Path $old 'requirements.txt')).Hash -ne (Get-FileHash (Join-Path $Target 'requirements.txt')).Hash

Say "--- Files: $Target"
& (Join-Path $Source 'ops\stop-hub.ps1') -Supervisor (Join-Path $Target 'ops\start-hub.ps1')
robocopy $old $Target /MIR /XD .venv .git __pycache__ /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { Stop-Pack "copying failed (robocopy $LASTEXITCODE). THE HUB IS OFF. Run this again." }
if ($packages) {
    Invoke-Limited "The packages of that version" "& '$Target\.venv\Scripts\python.exe' -m pip install -q -r '$Target\requirements.txt'; exit `$LASTEXITCODE"
    if ($script:LimitedCode -ne 0) { Stop-Pack 'its packages could not be installed. THE HUB IS OFF. Run this again.' }
}

Say '--- The scheduled task it had'
$text = [IO.File]::ReadAllText($xml)
$t = Register-ScheduledTask -TaskName ClaudeHub -Xml $text -Force
$start = 'logon'; if ($t.Triggers[0].CimClass.CimClassName -eq 'MSFT_TaskBootTrigger') { $start = 'boot' }
Push-Location $Target
try { & (Join-Path $Target '.venv\Scripts\python.exe') -c "from hub import config; config.update({'task_start': '$start'})" } finally { Pop-Location }
Say "ClaudeHub: $($t.Principal.LogonType), $($t.Principal.RunLevel), starts at $start"
Start-ScheduledTask -TaskName ClaudeHub
$until = (Get-Date).AddSeconds(60)
while (-not (Get-Health) -and (Get-Date) -lt $until) { Start-Sleep 2 }
if (Get-Health) { Say 'UNDONE. The version from before the update runs.'; exit 0 }
if ($start -eq 'logon') { Say 'UNDONE. The version from before the update is back, but does not run yet: it starts when you sign in to Windows on this PC.'; exit 0 }
Stop-Pack 'the version from before the update is back but does not answer. THE HUB IS OFF.'
