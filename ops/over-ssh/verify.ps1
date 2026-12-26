# Tests the installed hub. Kills the hub once to see it come back; touches nothing else.
# -Local tests it without the Tailscale address (for a PC without Tailscale); -NoJob starts no Claude job.
param([switch]$Local, [switch]$NoJob)
. (Join-Path $PSScriptRoot 'common.ps1')
$ErrorActionPreference = 'Continue'
$bad = 0
function Check([string]$what, [bool]$ok) { if ($ok) { Say "ok    $what" } else { Say "FAIL  $what"; $script:bad++ } }
$dns = ((& $Ts status --json | Out-String | ConvertFrom-Json).Self.DNSName).TrimEnd('.')
$url = "https://${dns}:$HttpsPort"
$as = @()
if ($Local) { $url = "http://127.0.0.1:$Port"; $as = @('-H', "Host: ${dns}:$HttpsPort", '-H', 'X-Forwarded-For: 100.64.0.9') }
function Code([string]$u, [string[]]$more = @()) {
    return [int](& "$env:SystemRoot\System32\curl.exe" -s -o NUL -m 15 -w '%{http_code}' @as @more $u)
}
function Get-Changers([string]$Path) {
    # Who may change this file or folder, besides Windows and administrators ('nothing there' when it is not).
    if (-not $Path -or -not (Test-Path -LiteralPath $Path)) { return 'nothing there' }
    $type = [Security.Principal.SecurityIdentifier]
    $good = 'S-1-5-18', 'S-1-5-32-544'
    $acl = Get-Acl -LiteralPath $Path
    $owner = $acl.GetOwner($type).Value
    if ($good -notcontains $owner) { "owner $owner" }
    foreach ($rule in $acl.GetAccessRules($true, $true, $type)) {
        if ("$($rule.AccessControlType)" -ne 'Allow' -or ([int]$rule.PropagationFlags -band 2)) { continue }      # (2: only for what is in the folder)
        # 0x500D0156: write, append, attributes, delete, rights, owner, all
        if (([int]$rule.FileSystemRights -band 0x500D0156) -and $good -notcontains $rule.IdentityReference.Value) { $rule.IdentityReference.Value }
    }
}
function Get-Rights($proc) {
    # 'normal' or 'administrator'; '' when the process has ended. One that is there and does not say
    # counts as administrator.
    try { if ((Get-HubProcessLevel $proc.ProcessId) -ge 0x3000) { return 'administrator' } else { return 'normal' } } catch { }
    if (Get-Process -Id $proc.ProcessId -ErrorAction SilentlyContinue) { return 'administrator' }
    return ''
}
function Get-ProcTree($Roots) {
    # These processes and everything under them. A child is not older than its parent: Windows gives
    # the number of an ended process to a new one.
    $all = @(Get-CimInstance Win32_Process); $seen = @{}; $next = @($Roots)
    while ($next.Count) {
        $more = @()
        foreach ($one in $next) {
            if ($seen.ContainsKey([int]$one.ProcessId)) { continue }
            $seen[[int]$one.ProcessId] = $true
            $one
            $more += @($all | Where-Object { $_.ParentProcessId -eq $one.ProcessId -and $_.CreationDate -ge $one.CreationDate })
        }
        $next = $more
    }
}
function Get-MyClaude {
    # This account's claude.exe processes (other people on this PC have their own).
    $me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    Get-CimInstance Win32_Process -Filter "Name='claude.exe'" | Where-Object {
        $sid = ''; try { $sid = (Invoke-CimMethod -InputObject $_ -MethodName GetOwnerSid -ErrorAction Stop).Sid } catch { }
        $sid -eq $me
    }
}
function Check-Claude {
    # Claude's background service, which runs the live jobs. Windows starts it, not the hub, and it keeps
    # the rights of the window that first needed it. $script:JobIds: what was looked at already.
    $mine = @(Get-MyClaude)
    $service = @($mine | Where-Object { $_.CommandLine -match '\sdaemon\s+run(\s|$)|\s--bg-pty-host' })
    $tree = @(); $seen = 0
    if ($service.Count) {
        $tree = @(Get-ProcTree $service); $admin = @()
        foreach ($one in $tree) { $r = Get-Rights $one; if ($r) { $seen++ }; if ($r -eq 'administrator') { $admin += $one } }
    }
    if ($seen) {
        Check "Claude's background service and what it runs are not administrator ($seen processes)" ($admin.Count -eq 0)
        foreach ($a in $admin) { Say "      administrator: process $($a.ProcessId) $($a.Name)" }
        if ($admin.Count) { Say "      It was first started from an administrator window. End its sessions, then: Stop-Process -Force -Id $(@($service | ForEach-Object { $_.ProcessId }) -join ',')" }
    } else { Say "note  Claude's background service does not run now, so its rights were not checked" }
    $known = @($tree | ForEach-Object { [int]$_.ProcessId }) + $script:JobIds
    foreach ($c in $mine) {
        if ($known -notcontains [int]$c.ProcessId -and (Get-Rights $c) -eq 'administrator') { Say "note  claude.exe $($c.ProcessId) is administrator, but neither the hub's nor the background service's (a Claude opened in an administrator window). Not counted." }
    }
}
$script:JobIds = @()
function Hub-Procs { @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -match '-m hub serve' }) }
Check 'answers on this PC' ([bool](Get-Health))
Check "answers at $url" ((Code "$url/api/health") -eq 200)
if (-not $Local -and ((& $Ts serve status | Out-String) -match "https://$([regex]::Escape($dns)) ")) {
    Check 'what was on https port 443 still answers' ((Code "https://$dns/") -in 200, 301, 302, 303, 307, 308, 401)
}
Check 'listens on this PC only' (@(Get-NetTCPConnection -State Listen -LocalPort $Port | Where-Object { $_.LocalAddress -ne '127.0.0.1' }).Count -eq 0)
Check 'gives no sessions without a sign-in' ((Code "$url/api/sessions") -eq 401)
Check 'refuses requests from another page' ((Code "$url/api/login" @('-X', 'POST', '-H', 'Origin: https://example.com', '-H', 'X-Hub-UI: 1', '-H', 'Content-Type: application/json', '-d', '1')) -eq 403)
Check 'takes no hook events from outside' ((Code "$url/api/hook" @('-X', 'POST', '-H', 'Content-Type: application/json', '-d', '1')) -eq 403)
Check 'Tailscale Funnel is off for it' (-not ((& $Ts funnel status | Out-String) -match "$HttpsPort \(Funnel on\)"))
$t = Get-ScheduledTask -TaskName ClaudeHub -ErrorAction SilentlyContinue
Check 'starts with the PC, without administrator rights' ($t -and $t.Principal.LogonType -eq 'S4U' -and $t.Principal.RunLevel -eq 'Limited' -and $t.Triggers[0].CimClass.CimClassName -eq 'MSFT_TaskBootTrigger')
# That task has administrator rights until its first file gives them up.
$first = ''; if ($t -and "$(@($t.Actions)[0].Arguments)" -match '-File "([^"]+)"') { $first = $matches[1] }
$changers = @(Get-Changers $first); if ($first) { $changers += @(Get-Changers (Split-Path -Parent $first)) }
Check "only administrators can change what that task runs first ($first)" ($changers.Count -eq 0)
foreach ($one in @($changers | Select-Object -Unique)) { Say "      can change it: $one" }
$acl = (Get-Acl (Join-Path $DataDir 'config.json')).Access | Where-Object { $_.IdentityReference -match 'Users|Everyone|Authenticated' }
Check 'other Windows users cannot read its settings' (-not $acl)
$p = @(Hub-Procs)
Check 'one hub runs, in the background session' ($p.Count -ge 1 -and @($p | Where-Object { $_.SessionId -ne 0 }).Count -eq 0)
. (Join-Path $Source 'ops\limited.ps1')
Check 'the hub is not administrator' ($p.Count -ge 1 -and @($p | Where-Object { (Get-Rights $_) -ne 'normal' }).Count -eq 0)
$p | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
$sw = [Diagnostics.Stopwatch]::StartNew(); Start-Sleep 3
while (-not (Get-Health) -and $sw.Elapsed.TotalSeconds -lt 90) { Start-Sleep 2 }
Check "comes back after a crash ($([int]$sw.Elapsed.TotalSeconds) s)" ([bool](Get-Health))
Push-Location $Target
$py = Join-Path $Target '.venv\Scripts\python.exe'
$more = ''
try {
    & $py -m hub.setup status
    & $py -m hub status
  if ($NoJob) { Check-Claude }
  else {
    Say '--- One tiny job through the hub (Claude counts to 100; uses a little of the plan)'
    $work = Join-Path $HOME 'claude-work'
    New-Item -ItemType Directory -Force $work | Out-Null
    $said = (& $py -m hub dispatch --json --title 'Install test' --max-runtime 5 default $work 'Write the numbers from 1 to 100 as words, one on each line, use no tools, and stop.' | Out-String)
    $job = $null; try { $job = ($said | ConvertFrom-Json).job } catch { }
    $until = (Get-Date).AddSeconds(60)
    while ($job -and @('queued', 'starting') -contains $job.status -and (Get-Date) -lt $until) {
        Start-Sleep 1
        $rows = $null; try { $rows = (& $py -m hub jobs --json | Out-String) | ConvertFrom-Json } catch { }
        $now = @($rows | Where-Object { $_ -and $_.id -eq $job.id })
        if ($now.Count) { $job = $now[0] }
    }
    # Look at its process first: a one-word job does not run for long.
    $proc = $null; $admin = @()
    if ($job -and $job.pid) { $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$([int]$job.pid) AND Name='claude.exe'" }
    if ($proc -and -not (Get-Rights $proc)) { $proc = $null }      # (ended meanwhile)
    if ($proc) {
        $tree = @(Get-ProcTree $proc)
        $admin = @($tree | Where-Object { (Get-Rights $_) -eq 'administrator' })
        $script:JobIds = @($tree | ForEach-Object { [int]$_.ProcessId })
    }
    $kind = 'no job'; if ($job -and $job.mode) { $kind = "$($job.mode)" }
    Check "the hub started a Claude job ($kind)" ($job -and @('running', 'done') -contains $job.status)
    if ($job) { Say "      job #$($job.id): $($job.status) $($job.waiting_reason) $($job.error)" } else { Say "      $said" }
    if ($proc) {
        Check "the job's process is not administrator" ($admin.Count -eq 0)
        foreach ($a in $admin) { Say "      administrator: process $($a.ProcessId) $($a.Name)" }
    } else { Check "the job's process could be looked at (it had ended or gave no number: run this again)" $false }
    Check-Claude
    $until = (Get-Date).AddSeconds(40)
    while ($job -and @('queued', 'starting', 'running') -contains $job.status -and (Get-Date) -lt $until) {
        Start-Sleep 2
        $rows = $null; try { $rows = (& $py -m hub jobs --json | Out-String) | ConvertFrom-Json } catch { }
        $now = @($rows | Where-Object { $_ -and $_.id -eq $job.id })
        if ($now.Count) { $job = $now[0] }
    }
    if ($job -and @('queued', 'starting', 'running') -contains $job.status) { Say 'note  the job still runs, so its result was not checked' }
    else { Check 'the hub noted the job as done' ($job -and $job.status -eq 'done'); if ($job) { Say "      job #$($job.id): $($job.status) $($job.error)" } }
    if ($kind -eq 'headless') {
        $more = ' (a live job was not tested)'
        Say "note  The job ran headless (claude -p): Claude does not trust $work yet. A live job runs in Claude's background"
        Say '      service, which this did not test. To test it: run claude in that folder once, accept the question about trust,'
        Say '      close it, and run verify.ps1 again.'
    }
  }
} finally { Pop-Location }
Say ''
if ($bad) { Say "$bad CHECK(S) FAILED"; exit 1 }
Say "ALL CHECKS PASSED$more"
exit 0
