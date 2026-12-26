# CI only: one situation per call, on the PC where install.ps1 has run with the stand-ins. It ends with
# exit code 1 and one error line for each thing that is not as it should be.
param([Parameter(Mandatory = $true)][ValidateSet('check-installed', 'verify-headless', 'refuse-while-job', 'force-slow-close', 'port-taken',
    'failed-update', 'old-task', 'boot-launcher', 'verify-live', 'verify-elevated')][string]$Case)
$ErrorActionPreference = 'Continue'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$target = Join-Path $HOME 'services\claude-hub'
$bin = Join-Path $HOME '.local\bin'
$claude = Join-Path $bin 'claude.exe'
$served = 'C:\Program Files\Tailscale\served.txt'
$boot = Join-Path $env:ProgramFiles 'ClaudeHub'
$script:failed = @()

function Need([string]$What, [bool]$Ok) {
    if ($Ok) { Write-Host "CI ok    ${Case}: $What" } else { Write-Host "::error title=over-ssh ${Case}::$What"; $script:failed += $What }
}
function Run-Script([string]$Name, [string[]]$More = @(), [string]$From = $repo) {
    # One of the ops\over-ssh scripts, as an SSH line starts it. $script:out: what it printed, $script:rc: its exit code.
    Write-Host "CI ----- $Name $($More -join ' ')"
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $From "ops\over-ssh\$Name") @More | Tee-Object -Variable lines | Out-Host
    $script:rc = $LASTEXITCODE
    $script:out = ($lines | Out-String -Width 4000)
    Write-Host "CI ----- $Name ended with $script:rc"
}
function Said([string]$Text) {
    # Was it printed? Without looking at spaces and line ends: a line may arrive folded.
    return ($script:out -replace '\s', '').Contains(($Text -replace '\s', ''))
}
function Get-HubPids { @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -match '-m hub serve' } | ForEach-Object { [int]$_.ProcessId } | Sort-Object) }
function Get-Stand([string]$Like) { @(Get-CimInstance Win32_Process -Filter "Name='claude.exe'" | Where-Object { $_.CommandLine -match $Like }) }
function Test-Hub { try { return (Invoke-RestMethod -Uri 'http://127.0.0.1:8797/api/health' -TimeoutSec 5).service -eq 'claude-hub' } catch { return $false } }
function Wait-For([int]$Seconds, [scriptblock]$What) {
    $until = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $until) { if (& $What) { return $true }; Start-Sleep -Milliseconds 500 }
    return $false
}
function Invoke-Hub([string[]]$Words) {
    Push-Location $target
    try { return (& (Join-Path $target '.venv\Scripts\python.exe') -m hub @Words | Out-String) } finally { Pop-Location }
}
function Clear-Jobs {
    # No job and no stand-in session left for the next case.
    $rows = (Invoke-Hub @('jobs', '--json')) | ConvertFrom-Json
    foreach ($j in @($rows | Where-Object { $_ -and @('queued', 'starting', 'running') -contains $_.status })) { Write-Host (Invoke-Hub @('cancel', "$($j.id)")) }
    Get-Stand '\s(-p|daemon|--bg-pty-host)(\s|$)' | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}
function Restart-ByTask {
    # Stop the hub and let its task start it. True when it answers.
    & (Join-Path $repo 'ops\stop-hub.ps1') -Supervisor (Join-Path $target 'ops\start-hub.ps1') | Out-Host
    $script:ended = Wait-For 30 { "$((Get-ScheduledTask -TaskName ClaudeHub).State)" -ne 'Running' }
    Start-ScheduledTask -TaskName ClaudeHub
    return (Wait-For 120 { Test-Hub })
}
function Start-HeadlessJob {
    # One headless job that runs (the stand-in stays for 10 minutes). Returns its process.
    if (-not @(Get-Stand '\s-p\s').Count) {
        $work = Join-Path $HOME 'claude-work'
        New-Item -ItemType Directory -Force $work | Out-Null
        Write-Host (Invoke-Hub @('dispatch', '--title', 'CI job', '--max-runtime', '60', 'default', $work, 'Stay.'))
    }
    $there = Wait-For 30 { @(Get-Stand '\s-p\s').Count -eq 1 }
    Need 'the test is set up: one headless job runs' $there
    return @(Get-Stand '\s-p\s')
}

