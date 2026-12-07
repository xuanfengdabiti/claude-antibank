# safe-rollback-watchdog.ps1 —— 独立看门狗：超时未确认就自动还原
# 由 safe-apply.ps1 以独立进程启动；即使主脚本崩溃/断网也能执行回滚。

param(
    [Parameter(Mandatory = $true)][string]$BakDir,
    [Parameter(Mandatory = $true)][string]$Deadline
)

$ErrorActionPreference = 'Continue'
$log = Join-Path $BakDir 'watchdog.log'
function Log($m) { Add-Content -Path $log -Value ((Get-Date -Format 'HH:mm:ss') + ' ' + $m) -Encoding UTF8 }

$marker = Join-Path $BakDir 'status.txt'
$deadlineDt = [datetime]::Parse($Deadline)

Log "watchdog start, deadline=$Deadline"

while ((Get-Date) -lt $deadlineDt) {
    if (Test-Path $marker) {
        $s = (Get-Content $marker -Raw).Trim()
        if ($s -eq 'confirmed' -or $s -eq 'rolled-back') { Log "status=$s, exit"; exit 0 }
    }
    Start-Sleep -Seconds 2
}

# 到点仍未确认 → 回滚
if (Test-Path $marker) {
    $s = (Get-Content $marker -Raw).Trim()
    if ($s -eq 'confirmed' -or $s -eq 'rolled-back') { Log "status=$s at deadline, exit"; exit 0 }
}

Log 'deadline reached without confirmation -> ROLLBACK'
$man = Join-Path $BakDir 'manifest.json'
if (Test-Path $man) {
    $items = Get-Content $man -Raw | ConvertFrom-Json
    foreach ($i in $items) {
        try { Copy-Item $i.bak $i.src -Force; Log ("restored " + $i.src) } catch { Log ("restore failed " + $i.src + " " + $_.Exception.Message) }
    }
}
$restoreFile = Join-Path $BakDir 'restore.txt'
if (Test-Path $restoreFile) {
    $rc = (Get-Content $restoreFile -Raw).Trim()
    if ($rc) {
        try {
            $b64 = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($rc))
            Start-Process -FilePath 'powershell.exe' -ArgumentList @('-NoProfile','-ExecutionPolicy','Bypass','-EncodedCommand',$b64) -Wait -WindowStyle Hidden | Out-Null
            Log 'post-restore command ok'
        } catch { Log ('post-restore failed: ' + $_.Exception.Message) }
    }
}
Set-Content $marker 'rolled-back' -Encoding ASCII
Log 'rollback done'
