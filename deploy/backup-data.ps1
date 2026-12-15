<#
.SYNOPSIS
  对 SQLite（WAL 模式）与图片资产目录执行在线安全热备份，适合挂到 Windows 任务计划程序每日运行。
.EXAMPLE
  .\deploy\backup-data.ps1 -BackupRoot D:\hit-workbench-backups -KeepDays 14
#>
[CmdletBinding()]
param(
    [string]$DataDir = "",
    [string]$BackupRoot = "",
    [int]$KeepDays = 14
)

$ErrorActionPreference = "Stop"

$WorkbenchRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$VenvPython = Join-Path $WorkbenchRoot "backend\.venv\Scripts\python.exe"
$Python = if (Test-Path $VenvPython) { $VenvPython } else { "python" }

if (-not $DataDir) {
    $envFile = Join-Path $WorkbenchRoot ".env"
    if (Test-Path $envFile) {
        foreach ($line in Get-Content $envFile -Encoding UTF8) {
            if ($line -match '^\s*WORKBENCH_DATA_DIR\s*=\s*(.+?)\s*$') {
                $DataDir = $Matches[1].Trim('"', "'")
                break
            }
        }
    }
}
if (-not $DataDir) {
    $DataDir = Join-Path $WorkbenchRoot "data"
}
if (-not $BackupRoot) {
    $BackupRoot = Join-Path $WorkbenchRoot "backups"
}

$DbPath = Join-Path $DataDir "workbench.db"
$AssetsDir = Join-Path $DataDir "assets"

if (-not (Test-Path $DbPath)) {
    throw "未找到数据库文件：$DbPath"
}

$Stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$TargetDir = Join-Path $BackupRoot $Stamp
New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null

# 使用 sqlite3 在线 backup API，避免直接拷贝 WAL 模式库文件导致损坏
$TargetDb = Join-Path $TargetDir "workbench.db"
$pyCode = @"
import sqlite3, sys
src = sqlite3.connect(sys.argv[1], timeout=30.0)
dst = sqlite3.connect(sys.argv[2])
with dst:
    src.backup(dst)
dst.close()
src.close()
"@
& $Python -c $pyCode $DbPath $TargetDb
if ($LASTEXITCODE -ne 0) { throw "SQLite 热备份失败。" }

if (Test-Path $AssetsDir) {
    Copy-Item -Path $AssetsDir -Destination (Join-Path $TargetDir "assets") -Recurse -Force
}

Write-Host "备份完成：$TargetDir" -ForegroundColor Green

if ($KeepDays -gt 0) {
    $Cutoff = (Get-Date).AddDays(-$KeepDays)
    Get-ChildItem -Path $BackupRoot -Directory | Where-Object { $_.LastWriteTime -lt $Cutoff } | ForEach-Object {
        Write-Host "清理过期备份：$($_.FullName)" -ForegroundColor Yellow
        Remove-Item -Path $_.FullName -Recurse -Force
    }
}
