@echo off
chcp 65001 >nul
title Claude 防封一键工具
set "ROOT=%~dp0"

net session >nul 2>&1
if %errorlevel% neq 0 (
    echo 正在申请管理员权限...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

:menu
cls
echo ================================================
echo            Claude 防封一键工具
echo ================================================
echo   [1] 基础部署 / 检测修复
echo       （自动补齐 Python/Node/Clash + 系统环境 + 守护）
echo.
echo   [2] 家宽节点部署
echo       （读取 01-scripts\ai-node.json，加入 AI-UK 分组）
echo.
echo   [0] 退出
echo ================================================
set "choice="
set /p "choice=请输入序号: "

if "%choice%"=="1" goto basic
if "%choice%"=="2" goto home
if "%choice%"=="0" exit /b
echo 无效选择，请重新输入
pause
goto menu

:basic
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%01-scripts\claude-guardian.ps1" -Apply -DeployMode Basic
echo.
pause
exit /b

:home
echo.
if not exist "%ROOT%01-scripts\ai-node.json" (
    echo 找不到节点配置：%ROOT%01-scripts\ai-node.json
    pause
    goto menu
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%01-scripts\claude-guardian.ps1" -Apply -DeployMode HomeNode
echo.
pause
exit /b
