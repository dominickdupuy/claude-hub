<#
.SYNOPSIS
  Register (or remove) the Claude Hub scheduled tasks for the current user.

.DESCRIPTION
  The hub task             at logon (+30 s): ops\start-hub.ps1, the hub server supervisor
  The Remote Control task  at logon (+90 s): ops\start-rc.ps1, one Remote Control server for each
                           profile that has "remote_control": true in config.json (Claude Duet)

  The task names come from config.json (task_name, rc_task_name; ClaudeHub and ClaudeHubRC unless
  it says otherwise). The Remote Control task is only registered when a profile asks for it; when
  none does any more, a leftover one is removed.

  With "task_start": "boot" in config.json (python -m hub.setup tasks install --at-boot) both start
  with the PC instead, whoever signs in to Windows or nobody. They then run as the same user in the
  background (S4U: Windows stores no password). Windows gives such a task of an administrator full
  rights all the same, so the tasks first run %ProgramFiles%\ClaudeHub\start.ps1, which gives them up
  (ops\boot-launcher.ps1). This script writes that file, for administrators only to change, and removes
  it when no task uses it any more. Windows lets only an administrator window register or remove such
  a task.

  Otherwise both run as the logged-on user (Interactive, not elevated) at BelowNormal priority
  (task priority 7), with no time limit, through `conhost.exe --headless` so no window
  ever appears. Re-running updates the tasks in place. No other task is touched.

.PARAMETER DryRun
  Print the tasks that would be registered or removed; change nothing and ask Windows nothing.

.EXAMPLE
  .\register-tasks.ps1                # the hub task, and the Remote Control task if config.json wants one
  .\register-tasks.ps1 -HubOnly
  .\register-tasks.ps1 -DryRun
  .\register-tasks.ps1 -Unregister    # remove both (stop the processes with stop-hub.ps1 -IncludeRC)
#>
[CmdletBinding()]
param(
    [string]$Root = '',   # default: the folder above this script
    [string]$HubDir = '',
    [ValidateSet('', 'boot', 'logon')][string]$Start = '',   # default: task_start in config.json
    [switch]$HubOnly,
    [switch]$RCOnly,
    [switch]$Unregister,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'hub-common.ps1')
