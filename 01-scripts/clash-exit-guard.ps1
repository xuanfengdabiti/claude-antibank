# clash-exit-guard.ps1 —— Clash 退出后消除影响
#   1) 关闭 Windows 系统代理（否则浏览器全部上不了网）
#   2) 删除守护加的防火墙封锁规则
#   3) 停掉 Claude 守护任务（Clash 都没了，不需要它继续封 Claude）
#   4) Clash 重新出现后，把守护任务再拉起来
$ErrorActionPreference = 'SilentlyContinue'
$Root = Split-Path $PSScriptRoot -Parent
$log = Join-Path $Root 'logs\clash-exit.log'
$tasks = @('ClaudeGuard', 'ClaudeWsWatch')

function Log($m) {
    New-Item -ItemType Directory -Force -Path (Split-Path $log -Parent) | Out-Null
    Add-Content -Path $log -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' ' + $m) -Encoding UTF8
}

Add-Type -Namespace W -Name WinInet -MemberDefinition @'
[DllImport("wininet.dll", SetLastError=true)]
public static extern bool InternetSetOption(IntPtr h, int opt, IntPtr buf, int len);
'@

function Refresh-Proxy {
    try { [W.WinInet]::InternetSetOption([IntPtr]::Zero, 39, [IntPtr]::Zero, 0) | Out-Null } catch {}
    try { [W.WinInet]::InternetSetOption([IntPtr]::Zero, 37, [IntPtr]::Zero, 0) | Out-Null } catch {}
}

function Disable-SystemProxy {
    $k = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings'
    $cur = (Get-ItemProperty $k -Name ProxyEnable -ErrorAction SilentlyContinue).ProxyEnable
    if ($cur -ne 0) {
        Set-ItemProperty $k -Name ProxyEnable -Value 0 -Type DWord
        Refresh-Proxy
        Log 'system proxy disabled'
    }
}

function Clear-FirewallBlock {
    if (Get-NetFirewallRule -DisplayName 'ClaudeGuard-Block-claude' -ErrorAction SilentlyContinue) {
        Remove-NetFirewallRule -DisplayName 'ClaudeGuard-Block-claude' -ErrorAction SilentlyContinue
        Log 'firewall block removed'
    }
}

function Stop-GuardTasks {
    foreach ($t in $tasks) {
        $st = Get-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue
        if ($st -and $st.State -eq 'Running') {
            Stop-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue
            Log "task stopped: $t"
        }
    }
}

function Start-GuardTasks {
    foreach ($t in $tasks) {
        $st = Get-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue
        if ($st -and $st.State -ne 'Running') {
            Start-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue
            Log "task started: $t"
        }
    }
}

Log 'clash-exit-guard started'
$wasRunning = $false
while ($true) {
    $running = [bool](Get-Process clash-verge -ErrorAction SilentlyContinue)
    if ($running -and -not $wasRunning) {
        Start-GuardTasks
        Log 'clash started'
    }
    elseif (-not $running -and $wasRunning) {
        Log 'clash exited -> cleanup'
        Disable-SystemProxy
        Clear-FirewallBlock
        Stop-GuardTasks
    }
    $wasRunning = $running
    Start-Sleep -Seconds 5
}
