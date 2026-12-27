# restore-point.ps1 — 系统还原点工具（创建 / 列出 / 检查可用性 / 恢复）。
# 用法（自动请求管理员权限）：
#   powershell -ExecutionPolicy Bypass -File scripts\restore-point.ps1 -Check      # 只检查系统还原是否可用
#   powershell -ExecutionPolicy Bypass -File scripts\restore-point.ps1 -Create
#   powershell -ExecutionPolicy Bypass -File scripts\restore-point.ps1 -Create -Description "ClaudeEnvClient 配置前备份"
#   powershell -ExecutionPolicy Bypass -File scripts\restore-point.ps1 -List
#   powershell -ExecutionPolicy Bypass -File scripts\restore-point.ps1 -Restore latest      # 会重启电脑
#   powershell -ExecutionPolicy Bypass -File scripts\restore-point.ps1 -Restore 12 -Force
param(
    [switch]$Create,
    [switch]$List,
    [switch]$Check,
    [string]$Restore = '',
    [string]$Description = 'ClaudeEnvClient pre-apply backup',
    [switch]$Force,
    [switch]$NoElevate
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch {}

function Test-Admin {
    $principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

if (-not (Test-Admin)) {
    if ($NoElevate) { Write-Host '需要管理员权限。'; exit 1 }
    $argList = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ('"' + $PSCommandPath + '"'))
    if ($Create) { $argList += '-Create' }
    if ($List) { $argList += '-List' }
    if ($Check) { $argList += '-Check' }
    if ($Restore) { $argList += @('-Restore', $Restore) }
    $argList += @('-Description', ('"' + ($Description -replace '"', '') + '"'))
    if ($Force) { $argList += '-Force' }
    $argList += '-NoElevate'
    try {
        $proc = Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList $argList -Wait -PassThru
        exit $proc.ExitCode
    } catch {
        Write-Host '用户取消了 UAC 授权，未创建/恢复还原点。'
        exit 1
    }
}

# 诊断：返回当前机器上系统还原不可用的原因列表（空数组 = 看起来可用）。
function Get-RestoreProblems {
    $problems = @()
    $srKey = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\SystemRestore'
    $policyKey = 'HKLM:\SOFTWARE\Policies\Microsoft\Windows NT\SystemRestore'
    foreach ($key in @($policyKey, $srKey)) {
        $props = Get-ItemProperty -Path $key -ErrorAction SilentlyContinue
        if ($null -ne $props) {
            if (($props.PSObject.Properties.Name -contains 'DisableSR') -and ($props.DisableSR -eq 1)) {
                $problems += "系统还原被注册表/组策略禁用（$key\DisableSR=1）"
            }
            if (($props.PSObject.Properties.Name -contains 'DisableConfig') -and ($props.DisableConfig -eq 1)) {
                $problems += "系统保护配置被禁用（$key\DisableConfig=1）"
            }
        }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $env:SystemRoot 'System32\srclient.dll'))) {
        $problems += '缺少系统还原组件 srclient.dll（系统还原被精简或移除）'
    }
    $provider = $null
    try {
        $provider = Get-CimInstance -Namespace root/default -ClassName __Win32Provider -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -eq 'SystemRestoreProv' } | Select-Object -First 1
    } catch {}
    if (-not $provider) {
        $problems += '未注册 SystemRestore WMI 提供程序（SystemRestoreProv）'
    } elseif ($provider.Clsid) {
        $clsidKey = 'HKLM:\SOFTWARE\Classes\CLSID\' + $provider.Clsid
        if (-not (Test-Path -LiteralPath $clsidKey)) {
            $problems += "SystemRestore WMI 提供程序的 COM 类未注册（$($provider.Clsid)）"
        }
    }
    try {
        $drive = Get-CimInstance -ClassName Win32_LogicalDisk -Filter ("DeviceID='" + $env:SystemDrive + "'") -ErrorAction SilentlyContinue
        if ($drive -and ($drive.FreeSpace / 1GB) -lt 1) {
            $problems += ("系统盘可用空间不足 1GB（当前 {0:N1} GB）" -f ($drive.FreeSpace / 1GB))
        }
    } catch {}
    return $problems
}

