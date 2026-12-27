# setup.ps1 — Windows 一键配置（免授权直接可跑）：
#   检查 Python/依赖 → 自检 → 只读预检 → 应用（自动 UAC）→ 可选安装实时守护 → 体检。
# 用法（在 windows-client 目录）：
#   powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\setup.ps1 -Guard          # 同时安装实时守护
#   powershell -ExecutionPolicy Bypass -File scripts\setup.ps1 -NoChrome -NoFonts
param(
    [switch]$Guard,
    [switch]$NoGuard,
    [switch]$NoFonts,
    [switch]$NoChrome,
    [switch]$NoLocation,
    [switch]$AllowIpv6,
    [string]$Python = ''
)

$ErrorActionPreference = 'Stop'
$scriptsDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$appDir = Split-Path -Parent $scriptsDir
$mainPy = Join-Path $appDir 'main.py'

function Find-Python {
    if ($Python) { return $Python }
    if ($env:CLAUDE_ENV_PYTHON) { return $env:CLAUDE_ENV_PYTHON }
    $venv = Join-Path $env:LOCALAPPDATA 'ClaudeEnvClientBuild\venv\Scripts\python.exe'
    if (Test-Path -LiteralPath $venv) { return $venv }
    $py = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($py) { return 'py' }
    $python = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($python) { return $python.Source }
    throw '未找到 Python 3。请安装 Python 3.12 或设置 CLAUDE_ENV_PYTHON。'
}

$py = Find-Python
function Invoke-Py {
    param([string[]]$Arguments)
    if ($py -eq 'py') { & py -3 @Arguments } else { & $py @Arguments }
    return $LASTEXITCODE
}

Write-Host '==> 检查 Python 依赖'
$depsOk = $false
if ($py -eq 'py') { & py -3 -c "import cryptography, fontTools" 2>$null; $depsOk = ($LASTEXITCODE -eq 0) }
else { & $py -c "import cryptography, fontTools" 2>$null; $depsOk = ($LASTEXITCODE -eq 0) }
if (-not $depsOk) {
    Write-Host '==> 安装依赖（requirements.txt）'
    $code = Invoke-Py @('-m', 'pip', 'install', '-r', (Join-Path $appDir 'requirements.txt'))
    if ($code -ne 0) { throw '依赖安装失败，请手动执行：python -m pip install -r requirements.txt' }
}

Write-Host '==> 自检'
$code = Invoke-Py @($mainPy, '--self-test')
if ($code -ne 0) { throw '自检失败。' }

Write-Host '==> 只读预检'
$code = Invoke-Py @($mainPy, '--preflight')
if ($code -ne 0) {
    Write-Host '预检未通过：请确认 Clash Verge 正在运行、Claude 分组已选好节点、出口国家与配置一致。'
    exit 1
}

$applyArgs = @($mainPy, '--apply')
if ($NoFonts) { $applyArgs += '--no-fonts' }
if ($NoChrome) { $applyArgs += '--no-chrome' }
if ($NoLocation) { $applyArgs += '--no-location' }
if ($AllowIpv6) { $applyArgs += '--allow-ipv6' }
Write-Host '==> 应用配置（会弹出 UAC 授权）'
$code = Invoke-Py $applyArgs
if ($code -ne 0) {
    Write-Host '应用未完成（详见上面的 JSON 输出）。'
    exit 1
}

$guardConfig = Join-Path $env:ProgramData 'ClaudeEnvClient\guardian.config.json'
$wantGuard = $Guard -or ((-not $NoGuard) -and (Test-Path -LiteralPath $guardConfig))
if ($wantGuard) {
    Write-Host '==> 安装实时守护（计划任务，需要管理员 PowerShell）'
    $isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if (-not $isAdmin) {
        Write-Host '当前不是管理员：请用管理员 PowerShell 运行 scripts\guard\install-guard.ps1'
    } else {
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $scriptsDir 'guard\install-guard.ps1')
    }
} else {
    Write-Host '==> 未安装实时守护。需要时（管理员 PowerShell）：'
    Write-Host '    powershell -ExecutionPolicy Bypass -File scripts\guard\install-guard.ps1'
}

Write-Host '==> 体检'
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $scriptsDir 'check.ps1')
Write-Host '完成。部分设置（时区/字体/Chrome 策略）可能需要重新登录或重启浏览器后生效。'
