@echo off
title Claude Anti-Ban Toolkit
set "ROOT=%~dp0"

net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Requesting administrator privileges...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

:menu
cls
echo ================================================
echo            Claude Anti-Ban Toolkit
echo ================================================
echo   [1] Basic deploy / check and fix
echo       auto install Python / Node / Clash
echo       system disguise + browser language
echo.
echo   [2] Home broadband node deploy
echo       AI group / rules / DNS + offline guard
echo       reads 01-scripts\ai-node.json
echo.
echo   [0] Exit
echo ================================================
set "choice="
set /p "choice=Select: "
set "choice=%choice: =%"

if "%choice%"=="1" goto basic
if "%choice%"=="2" goto home
if "%choice%"=="0" exit /b
echo Invalid choice, try again.
pause
goto menu

:basic
echo.
echo [Basic] starting...
powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%01-scripts\claude-guardian.ps1" -Apply -DeployMode Basic
echo.
echo [Basic] done. Closing in 10 seconds...
timeout /t 10 >nul
exit /b

:home
echo.
if not exist "%ROOT%01-scripts\ai-node.json" (
    echo [Home] ai-node.json not found.
    pause >nul
    exit /b
)
echo [Home] starting...
powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%01-scripts\claude-guardian.ps1" -Apply -DeployMode HomeNode
echo.
echo [Home] done. Closing in 10 seconds...
timeout /t 10 >nul
exit /b