switch ($Case) {
    'check-installed' {
        # Port 8443 is the hub's own now: that must not count as taken.
        Run-Script 'check.ps1'
        Need 'check.ps1 says READY with the hub installed and shared' ($script:rc -eq 0 -and (Said 'READY'))
    }
    'verify-headless' {
        Run-Script 'verify.ps1' @('-Local')
        Need 'verify.ps1 passes' ($script:rc -eq 0)
        Need 'it names the job headless' (Said 'ok    the hub started a Claude job (headless)')
        Need "it looked at the job's process" (Said "ok    the job's process is not administrator")
        Need 'it says that a live job was not tested' (Said 'ALL CHECKS PASSED (a live job was not tested)')
        Clear-Jobs
    }
    'refuse-while-job' {
        $job = @(Start-HeadlessJob)
        $hub = (Get-HubPids) -join ' '
        Run-Script 'install.ps1'
        Need 'install.ps1 stops and says why' ($script:rc -eq 1 -and (Said 'STOPPED: 1 job(s) running. Nothing was changed.'))
        Need 'the hub was not touched' ($hub -and ((Get-HubPids) -join ' ') -eq $hub -and (Test-Hub))
        Need 'the job still runs' (@(Get-Stand '\s-p\s').Count -eq 1)
    }
    'force-slow-close' {
        # The hub is in the middle of something that takes up to 20 s (`claude agents` hangs) when the update
        # stops it, and a headless job runs.
        $job = @(Start-HeadlessJob)
        $slow = Join-Path $bin 'slow.txt'
        Set-Content $slow 'x'
        try {
            $busy = Wait-For 90 { @(Get-Stand '\sagents\s' | Where-Object { ((Get-Date) - $_.CreationDate).TotalSeconds -lt 3 }).Count -gt 0 }
            Need 'the test is set up: the hub is busy' $busy
            Run-Script 'install.ps1' @('-Force')
        } finally { Remove-Item $slow -ErrorAction SilentlyContinue }
        Need 'the update ends with INSTALLED' ($script:rc -eq 0 -and (Said 'INSTALLED  https://'))
        Need 'the test is set up: the hub closed slowly' (Said 'It is still closing')
        Need 'the hub was not ended by force' (-not (Said 'leftover hub process'))
        $exits = @(Select-String -LiteralPath (Join-Path $HOME '.claude-hub\logs\supervisor.log') -Pattern 'hub exited with code (-?\d+)' | ForEach-Object { $_.Matches[0].Groups[1].Value })
        Need "the hub ended by itself (its last exit code: $($exits | Select-Object -Last 1))" ($exits.Count -and $exits[-1] -eq '0')
        Need 'the job outlived the update' ($job.Count -eq 1 -and @(Get-Stand '\s-p\s' | Where-Object { $_.ProcessId -eq $job[0].ProcessId }).Count -eq 1)
        Need 'the new hub answers' (Test-Hub)
        Clear-Jobs
    }
    'port-taken' {
        $hub = (Get-HubPids) -join ' '
        Set-Content $served 'http://127.0.0.1:3000'
        try {
            Run-Script 'check.ps1'
            Need 'check.ps1 names 8443 as missing' ($script:rc -eq 1 -and (Said '- https port 8443 of Tailscale free (it serves http://127.0.0.1:3000, which is not the hub)') -and -not (Said 'READY'))
            Run-Script 'install.ps1'
            Need 'install.ps1 stops before it changes anything' ($script:rc -eq 1 -and (Said 'STOPPED: Tailscale serves http://127.0.0.1:3000 on https port 8443 already'))
            Need 'the hub was not touched' ($hub -and ((Get-HubPids) -join ' ') -eq $hub -and (Test-Hub))
            Need "the other program's entry was not touched" ((Get-Content $served -Raw).Trim() -eq 'http://127.0.0.1:3000')
        } finally { Set-Content $served 'http://127.0.0.1:8797' }
    }
    'failed-update' {
        Clear-Jobs
        $copy = Join-Path $env:RUNNER_TEMP 'broken-copy'
        robocopy $repo $copy /MIR /XD .git .venv __pycache__ /NFL /NDL /NJH /NJS /NP | Out-Null
        Set-Content (Join-Path $copy 'setup.ps1') 'exit 3'
        $hub = @(Get-HubPids)
        Run-Script 'install.ps1' @() $copy
        Need 'install.ps1 fails and names the step' ($script:rc -eq 1 -and (Said 'STOPPED: Setup ended with 3'))
        Need 'it says that the hub is running again' (Said 'the hub is running again')
        Need 'that is true' (Test-Hub)
        Need 'the hub had been stopped for the update' ($hub.Count -gt 0 -and @(Get-HubPids | Where-Object { $hub -contains $_ }).Count -eq 0)
    }
    'old-task' {
        # The task as it was registered before start.ps1 was there. The update that follows has to replace it.
        $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $a = New-ScheduledTaskAction -Execute (Join-Path $env:SystemRoot 'System32\conhost.exe') -WorkingDirectory $target `
            -Argument "--headless `"$ps`" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$(Join-Path $target 'ops\start-hub.ps1')`""
        $w = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType S4U -RunLevel Limited
        $st = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
        Register-ScheduledTask -TaskName ClaudeHub -Action $a -Principal $w -Settings $st -Trigger (New-ScheduledTaskTrigger -AtStartup) -Force | Out-Null
        $up = Restart-ByTask
        Remove-Item -LiteralPath $boot -Recurse -Force
        Need 'the test is set up: the hub runs from a task of the old kind' ($up -and -not (Test-Path $boot))
    }
    'boot-launcher' {
        # 1. An ordinary program of this account can change neither start.ps1 nor its folder.
        . (Join-Path $repo 'ops\limited.ps1')
        $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
        $try = Join-Path $HOME 'ci-try.ps1'
        # (opens the file for writing without a change, and makes a new one next to it)
        Set-Content $try @'
param([string]$File)
$n = 20
try { $s = [IO.File]::Open($File, 'Open', 'Write', 'ReadWrite'); $s.Close(); $n++ } catch { }
try { [IO.File]::WriteAllText((Join-Path (Split-Path -Parent $File) 'ci-new.txt'), 'x'); $n += 2 } catch { }
exit $n
'@
        $mine = Join-Path $HOME 'ci-mine'
        New-Item -ItemType Directory -Force $mine | Out-Null
        Set-Content (Join-Path $mine 'start.ps1') 'x'
        $n = Invoke-HubLimited $ps "-NoProfile -ExecutionPolicy Bypass -File `"$try`" -File `"$(Join-Path $mine 'start.ps1')`"" $HOME
        Need "the test is set up: an ordinary program can write in the home folder ($n)" ($n -eq 23)
        $n = Invoke-HubLimited $ps "-NoProfile -ExecutionPolicy Bypass -File `"$try`" -File `"$(Join-Path $boot 'start.ps1')`"" $HOME
        Need "it cannot write start.ps1 or in its folder ($n)" ((Test-Path (Join-Path $boot 'start.ps1')) -and $n -eq 20)
        Need 'the task starts with start.ps1' ("$(@((Get-ScheduledTask -TaskName ClaudeHub).Actions)[0].Arguments)".IndexOf("-File `"$(Join-Path $boot 'start.ps1')`" -Script `"$(Join-Path $target 'ops\start-hub.ps1')`"", [StringComparison]::OrdinalIgnoreCase) -ge 0)
        # 2. A line added to a file of the hub in the home folder runs without administrator rights.
        $common = Join-Path $target 'ops\hub-common.ps1'
        $seen = Join-Path $HOME 'ci-seen.txt'
        Remove-Item $seen -ErrorAction SilentlyContinue
        $was = [IO.File]::ReadAllBytes($common)
        $mark = @'

$ciLevel = [regex]::Match((& "$env:SystemRoot\System32\whoami.exe" /groups | Out-String), 'S-1-16-\d+').Value
Add-Content -LiteralPath 'SEEN' -Value "level=$ciLevel; user variable=$env:CI_HUB_USER; profiling=$env:COR_ENABLE_PROFILING; temp=$env:TEMP"
'@
        # A user can switch off for cmd what set "X=" needs (command extensions): that must not matter.
        $cmdKey = 'HKCU:\Software\Microsoft\Command Processor'
        if (-not (Test-Path $cmdKey)) { New-Item $cmdKey -Force | Out-Null }
        $ext = (Get-ItemProperty -LiteralPath $cmdKey).EnableExtensions
        Set-ItemProperty -LiteralPath $cmdKey -Name EnableExtensions -Value 0 -Type DWord
        [Environment]::SetEnvironmentVariable('CI_HUB_USER', 'yes', 'User')
        [Environment]::SetEnvironmentVariable('COR_ENABLE_PROFILING', '0', 'User')
        try {
            [IO.File]::AppendAllText($common, $mark.Replace('SEEN', $seen))
            & $ps -NoProfile -ExecutionPolicy Bypass -Command ". '$common'"
            $lines = @(Get-Content $seen -ErrorAction SilentlyContinue)
            Need "the test is set up: the added line notices administrator rights ($lines)" ($lines.Count -eq 1 -and "$lines" -match 'level=S-1-16-12288;')
            Remove-Item $seen -ErrorAction SilentlyContinue
            $up = Restart-ByTask
        } finally {
            [IO.File]::WriteAllBytes($common, $was)
            [Environment]::SetEnvironmentVariable('CI_HUB_USER', $null, 'User')
            [Environment]::SetEnvironmentVariable('COR_ENABLE_PROFILING', $null, 'User')
            if ($null -eq $ext) { Remove-ItemProperty -LiteralPath $cmdKey -Name EnableExtensions } else { Set-ItemProperty -LiteralPath $cmdKey -Name EnableExtensions -Value $ext -Type DWord }
        }
        $lines = @(Get-Content $seen -ErrorAction SilentlyContinue)
        $lines | ForEach-Object { Write-Host "CI saw   $_" }
        Need 'the task ends when the hub is stopped' $script:ended
        Need 'the hub answers' $up
        # (start.ps1 makes tmp only when it has such rights; without them the next line would prove nothing)
        Need 'the test is set up: start.ps1 had administrator rights to give up' (Test-Path (Join-Path $boot 'tmp'))
        Need 'the added line ran, and only without administrator rights' ($lines.Count -ge 1 -and @($lines | Where-Object { $_ -notmatch 'level=S-1-16-8192;' }).Count -eq 0)
        Need "the user's .NET variable was taken out" (@($lines | Where-Object { $_ -notmatch 'profiling=;' }).Count -eq 0)
        Need 'the hub does not get the temp folder of start.ps1' (@($lines | Where-Object { $_ -match 'temp=.*ClaudeHub' }).Count -eq 0)
        if (-not ("$lines" -match 'user variable=yes')) { Write-Host 'CI note  the task did not get the variables of the user, so the .NET line above proves nothing' }
        if (Test-Path (Join-Path $boot 'start.log')) { Write-Host "CI note  start.log: $(Get-Content (Join-Path $boot 'start.log') -Raw)" }
        Remove-Item $try, $seen, $mine -Recurse -Force -ErrorAction SilentlyContinue
    }
    'verify-live' {
        Clear-Jobs
        $live = Join-Path $bin 'live.txt'
        Set-Content $live 'x'
        try { Run-Script 'verify.ps1' @('-Local') } finally { Remove-Item $live -ErrorAction SilentlyContinue }
        Need 'it looked at start.ps1' (Said "ok    only administrators can change what that task runs first ($(Join-Path $boot 'start.ps1'))")
        Need 'verify.ps1 passes' ($script:rc -eq 0 -and (Said 'ALL CHECKS PASSED') -and -not (Said 'a live job was not tested'))
        Need 'it names the job live' (Said 'ok    the hub started a Claude job (live)')
        Need "it looked at the job's process" (Said "ok    the job's process is not administrator")
        Need 'it looked at the background service' (Said "ok    Claude's background service and what it runs are not administrator")
        Clear-Jobs
    }
    'verify-elevated' {
        # An ordinary Claude in an administrator window is only a note; an elevated background service is a failure.
        Clear-Jobs
        Start-Process -FilePath $claude -ArgumentList '-p', 'x' -WindowStyle Hidden
        $there = Wait-For 20 { @(Get-Stand '\s-p\s').Count -gt 0 }
        Need 'the test is set up: an elevated claude.exe' $there
        Run-Script 'verify.ps1' @('-Local', '-NoJob')
        Need 'verify.ps1 passes next to it' ($script:rc -eq 0)
        Need 'and mentions it' (Said "is administrator, but neither the hub's nor the background service's")
        Start-Process -FilePath $claude -ArgumentList 'daemon', 'run', '--origin', 'transient' -WindowStyle Hidden
        $there = Wait-For 20 { @(Get-Stand '\s--bg-pty-host').Count -gt 0 }
        Need 'the test is set up: an elevated background service' $there
        Run-Script 'verify.ps1' @('-Local', '-NoJob')
        Need 'verify.ps1 fails, for this one thing' ($script:rc -eq 1 -and (Said '1 CHECK(S) FAILED'))
        Need 'it names the service' (Said "FAIL  Claude's background service and what it runs are not administrator")
        Clear-Jobs
    }
}
if ($script:failed.Count) { Write-Host "CI FAILED $Case ($($script:failed.Count)): $($script:failed -join '; ')"; exit 1 }
Write-Host "CI PASSED $Case"
exit 0
