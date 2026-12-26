# CI only: the update of a hub that was installed from an older version (its files are in C:\hub-ci\old) the
# way the README describes it: by its own setup, started at sign-in, without a passcode at first, with another PC
# that reports. One step per call, as the account that has the hub.
param([Parameter(Mandatory = $true)][ValidateSet('old', 'updated', 'undone')][string]$Step)
. (Join-Path $PSScriptRoot '..\..\ops\over-ssh\common.ps1')
$ErrorActionPreference = 'Continue'
$old = 'C:\hub-ci\old'
$py = Join-Path $Target '.venv\Scripts\python.exe'
$ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$remote = Join-Path $HOME '.claude-hub-remote\remote.py'
$note = 'C:\hub-ci\keep.txt'
$script:failed = @()

function Need([string]$What, [bool]$Ok) {
    if ($Ok) { Write-Host "CI ok    ${Step}: $What" } else { Write-Host "::error title=old-version ${Step}::$What"; $script:failed += $What }
}
function Start-Old {
    # Its task needs somebody who is signed in to Windows. Nobody is here, so a task of ours starts what it
    # would start, with the same rights.
    $f = 'C:\hub-ci\start-old.ps1'
    Set-Content $f ". '$Source\ops\limited.ps1'; Invoke-HubLimited '$ps' '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$Target\ops\start-hub.ps1`"' '$HOME'"
    $a = New-ScheduledTaskAction -Execute $ps -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File $f"
    $p = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType S4U -RunLevel Limited
    $s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero)
    Register-ScheduledTask -TaskName start-old -Action $a -Principal $p -Settings $s -Force | Out-Null
    Start-ScheduledTask -TaskName start-old
    $until = (Get-Date).AddSeconds(120)
    while (-not (Get-Health) -and (Get-Date) -lt $until) { Start-Sleep 1 }
    return [bool](Get-Health)
}
function Get-Keep {
    # What an update must not change: secrets, passcode, the keys of other PCs. (Only a hash goes to the log.)
    $c = Get-Content (Join-Path $DataDir 'config.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $r = (Get-Content (Join-Path $DataDir 'phone.json') -Raw -Encoding UTF8 | ConvertFrom-Json).remotes.laptop
    $all = "$($c.api_token)|$($c.hook_secret)|$($c.passcode_hash)|$($c.port)|$($c.preset)|$($r.key)|$($r.added)"
    if (-not $c.passcode_hash -or -not $r) { return '' }
    $sha = [Security.Cryptography.SHA256]::Create()
    return [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($all)))
}
function Invoke-ShortJob {
    # A job that answers at once and closes. Returns the job as the hub has it in the end.
    $flag = Join-Path $HOME '.local\bin\answer.txt'
    Set-Content $flag 'x'
    Push-Location $Target
    try {
        $id = ((& $py -m hub dispatch --json --title 'One word' --max-runtime 5 default $HOME 'Say OK' | Out-String) | ConvertFrom-Json).job.id
        for ($i = 0; $i -lt 25; $i++) {
            Start-Sleep 2
            $job = @((& $py -m hub jobs --json | Out-String) | ConvertFrom-Json) | ForEach-Object { $_ } | Where-Object { $_.id -eq $id }
            if ($job -and @('queued', 'starting', 'running') -notcontains $job.status) { break }
        }
        Write-Host "CI saw   job #${id}: $($job.status) $($job.result) $($job.error)"
        return $job
    } finally { Pop-Location; Remove-Item $flag }
}
function Test-Version([string]$Of) { return (Get-FileHash (Join-Path $Target 'hub\jobs.py')).Hash -eq (Get-FileHash (Join-Path $Of 'hub\jobs.py')).Hash }
function Test-Laptop { & $py $remote status | Out-Host; return $LASTEXITCODE -eq 0 }
function Get-First { Push-Location $Target; try { return @((& $py -m hub jobs --json | Out-String) | ConvertFrom-Json) | ForEach-Object { $_ } | Where-Object { $_.id -eq 1 } } finally { Pop-Location } }

