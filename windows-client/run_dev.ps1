$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_venv.ps1')
if (-not (Test-Path $Python)) { throw 'Missing build venv. Run build.ps1 first.' }
& $Python (Join-Path $PSScriptRoot 'main.py') @args
exit $LASTEXITCODE