function Write-RestoreFailure {
    param([string]$Reason, [string[]]$Problems)
    Write-Host ''
    Write-Host ('无法创建系统还原点：' + $Reason)
    if ($Problems -and $Problems.Count -gt 0) {
        Write-Host '诊断结果：'
        foreach ($p in $Problems) { Write-Host ('  - ' + $p) }
    }
    Write-Host '处理建议：'
    Write-Host '  - 本脚本不会在未备份的情况下继续修改系统（fail-closed）。'
    Write-Host '  - 换一台系统还原正常的 Windows 电脑运行；或在“系统属性 → 系统保护”里确认 C 盘保护已开启。'
    Write-Host '  - 若确认这台电脑的系统还原不可用且愿意承担风险，可在 setup.ps1 加 -SkipRestorePoint（或 --apply 加 --skip-restore-point）跳过。'
    Write-Host ''
}

function New-RestorePoint {
    param([string]$Text)
    $drive = $env:SystemDrive + '\'
    foreach ($svc in @('VSS', 'swprv')) {
        try { Start-Service -Name $svc -ErrorAction SilentlyContinue } catch {}
    }
    # Windows 默认 24h 内只允许一个还原点；改成 0 让每次运行都能真正创建。
    $srKey = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\SystemRestore'
    try {
        if (-not (Test-Path -LiteralPath $srKey)) { New-Item -Path $srKey -Force | Out-Null }
        New-ItemProperty -Path $srKey -Name 'SystemRestorePointCreationFrequency' -Value 0 -PropertyType DWord -Force | Out-Null
    } catch {}

    $problems = @(Get-RestoreProblems)
    # 组件缺失/未注册时直接中止，连 Enable-ComputerRestore 都不调用（避免无谓的系统改动）。
    $hard = @($problems | Where-Object { $_ -match 'srclient\.dll|WMI 提供程序|COM 类' })
    if ($hard.Count -gt 0) {
        Write-RestoreFailure -Reason '系统还原组件缺失或未注册' -Problems $problems
        exit 1
    }
    $before = @()
    try {
        $before = @(Get-ComputerRestorePoint -ErrorAction Stop | ForEach-Object { $_.SequenceNumber })
    } catch {
        Write-RestoreFailure -Reason ("读取现有还原点失败：" + $_.Exception.Message) -Problems $problems
        exit 1
    }

    try {
        Enable-ComputerRestore -Drive $drive -ErrorAction Stop
    } catch {
        Write-RestoreFailure -Reason ("启用系统保护失败：" + $_.Exception.Message) -Problems $problems
        exit 1
    }
    try {
        Checkpoint-Computer -Description $Text -RestorePointType 'MODIFY_SETTINGS' -ErrorAction Stop
    } catch {
        Write-RestoreFailure -Reason ("创建还原点失败：" + $_.Exception.Message) -Problems $problems
        exit 1
    }

    # 验证：新还原点必须真的出现在列表里，否则视为失败（fail-closed）。
    $created = $null
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Seconds 2
        try {
            $all = @(Get-ComputerRestorePoint -ErrorAction Stop)
        } catch {
            $all = @()
        }
        $created = $all | Where-Object { $before -notcontains $_.SequenceNumber } |
            Sort-Object SequenceNumber -Descending | Select-Object -First 1
        if ($created) { break }
    }
    if (-not $created) {
        Write-RestoreFailure -Reason 'Checkpoint-Computer 返回成功，但 40 秒内未查询到新还原点（系统保护可能未生效）。' -Problems $problems
        exit 1
    }
    Write-Host ("已创建系统还原点：序号={0} 时间={1} 描述={2}" -f $created.SequenceNumber, $created.ConvertToDateTime($created.CreationTime), $created.Description)
    # 记录到 %LOCALAPPDATA%\ClaudeEnvClient\restore-point.json，供 setup 汇总 / --status / check 读取
    try {
        $stateDir = Join-Path $env:LOCALAPPDATA 'ClaudeEnvClient'
        if (-not (Test-Path -LiteralPath $stateDir)) { New-Item -ItemType Directory -Path $stateDir -Force | Out-Null }
        $info = [ordered]@{
            created = $true
            description = [string]$created.Description
            sequenceNumber = $created.SequenceNumber
            creationTime = [string]$created.CreationTime
            createdLocal = $created.ConvertToDateTime($created.CreationTime).ToString('yyyy-MM-dd HH:mm:ss')
            source = 'restore-point.ps1'
            createdAt = (Get-Date).ToString('o')
        }
        [System.IO.File]::WriteAllText((Join-Path $stateDir 'restore-point.json'), ($info | ConvertTo-Json -Compress), (New-Object System.Text.UTF8Encoding($false)))
    } catch {}
}

