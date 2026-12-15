<#
.SYNOPSIS
  使用 NSSM 将「瑞见 HIT 图文工作台」一键注册为 Windows 开机自启服务（需以管理员身份运行）。
.DESCRIPTION
  默认监听 0.0.0.0:9000。自动查找 deploy\nssm.exe 或 PATH 中的 nssm.exe，自动初始化 .env、.venv 并放行防火墙端口。
.EXAMPLE
  .\deploy\install-service.ps1
  .\deploy\install-service.ps1 -NssmPath C:\tools\nssm\win64\nssm.exe -BindHost 0.0.0.0 -Port 9000
  .\deploy\install-service.ps1 -Uninstall
#>
[CmdletBinding()]
param(
    [string]$ServiceName = "HITWorkbench",
    [string]$NssmPath = "",
    [string]$BindHost = "0.0.0.0",
    [int]$Port = 9000,
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$WorkbenchRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$BackendDir = Join-Path $WorkbenchRoot "backend"
$VenvDir = Join-Path $BackendDir ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$UvicornExe = Join-Path $VenvDir "Scripts\uvicorn.exe"
$LogDir = Join-Path $WorkbenchRoot "logs"
$EnvFile = Join-Path $WorkbenchRoot ".env"
$EnvExample = Join-Path $WorkbenchRoot ".env.example"

# 自动定位 nssm.exe（优先 deploy\nssm.exe，其次 PATH）
if (-not $NssmPath) {
    $localNssm = Join-Path $PSScriptRoot "nssm.exe"
    if (Test-Path $localNssm) {
        $NssmPath = $localNssm
    } else {
        $NssmPath = "nssm.exe"
    }
}
$nssmCmd = Get-Command $NssmPath -ErrorAction SilentlyContinue
if (-not $nssmCmd) {
    throw "未找到 nssm.exe。请从 https://nssm.cc/ 下载 win64\nssm.exe 放到 $PSScriptRoot\nssm.exe 后再重新运行。"
}
$Nssm = $nssmCmd.Source

if ($Uninstall) {
    Write-Host "正在停止并卸载服务 $ServiceName ..." -ForegroundColor Yellow
    & $Nssm stop $ServiceName 2>$null | Out-Null
    & $Nssm remove $ServiceName confirm
    Write-Host "已卸载服务 $ServiceName（数据目录与 .env 已保留）。" -ForegroundColor Green
    exit 0
}

# 首次自动生成 .env
if (-not (Test-Path $EnvFile) -and (Test-Path $EnvExample)) {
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
    Write-Host "[初始化] 已自动生成 $EnvFile（默认口令 mindray）" -ForegroundColor Yellow
}

# 若尚未建虚拟环境或依赖清单有变，则自动初始化/增量安装
$reqFile = Join-Path $BackendDir "requirements.txt"
$reqStampFile = Join-Path $VenvDir ".requirements.sha256"
$currentReqHash = if (Test-Path $reqFile) { (Get-FileHash -Path $reqFile -Algorithm SHA256).Hash } else { "" }
$savedReqHash = if (Test-Path $reqStampFile) { (Get-Content -Path $reqStampFile -Raw -ErrorAction SilentlyContinue).Trim() } else { "" }
if (-not (Test-Path $UvicornExe) -or ($currentReqHash -and $currentReqHash -ne $savedReqHash)) {
    Write-Host "[初始化] 创建虚拟环境并安装后端依赖..." -ForegroundColor Cyan
    if (-not (Test-Path $VenvPython)) {
        & python -m venv $VenvDir
        if ($LASTEXITCODE -ne 0) { throw "创建 venv 失败，请确认已安装 Python 3.11+ 并加入 PATH。" }
    }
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
        & $VenvPython -m pip install --disable-pip-version-check @pipTarget
        if ($LASTEXITCODE -ne 0) { throw "pip install 失败，请检查服务器网络或代理配置。" }
    }
    if ($currentReqHash) {
        Set-Content -Path $reqStampFile -Value $currentReqHash -Encoding Ascii
    }
}

# 自动放行防火墙端口
$ruleName = "HIT Workbench $Port"
if (-not (Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue)) {
    try {
        New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow | Out-Null
        Write-Host "[防火墙] 已自动放行入站端口 TCP $Port。" -ForegroundColor Green
    } catch {
        Write-Warning "自动配置防火墙失败（请手动放行 TCP $Port）：$($_.Exception.Message)"
    }
}

New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

$existing = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
if ($existing) {
    Write-Host "检测到已有服务 $ServiceName，先停止并更新配置..." -ForegroundColor Yellow
    & $Nssm stop $ServiceName 2>$null | Out-Null
    & $Nssm remove $ServiceName confirm | Out-Null
}

$args = "app.main:app --app-dir `"$BackendDir`" --host $BindHost --port $Port --workers 1 --proxy-headers --forwarded-allow-ips=127.0.0.1"

& $Nssm install $ServiceName $UvicornExe $args
& $Nssm set $ServiceName AppDirectory $WorkbenchRoot
& $Nssm set $ServiceName DisplayName "HIT 扫地僧 图文排版工作台"
& $Nssm set $ServiceName Description "HIT Workbench FastAPI + SQLite standalone service (Port $Port)"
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
Write-Host "服务已安装并开机自启！访问地址：http://<服务器IP>:$Port （默认口令 mindray）" -ForegroundColor Green
Write-Host "日志目录：$LogDir" -ForegroundColor Gray
