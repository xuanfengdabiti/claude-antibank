# deploy-ai.ps1 —— 兼容入口：调用 claude-guardian.ps1
#   -Mode Basic     只做环境 + 系统
#   -Mode HomeNode  把 AI 分组/规则/DNS 注入【当前订阅】，并安装掉线守护
#   -Mode Auto      有家宽节点用家宽，没有就用内置 YG
param(
    [ValidateSet('Auto', 'Basic', 'HomeNode')][string]$Mode = 'Auto'
)

$guardian = Join-Path $PSScriptRoot 'claude-guardian.ps1'
if (-not (Test-Path $guardian)) { Write-Host "缺少 claude-guardian.ps1"; exit 1 }

$args = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $guardian, '-Apply', '-DeployMode', $Mode)
& powershell @args
exit $LASTEXITCODE