$hub = Get-HubSettings -DataDir $HubDir -Root $Root
$Root = $hub.Root
if (-not $Start) { $Start = $hub.TaskStart }
$boot = $Start -eq 'boot'
if ($DryRun) { $user = "$env:USERDOMAIN\$env:USERNAME" } else { $user = Get-HubUserName }
$when = "at logon of $user"
if ($boot) { $when = "at boot as $user" }
if ($boot -and -not $DryRun -and -not (Test-HubElevated)) {
    Write-Output 'These tasks start with the PC, and only an administrator window can change them. Nothing was changed.'
    exit 1
}
$conhost = Join-Path $env:SystemRoot 'System32\conhost.exe'
$powershell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
# Tasks that start with the PC. These paths come from Windows, not from variables a user can set.
$system = [Environment]::SystemDirectory
$bootDir = Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'ClaudeHub'
$launcher = Join-Path $bootDir 'start.ps1'
$rcIds = @($hub.Profiles | Where-Object { $_.RemoteControl } | ForEach-Object { $_.Id })
# A data dir that is not the standard one has to be handed to the scripts the tasks start.
$dirArg = ''
if (-not $hub.DataDirIsDefault) { $dirArg = " -HubDir `"$($hub.DataDir)`"" }

$tasks = @()
if (-not $RCOnly) {
    $tasks += @{ Name = $hub.TaskName; Script = (Join-Path $Root 'ops\start-hub.ps1'); Delay = 'PT30S'; Remove = [bool]$Unregister
                 Desc = "Claude Hub server (python -m hub serve on 127.0.0.1:$($hub.Port)), supervised with restart/backoff. Logs: $($hub.LogDir)" }
}
if (-not $HubOnly) {
    $tasks += @{ Name = $hub.RcTaskName; Script = (Join-Path $Root 'ops\start-rc.ps1'); Delay = 'PT90S'
                 Remove = ([bool]$Unregister -or $rcIds.Count -eq 0)
                 Desc = "Claude Code Remote Control servers for Claude Duet (profiles: $($rcIds -join ', ')). Logs: $($hub.LogDir)" }
}

function Invoke-Icacls([string[]]$Words) {
    $ErrorActionPreference = 'Continue'      # (5.1 turns a program's error output into an error)
    $said = (& (Join-Path $system 'icacls.exe') @Words 2>&1 | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) { throw "icacls $($Words -join ' ') failed ($LASTEXITCODE): $said" }
}

function Install-HubLauncher {
    # start.ps1: boot-launcher.ps1 with limited.ps1 in it. SYSTEM and Administrators may change it, users read it.
    $mark = '# {{limited.ps1}}'
    $text = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'boot-launcher.ps1'))
    if (-not $text.Contains($mark)) { throw "ops\boot-launcher.ps1 has no line $mark" }
    $text = $text.Replace($mark, [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'limited.ps1')))
    if (-not (Test-Path -LiteralPath $bootDir)) { New-Item -ItemType Directory -Path $bootDir | Out-Null }
    Invoke-Icacls @($bootDir, '/reset', '/T')      # (/T: a tmp from before too)
    Invoke-Icacls @($bootDir, '/inheritance:r', '/grant:r', '*S-1-5-18:(OI)(CI)F', '*S-1-5-32-544:(OI)(CI)F', '*S-1-5-32-545:(OI)(CI)RX')
    [IO.File]::WriteAllText($launcher, $text, (New-Object Text.UTF8Encoding($true)))
    Invoke-Icacls @($launcher, '/reset')
    Invoke-Icacls @($bootDir, '/setowner', '*S-1-5-32-544', '/T')
}

function Remove-HubLauncher {
    # When no task starts it any more (two hubs on one PC share it).
    if (-not (Test-Path -LiteralPath $bootDir)) { return }
    try {
        $all = @(Get-ScheduledTask -ErrorAction SilentlyContinue)
        if (-not $all.Count) { return }      # (Windows always has some: it did not answer)
        foreach ($one in $all) {
            $text = (@($one.Actions) | ForEach-Object { "$($_.Execute) $($_.Arguments)" }) -join ' '
            if ($text.IndexOf($launcher, [StringComparison]::OrdinalIgnoreCase) -ge 0) { return }
        }
        foreach ($name in 'start.ps1', 'start.log', 'tmp') {
            $item = Join-Path $bootDir $name
            if (Test-Path -LiteralPath $item) { Remove-Item -LiteralPath $item -Recurse -Force }
        }
        if (@(Get-ChildItem -LiteralPath $bootDir -Force).Count) { return }      # (not ours)
        Remove-Item -LiteralPath $bootDir -Force
        Write-Output "Deleted $bootDir."
    } catch { Write-Output "WARNING: $bootDir is not needed any more but could not be deleted: $($_.Exception.Message)" }
}

if ($boot -and -not $DryRun -and @($tasks | Where-Object { -not $_.Remove }).Count) { Install-HubLauncher }

foreach ($t in $tasks) {
    $run = "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File"
    if ($boot) {
        # Through cmd, which first takes out the user's variables that make .NET (so PowerShell) load a
        # program file of the user's choice at its start. The user's own settings of cmd do not count: /d
        # runs no AutoRun, /e:on is what makes set "X=" work, /v:off leaves a ! in a path alone. No conhost
        # --headless: such a task runs where no window can show.
        $exe = Join-Path $system 'cmd.exe'
        $clear = 'set "COR_ENABLE_PROFILING=" & set "COMPLUS_InstallRoot=" & set "COMPLUS_Version=" & set "PSModuleAnalysisCachePath=nul" &'
        $arg = "/d /e:on /v:off /s /c `"$clear `"$system\WindowsPowerShell\v1.0\powershell.exe`" $run `"$launcher`" -Script `"$($t.Script)`"$dirArg`""
        $folder = $system
    } else {
        $exe = $conhost
        $arg = "--headless `"$powershell`" $run `"$($t.Script)`"$dirArg"
        $folder = $Root
    }
    if ($t.Remove) {
        $why = ''
        if (-not $Unregister) { $why = ' (no profile has a Remote Control server)' }
        if ($DryRun) { Write-Output "DRY RUN: would remove task $($t.Name) if it is registered$why."; continue }
        if (Get-ScheduledTask -TaskName $t.Name -ErrorAction SilentlyContinue) {
            Stop-ScheduledTask -TaskName $t.Name -ErrorAction SilentlyContinue
            Unregister-ScheduledTask -TaskName $t.Name -Confirm:$false
            Write-Output "Removed task $($t.Name)$why."
        } elseif ($Unregister) {
            Write-Output "Task $($t.Name) not registered."
        }
        continue
    }
    if ($DryRun) {
        Write-Output ("DRY RUN: would register task {0} ({1} +{2}, priority 7, not elevated, no window):" -f $t.Name, $when, $t.Delay)
        Write-Output "    $exe $arg"
        continue
    }
    $action = New-ScheduledTaskAction -Execute $exe -Argument $arg -WorkingDirectory $folder
    if ($boot) { $trigger = New-ScheduledTaskTrigger -AtStartup } else { $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user }
    $trigger.Delay = $t.Delay
    $settings = New-ScheduledTaskSettingsSet -Priority 7 -ExecutionTimeLimit ([TimeSpan]::Zero) `
        -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
        -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 5)
    $logon = 'Interactive'
    if ($boot) { $logon = 'S4U' }
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType $logon -RunLevel Limited
    Register-ScheduledTask -TaskName $t.Name -TaskPath '\' -Action $action -Trigger $trigger -Settings $settings `
        -Principal $principal -Description $t.Desc -Force | Out-Null
    $info = Get-ScheduledTask -TaskName $t.Name
    Write-Output ("Registered task {0} (state {1}, priority {2}, {3} +{4})" -f `
        $t.Name, $info.State, $info.Settings.Priority, $when, $t.Delay)
}
if (-not $DryRun -and (Test-HubElevated)) { Remove-HubLauncher }
