# What the hub's tasks run first when the hub starts with the PC. Not started from here:
# ops\register-tasks.ps1 writes it, with ops\limited.ps1 in it, to %ProgramFiles%\ClaudeHub\start.ps1,
# which only an administrator can change.
#
# Windows gives such a task of an administrator full rights, whatever its settings say. This file gives
# them up before anything from the home folder runs: every ordinary program of the user can change what
# is there, so it would become administrator that way. While it has the rights it uses only Windows' own
# files and its own folder. It then starts the hub's script (-Script: ops\start-hub.ps1 or
# ops\start-rc.ps1), waits for it and ends with its exit code. If it cannot give the rights up it starts
# nothing. The last failure is in start.log next to it.
param([string]$Script = '', [string]$HubDir = '')

$ErrorActionPreference = 'Stop'
# The user's own variables name folders of theirs. No command before these lines: PowerShell looks for
# commands in PSModulePath and keeps a list of them in the user's folder ('nul': no such file; it has
# to be set before PowerShell starts, so the task's command line does it too, and '' takes it out again).
$was = @{ PSModulePath = $env:PSModulePath; PSModuleAnalysisCachePath = ''; TMP = $env:TMP; TEMP = $env:TEMP }
$env:PSModulePath = "$PSHOME\Modules"
$env:PSModuleAnalysisCachePath = 'nul'

# {{limited.ps1}}

function Write-StartLog([string]$Text) {
    try { [IO.File]::WriteAllText("$PSScriptRoot\start.log", "$([DateTime]::Now.ToString('s')) $Text`r`n") } catch { }
}

$code = 1
try {
    if (-not $Script) { throw 'no -Script given' }
    $program = "$PSHOME\powershell.exe"
    $line = '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + $Script + '"'
    if ($HubDir) { $line += ' -HubDir "' + $HubDir + '"' }
    $me = [Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
    $admin = $me.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if ($admin) {
        [IO.File]::Delete("$PSScriptRoot\start.log")
        # Add-Type compiles in TMP.
        [void][IO.Directory]::CreateDirectory("$PSScriptRoot\tmp")
        $env:TMP = "$PSScriptRoot\tmp"
        $env:TEMP = "$PSScriptRoot\tmp"
        Import-Module "$PSHOME\Modules\Microsoft.PowerShell.Utility\Microsoft.PowerShell.Utility.psd1"
        Add-Type -TypeDefinition $HubLimitedSource
    }
    # The script gets the variables as they were. From here on no command, only .NET and functions of this file.
    foreach ($name in $was.Keys) { [Environment]::SetEnvironmentVariable($name, $was[$name]) }
    if ($admin) {
        $code = Invoke-HubLimited $program $line ([Environment]::SystemDirectory)
    } else {
        $psi = [Diagnostics.ProcessStartInfo]::new($program, $line)
        $psi.WorkingDirectory = [Environment]::SystemDirectory
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $child = [Diagnostics.Process]::Start($psi)
        $child.WaitForExit()
        $code = $child.ExitCode
    }
    if ($code) { Write-StartLog "$Script ended with exit code $code" }
} catch {
    $code = 1
    Write-StartLog "$Script was not started: $($_.Exception.Message)"
}
exit $code
