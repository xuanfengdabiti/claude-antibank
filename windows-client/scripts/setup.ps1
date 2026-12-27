# setup.ps1 — Windows 一键配置（免授权直接可跑）：
#   0) 自动提权（单个 UAC）→ 1) 先创建系统还原点（失败即中止，不做任何修改）
#   → 2) 检查 Python/依赖 → 3) 自检 → 4) 只读预检 → 5) 应用（已提权，无需再次 UAC）
#   → 6) 可选安装实时守护 → 7) 体检。
# 用法（在 windows-client 目录）：
#   powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\setup.ps1 -Guard          # 同时安装实时守护
#   powershell -ExecutionPolicy Bypass -File scripts\setup.ps1 -NoChrome -NoFonts
#   powershell -ExecutionPolicy Bypass -File scripts\setup.ps1 -SkipRestorePoint  # 不推荐
param(
    [switch]$Guard,
    [switch]$NoGuard,
    [switch]$NoFonts,
    [switch]$NoChrome,
    [switch]$NoLocation,
    [switch]$AllowIpv6,
    [switch]$SkipRestorePoint,
    [string]$Python = '',
    [switch]$NoElevate
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch {}
$scriptsDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$appDir = Split-Path -Parent $scriptsDir
$mainPy = Join-Path $appDir 'main.py'

function Test-Admin {
    $principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

# 0) 提权：创建还原点/写系统设置都需要管理员；一次 UAC 后整个流程都以管理员运行。
if (-not (Test-Admin)) {
    if ($NoElevate) { throw 'setup.ps1 需要管理员权限：请用“以管理员身份运行”的 PowerShell 执行。' }
    $argList = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ('"' + $PSCommandPath + '"'))
    if ($Guard) { $argList += '-Guard' }
    if ($NoGuard) { $argList += '-NoGuard' }
    if ($NoFonts) { $argList += '-NoFonts' }
    if ($NoChrome) { $argList += '-NoChrome' }
    if ($NoLocation) { $argList += '-NoLocation' }
    if ($AllowIpv6) { $argList += '-AllowIpv6' }
    if ($SkipRestorePoint) { $argList += '-SkipRestorePoint' }
    if ($Python) { $argList += @('-Python', ('"' + $Python + '"')) }
    $argList += '-NoElevate'
    try {
        $proc = Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList $argList -Wait -PassThru
        exit $proc.ExitCode
    } catch {
        Write-Host '用户取消了 UAC 授权，未做任何修改。'
        exit 1
    }
}

# 1) 第一步：创建系统还原点（备份电脑）。失败则中止，避免把别人的电脑改坏。
if (-not $SkipRestorePoint) {
    Write-Host '==> 第 1 步：创建系统还原点（备份当前系统状态）'
    $rpScript = Join-Path $scriptsDir 'restore-point.ps1'
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $rpScript -Create -Description 'ClaudeEnvClient setup backup' -NoElevate
    if ($LASTEXITCODE -ne 0) {
        Write-Host '创建系统还原点失败，已中止（未做任何修改）。'
        Write-Host '若确认这台电脑的系统还原不可用且愿意承担风险，可加 -SkipRestorePoint 跳过（不推荐）。'
        exit 1
    }
    $env:CLAUDE_ENV_RESTORE_POINT_DONE = '1'
    Write-Host '还原点已就绪（出问题可运行 scripts\restore-point.ps1 -Restore latest 或 rstrui.exe 还原）。'
} else {
    Write-Host '==> 已跳过第 1 步：系统还原点（-SkipRestorePoint）'
}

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

Write-Host '==> 第 2 步：检查 Python 依赖'
$depsOk = $false
if ($py -eq 'py') { & py -3 -c "import cryptography, fontTools" 2>$null; $depsOk = ($LASTEXITCODE -eq 0) }
else { & $py -c "import cryptography, fontTools" 2>$null; $depsOk = ($LASTEXITCODE -eq 0) }
if (-not $depsOk) {
    Write-Host '==> 安装依赖（requirements.txt）'
    $code = Invoke-Py @('-m', 'pip', 'install', '-r', (Join-Path $appDir 'requirements.txt'))
    if ($code -ne 0) { throw '依赖安装失败，请手动执行：python -m pip install -r requirements.txt' }
}

Write-Host '==> 第 3 步：自检'
$code = Invoke-Py @($mainPy, '--self-test')
if ($code -ne 0) { throw '自检失败。' }

Write-Host '==> 第 4 步：只读预检'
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
if ($SkipRestorePoint) { $applyArgs += '--skip-restore-point' }
Write-Host '==> 第 5 步：应用配置（已提权）'
$code = Invoke-Py $applyArgs
if ($code -ne 0) {
    Write-Host '应用未完成（详见上面的 JSON 输出）。'
    exit 1
}

$guardConfig = Join-Path $env:ProgramData 'ClaudeEnvClient\guardian.config.json'
$wantGuard = $Guard -or ((-not $NoGuard) -and (Test-Path -LiteralPath $guardConfig))
if ($wantGuard) {
    Write-Host '==> 第 6 步：安装实时守护（计划任务）'
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $scriptsDir 'guard\install-guard.ps1')
} else {
    Write-Host '==> 第 6 步：未安装实时守护。需要时：'
    Write-Host '    powershell -ExecutionPolicy Bypass -File scripts\guard\install-guard.ps1'
}

Write-Host '==> 第 7 步：体检'
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $scriptsDir 'check.ps1')
Write-Host '完成。部分设置（时区/字体/Chrome 策略）可能需要重新登录或重启浏览器后生效。'
