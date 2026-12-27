# setup.ps1 — Windows 一键配置（免授权直接可跑）：
#   0) 自动提权（单个 UAC）→ 1) 先创建系统还原点（失败即中止，不做任何修改）
#   → 2) 检查 Python/依赖 → 3) 自检 → 4) 只读预检 → 5) 应用（已提权，无需再次 UAC）
#   → 6) 可选安装实时守护 → 7) 体检 → 最后打印「执行结果汇总」（每一步/每个配置项 成功·失败·跳过）。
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
    [switch]$NoDns,
    [switch]$SkipRestorePoint,
    [string]$Python = '',
    [switch]$NoElevate
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch {}
$scriptsDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$appDir = Split-Path -Parent $scriptsDir
$mainPy = Join-Path $appDir 'main.py'
$stateRoot = Join-Path $env:LOCALAPPDATA 'ClaudeEnvClient'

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
    if ($NoDns) { $argList += '-NoDns' }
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

# ---------- 结果收集与汇总 ----------
$script:StepNames = @(
    '系统还原点（备份）',
    'Python 依赖',
    '自检',
    '只读预检',
    '应用配置',
    '实时守护',
    '体检'
)
$script:Results = New-Object System.Collections.ArrayList
foreach ($name in $script:StepNames) {
    [void]$script:Results.Add([pscustomobject]@{ Name = $name; Status = 'PENDING'; Detail = ''; Items = @() })
}

function Set-Result {
    param([int]$Index, [string]$Status, [string]$Detail = '', $Items = @())
    $entry = $script:Results[$Index - 1]
    $entry.Status = $Status
    $entry.Detail = $Detail
    $entry.Items = @($Items)
}

function Show-Summary {
    Write-Host ''
    Write-Host '================ 执行结果汇总 ================' -ForegroundColor Cyan
    $index = 0
    foreach ($r in $script:Results) {
        $index++
        $label = '[未执行]'
        $color = 'DarkGray'
        switch ($r.Status) {
            'OK' { $label = '[成功]'; $color = 'Green' }
            'FAIL' { $label = '[失败]'; $color = 'Red' }
            'SKIP' { $label = '[跳过]'; $color = 'DarkYellow' }
            'WARN' { $label = '[注意]'; $color = 'Yellow' }
        }
        $line = "{0} {1}. {2}" -f $label, $index, $r.Name
        if ($r.Detail) { $line = $line + '  ' + $r.Detail }
        Write-Host $line -ForegroundColor $color
        foreach ($it in $r.Items) {
            $itLabel = '[未执行]'
            $itColor = 'DarkGray'
            switch ($it.result) {
                'success' { $itLabel = '[成功]'; $itColor = 'Green' }
                'failed' { $itLabel = '[失败]'; $itColor = 'Red' }
                'rolled_back' { $itLabel = '[已回滚]'; $itColor = 'Yellow' }
                'unchanged' { $itLabel = '[无需修改]'; $itColor = 'DarkGray' }
                'warn' { $itLabel = '[提示]'; $itColor = 'Yellow' }
            }
            $itLine = "      {0} {1}" -f $itLabel, $it.title
            if ($it.detail) { $itLine = $itLine + '（' + $it.detail + '）' }
            Write-Host $itLine -ForegroundColor $itColor
        }
    }
    Write-Host '------------------------------------------------' -ForegroundColor Cyan
    $failed = @($script:Results | Where-Object { $_.Status -eq 'FAIL' })
    $pending = @($script:Results | Where-Object { $_.Status -eq 'PENDING' })
    if ($failed.Count -eq 0) {
        if ($pending.Count -gt 0) {
            Write-Host ('结果：已完成，但有未执行步骤：' + (($pending | ForEach-Object { $_.Name }) -join '、')) -ForegroundColor Yellow
        } else {
            Write-Host '结果：全部成功。' -ForegroundColor Green
        }
    } else {
        $names = ($failed | ForEach-Object { $_.Name }) -join '、'
        Write-Host ("结果：失败（{0}）" -f $names) -ForegroundColor Red
    }
    Write-Host '还原：出问题可运行 rstrui.exe 选还原点，或 scripts\restore-point.ps1 -Restore latest'
    Write-Host '复查：scripts\check.ps1 或 main.py --status（数据目录 %LOCALAPPDATA%\ClaudeEnvClient）'
}

function Read-RestorePointInfo {
    $file = Join-Path $stateRoot 'restore-point.json'
    if (-not (Test-Path -LiteralPath $file)) { return $null }
    try { return (Get-Content -LiteralPath $file -Raw -Encoding UTF8 | ConvertFrom-Json) } catch { return $null }
}

