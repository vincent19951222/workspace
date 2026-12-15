@echo off
setlocal
chcp 65001 >nul
title Uninstall HIT Workbench Windows Service
net session >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Please right-click this file and select "Run as administrator".
    echo.
    pause
    exit /b 1
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy\install-service.ps1" -Uninstall
echo.
pause
