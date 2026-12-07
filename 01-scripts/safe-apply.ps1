# safe-apply.ps1 —— 带"死手开关"的安全变更包装器
#
# 用法：
#   safe-apply.ps1 -Name "改DNS" `
#                  -Files "C:\path\a.yaml","C:\path\b.json" `
#                  -ApplyCommand "powershell -File apply.ps1" `
#                  -VerifyCommand "powershell -File verify.ps1" `
#                  -TimeoutSec 90
#
# 机制：
#   1. 变更前把 -Files 列出的文件拷到 backups\<Name>-<时间戳>\
#   2. 起一个独立看门狗进程（即使本脚本崩溃/断网也活着）
#   3. 执行 ApplyCommand
#   4. 每 3 秒跑一次 VerifyCommand；连续 3 次通过 → 写 confirmed 标记，看门狗自行退出
#   5. 超时或连续 3 次失败 → 立即还原文件并执行 -RestoreCommand（可选），再验证

param(
    [Parameter(Mandatory = $true)][string]$Name,
    [Parameter(Mandatory = $true)][string[]]$Files,
    [Parameter(Mandatory = $true)][string]$ApplyCommand,
    [Parameter(Mandatory = $true)][string]$VerifyCommand,
    [string]$RestoreCommand = '',
    [int]$TimeoutSec = 90,
    [int]$PollSec = 3,
    [int]$NeedPass = 3
)

$ErrorActionPreference = 'Continue'
$Root = Split-Path $PSScriptRoot -Parent
$Stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$BakDir = Join-Path $Root "backups\$Name-$Stamp"
New-Item -ItemType Directory -Force -Path $BakDir | Out-Null

$manifest = @()
foreach ($f in $Files) {
    if (Test-Path $f) {
        $leaf = Split-Path $f -Leaf
        Copy-Item $f (Join-Path $BakDir $leaf) -Force
        $manifest += @{ src = $f; bak = (Join-Path $BakDir $leaf) }
    }
}
$manifest | ConvertTo-Json -Depth 3 | Set-Content (Join-Path $BakDir 'manifest.json') -Encoding UTF8

$marker = Join-Path $BakDir 'status.txt'
Set-Content $marker 'pending' -Encoding ASCII
$deadline = (Get-Date).AddSeconds($TimeoutSec)

# 恢复命令写入文件，避免引号在进程参数里被拆坏
Set-Content -Path (Join-Path $BakDir 'restore.txt') -Value $RestoreCommand -Encoding UTF8

$watchdog = Join-Path $PSScriptRoot 'safe-rollback-watchdog.ps1'
Start-Process -FilePath 'powershell.exe' -ArgumentList @(
    '-NoProfile', '-WindowStyle', 'Hidden', '-ExecutionPolicy', 'Bypass',
    '-File', ('"' + $watchdog + '"'),
    '-BakDir', ('"' + $BakDir + '"'),
    '-Deadline', ('"' + $deadline.ToString('o') + '"')
) -WindowStyle Hidden | Out-Null

function Invoke-Child([string]$cmd) {
    # 用 -EncodedCommand 传参，彻底避免引号/空格被拆开
    $b64 = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($cmd))
    $psi = Start-Process -FilePath 'powershell.exe' -ArgumentList @('-NoProfile','-ExecutionPolicy','Bypass','-EncodedCommand', $b64) -Wait -PassThru -WindowStyle Hidden
    return $psi.ExitCode
}

Write-Host "[safe-apply] $Name : 变更前备份 -> $BakDir"
Write-Host "[safe-apply] 看门狗已启动，$TimeoutSec 秒内未确认将自动回滚"

# 执行变更
try {
    $rc = Invoke-Child $ApplyCommand
    Write-Host "[safe-apply] Apply exit=$rc"
} catch {
    Write-Host "[safe-apply] Apply 失败: $($_.Exception.Message)"
}

# 验证循环
$pass = 0; $fail = 0
$sw = [Diagnostics.Stopwatch]::StartNew()
while ($sw.Elapsed.TotalSeconds -lt $TimeoutSec) {
    Start-Sleep -Seconds $PollSec
    $ok = $false
    try { $ok = ((Invoke-Child $VerifyCommand) -eq 0) } catch { $ok = $false }

    if ($ok) { $pass++; $fail = 0 } else { $fail++; $pass = 0 }
    Write-Host ("[safe-apply] verify: {0} (pass={1} fail={2})" -f $(if ($ok) { 'OK' } else { 'NG' }), $pass, $fail)

    if ($pass -ge $NeedPass) {
        Set-Content $marker 'confirmed' -Encoding ASCII
        Write-Host "[safe-apply] 验证通过，已确认（看门狗退出）"
        exit 0
    }
    if ($fail -ge $NeedPass) {
        Write-Host "[safe-apply] 连续失败，立即回滚"
        break
    }
}

# 回滚
foreach ($m in $manifest) {
    try { Copy-Item $m.bak $m.src -Force } catch {}
}
if ($RestoreCommand) { try { Invoke-Child $RestoreCommand | Out-Null } catch {} }
Set-Content $marker 'rolled-back' -Encoding ASCII
Write-Host "[safe-apply] 已回滚到变更前状态"
exit 1