# 1) 第一步：创建系统还原点（备份电脑）。失败则中止，避免把别人的电脑改坏。
if ($SkipRestorePoint) {
    Write-Host '==> 第 1 步：已跳过系统还原点（-SkipRestorePoint，不推荐）'
    Set-Result 1 'SKIP' '已按参数 -SkipRestorePoint 跳过'
} else {
    Write-Host '==> 第 1 步：创建系统还原点（备份当前系统状态）'
    $rpScript = Join-Path $scriptsDir 'restore-point.ps1'
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $rpScript -Create -Description 'ClaudeEnvClient setup backup' -NoElevate
    if ($LASTEXITCODE -ne 0) {
        Set-Result 1 'FAIL' '未能创建系统还原点（已中止，未做任何修改）'
        Write-Host '创建系统还原点失败，已中止（未做任何修改）。' -ForegroundColor Red
        Show-Summary
        exit 1
    }
    $env:CLAUDE_ENV_RESTORE_POINT_DONE = '1'
    $rpInfo = Read-RestorePointInfo
    if ($rpInfo -and $rpInfo.sequenceNumber) {
        $when = if ($rpInfo.createdLocal) { $rpInfo.createdLocal } else { [string]$rpInfo.creationTime }
        Set-Result 1 'OK' ("序号 {0}，{1}（出问题运行 scripts\restore-point.ps1 -Restore latest 或 rstrui.exe）" -f $rpInfo.sequenceNumber, $when)
    } else {
        Set-Result 1 'OK' '已创建'
    }
}

