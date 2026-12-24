$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '_venv.ps1')
$Root = $PSScriptRoot

if (-not (Test-Path $Python)) {
    New-Item -ItemType Directory -Force -Path (Split-Path $VenvDir -Parent) | Out-Null
    $created = $false
    if (Get-Command py -ErrorAction SilentlyContinue) {
        & py -3.12 -m venv $VenvDir
        $created = ($LASTEXITCODE -eq 0)
    }
    if (-not $created -and (Get-Command python -ErrorAction SilentlyContinue)) {
        & python -m venv $VenvDir
        $created = ($LASTEXITCODE -eq 0)
    }
    if (-not $created -or -not (Test-Path $Python)) { throw 'Failed to create virtual environment.' }
}

& $Python -m pip install --disable-pip-version-check -r (Join-Path $Root 'requirements-build.txt')
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }

$PublicKey = Join-Path $Root 'license_public_key.pem'
$ServerPublicKey = Join-Path $Root 'server_data\license_public_key.pem'
if (-not (Test-Path $PublicKey) -and (Test-Path $ServerPublicKey)) {
    Copy-Item $ServerPublicKey $PublicKey
}
if (-not (Test-Path $PublicKey)) {
    throw 'Missing license_public_key.pem. Run license_admin.ps1 init, then copy the public key into the project root.'
}

& $Python -m PyInstaller --noconfirm --clean --onedir --windowed `
    --name ClaudeEnvClient `
    --distpath (Join-Path $Root 'dist') `
    --workpath (Join-Path $Root 'build') `
    --specpath (Join-Path $Root 'build') `
    --paths $Root `
    --add-data "$Root\client_config.json;." `
    --add-data "$PublicKey;." `
    --add-data "$Root\chrome-extension;chrome-extension" `
    --collect-submodules fontTools `
    (Join-Path $Root 'main.py')
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller build failed.' }
Write-Host "Build complete: $Root\dist\ClaudeEnvClient\ClaudeEnvClient.exe"
