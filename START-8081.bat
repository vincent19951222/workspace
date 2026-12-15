@echo off
setlocal
chcp 65001 >nul
title HIT Workbench (Port 8081)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy\start-server.ps1" -Setup -BindHost 0.0.0.0 -Port 8081
echo.
if errorlevel 1 (
    echo [ERROR] Startup exited with code %errorlevel%.
) else (
    echo [INFO] Service stopped.
)
pause
