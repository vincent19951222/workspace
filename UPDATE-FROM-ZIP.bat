@echo off
setlocal
chcp 65001 >nul
title Update HIT Workbench From Zip
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy\update-from-zip.ps1" -ZipPath "%~1"
echo.
pause
