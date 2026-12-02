@echo off
chcp 65001 >nul
title Claude Anti-Ban - One Click Check and Fix
net session >nul 2>&1
if %errorlevel% neq 0 (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp001-scripts\claude-guardian.ps1" -Apply
echo.
echo Done. Rollback: powershell -File "%~dp001-scripts\claude-guardian.ps1" -Rollback
pause
