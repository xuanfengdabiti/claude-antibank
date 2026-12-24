$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_venv.ps1')
if (-not (Test-Path $Python)) { throw 'Missing build venv. Run build.ps1 first.' }
Push-Location $ProjectRoot
try {
    & $Python -m server.server --host 127.0.0.1 --port 18765 @args
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