function Show-RestorePoints {
    try {
        $points = @(Get-ComputerRestorePoint -ErrorAction Stop | Sort-Object SequenceNumber)
    } catch {
        Write-Host ('读取还原点失败：' + $_.Exception.Message)
        $problems = @(Get-RestoreProblems)
        if ($problems.Count -gt 0) {
            Write-Host '诊断结果：'
            foreach ($p in $problems) { Write-Host ('  - ' + $p) }
        }
        exit 1
    }
    if ($points.Count -eq 0) {
        Write-Host '当前没有可用的系统还原点（或系统保护未开启）。'
        return
    }
    $points | ForEach-Object {
        Write-Host ("{0,4}  {1}  {2}" -f $_.SequenceNumber, $_.ConvertToDateTime($_.CreationTime).ToString('yyyy-MM-dd HH:mm:ss'), $_.Description)
    }
}

function Show-RestoreCheck {
    $problems = @(Get-RestoreProblems)
    if ($problems.Count -eq 0) {
        Write-Host '系统还原组件检测正常（是否真正能创建还取决于系统保护与磁盘空间，运行 -Create 实测）。'
        exit 0
    }
    Write-Host '系统还原不可用：'
    foreach ($p in $problems) { Write-Host ('  - ' + $p) }
    exit 1
}

function Invoke-Restore {
    param([string]$Target)
    try {
        $points = @(Get-ComputerRestorePoint -ErrorAction Stop)
    } catch {
        throw ('读取还原点失败：' + $_.Exception.Message)
    }
    if ($points.Count -eq 0) { throw '当前没有可用的系统还原点。' }
    if ($Target -eq '' -or $Target -eq 'latest') {
        $rp = $points | Sort-Object SequenceNumber -Descending | Select-Object -First 1
    } else {
        $seq = 0
        if (-not [int]::TryParse($Target, [ref]$seq)) { throw "还原点序号无效：$Target" }
        $rp = $points | Where-Object { $_.SequenceNumber -eq $seq } | Select-Object -First 1
    }
    if (-not $rp) { throw "找不到还原点：$Target" }
    Write-Host ("即将恢复到：序号={0} 时间={1} 描述={2}" -f $rp.SequenceNumber, $rp.ConvertToDateTime($rp.CreationTime), $rp.Description)
    if (-not $Force) {
        $answer = Read-Host '恢复系统还原点会重启电脑，确认请输入 YES'
        if ($answer -ne 'YES') { Write-Host '已取消。'; return }
    }
    Restore-Computer -RestorePoint $rp.SequenceNumber -Confirm:$false -ErrorAction Stop
}

if ($Create) {
    New-RestorePoint -Text $Description
    exit 0
}
if ($List) {
    Show-RestorePoints
    exit 0
}
if ($Check) {
    Show-RestoreCheck
    exit 0
}
if ($Restore) {
    try {
        Invoke-Restore -Target $Restore
    } catch {
        Write-Host ('恢复失败：' + $_.Exception.Message)
        exit 1
    }
    exit 0
}
Write-Host '用法: restore-point.ps1 -Check | -Create [-Description 文本] | -List | -Restore <序号|latest> [-Force]'
exit 0
