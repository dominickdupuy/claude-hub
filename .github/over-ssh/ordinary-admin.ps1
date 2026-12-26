# CI only, on a throw-away PC of GitHub: it makes an account and tasks. The runner's own account is the
# built-in Administrator, which has only one token. A PC at home has an ordinary account that is in
# Administrators, with UAC on: its normal windows have no administrator rights, but a task of it that runs
# in the background gets them all, also with RunLevel Limited. So this installs the hub as such an account,
# hubadmin, and looks at the rights there. Everything runs as hubadmin in an administrator session, as over SSH.
# -From: a folder with an older version of the repository. Then that one is installed first, and updated.
param([string]$From = '')
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
if ($env:GITHUB_ACTIONS -ne 'true') { throw 'Only for a throw-away PC of GitHub.' }
$source = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$lab = 'C:\hub-ci'; $user = "$env:COMPUTERNAME\hubadmin"; $at = 'C:\Users\hubadmin\hub-copy'
$script:n = 0
$script:failed = @()

function Need([string]$What, [bool]$Ok) {
    if ($Ok) { Write-Host "CI ok    ordinary-admin: $What" } else { Write-Host "::error title=ordinary-admin::$What"; $script:failed += $What }
}
function Invoke-AsAdmin([string]$What, [string]$Line, [int]$Minutes = 10) {
    # One line of cmd as hubadmin, with administrator rights and without a console. $script:rc, $script:out.
    $script:n++
    $out = "$lab\out-$script:n.txt"; $end = "$lab\end-$script:n.txt"; $name = "as-hubadmin-$script:n"
    [IO.File]::WriteAllLines("$lab\run-$script:n.cmd", @('@echo off', 'cd /d "%USERPROFILE%"', "( $Line ) > `"$out`" 2>&1 < nul",
            "(echo %errorlevel%)> `"$end.new`"", "move `"$end.new`" `"$end`" >nul"), [Text.Encoding]::ASCII)
    $act = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\cmd.exe" -Argument "/d /c $lab\run-$script:n.cmd"
    $st = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -Priority 5
    Register-ScheduledTask -TaskName $name -Action $act -Settings $st -User $user -Password $script:pass -RunLevel Highest -Force | Out-Null
    Write-Host "##[group]$What"
    Start-ScheduledTask -TaskName $name
    $until = (Get-Date).AddMinutes($Minutes)
    while (-not (Test-Path $end) -and (Get-Date) -lt $until) { Start-Sleep -Milliseconds 700 }
    $script:rc = -999; $script:out = ''
    if (Test-Path $end) { $script:rc = [int](Get-Content $end) } else { Stop-ScheduledTask -TaskName $name }
    Unregister-ScheduledTask -TaskName $name -Confirm:$false
    if (Test-Path $out) { $script:out = [string](Get-Content $out -Raw -Encoding UTF8) }
    Write-Host $script:out
    Write-Host '##[endgroup]'
}
$ps = 'powershell -NoProfile -ExecutionPolicy Bypass -File'

$os = Get-CimInstance Win32_OperatingSystem
$uac = (Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System').EnableLUA
Write-Host "$($os.Caption) $($os.Version), UAC (EnableLUA) = $uac"
Need 'the test is set up: UAC is on' ($uac -eq 1)
$b = New-Object byte[] 24; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b)
$script:pass = 'aA1!' + [Convert]::ToBase64String($b)
New-LocalUser -Name 'hubadmin' -Password (ConvertTo-SecureString $script:pass -AsPlainText -Force) -PasswordNeverExpires | Out-Null
Add-LocalGroupMember -SID 'S-1-5-32-545' -Member 'hubadmin'
Add-LocalGroupMember -SID 'S-1-5-32-544' -Member 'hubadmin'
New-Item -ItemType Directory -Force $lab | Out-Null
icacls $lab /grant "${user}:(OI)(CI)M" /q | Out-Null

Invoke-AsAdmin 'An account like the one at home' "whoami & echo home=%USERPROFILE%& robocopy `"$source`" `"$at`" /E /XD .git .venv __pycache__ /NFL /NDL /NJH /NJS /NP >nul & where python"
Need 'the test is set up: an account hubadmin with its home folder and a copy' ($script:out -match 'home=C:\\Users\\hubadmin' -and (Test-Path "$at\ops\over-ssh\install.ps1"))

# The reason for start.ps1: what Windows gives a background task of such an account that asks for no rights.
[IO.File]::WriteAllText("$lab\plain.ps1", @'
$ErrorActionPreference = 'Stop'
$f = 'C:\hub-ci\plain.txt'
$a = New-ScheduledTaskAction -Execute "$env:SystemRoot\System32\cmd.exe" -Argument "/d /c whoami /groups > $f.new & move $f.new $f"
$p = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType S4U -RunLevel Limited
Register-ScheduledTask -TaskName plain -Action $a -Principal $p -Force | Out-Null
Start-ScheduledTask -TaskName plain
for ($i = 0; $i -lt 40 -and -not (Test-Path $f); $i++) { Start-Sleep -Milliseconds 500 }
Unregister-ScheduledTask -TaskName plain -Confirm:$false
Get-Content $f | Where-Object { $_ -match 'S-1-5-32-544|S-1-16-' }
'@, [Text.Encoding]::ASCII)
Invoke-AsAdmin 'A plain background task that asks for no rights' "$ps $lab\plain.ps1"
Need 'the test is set up: Windows gives a plain background task of hubadmin administrator rights all the same' ($script:out -match 'S-1-16-12288' -and $script:out -notmatch 'deny only')

Invoke-AsAdmin 'Stand-ins' "$ps $at\.github\over-ssh\stand-ins.ps1"
Need 'the stand-ins are there' ($script:rc -eq 0)
Invoke-AsAdmin 'check.ps1' "$ps $at\ops\over-ssh\check.ps1"
Need 'check.ps1 says READY' ($script:rc -eq 0 -and $script:out -match '(?m)^READY')
if ($From) {
    robocopy $From "$lab\old" /E /NFL /NDL /NJH /NJS /NP | Out-Null
    Invoke-AsAdmin 'The old version' "$ps $at\.github\over-ssh\old-version.ps1 old" 20
    Need 'the test is set up: the old version runs' ($script:rc -eq 0)
    Invoke-AsAdmin 'The update' "$ps $at\ops\over-ssh\install.ps1" 20
    Need 'the update ends with INSTALLED' ($script:rc -eq 0 -and $script:out -match 'INSTALLED  https://')
    Invoke-AsAdmin 'After the update' "$ps $at\.github\over-ssh\old-version.ps1 updated"
    Need 'the update kept what it should, and works' ($script:rc -eq 0)
    Invoke-AsAdmin 'verify.ps1' "$ps $at\.github\over-ssh\cases.ps1 verify-headless"
    Need 'verify.ps1 passes after the update' ($script:rc -eq 0)
    Invoke-AsAdmin 'The way back' "$ps $at\ops\over-ssh\undo.ps1"
    Need 'undo.ps1 ends with UNDONE' ($script:rc -eq 0 -and $script:out -match '(?m)^UNDONE')
    Invoke-AsAdmin 'After the way back' "$ps $at\.github\over-ssh\old-version.ps1 undone"
    Need 'the old version is back, with the same data' ($script:rc -eq 0)
}
Invoke-AsAdmin 'install.ps1' "$ps $at\ops\over-ssh\install.ps1" 20
Need 'install.ps1 ends with INSTALLED' ($script:rc -eq 0 -and $script:out -match 'INSTALLED  https://')
if ($From) {
    Invoke-AsAdmin 'After the second update' "$ps $at\.github\over-ssh\old-version.ps1 updated"
    Need 'the second update works too' ($script:rc -eq 0)
    Invoke-AsAdmin 'Remove, with the data' "$ps $at\ops\over-ssh\remove.ps1 -Purge"
    Need 'remove.ps1 leaves nothing' ($script:rc -eq 0 -and -not (Get-ScheduledTask -TaskName ClaudeHub -ErrorAction SilentlyContinue) -and -not (Test-Path "$env:ProgramFiles\ClaudeHub") -and -not (Test-Path 'C:\Users\hubadmin\.claude-hub'))
} elseif ($script:rc -eq 0) {
    Invoke-AsAdmin 'A changed file in the home folder' "$ps $at\.github\over-ssh\cases.ps1 boot-launcher"
    Need 'what an ordinary program can change never runs as administrator' ($script:rc -eq 0 -and $script:out -match 'CI PASSED boot-launcher')
    Need 'the hub started from the task had those rights to give up' ($script:out -match 'CI ok    boot-launcher: the test is set up: start.ps1 had administrator rights to give up')
    Invoke-AsAdmin 'verify.ps1 with a headless job' "$ps $at\.github\over-ssh\cases.ps1 verify-headless"
    Need 'verify.ps1 passes, with a headless job' ($script:rc -eq 0 -and $script:out -match 'ok    the hub is not administrator')
    Invoke-AsAdmin 'verify.ps1 with a live job' "$ps $at\.github\over-ssh\cases.ps1 verify-live"
    Need 'verify.ps1 passes, with a live job' ($script:rc -eq 0)
    Invoke-AsAdmin 'An update' "$ps $at\ops\over-ssh\install.ps1" 20
    Need 'an update ends with INSTALLED' ($script:rc -eq 0 -and $script:out -match 'INSTALLED  https://')
    Invoke-AsAdmin 'Remove, with the data' "$ps $at\ops\over-ssh\remove.ps1 -Purge"
    Need 'remove.ps1 leaves nothing' ($script:rc -eq 0 -and -not (Get-ScheduledTask -TaskName ClaudeHub -ErrorAction SilentlyContinue) -and -not (Test-Path "$env:ProgramFiles\ClaudeHub") -and -not (Test-Path 'C:\Users\hubadmin\.claude-hub'))
}
if ($script:failed.Count) { Write-Host "CI FAILED ordinary-admin ($($script:failed.Count)): $($script:failed -join '; ')"; exit 1 }
Write-Host 'CI PASSED ordinary-admin'
exit 0
