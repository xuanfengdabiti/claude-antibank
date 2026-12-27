# ClaudeEnvClient 一次性脚本模板（由 tools/build_onetime.py 注入负载后生成最终脚本）。
# 特性：自动提权 → 解包内嵌客户端到临时目录 → 系统还原点 → 依赖/自检/预检/应用/体检 → 清理临时目录 → 自动销毁自身。
# 用法（右键“使用 PowerShell 运行”，或命令行）：
#   powershell -ExecutionPolicy Bypass -File .\ClaudeEnvClient-OneTime.ps1
#   powershell -ExecutionPolicy Bypass -File .\ClaudeEnvClient-OneTime.ps1 -Guard
#   powershell -ExecutionPolicy Bypass -File .\ClaudeEnvClient-OneTime.ps1 -NoChrome -NoFonts
# 换一台电脑时按那台电脑的 Clash 情况调整（不填则自动探测）：
#   -ClashGroup <分组名> -ProxyPort <端口> -ClashController <host:port> -ClashSecret <secret>
# 可选参数：
#   -Guard            同时安装实时守护（守护脚本会复制到 %ProgramData%\ClaudeEnvClient\guard 长期保留）
#   -NoGuard          不安装守护（默认）
#   -NoFonts / -NoChrome / -NoLocation / -AllowIpv6 / -NoDns   透传给 setup.ps1
#   -SkipRestorePoint 跳过系统还原点（不推荐）
#   -NoInstallPython  没装 Python 3.12 时不自动安装（默认自动下载安装）
#   -Python <路径>    指定 Python 解释器
#   -NoPause          结束时不等待回车（默认会停一下方便看汇总）
#   -KeepScript       调试用：运行完不删除自身
param(
    [switch]$Guard,
    [switch]$NoGuard,
    [switch]$NoFonts,
    [switch]$NoChrome,
    [switch]$NoLocation,
    [switch]$AllowIpv6,
    [switch]$NoDns,
    [switch]$SkipRestorePoint,
    [switch]$InstallPython,
    [switch]$NoInstallPython,
    [switch]$NoPause,
    [switch]$KeepScript,
    [string]$Python = '',
    [string]$ClashGroup = '',
    [string]$ProxyPort = '',
    [string]$ClashController = '',
    [string]$ClashSecret = '',
    [switch]$NoElevate
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch {}
$ScriptSelf = $PSCommandPath

function Test-Admin {
    $principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Remove-SelfScript {
    if ($KeepScript) {
        Write-Host ('（-KeepScript：保留脚本 ' + $ScriptSelf + '）')
        return
    }
    if (-not $ScriptSelf -or -not (Test-Path -LiteralPath $ScriptSelf)) { return }
    try { Remove-Item -LiteralPath $ScriptSelf -Force -ErrorAction Stop } catch {}
    if (Test-Path -LiteralPath $ScriptSelf) {
        # 文件被占用/只读：起一个延迟删除的后台进程
        $escaped = $ScriptSelf -replace "'", "''"
        try {
            Start-Process -FilePath 'powershell.exe' -WindowStyle Hidden -ArgumentList @(
                '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command',
                ("Start-Sleep -Seconds 2; Remove-Item -LiteralPath '{0}' -Force -ErrorAction SilentlyContinue" -f $escaped)
            ) | Out-Null
        } catch {}
    }
    if (-not (Test-Path -LiteralPath $ScriptSelf)) { Write-Host '脚本已自动销毁（原文件已删除）。' }
}

# 0) 提权：创建还原点 / 写系统设置都需要管理员。
if (-not (Test-Admin)) {
    if ($NoElevate) { Write-Host '需要管理员权限：请用“以管理员身份运行”的 PowerShell 执行本脚本。'; exit 1 }
    Write-Host '正在请求管理员权限（UAC）...'
    $argList = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ('"' + $ScriptSelf + '"'), '-NoElevate')
    foreach ($sw in @('Guard', 'NoGuard', 'NoFonts', 'NoChrome', 'NoLocation', 'AllowIpv6', 'NoDns', 'SkipRestorePoint', 'InstallPython', 'NoInstallPython', 'NoPause', 'KeepScript')) {
        if ([bool](Get-Variable -Name $sw -ValueOnly)) { $argList += ('-' + $sw) }
    }
    foreach ($pair in @(@('Python', $Python), @('ClashGroup', $ClashGroup), @('ProxyPort', $ProxyPort), @('ClashController', $ClashController), @('ClashSecret', $ClashSecret))) {
        if ($pair[1]) { $argList += @(('-' + $pair[0]), ('"' + ($pair[1] -replace '"', '') + '"')) }
    }
    try {
        $proc = Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList $argList -Wait -PassThru
    } catch {
        Write-Host '用户取消了 UAC 授权，未做任何修改。'
        exit 1
    }
    $code = $proc.ExitCode
    Remove-SelfScript
    exit $code
}

# 按参数覆盖 Clash 探测（不填则用内置的 auto 自动探测那台电脑的 Clash 配置）
if ($ClashGroup) { $env:CLAUDE_ENV_CLASH_GROUP = $ClashGroup }
if ($ProxyPort) { $env:CLAUDE_ENV_PROXY_PORT = $ProxyPort }
if ($ClashController) { $env:CLAUDE_ENV_CLASH_CONTROLLER = $ClashController }
if ($ClashSecret) { $env:CLAUDE_ENV_CLASH_SECRET = $ClashSecret }

function Expand-Payload {
    param([string]$Destination)
    $raw = [Convert]::FromBase64String($Payload)
    for ($i = 0; $i -lt $raw.Length; $i++) {
        $raw[$i] = $raw[$i] -bxor $PayloadKey[$i % $PayloadKey.Length]
    }
    $zip = Join-Path $Destination 'payload.zip'
    [System.IO.File]::WriteAllBytes($zip, $raw)
    Expand-Archive -LiteralPath $zip -DestinationPath $Destination -Force
    Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue
}

function Find-Python {
    $candidates = New-Object System.Collections.Generic.List[string]
    if ($Python) { $candidates.Add($Python) }
    if ($env:CLAUDE_ENV_PYTHON) { $candidates.Add($env:CLAUDE_ENV_PYTHON) }
    $candidates.Add((Join-Path $env:LOCALAPPDATA 'ClaudeEnvClientBuild\venv\Scripts\python.exe'))
    $candidates.Add((Join-Path $env:ProgramFiles 'Python312\python.exe'))
    $candidates.Add((Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\python.exe'))
    $candidates.Add('C:\Python312\python.exe')
    foreach ($c in $candidates) {
        if ($c -and (Test-Path -LiteralPath $c)) { return $c }
    }
    if (Get-Command py.exe -ErrorAction SilentlyContinue) { return 'py' }
    $pythonCmd = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($pythonCmd) { return $pythonCmd.Source }
    return ''
}

function Install-PythonRuntime {
    $version = '3.12.10'
    $url = "https://www.python.org/ftp/python/$version/python-$version-amd64.exe"
    $installer = Join-Path $env:TEMP ("python-$version-amd64.exe")
    Write-Host ("正在下载 Python {0}：{1}" -f $version, $url)
    try {
        try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12 } catch {}
        $ProgressPreference = 'SilentlyContinue'
        Invoke-WebRequest -Uri $url -OutFile $installer -UseBasicParsing -TimeoutSec 600
    } catch {
        throw ('下载 Python 安装包失败：' + $_.Exception.Message + '。请手动安装 Python 3.12 后重试。')
    }
    Write-Host '正在静默安装 Python 3.12（约 1-2 分钟）...'
    $p = Start-Process -FilePath $installer -ArgumentList @('/quiet', 'InstallAllUsers=1', 'PrependPath=1', 'Include_launcher=1', 'Include_pip=1') -Wait -PassThru
    Remove-Item -LiteralPath $installer -Force -ErrorAction SilentlyContinue
    if ($p.ExitCode -ne 0) { throw ("Python 安装失败（exit={0}）。请手动安装 Python 3.12。" -f $p.ExitCode) }
    Write-Host 'Python 3.12 安装完成。'
}

$PayloadKey = [System.Text.Encoding]::ASCII.GetBytes('%%PAYLOAD_KEY%%')
$Payload = @'
%%PAYLOAD%%
'@

$workDir = Join-Path $env:TEMP ('cec-ot-' + [Guid]::NewGuid().ToString('N').Substring(0, 8))
$exitCode = 1
Write-Host 'ClaudeEnvClient 一次性脚本：先建系统还原点 → 配置 → 体检；运行结束后自动销毁自身。'
try {
    Write-Host '==> [1/3] 解包运行环境（临时目录，结束后自动删除）'
    New-Item -ItemType Directory -Path $workDir -Force | Out-Null
    Expand-Payload -Destination $workDir
    $setup = Join-Path $workDir 'scripts\setup.ps1'
    if (-not (Test-Path -LiteralPath $setup)) { throw '运行包不完整（缺少 scripts\setup.ps1）。' }

    Write-Host '==> [2/3] 检查 Python 运行环境'
    $py = Find-Python
    if (-not $py) {
        if ($NoInstallPython) {
            throw '未找到 Python 3.12。请先安装 Python 3.12，或去掉 -NoInstallPython 让脚本自动安装。'
        }
        Write-Host '未检测到 Python 3.12，自动下载安装（静默，约 1-2 分钟；可用 -NoInstallPython 关闭）...'
        Install-PythonRuntime
        $py = Find-Python
    }
    if (-not $py) { throw '未找到 Python 3.12（自动安装后仍未找到）。请手动安装 Python 3.12 后重试。' }
    Write-Host ("使用 Python：{0}" -f $py)

    Write-Host '==> [3/3] 开始执行：系统还原点 → 依赖 → 自检 → 预检 → 应用 → 体检'
    $setupArgs = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $setup, '-NoElevate', '-NoGuard', '-Python', $py)
    if ($NoFonts) { $setupArgs += '-NoFonts' }
    if ($NoChrome) { $setupArgs += '-NoChrome' }
    if ($NoLocation) { $setupArgs += '-NoLocation' }
    if ($AllowIpv6) { $setupArgs += '-AllowIpv6' }
    if ($NoDns) { $setupArgs += '-NoDns' }
    if ($SkipRestorePoint) { $setupArgs += '-SkipRestorePoint' }
    & powershell.exe @setupArgs
    $exitCode = $LASTEXITCODE

    if ($exitCode -eq 0) {
        $guardConfig = Join-Path $env:ProgramData 'ClaudeEnvClient\guardian.config.json'
        $wantGuard = $Guard -or ((-not $NoGuard) -and (Test-Path -LiteralPath $guardConfig))
        if ($wantGuard) {
            Write-Host '==> 安装实时守护（守护脚本复制到 %ProgramData%\ClaudeEnvClient\guard，不随临时目录删除）'
            $guardTarget = Join-Path $env:ProgramData 'ClaudeEnvClient\guard'
            New-Item -ItemType Directory -Path $guardTarget -Force | Out-Null
            Copy-Item -Path (Join-Path $workDir 'scripts\guard\*') -Destination $guardTarget -Recurse -Force
            & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $guardTarget 'install-guard.ps1')
        }
    }
} catch {
    Write-Host ('执行失败：' + $_.Exception.Message)
    $exitCode = 1
} finally {
    try { Remove-Item -LiteralPath $workDir -Recurse -Force -ErrorAction SilentlyContinue } catch {}
    # 清掉 PowerShell 命令历史里提到本脚本的行，避免残留线索
    try {
        $hist = (Get-PSReadLineOption -ErrorAction SilentlyContinue).HistorySavePath
        if ($hist -and (Test-Path -LiteralPath $hist)) {
            $leaf = Split-Path -Leaf $ScriptSelf
            $lines = @(Get-Content -LiteralPath $hist -ErrorAction SilentlyContinue | Where-Object { $_ -notmatch [regex]::Escape($leaf) })
            [System.IO.File]::WriteAllLines($hist, $lines, (New-Object System.Text.UTF8Encoding($false)))
        }
    } catch {}
    Remove-SelfScript
}
if ($exitCode -eq 0) { Write-Host '结果：成功（详见上方汇总）。' } else { Write-Host ("结果：失败（exit={0}，详见上方汇总）。" -f $exitCode) }
if (-not $NoPause -and -not [Console]::IsInputRedirected) {
    try { [void](Read-Host '按回车键退出') } catch {}
}
exit $exitCode
