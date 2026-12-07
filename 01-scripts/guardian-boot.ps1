# guardian-boot.ps1 —— 开机时等 Clash 就绪，再跑一次 guardian -Apply（静默）
$deadline = (Get-Date).AddSeconds(180)
$ready = $false
while ((Get-Date) -lt $deadline) {
    try {
        $c = New-Object System.Net.Sockets.TcpClient
        $iar = $c.BeginConnect('127.0.0.1', 9097, $null, $null)
        if ($iar.AsyncWaitHandle.WaitOne(1500)) { $c.EndConnect($iar); $c.Close(); $ready = $true; break }
        $c.Close()
    } catch {}
    Start-Sleep -Seconds 3
}
$Root = Split-Path $PSScriptRoot -Parent
Add-Content -Path (Join-Path $Root 'logs\guardian.log') -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + " boot: clash ready=$ready") -Encoding UTF8
powershell -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot 'claude-guardian.ps1') -Apply -Silent
