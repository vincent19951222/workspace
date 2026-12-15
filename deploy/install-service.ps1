<#
.SYNOPSIS
  使用 NSSM 将「瑞见 HIT 图文工作台」注册为 Windows Service（需以管理员身份运行 PowerShell）。
.DESCRIPTION
  请先下载 NSSM（https://nssm.cc/）并将 nssm.exe 放到 PATH 或通过 -NssmPath 指定。
.EXAMPLE
  .\deploy\install-service.ps1 -NssmPath C:\tools\nssm\win64\nssm.exe -BindHost 127.0.0.1 -Port 8000
#>
[CmdletBinding()]
param(
    [string]$ServiceName = "HITWorkbench",
    [string]$NssmPath = "nssm.exe",
    [string]$BindHost = "127.0.0.1",
    [int]$Port = 8000,
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"

$WorkbenchRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$BackendDir = Join-Path $WorkbenchRoot "backend"
$UvicornExe = Join-Path $BackendDir ".venv\Scripts\uvicorn.exe"
$LogDir = Join-Path $WorkbenchRoot "logs"

$nssmCmd = Get-Command $NssmPath -ErrorAction SilentlyContinue
if (-not $nssmCmd) {
    throw "未找到 NSSM（$NssmPath）。请先下载 nssm.exe 并放入 PATH，或通过 -NssmPath 指定完整路径。"
}
$Nssm = $nssmCmd.Source

if ($Uninstall) {
    Write-Host "停止并移除服务 $ServiceName ..." -ForegroundColor Yellow
    & $Nssm stop $ServiceName | Out-Null
    & $Nssm remove $ServiceName confirm
    Write-Host "已卸载服务 $ServiceName。" -ForegroundColor Green
    exit 0
}

if (-not (Test-Path $UvicornExe)) {
    throw "未找到 $UvicornExe，请先运行 .\deploy\start-server.ps1 -Setup 初始化虚拟环境。"
}

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

$existing = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "检测到已有服务 $ServiceName，先停止并更新配置..." -ForegroundColor Yellow
    & $Nssm stop $ServiceName | Out-Null
    & $Nssm remove $ServiceName confirm | Out-Null
}

$args = "app.main:app --app-dir `"$BackendDir`" --host $BindHost --port $Port --workers 1 --proxy-headers --forwarded-allow-ips=127.0.0.1"

& $Nssm install $ServiceName $UvicornExe $args
& $Nssm set $ServiceName AppDirectory $WorkbenchRoot
& $Nssm set $ServiceName DisplayName "HIT 扫地僧 图文排版工作台"
& $Nssm set $ServiceName Description "HIT Workbench FastAPI + SQLite standalone service"
& $Nssm set $ServiceName Start SERVICE_AUTO_START
& $Nssm set $ServiceName AppStdout (Join-Path $LogDir "service-stdout.log")
& $Nssm set $ServiceName AppStderr (Join-Path $LogDir "service-stderr.log")
& $Nssm set $ServiceName AppRotateFiles 1
& $Nssm set $ServiceName AppRotateOnline 1
& $Nssm set $ServiceName AppRotateBytes 10485760
& $Nssm set $ServiceName AppExit Default Restart
& $Nssm set $ServiceName AppRestartDelay 5000

& $Nssm start $ServiceName
Start-Sleep -Seconds 2
Get-Service -Name $ServiceName | Format-Table Name, Status, StartType
Write-Host "服务安装并启动完成。日志目录：$LogDir" -ForegroundColor Green
