<#
.SYNOPSIS
  从新版发布包（.zip）3 秒原地热更新「瑞见 HIT 图文工作台」，自动保留 .venv、.env、nssm.exe 与全部稿件数据。
.DESCRIPTION
  使用方式（任选其一）：
  1. 直接把新版 hit-workbench-*.zip 拖到根目录 UPDATE-FROM-ZIP.bat 上松手；
  2. 把新版 zip 放到当前目录或上级目录，双击 UPDATE-FROM-ZIP.bat 自动识别最新 zip。
.EXAMPLE
  .\deploy\update-from-zip.ps1 -ZipPath D:\hit-workbench-9000-20261215.zip
#>
[CmdletBinding()]
param(
    [string]$ZipPath = "",
    [string]$ServiceName = "HITWorkbench",
    [switch]$OverwriteEnv
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$WorkbenchRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$ParentRoot = Split-Path -Parent $WorkbenchRoot
$BackendDir = Join-Path $WorkbenchRoot "backend"
$VenvDir = Join-Path $BackendDir ".venv"
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$UvicornExe = Join-Path $VenvDir "Scripts\uvicorn.exe"
$ReqFile = Join-Path $BackendDir "requirements.txt"
$ReqStampFile = Join-Path $VenvDir ".requirements.sha256"

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  HIT 扫地僧 · 一键热更新（保留 .venv / .env / 数据目录）" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

# 1. 定位更新包 zip
if (-not $ZipPath) {
    $candidates = @()
    foreach ($searchDir in @($WorkbenchRoot, $ParentRoot)) {
        if ($searchDir -and (Test-Path $searchDir)) {
            $candidates += Get-ChildItem -Path $searchDir -Filter "hit-workbench-*.zip" -File -ErrorAction SilentlyContinue
        }
    }
    $picked = $candidates | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($picked) {
        $ZipPath = $picked.FullName
        Write-Host "[自动发现] 最新更新包：$ZipPath" -ForegroundColor Green
    } else {
        $inputPath = Read-Host "未在当前目录找到 hit-workbench-*.zip，请把新 zip 拖进本窗口后按回车"
        $ZipPath = $inputPath.Trim().Trim('"')
    }
}

$ZipPath = $ZipPath.Trim().Trim('"')
if (-not $ZipPath -or -not (Test-Path $ZipPath)) {
    throw "找不到更新包文件：$ZipPath"
}
$ZipPath = (Resolve-Path $ZipPath).Path

# 2. 解压到临时目录并校验结构
$TempDir = Join-Path ([System.IO.Path]::GetTempPath()) ("hit-wb-upd-" + [Guid]::NewGuid().ToString("N").Substring(0, 8))
$startedServiceBack = $false

function Mirror-Tree {
    param([string]$Source, [string]$Dest, [string[]]$ExcludeFiles = @())
    if (-not (Test-Path $Source)) { return }
    New-Item -ItemType Directory -Force -Path $Dest | Out-Null
    $args = @($Source, $Dest, "/MIR", "/NFL", "/NDL", "/NJH", "/NJS", "/NC", "/NS", "/NP")
    if ($ExcludeFiles.Count -gt 0) {
        $args += "/XF"
        $args += $ExcludeFiles
    }
    & robocopy @args | Out-Null
    if ($LASTEXITCODE -ge 8) {
        throw "同步目录失败：$Source -> $Dest (robocopy exit $LASTEXITCODE)"
    }
}

try {
    Write-Host "[1/5] 解压并校验新版本发布包..." -ForegroundColor Cyan
    Expand-Archive -Path $ZipPath -DestinationPath $TempDir -Force
    $SrcRoot = if (Test-Path (Join-Path $TempDir "workbench\backend\app\main.py")) {
        Join-Path $TempDir "workbench"
    } elseif (Test-Path (Join-Path $TempDir "backend\app\main.py")) {
        $TempDir
    } else {
        throw "压缩包结构无效（未找到 backend\app\main.py），已终止更新，原目录未做任何改动。"
    }
    if (-not (Test-Path (Join-Path $SrcRoot "frontend\dist\index.html"))) {
        throw "压缩包缺少 frontend\dist\index.html，已终止更新。"
    }

    # 3. 如有 Windows Service 正在运行，先安全停止
    $svc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
    if ($svc -and $svc.Status -eq "Running") {
        Write-Host "[2/5] 检测到开机服务 $ServiceName 正在运行，先安全停止..." -ForegroundColor Yellow
        Stop-Service -Name $ServiceName -Force
        Start-Sleep -Seconds 2
        $startedServiceBack = $true
    } else {
        Write-Host "[2/5] 未检测到运行中的 Windows 服务（如开着 START-9000.bat 黑框，请先手动关闭再继续）..." -ForegroundColor Gray
    }

    # 4. 更新前顺手备份一次数据库（若存在）
    $backupScript = Join-Path $PSScriptRoot "backup-data.ps1"
    if (Test-Path $backupScript) {
        try {
            & $backupScript | Out-Null
            Write-Host "[备份] 已在更新前自动保留一份数据库热备份。" -ForegroundColor DarkGray
        } catch {
            Write-Host "[备份] 未发现已有数据库或跳过更新前备份（首次/空库属正常）。" -ForegroundColor DarkGray
        }
    }

    # 记录更新前的 requirements.txt 哈希
    $oldReqHash = if (Test-Path $ReqFile) { (Get-FileHash -Path $ReqFile -Algorithm SHA256).Hash } else { "" }

    # 5. 精确覆盖代码与静态产物（不动 .venv、.env、data、logs、backups、deploy\nssm.exe）
    Write-Host "[3/5] 覆盖代码、提示词、素材与前端构建产物..." -ForegroundColor Cyan
    Mirror-Tree -Source (Join-Path $SrcRoot "backend\app") -Dest (Join-Path $WorkbenchRoot "backend\app")
    Mirror-Tree -Source (Join-Path $SrcRoot "backend\prompts") -Dest (Join-Path $WorkbenchRoot "backend\prompts")
    Mirror-Tree -Source (Join-Path $SrcRoot "backend\vendor") -Dest (Join-Path $WorkbenchRoot "backend\vendor")
    Mirror-Tree -Source (Join-Path $SrcRoot "frontend\dist") -Dest (Join-Path $WorkbenchRoot "frontend\dist")
    Mirror-Tree -Source (Join-Path $SrcRoot "assets") -Dest (Join-Path $WorkbenchRoot "assets")
    Mirror-Tree -Source (Join-Path $SrcRoot "deploy") -Dest (Join-Path $WorkbenchRoot "deploy") -ExcludeFiles @("nssm.exe", "Caddyfile")

    foreach ($f in @("backend\pyproject.toml", "backend\requirements.txt", "README.md", ".env.example", "START-9000.bat", "INSTALL-SERVICE-9000.bat", "UNINSTALL-SERVICE.bat", "UPDATE-FROM-ZIP.bat")) {
        $srcF = Join-Path $SrcRoot $f
        if (Test-Path $srcF) {
            Copy-Item -Path $srcF -Destination (Join-Path $WorkbenchRoot $f) -Force
        }
    }

    # 默认严格保护服务器已有 .env；仅当本地无 .env 或显式 -OverwriteEnv 时才复制包内 .env
    $srcEnv = Join-Path $SrcRoot ".env"
    $dstEnv = Join-Path $WorkbenchRoot ".env"
    if ((Test-Path $srcEnv) -and ($OverwriteEnv -or -not (Test-Path $dstEnv))) {
        Copy-Item -Path $srcEnv -Destination $dstEnv -Force
        Write-Host "  已写入包内 .env 配置。" -ForegroundColor Yellow
    } else {
        Write-Host "  已保留服务器原有 .env 与数据目录，未覆盖。" -ForegroundColor Green
    }

    # 6. 智能判断是否需要增量装依赖
    $newReqHash = if (Test-Path $ReqFile) { (Get-FileHash -Path $ReqFile -Algorithm SHA256).Hash } else { "" }
    $savedStamp = if (Test-Path $ReqStampFile) { (Get-Content -Path $ReqStampFile -Raw -ErrorAction SilentlyContinue).Trim() } else { "" }

    if ((Test-Path $UvicornExe) -and $newReqHash -and ($newReqHash -eq $oldReqHash -or $newReqHash -eq $savedStamp)) {
        Set-Content -Path $ReqStampFile -Value $newReqHash -Encoding Ascii
        Write-Host "[4/5] requirements.txt 无变化，直接复用现有 .venv（0 秒跳过依赖安装）！" -ForegroundColor Green
    } elseif (Test-Path $VenvPython) {
        Write-Host "[4/5] 检测到依赖清单有变化，正在使用国内镜像源增量更新依赖..." -ForegroundColor Yellow
        $mirrors = @(
            @{ Name = "清华源"; Url = "https://pypi.tuna.tsinghua.edu.cn/simple"; Host = "pypi.tuna.tsinghua.edu.cn" },
            @{ Name = "阿里源"; Url = "https://mirrors.aliyun.com/pypi/simple/"; Host = "mirrors.aliyun.com" },
            @{ Name = "腾讯源"; Url = "https://mirrors.cloud.tencent.com/pypi/simple"; Host = "mirrors.cloud.tencent.com" }
        )
        $installed = $false
        foreach ($m in $mirrors) {
            & $VenvPython -m pip install --disable-pip-version-check -i $m.Url --trusted-host $m.Host -r $ReqFile
            if ($LASTEXITCODE -eq 0) { $installed = $true; break }
        }
        if (-not $installed) {
            & $VenvPython -m pip install --disable-pip-version-check -r $ReqFile
            if ($LASTEXITCODE -ne 0) { throw "增量更新依赖失败，请检查网络。" }
        }
        if ($newReqHash) {
            Set-Content -Path $ReqStampFile -Value $newReqHash -Encoding Ascii
        }
    } else {
        Write-Host "[4/5] 尚未初始化 .venv，首次运行 START-9000.bat 时会自动安装。" -ForegroundColor Gray
    }

    # 7. 若之前停掉了开机服务，自动拉起
    if ($startedServiceBack) {
        Write-Host "[5/5] 正在重新启动开机服务 $ServiceName ..." -ForegroundColor Cyan
        Start-Service -Name $ServiceName
        Start-Sleep -Seconds 2
        Get-Service -Name $ServiceName | Format-Table Name, Status, StartType
        Write-Host "热更新完成并已重启服务！" -ForegroundColor Green
    } else {
        Write-Host "[5/5] 热更新完成！直接双击 START-9000.bat 即可秒启新版。" -ForegroundColor Green
    }
} finally {
    if (Test-Path $TempDir) {
        Remove-Item -Path $TempDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