$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
if ($Step -eq 'old') {
    robocopy $old $Target /MIR /XD .venv .git __pycache__ /NFL /NDL /NJH /NJS /NP | Out-Null
    Invoke-Limited 'The setup of the old version' "Set-Location '$Target'; & powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File '$Target\setup.ps1' -Preset careful -Duet none -Chrome none -DriveReports off -Port $Port -NoStart -Yes; exit `$LASTEXITCODE" 15
    Need 'the test is set up: its setup worked' ($script:LimitedCode -eq 0)
    $t = Get-ScheduledTask -TaskName ClaudeHub -ErrorAction SilentlyContinue
    Need 'the test is set up: its task starts at sign-in' ("$($t.Principal.LogonType)" -eq 'Interactive' -and $t.Triggers[0].CimClass.CimClassName -eq 'MSFT_TaskLogonTrigger')
    Need 'the test is set up: it runs' (Start-Old)
    & (Join-Path $Target 'ops\tailscale-serve.ps1') -Ports $HttpsPort | Out-Host
    New-Item -ItemType Directory -Force (Split-Path $remote) | Out-Null
    Copy-Item (Join-Path $old 'hooks\remote.py') $remote
    Push-Location $Target
    & cmd.exe /d /c "`"$py`" -m hub remote add laptop --key-only | `"$py`" `"$remote`" install --url http://127.0.0.1:$Port --name laptop --key-stdin" | Out-Host
    & $py -c "from hub import config; config.set_passcode('ci-only-9-words')"
    Pop-Location
    Need 'the test is set up: another PC reports' (Test-Laptop)
    $job = Invoke-ShortJob
    Need 'the test is set up: the old version ran a job' ($job.id -eq 1 -and $job.status -eq 'done')
    Set-Content $note (Get-Keep)
    Need 'the test is set up: there is something to keep' ([bool](Get-Keep))
}
if ($Step -eq 'updated') {
    Need 'the new files are there' ((Test-Version $Source) -and -not (Test-Version $old))
    Need 'the hub answers' ([bool](Get-Health))
    $t = Get-ScheduledTask -TaskName ClaudeHub
    Need 'it starts with the PC now' ("$($t.Principal.LogonType)" -eq 'S4U' -and $t.Triggers[0].CimClass.CimClassName -eq 'MSFT_TaskBootTrigger')
    Need 'one supervisor and one hub run' (@(Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" | Where-Object { $_.CommandLine -match '-File "?[^"]*start-hub\.ps1' -and $_.CommandLine -notmatch 'start\.ps1' }).Count -eq 1)
    Need 'passcode, secrets and the key of the other PC are the same' ((Get-Keep) -and (Get-Keep) -eq (Get-Content $note))
    Need 'the other PC still reports, with nothing done there' (Test-Laptop)
    Need 'the old job is still in the list' ([bool](Get-First))
    $job = Invoke-ShortJob
    Need 'a short job counts as done, with its answer' ($job.status -eq 'done' -and $job.result -eq 'OK')
    Need 'the old version is kept' (Test-Path (Join-Path $Kept 'task.xml'))
    . (Join-Path $Source 'ops\limited.ps1')
    $try = 'C:\hub-ci\try.ps1'
    Set-Content $try "try { `$s = [IO.File]::Open('$Kept\task.xml', 'Open', 'Write', 'ReadWrite'); `$s.Close(); exit 21 } catch { exit 20 }"
    Need 'an ordinary program cannot change what is kept' ((Invoke-HubLimited $ps "-NoProfile -ExecutionPolicy Bypass -File $try" $HOME) -eq 20)
}
if ($Step -eq 'undone') {
    Need 'the old files are back' ((Test-Version $old) -and -not (Test-Version $Source))
    $t = Get-ScheduledTask -TaskName ClaudeHub
    Need 'its task is back' ("$($t.Principal.LogonType)" -eq 'Interactive' -and "$($t.Principal.RunLevel)" -eq 'Limited' -and $t.Triggers[0].CimClass.CimClassName -eq 'MSFT_TaskLogonTrigger')
    Need 'the old version runs with the same data' ((Get-Health) -or (Start-Old))
    Need 'passcode, secrets and the key of the other PC are the same' ((Get-Keep) -and (Get-Keep) -eq (Get-Content $note))
    Need 'the other PC still reports' (Test-Laptop)
    Need 'the jobs are still in the list' ([bool](Get-First))
}
if ($script:failed.Count) { Write-Host "CI FAILED $Step ($($script:failed.Count)): $($script:failed -join '; ')"; exit 1 }
Write-Host "CI PASSED $Step"
exit 0
