# Looks, changes nothing that stays. Run first. Ends with READY or with what is missing.
. (Join-Path $PSScriptRoot 'common.ps1')
$ErrorActionPreference = 'Continue'
$missing = @()
Say "PC $env:COMPUTERNAME, user $([Security.Principal.WindowsIdentity]::GetCurrent().Name), administrator window: $(Test-Admin), PowerShell $($PSVersionTable.PSVersion)"
if (-not (Test-Admin)) { $missing += 'an administrator window (an SSH session of an administrator is one)' }

$py = Find-Python
if ($py) { Say "Python: $py $(& $py --version 2>&1)" } else { $missing += 'Python 3.12 or newer' }

$claude = Find-Claude
if ($claude) {
    Say "Claude Code: $claude $(& $claude --version 2>&1)"
    # Only auth status. Never `claude --bg` or `claude agents` in this window: they start Claude's
    # background service, and it would keep administrator rights.
    $auth = (& $claude auth status 2>&1 | Out-String)
    if ($auth -match '"loggedIn"\s*:\s*true') { Say 'Claude Code: signed in' } else { $missing += 'a Claude Code sign-in on this PC (claude auth login)' }
} else {
    $other = (Get-Command claude -ErrorAction SilentlyContinue | Select-Object -First 1).Source
    if ($other) { $missing += "the native claude.exe (only $other was found)" } else { $missing += 'Claude Code' }
}

foreach ($p in $Port, $HttpsPort) {
    if (Test-Port $p) {
        $h = Get-Health
        if ($p -eq $Port -and $h -and $h.service -eq 'claude-hub') { Say "Port ${p}: this hub is running already" }
        else { Say "Port ${p}: in use by process $((Get-NetTCPConnection -State Listen -LocalPort $p | Select-Object -First 1).OwningProcess)"; if ($p -eq $Port) { $missing += "port $p free" } }
    } else { Say "Port ${p}: free" }
}
Say '--- tailscale serve (must look the same afterwards, plus one entry on 8443)'
& $Ts serve status
$other = @(Get-OtherServe)
if ($other.Count) { $missing += "https port $HttpsPort of Tailscale free (it serves $($other -join ', '), which is not the hub)" }
$unattended = ((& $Ts debug prefs 2>$null | Out-String) -match '"ForceDaemon"\s*:\s*true')
Say "Tailscale runs with nobody signed in: $unattended"
Say '--- scheduled tasks of ours'
Get-ScheduledTask -ErrorAction SilentlyContinue | Where-Object { $_.TaskPath -eq '\' -and $_.Principal.LogonType -eq 'S4U' } | ForEach-Object { "$($_.TaskName): $($_.State)" }
$os = Get-CimInstance Win32_OperatingSystem
Say ("Memory: {0:n1} of {1:n1} GB free. Disk C: {2:n0} GB free." -f ($os.FreePhysicalMemory / 1MB), ($os.TotalVisibleMemorySize / 1MB), ((Get-PSDrive C).Free / 1GB))
Say '--- sleep on mains power (0x00000000 = never)'
(powercfg /query SCHEME_CURRENT SUB_SLEEP STANDBYIDLE | Select-String 'AC Power Setting').Line

Invoke-Limited 'Does a background task without administrator rights work here?' @"
whoami
try { 'HTTPS: ' + (Invoke-WebRequest -UseBasicParsing -TimeoutSec 20 https://pypi.org/simple/duckdb/).StatusCode } catch { 'HTTPS: ' + `$_ }
if ('$claude') {
    `$auth = (& '$claude' auth status 2>&1 | Out-String)
    if (`$auth -notmatch '"loggedIn"\s*:\s*true') { 'Claude Code: NOT signed in, seen from here'; exit 12 }
    'Claude Code: signed in, seen from here'
}
exit 0
"@ 3
if ($script:LimitedCode -eq 12) { $missing += "Claude Code's sign-in in a background task (it is only there in your own window)"; $script:LimitedCode = 0 }
if ($script:LimitedCode -ne 0) { $missing += 'a background task that runs without administrator rights' }

if ($missing.Count) { Say ''; Say 'MISSING:'; $missing | ForEach-Object { Say "  - $_" }; exit 1 }
Say ''; Say 'READY'
exit 0
