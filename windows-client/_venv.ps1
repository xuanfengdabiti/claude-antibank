# Shared virtual-environment resolver.
# The build venv lives OUTSIDE the project folder on purpose: on some locked-down
# machines executables placed under the workspace path cannot be launched.
# Override the location with the CLAUDE_ENV_VENV environment variable if needed.
$ErrorActionPreference = 'Stop'
$ProjectRoot = $PSScriptRoot
$VenvDir = $env:CLAUDE_ENV_VENV
if (-not $VenvDir) {
    $VenvDir = Join-Path $env:LOCALAPPDATA 'ClaudeEnvClientBuild\venv'
}
$Python = Join-Path $VenvDir 'Scripts\python.exe'
