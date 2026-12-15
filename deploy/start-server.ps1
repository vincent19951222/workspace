<#
.SYNOPSIS
  在 Windows / Windows Server 上启动「瑞见 HIT 图文工作台」（单端口托管前后端）。
.EXAMPLE
  # 首次初始化虚拟环境并启动（监听局域网/公网 8000 端口）
  .\deploy\start-server.ps1 -Setup -BindHost 0.0.0.0 -Port 8000

  # 配合 Caddy/Nginx 本机反代时，仅监听 127.0.0.1
  .\deploy\start-server.ps1 -BindHost 127.0.0.1 -Port 8000
#>
[CmdletBinding()]
param(
    [string]$BindHost = "127.0.0.1",
    [int]$Port = 8000,
    [string]$PythonExe = "python",
    [switch]$Setup
)

$ErrorActionPreference = "Stop"

$WorkbenchRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$BackendDir = Join-Path $WorkbenchRoot "backend"
$VenvDir = Join-Path $BackendDir ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$UvicornExe = Join-Path $VenvDir "Scripts\uvicorn.exe"
$DistIndex = Join-Path $WorkbenchRoot "frontend\dist\index.html"
$EnvFile = Join-Path $WorkbenchRoot ".env"

if ($Setup -or -not (Test-Path $UvicornExe)) {
    Write-Host "[1/2] 准备 Python 虚拟环境：$VenvDir" -ForegroundColor Cyan
    if (-not (Test-Path $VenvPython)) {
        & $PythonExe -m venv $VenvDir
        if ($LASTEXITCODE -ne 0) { throw "创建 venv 失败，请确认已安装 Python 3.11+。" }
    }
    Write-Host "[2/2] 安装后端依赖..." -ForegroundColor Cyan
    & $VenvPython -m pip install --upgrade pip
    & $VenvPython -m pip install $BackendDir
    if ($LASTEXITCODE -ne 0) { throw "pip install 失败。" }
}

if (-not (Test-Path $DistIndex)) {
    Write-Warning "未检测到 frontend\dist\index.html，页面将无法直接访问。请先在开发机运行 npm run build 并复制 frontend\dist。"
}

if (-not (Test-Path $EnvFile)) {
    Write-Warning "未检测到 $EnvFile，将仅使用系统环境变量或默认值。建议复制 .env.example 为 .env 并配置口令与密钥。"
}

# 严格单 worker：SQLite (WAL) 与后台 AI/生图线程池依赖单进程协调
Write-Host "启动 HIT 图文工作台：http://$($BindHost):$Port （单进程模式）" -ForegroundColor Green
Set-Location $WorkbenchRoot
& $UvicornExe app.main:app --app-dir $BackendDir --host $BindHost --port $Port --workers 1 --proxy-headers --forwarded-allow-ips="127.0.0.1"
exit $LASTEXITCODE
