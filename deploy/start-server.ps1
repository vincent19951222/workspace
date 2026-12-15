<#
.SYNOPSIS
  一键初始化并启动「瑞见 HIT 图文工作台」（Windows Server 默认监听 0.0.0.0:9000）。
.DESCRIPTION
  自动完成：
  1. 检查 Python 3.11+ 环境
  2. 首次运行时自动从 .env.example 生成 .env（含随机 SESSION_SECRET，默认口令 mindray，关闭 COOKIE_SECURE 以支持纯 HTTP 端口访问）
  3. 首次运行时自动创建 backend\.venv 并安装依赖
  4. 若当前为管理员权限，自动放行 Windows 防火墙对应 TCP 端口
  5. 以单进程模式（--workers 1）启动服务，并打印局域网/本机访问地址
#>
[CmdletBinding()]
param(
    [string]$BindHost = "0.0.0.0",
    [int]$Port = 9000,
    [string]$PythonExe = "python",
    [switch]$Setup,
    [switch]$ForceSetup
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$WorkbenchRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$BackendDir = Join-Path $WorkbenchRoot "backend"
$VenvDir = Join-Path $BackendDir ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$UvicornExe = Join-Path $VenvDir "Scripts\uvicorn.exe"
$DistIndex = Join-Path $WorkbenchRoot "frontend\dist\index.html"
$EnvFile = Join-Path $WorkbenchRoot ".env"
$EnvExample = Join-Path $WorkbenchRoot ".env.example"

function Test-IsAdmin {
    try {
        $id = [Security.Principal.WindowsIdentity]::GetCurrent()
        $principal = New-Object Security.Principal.WindowsPrincipal($id)
        return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    } catch {
        return $false
    }
}

function Ensure-FirewallPort {
    param([int]$TargetPort)
    $ruleName = "HIT Workbench $TargetPort"
    try {
        $existing = Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
        if ($existing) { return }
        if (Test-IsAdmin) {
            New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Protocol TCP -LocalPort $TargetPort -Action Allow | Out-Null
            Write-Host "[防火墙] 已自动放行入站端口 TCP $TargetPort。" -ForegroundColor Green
        } else {
            Write-Warning "当前非管理员窗口，跳过自动配防火墙。若其他电脑无法访问，请右键以管理员身份运行一次本脚本，或放行 TCP $TargetPort。"
        }
    } catch {
        Write-Warning "自动配置防火墙未执行（可手动在防火墙放行 TCP $TargetPort）：$($_.Exception.Message)"
    }
}

function Ensure-EnvFile {
    if (Test-Path $EnvFile) { return }
    if (-not (Test-Path $EnvExample)) {
        Write-Warning "未找到 .env.example，跳过自动生成 .env。"
        return
    }
    $bytes = New-Object byte[] 32
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $randSecret = -join ($bytes | ForEach-Object { $_.ToString("x2") })

    $lines = Get-Content -Path $EnvExample -Encoding UTF8
    $out = foreach ($line in $lines) {
        if ($line -match '^\s*#\s*WORKBENCH_SESSION_SECRET=') {
            "WORKBENCH_SESSION_SECRET=$randSecret"
        } else {
            $line
        }
    }
    Set-Content -Path $EnvFile -Value $out -Encoding UTF8
    Write-Host "[初始化] 已自动生成默认配置文件：$EnvFile" -ForegroundColor Yellow
    Write-Host "         默认统一登录口令：mindray（AI 密钥与公众号 AppID/AppSecret 启动后可直接在网页「后台管理」里填写）" -ForegroundColor Yellow
}

function Resolve-PythonCommand {
    param([string]$Preferred)
    $candidates = @($Preferred, "python", "py")
    foreach ($cmd in $candidates) {
        if (-not $cmd) { continue }
        $found = Get-Command $cmd -ErrorAction SilentlyContinue
        if (-not $found) { continue }
        try {
            $verArgs = if ($cmd -eq "py") { @("-3", "-c", "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')") } else { @("-c", "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')") }
            $verStr = (& $found.Source @verArgs 2>$null | Select-Object -First 1).Trim()
            if ($verStr -match '^(\d+)\.(\d+)$') {
                $maj = [int]$Matches[1]; $min = [int]$Matches[2]
                if ($maj -gt 3 -or ($maj -eq 3 -and $min -ge 11)) {
                    return @{ Exe = $found.Source; IsPyLauncher = ($cmd -eq "py"); Version = $verStr }
                }
            }
        } catch {}
    }
    throw "未检测到 Python 3.11+。请先在 Windows Server 安装 Python 3.11 或 3.12（安装时勾选 Add python.exe to PATH），然后重新双击启动。"
}

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  HIT 扫地僧 · 图文排版工作台 一键启动（端口 $Port）" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

Ensure-EnvFile

$reqFile = Join-Path $BackendDir "requirements.txt"
$reqStampFile = Join-Path $VenvDir ".requirements.sha256"
$currentReqHash = if (Test-Path $reqFile) { (Get-FileHash -Path $reqFile -Algorithm SHA256).Hash } else { "" }
$savedReqHash = if (Test-Path $reqStampFile) { (Get-Content -Path $reqStampFile -Raw -ErrorAction SilentlyContinue).Trim() } else { "" }
$needsInstall = $ForceSetup -or (-not (Test-Path $UvicornExe)) -or ($currentReqHash -and $currentReqHash -ne $savedReqHash)

if ($needsInstall) {
    $pyInfo = Resolve-PythonCommand -Preferred $PythonExe
    Write-Host "[1/2] 检测到 Python $($pyInfo.Version)，准备虚拟环境：$VenvDir" -ForegroundColor Cyan
    if (-not (Test-Path $VenvPython)) {
        if ($pyInfo.IsPyLauncher) {
            & $pyInfo.Exe -3 -m venv $VenvDir
        } else {
            & $pyInfo.Exe -m venv $VenvDir
        }
        if ($LASTEXITCODE -ne 0) { throw "创建 Python 虚拟环境失败。" }
    }
    Write-Host "[2/2] 安装/更新后端依赖（自动使用国内镜像源，跳过编译步骤）..." -ForegroundColor Cyan
    $pipTarget = if (Test-Path $reqFile) { @("-r", $reqFile) } else { @("--no-build-isolation", $BackendDir) }
    $mirrors = @(
        @{ Name = "清华源"; Url = "https://pypi.tuna.tsinghua.edu.cn/simple"; Host = "pypi.tuna.tsinghua.edu.cn" },
        @{ Name = "阿里源"; Url = "https://mirrors.aliyun.com/pypi/simple/"; Host = "mirrors.aliyun.com" },
        @{ Name = "腾讯源"; Url = "https://mirrors.cloud.tencent.com/pypi/simple"; Host = "mirrors.cloud.tencent.com" }
    )
    $installed = $false
    foreach ($m in $mirrors) {
        Write-Host "  尝试 $($m.Name) ($($m.Url))..." -ForegroundColor Gray
        & $VenvPython -m pip install --disable-pip-version-check -i $m.Url --trusted-host $m.Host @pipTarget
        if ($LASTEXITCODE -eq 0) {
            $installed = $true
            break
        }
        Write-Warning "$($m.Name) 安装失败，自动切换下一个源..."
    }
    if (-not $installed) {
        Write-Warning "国内镜像源均未成功，尝试默认官方源..."
        & $VenvPython -m pip install --disable-pip-version-check @pipTarget
        if ($LASTEXITCODE -ne 0) { throw "安装 Python 依赖失败，请检查服务器网络或代理配置。" }
    }
    if ($currentReqHash) {
        Set-Content -Path $reqStampFile -Value $currentReqHash -Encoding Ascii
    }
} else {
    Write-Host "[依赖] 已复用现有虚拟环境（requirements.txt 无变化，跳过 pip 安装）。" -ForegroundColor DarkGray
}

if (-not (Test-Path $DistIndex)) {
    Write-Warning "未检测到 frontend\dist\index.html，网页将无法打开。请确认使用的是完整发布包。"
}

Ensure-FirewallPort -TargetPort $Port

# 检查端口占用
$inUse = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($inUse) {
    $procId = ($inUse | Select-Object -First 1).OwningProcess
    $procName = (Get-Process -Id $procId -ErrorAction SilentlyContinue).ProcessName
    throw "端口 $Port 已被占用（进程：$procName，PID=$procId）。请先停止占用进程，或更换其他端口启动。"
}

# 打印本机访问地址，方便直接复制打开
$ips = @()
try {
    $ips = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254.*' } |
        Select-Object -ExpandProperty IPAddress -Unique
} catch {}

Write-Host ""
Write-Host "服务即将启动（关闭此窗口即停止服务；长期后台运行请右键管理员运行 INSTALL-SERVICE-9000.bat）：" -ForegroundColor Green
Write-Host "  本机访问：http://127.0.0.1:$Port" -ForegroundColor Green
foreach ($ip in $ips) {
    Write-Host "  局域网/服务器访问：http://$($ip):$Port" -ForegroundColor Green
}
Write-Host "  默认统一口令：mindray（可在 .env 中修改 WORKBENCH_TEAM_PASSCODE）" -ForegroundColor Gray
Write-Host ""

# 严格单 worker：SQLite (WAL) 与后台 AI/生图线程池依赖单进程协调
Set-Location $WorkbenchRoot
& $UvicornExe app.main:app --app-dir $BackendDir --host $BindHost --port $Port --workers 1 --proxy-headers --forwarded-allow-ips="127.0.0.1"
exit $LASTEXITCODE
