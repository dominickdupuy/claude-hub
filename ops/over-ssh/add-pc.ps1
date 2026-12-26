# Prints a key for another PC and nothing else, to be piped (see README.md, step 5).
param([Parameter(Mandatory = $true)][ValidatePattern('^[a-z0-9][a-z0-9_-]{0,23}$')][string]$Name)
. (Join-Path $PSScriptRoot 'common.ps1')
Set-Location $Target
& (Join-Path $Target '.venv\Scripts\python.exe') -m hub remote add $Name --key-only
exit $LASTEXITCODE
