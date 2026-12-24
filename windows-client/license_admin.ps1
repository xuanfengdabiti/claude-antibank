$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_venv.ps1')
if (-not (Test-Path $Python)) { throw 'Missing build venv. Run build.ps1 first.' }
Push-Location $ProjectRoot
try {
    & $Python -m server.manage @args
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
