# Shared by these scripts. They run on the hub's PC over SSH, in the elevated window OpenSSH gives an
# administrator (README.md in this folder). The hub's own setup refuses such a window on purpose (everything it starts would be
# administrator too), so it runs through Invoke-Limited: a one-off task as the same user, not elevated.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$Target = Join-Path $HOME 'services\claude-hub'
$DataDir = Join-Path $HOME '.claude-hub'
$Source = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path      # this checkout or its copy
$Port = 8797
$HttpsPort = 8443
$Kept = Join-Path $env:ProgramFiles 'ClaudeHub\before'      # the version before the last update (undo.ps1)
$Ts = 'C:\Program Files\Tailscale\tailscale.exe'
if (-not (Test-Path -LiteralPath $Ts)) { $Ts = 'tailscale' }

function Say([string]$t) { Write-Output $t }
function Stop-Pack([string]$t) { Write-Output "STOPPED: $t"; exit 1 }

function Test-Admin {
    $p = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Find-Python {
    $ErrorActionPreference = 'Continue'      # (5.1 turns a program's stderr into an error)
    # A real python.exe of 3.12 or newer (not the Microsoft Store placeholder).
    $c = @(Get-ChildItem (Join-Path $env:LOCALAPPDATA 'Python\*\python.exe'), (Join-Path $env:LOCALAPPDATA 'Programs\Python\*\python.exe'),
        'C:\Program Files\Python3*\python.exe', 'C:\Python3*\python.exe' -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
    $c += @(Get-ChildItem 'HKCU:\SOFTWARE\Python\PythonCore', 'HKLM:\SOFTWARE\Python\PythonCore' -ErrorAction SilentlyContinue |
        ForEach-Object { (Get-ItemProperty -LiteralPath (Join-Path $_.PSPath 'InstallPath') -ErrorAction SilentlyContinue).ExecutablePath } |
        Where-Object { $_ -and (Test-Path -LiteralPath $_) })
    foreach ($p in $c) {
        $v = & $p -c "import sys; print('%d.%d' % sys.version_info[:2] if sys.version_info >= (3, 12) else '')" 2>$null
        if ($v) { return $p }
    }
    return ''
}

function Find-Claude {
    foreach ($p in (Join-Path $env:APPDATA 'npm\node_modules\@anthropic-ai\claude-code\bin\claude.exe'), (Join-Path $HOME '.local\bin\claude.exe')) {
        if (Test-Path -LiteralPath $p) { return $p }
    }
    return ''
}

function Test-Port([int]$p) {
    return [bool](Get-NetTCPConnection -State Listen -LocalPort $p -ErrorAction SilentlyContinue)
}

function Get-Health {
    try { return Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/health" -TimeoutSec 4 } catch { return $null }
}

function Get-RunningJobs {
    # One line for each job the hub runs now. Stops nothing.
    if (-not (Get-Health)) { return }
    try {
        $token = (Get-Content -LiteralPath (Join-Path $DataDir 'config.json') -Raw -Encoding UTF8 | ConvertFrom-Json).api_token
        $rows = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/jobs?status=starting,running" -Headers @{ Authorization = "Bearer $token" } -TimeoutSec 20
    } catch { Write-Warning "the hub did not say whether jobs are running: $($_.Exception.Message)"; return }
    foreach ($j in @($rows | Where-Object { $_ -and $_.id })) { "job #$($j.id) $($j.title)" }
}

function Get-OtherServe {
    # What Tailscale serves on our https port already, if that is not the hub. Nothing when the port
    # is free or the hub's own (then ops\tailscale-serve.ps1 finds or makes the entry).
    $ErrorActionPreference = 'Continue'
    $cfg = $null
    try { $cfg = (& $Ts serve status --json 2>$null | Out-String) | ConvertFrom-Json } catch { }
    if (-not $cfg) { return }
    $found = @()
    if ($cfg.Web) {
        foreach ($site in $cfg.Web.PSObject.Properties) {
            if (-not $site.Name.EndsWith(":$HttpsPort") -or -not $site.Value.Handlers) { continue }
            foreach ($h in $site.Value.Handlers.PSObject.Properties) {
                $to = "$($h.Value.Proxy)".TrimEnd('/')
                if ($to -eq "http://127.0.0.1:$Port") { return }
                if ($to) { $found += $to } else { $found += 'files or text' }
            }
        }
    }
    if (-not $found.Count -and $cfg.TCP -and $cfg.TCP.PSObject.Properties["$HttpsPort"]) { $found += 'another program' }
    return $found
}

function Invoke-Limited([string]$What, [string]$Command, [int]$Minutes = 15) {
    # Run PowerShell code as this user WITHOUT administrator rights and wait for it. Prints its output,
    # returns nothing; $script:LimitedCode holds the exit code.
    $ErrorActionPreference = 'Continue'
    $dir = Join-Path $env:TEMP ('hub-pack-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
    New-Item -ItemType Directory -Force $dir -ErrorAction Stop | Out-Null
    $log = Join-Path $dir 'out.txt'; $code = Join-Path $dir 'code.txt'; $file = Join-Path $dir 'run.ps1'; $inner = Join-Path $dir 'command.ps1'
    $utf8 = New-Object Text.UTF8Encoding($true)
    $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    [IO.File]::WriteAllText($inner, "`$ProgressPreference = 'SilentlyContinue'`r`n$Command", $utf8)
    $text = @"
param([switch]`$Again)
`$ProgressPreference = 'SilentlyContinue'
`$rc = 99
try {
    `$id = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    if (`$id.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        # A background task of an administrator is one too, whatever its settings say: give that up.
        if (`$Again) { 'Still running as administrator, which it must not be.' *> '$log'; `$rc = 98 }
        else {
            . '$(Join-Path $Source 'ops\limited.ps1')'
            `$null = Invoke-HubLimited '$ps' '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "$file" -Again' '$HOME'
            exit      # (the second start writes the exit code)
        }
    } else { & '$ps' -NoProfile -NonInteractive -ExecutionPolicy Bypass -File '$inner' *> '$log'; `$rc = `$LASTEXITCODE }
} catch { (`$_ | Out-String) | Add-Content '$log' }
Set-Content '$code' `$rc
"@
    [IO.File]::WriteAllText($file, $text, $utf8)
    $name = 'ClaudeHubPack-' + (Split-Path $dir -Leaf)
    $a = New-ScheduledTaskAction -Execute $ps `
        -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$file`"" -WorkingDirectory $HOME
    $pr = New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) -LogonType S4U -RunLevel Limited
    $st = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes ($Minutes + 5))
    Say "--- $What (as this user, not as administrator)"
    $script:LimitedCode = 97
    try {
        Register-ScheduledTask -TaskName $name -Action $a -Principal $pr -Settings $st -ErrorAction Stop | Out-Null
        Start-ScheduledTask -TaskName $name -ErrorAction Stop
        $until = (Get-Date).AddMinutes($Minutes)
        while (-not (Test-Path -LiteralPath $code) -and (Get-Date) -lt $until) { Start-Sleep -Seconds 1 }
        Start-Sleep -Milliseconds 300
        if (Test-Path -LiteralPath $log) { Get-Content -LiteralPath $log | ForEach-Object { "    $_" } }
        if (Test-Path -LiteralPath $code) { $script:LimitedCode = [int]((Get-Content -LiteralPath $code -Raw).Trim()) }
        else { Say "    No answer within $Minutes minutes." }
    } finally {
        Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $name -Confirm:$false -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath $dir -Recurse -Force -ErrorAction SilentlyContinue
    }
    Say "    exit code $script:LimitedCode"
}