function Find-Python {
    if ($Python) { return $Python }
    if ($env:CLAUDE_ENV_PYTHON) { return $env:CLAUDE_ENV_PYTHON }
    $venv = Join-Path $env:LOCALAPPDATA 'ClaudeEnvClientBuild\venv\Scripts\python.exe'
    if (Test-Path -LiteralPath $venv) { return $venv }
    $pyCmd = Get-Command py.exe -ErrorAction SilentlyContinue
    if ($pyCmd) { return 'py' }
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

function Invoke-PyJson {
    param([string[]]$Arguments)
    if ($py -eq 'py') { $out = & py -3 @Arguments } else { $out = & $py @Arguments }
    $code = $LASTEXITCODE
    $text = (@($out) | Out-String).Trim()
    $json = $null
    try { if ($text) { $json = $text | ConvertFrom-Json } } catch {}
    return [pscustomobject]@{ Code = $code; Json = $json; Text = $text }
}

Write-Host '==> 第 2 步：检查 Python 依赖'
$depsOk = $false
if ($py -eq 'py') { & py -3 -c "import cryptography, fontTools, yaml" 2>$null; $depsOk = ($LASTEXITCODE -eq 0) }
else { & $py -c "import cryptography, fontTools, yaml" 2>$null; $depsOk = ($LASTEXITCODE -eq 0) }
if (-not $depsOk) {
    Write-Host '==> 安装依赖（requirements.txt）'
    $code = Invoke-Py @('-m', 'pip', 'install', '-r', (Join-Path $appDir 'requirements.txt'))
    if ($code -ne 0) {
        Set-Result 2 'FAIL' '依赖安装失败（可手动执行 python -m pip install -r requirements.txt）'
        Show-Summary
        exit 1
    }
    Set-Result 2 'OK' '已安装 requirements.txt'
} else {
    Set-Result 2 'OK' '已就绪（cryptography / fontTools / pyyaml）'
}

Write-Host '==> 第 3 步：自检'
$self = Invoke-PyJson @($mainPy, '--self-test')
if ($self.Code -ne 0 -or -not $self.Json) {
    if ($self.Text) { Write-Host $self.Text }
    Set-Result 3 'FAIL' ("自检未通过（exit={0}）" -f $self.Code)
    Show-Summary
    exit 1
}
$selfDetail = "版本 {0}" -f $self.Json.version
if ($null -ne $self.Json.admin) { $selfDetail += "，管理员=" + $(if ($self.Json.admin) { '是' } else { '否' }) }
Set-Result 3 'OK' $selfDetail

Write-Host '==> 第 4 步：只读预检'
$pre = Invoke-PyJson @($mainPy, '--preflight')
if ($pre.Code -ne 0 -or -not $pre.Json -or -not $pre.Json.ok) {
    $err = '预检未通过'
    if ($pre.Json -and $pre.Json.error) { $err = [string]$pre.Json.error }
    Write-Host ('预检失败：' + $err) -ForegroundColor Red
    Set-Result 4 'FAIL' $err
    Show-Summary
    exit 1
}
$clash = $pre.Json.clash
$preDetail = "出口 {0}，节点 {1}，分组 {2}，链路校验{3}" -f $clash.country, $clash.currentNode, $clash.group, $(if ($clash.chainVerified) { '通过' } else { '未通过' })
Set-Result 4 'OK' $preDetail

$applyArgs = @($mainPy, '--apply')
if ($NoFonts) { $applyArgs += '--no-fonts' }
if ($NoChrome) { $applyArgs += '--no-chrome' }
if ($NoLocation) { $applyArgs += '--no-location' }
if ($AllowIpv6) { $applyArgs += '--allow-ipv6' }
if ($NoDns) { $applyArgs += '--no-dns' }
if ($SkipRestorePoint) { $applyArgs += '--skip-restore-point' }
Write-Host '==> 第 5 步：应用配置（已提权）'
$apply = Invoke-PyJson $applyArgs
$applyOk = ($apply.Code -eq 0) -and $apply.Json -and $apply.Json.ok
$summary = $null
if ($apply.Json -and $apply.Json.summary) { $summary = $apply.Json.summary }
if ($summary) {
    $detail = "事务 {0}（{1}）" -f $summary.transactionId, $summary.statusLabel
    if ($summary.errors -and @($summary.errors).Count -gt 0) { $detail += "；原因：" + (@($summary.errors) -join '；') }
    $items = @($summary.items)
    foreach ($w in @($summary.warnings)) {
        if ($w) { $items += [pscustomobject]@{ result = 'warn'; title = [string]$w; detail = '' } }
    }
    Set-Result 5 $(if ($applyOk) { 'OK' } else { 'FAIL' }) $detail $items
} else {
    $stage = 'apply'
    $reason = ''
    if ($apply.Json) {
        if ($apply.Json.stage) { $stage = [string]$apply.Json.stage }
        if ($apply.Json.hint) { $reason = [string]$apply.Json.hint }
        if ($apply.Json.restorePoint -and $apply.Json.restorePoint.error) { $reason = [string]$apply.Json.restorePoint.error }
        if (-not $reason -and $apply.Json.preflight -and $apply.Json.preflight.error) { $reason = [string]$apply.Json.preflight.error }
    }
    if (-not $reason) { $reason = ($apply.Text -replace '\s+', ' ') }
    if ($reason.Length -gt 300) { $reason = $reason.Substring(0, 300) + '...' }
    Set-Result 5 'FAIL' ("阶段 {0}{1}" -f $stage, $(if ($reason) { '：' + $reason } else { '' }))
}
if (-not $applyOk) {
    Write-Host '应用未完成（详见上方汇总）。' -ForegroundColor Red
    Show-Summary
    exit 1
}

$guardConfig = Join-Path $env:ProgramData 'ClaudeEnvClient\guardian.config.json'
$wantGuard = $Guard -or ((-not $NoGuard) -and (Test-Path -LiteralPath $guardConfig))
if ($wantGuard) {
    Write-Host '==> 第 6 步：安装实时守护（计划任务）'
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $scriptsDir 'guard\install-guard.ps1')
    if ($LASTEXITCODE -eq 0) {
        Set-Result 6 'OK' '计划任务已注册（ClaudeGuard + 看门狗）'
    } else {
        Set-Result 6 'FAIL' ("安装失败（exit={0}）" -f $LASTEXITCODE)
    }
} else {
    Write-Host '==> 第 6 步：未安装实时守护。需要时加 -Guard 或运行 scripts\guard\install-guard.ps1'
    Set-Result 6 'SKIP' '未安装（需要时加 -Guard 或运行 scripts\guard\install-guard.ps1）'
}

Write-Host '==> 第 7 步：体检'
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $scriptsDir 'check.ps1')
if ($LASTEXITCODE -eq 0) {
    Set-Result 7 'OK' '已完成（详见上方体检输出）'
} else {
    Set-Result 7 'FAIL' ("体检脚本退出码 {0}" -f $LASTEXITCODE)
}

Show-Summary
Write-Host '完成。部分设置（时区/字体/Chrome 策略）可能需要重新登录或重启浏览器后生效。'
if (@($script:Results | Where-Object { $_.Status -eq 'FAIL' }).Count -gt 0) { exit 1 }
exit 0
