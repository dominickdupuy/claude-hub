# Takes the hub off this PC. -Purge also deletes its data (settings, keys, its index of transcripts).
# Claude Code's own transcripts are never touched.
param([switch]$Purge)
. (Join-Path $PSScriptRoot 'common.ps1')
if (-not (Test-Admin)) { Stop-Pack 'this needs an administrator window (an SSH session of an administrator is one).' }
if (-not (Test-Path (Join-Path $Target 'hub\setup.py'))) { Stop-Pack "no hub in $Target" }
Say '--- Tailscale entry'
& (Join-Path $Target 'ops\tailscale-serve.ps1') -Off
Say '--- Stop, and the scheduled task'
& (Join-Path $Target 'ops\stop-hub.ps1') -IncludeRC
Remove-Item -LiteralPath $Kept -Recurse -Force -ErrorAction SilentlyContinue
Push-Location $Target
try { & (Join-Path $Target '.venv\Scripts\python.exe') -m hub.setup tasks uninstall; $rc = $LASTEXITCODE } finally { Pop-Location }
if ($rc -ne 0) { Stop-Pack 'the scheduled task could not be removed; the rest is unchanged.' }
$more = ''; if ($Purge) { $more = ' -Purge' }
Invoke-Limited "The hub's own uninstall" @"
Set-Location '$Target'
& powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File '$Target\uninstall.ps1' -Yes$more
exit `$LASTEXITCODE
"@ 10
if ($script:LimitedCode -ne 0) { Stop-Pack 'uninstall reported a problem (see above). The program folder stays.' }
Say "REMOVED. Left: the program folder $Target$(if (-not $Purge) { " and the data folder $DataDir" }). On your other PCs: python hooks/remote.py uninstall"
exit 0
