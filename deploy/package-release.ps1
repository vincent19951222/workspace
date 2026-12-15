<#
.SYNOPSIS
  在开发机一键构建前端并打包出干净、跨平台（Windows Server / Linux 通用）的独立 workbench 部署包（.zip）。
.DESCRIPTION
  默认不携带本地 .env（安全，适合分享或留档）。
  若本人直接拷到自维护服务器不想重新填写配置，可传入 -IncludeLocalEnv：
  将自动打入本地 workbench\.env，并自动补齐独立数据目录（默认 D:\hit-workbench-data）与随机 SESSION_SECRET，
  输出文件名自动带 -private 标识提醒仅限本人内网/服务器使用。
.EXAMPLE
  # 打标准无密钥发布包
  .\deploy\package-release.ps1

  # 打本人自用包（自动带上本地 .env 配置，解压即用）
  .\deploy\package-release.ps1 -IncludeLocalEnv
#>
[CmdletBinding()]
param(
    [switch]$SkipBuild,
    [switch]$IncludeFrontendSource,
    [switch]$IncludeLocalEnv,
    [string]$DataDir = "D:\hit-workbench-data",
    [string]$OutputPath = ""
)

$ErrorActionPreference = "Stop"

$WorkbenchRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$FrontendDir = Join-Path $WorkbenchRoot "frontend"
$DistDir = Join-Path $FrontendDir "dist"

if (-not $SkipBuild) {
    Write-Host "[1/4] 构建前端静态产物 (npm run build)..." -ForegroundColor Cyan
    Push-Location $FrontendDir
    try {
        npm run build
        if ($LASTEXITCODE -ne 0) { throw "前端构建失败。" }
    } finally {
        Pop-Location
    }
}

if (-not (Test-Path (Join-Path $DistDir "index.html"))) {
    throw "未找到 $DistDir\index.html，请先运行 npm run build。"
}

$Stamp = Get-Date -Format "yyyyMMdd-HHmm"
if (-not $OutputPath) {
    $ReleaseDir = Join-Path $WorkbenchRoot "release"
    New-Item -ItemType Directory -Force -Path $ReleaseDir | Out-Null
    $tag = if ($IncludeLocalEnv) { "hit-workbench-9000-private-$Stamp.zip" } else { "hit-workbench-9000-$Stamp.zip" }
    $OutputPath = Join-Path $ReleaseDir $tag
} else {
    $OutParent = Split-Path -Parent $OutputPath
    if ($OutParent) { New-Item -ItemType Directory -Force -Path $OutParent | Out-Null }
}

$StageRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("hit-workbench-stage-" + [Guid]::NewGuid().ToString("N").Substring(0, 8))
$StageApp = Join-Path $StageRoot "workbench"

function Copy-CleanTree {
    param([string]$Source, [string]$Dest, [string[]]$ExcludeDirs)
    New-Item -ItemType Directory -Force -Path $Dest | Out-Null
    $robocopyArgs = @($Source, $Dest, "/E", "/NFL", "/NDL", "/NJH", "/NJS", "/NC", "/NS", "/NP")
    if ($ExcludeDirs.Count -gt 0) {
        $robocopyArgs += "/XD"
        $robocopyArgs += $ExcludeDirs
    }
    $robocopyArgs += "/XF"
    $robocopyArgs += @("*.pyc", "*.pyo", ".DS_Store", "Thumbs.db")
    & robocopy @robocopyArgs | Out-Null
    if ($LASTEXITCODE -ge 8) {
        throw "复制目录失败：$Source (robocopy exit $LASTEXITCODE)"
    }
}

Write-Host "[2/4] 整理干净的独立部署目录..." -ForegroundColor Cyan
try {
    New-Item -ItemType Directory -Force -Path $StageApp | Out-Null

    Copy-Item (Join-Path $WorkbenchRoot ".env.example") (Join-Path $StageApp ".env.example") -Force
    Copy-Item (Join-Path $WorkbenchRoot "README.md") (Join-Path $StageApp "README.md") -Force
    foreach ($bat in @("START-9000.bat", "INSTALL-SERVICE-9000.bat", "UNINSTALL-SERVICE.bat", "UPDATE-FROM-ZIP.bat")) {
        Copy-Item (Join-Path $WorkbenchRoot $bat) (Join-Path $StageApp $bat) -Force
    }

    if ($IncludeLocalEnv) {
        $localEnv = Join-Path $WorkbenchRoot ".env"
        if (-not (Test-Path $localEnv)) {
            throw "指定了 -IncludeLocalEnv，但未找到本地配置文件：$localEnv"
        }
        $lines = Get-Content -Path $localEnv -Encoding UTF8
        $hasDataDir = $false
        $hasSessionSecret = $false
        $hasTeamPass = $false
        $outLines = New-Object System.Collections.Generic.List[string]
        foreach ($line in $lines) {
            # 纯 HTTP 端口部署时强制移除 WORKBENCH_COOKIE_SECURE=1，避免无法写入登录 Cookie
            if ($line -match '^\s*WORKBENCH_COOKIE_SECURE\s*=') { continue }
            if ($line -match '^\s*WORKBENCH_DATA_DIR\s*=') { $hasDataDir = $true }
            if ($line -match '^\s*WORKBENCH_SESSION_SECRET\s*=') { $hasSessionSecret = $true }
            if ($line -match '^\s*WORKBENCH_TEAM_PASSCODE\s*=') { $hasTeamPass = $true }
            $outLines.Add($line)
        }
        if (-not $hasTeamPass) {
            $outLines.Add("WORKBENCH_TEAM_PASSCODE=mindray")
        }
        if (-not $hasDataDir -and $DataDir) {
            $outLines.Add("WORKBENCH_DATA_DIR=$DataDir")
        }
        if (-not $hasSessionSecret) {
            $bytes = New-Object byte[] 32
            [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
            $randSecret = -join ($bytes | ForEach-Object { $_.ToString("x2") })
            $outLines.Add("WORKBENCH_SESSION_SECRET=$randSecret")
        }
        $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
        [System.IO.File]::WriteAllLines((Join-Path $StageApp ".env"), $outLines, $utf8NoBom)
        Write-Host "  [私用模式] 已自动同步本地 .env（含数据目录 $DataDir 与随机 SESSION_SECRET）" -ForegroundColor Yellow
    }

    Copy-CleanTree -Source (Join-Path $WorkbenchRoot "assets") -Dest (Join-Path $StageApp "assets") -ExcludeDirs @()
    Copy-CleanTree -Source (Join-Path $WorkbenchRoot "deploy") -Dest (Join-Path $StageApp "deploy") -ExcludeDirs @()
    Copy-CleanTree -Source (Join-Path $WorkbenchRoot "backend") -Dest (Join-Path $StageApp "backend") -ExcludeDirs @(
        ".venv", "__pycache__", ".pytest_cache", "hit_workbench_backend.egg-info"
    )

    if ($IncludeFrontendSource) {
        Copy-CleanTree -Source $FrontendDir -Dest (Join-Path $StageApp "frontend") -ExcludeDirs @("node_modules")
    } else {
        Copy-CleanTree -Source $DistDir -Dest (Join-Path $StageApp "frontend\dist") -ExcludeDirs @()
    }

    Write-Host "[3/4] 校验关键运行文件完整性..." -ForegroundColor Cyan
    $requiredRelPaths = @(
        ".env.example",
        "START-9000.bat",
        "INSTALL-SERVICE-9000.bat",
        "UNINSTALL-SERVICE.bat",
        "UPDATE-FROM-ZIP.bat",
        "backend\pyproject.toml",
        "backend\requirements.txt",
        "backend\app\main.py",
        "backend\app\wechat_config_service.py",
        "backend\app\jobs\pipeline_logger.py",
        "backend\prompts\system.txt",
        "backend\prompts\section_refine.txt",
        "backend\prompts\full_plan.txt",
        "backend\vendor\check_prose.py",
        "backend\vendor\wechat_publish\wechat_api.py",
        "backend\vendor\wechat_publish\layouts\hit_style.py",
        "assets\icon.jpg",
        "assets\ip\elder-45.png",
        "assets\ip\robot-45.png",
        "assets\ip\character-sheet-v1.png",
        "assets\ip\hero-tea-welcome.png",
        "assets\ip\ip-style.md",
        "assets\samples\hl7-article.md",
        "frontend\dist\index.html",
        "frontend\dist\assets\hero-tea-welcome.png",
        "frontend\dist\assets\elder-cameo.png",
        "frontend\dist\assets\robot-cameo.png",
        "frontend\dist\assets\logo-ip-128.png"
    )
    if ($IncludeLocalEnv) {
        $requiredRelPaths += ".env"
    }
    foreach ($rel in $requiredRelPaths) {
        $full = Join-Path $StageApp $rel
        if (-not (Test-Path $full)) {
            throw "发布包自检失败，缺少关键文件：$rel"
        }
    }

    Write-Host "[4/4] 压缩生成跨平台发布包：$OutputPath" -ForegroundColor Cyan
    if (Test-Path $OutputPath) { Remove-Item $OutputPath -Force }

    # 使用 .NET ZipArchive 手动写入 POSIX '/' 路径，保证 Windows Server 与 Linux 均可直接解压
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $stageRootResolved = (Resolve-Path $StageRoot).Path.TrimEnd('\', '/')
    $fs = [System.IO.File]::Open($OutputPath, [System.IO.FileMode]::Create)
    try {
        $archive = New-Object System.IO.Compression.ZipArchive($fs, [System.IO.Compression.ZipArchiveMode]::Create, $false)
        try {
            $allFiles = Get-ChildItem -Path $StageApp -Recurse -File
            foreach ($file in $allFiles) {
                $entryName = $file.FullName.Substring($stageRootResolved.Length + 1).Replace('\', '/')
                [System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
                    $archive,
                    $file.FullName,
                    $entryName,
                    [System.IO.Compression.CompressionLevel]::Optimal
                ) | Out-Null
            }
        } finally {
            $archive.Dispose()
        }
    } finally {
        $fs.Dispose()
    }

    $sizeMb = [Math]::Round((Get-Item $OutputPath).Length / 1MB, 2)
    Write-Host "打包成功：$OutputPath ($sizeMb MB，$($allFiles.Count) 个文件，自检通过)" -ForegroundColor Green
    if ($IncludeLocalEnv) {
        Write-Warning "注意：该包内含本地 .env 真实密钥，仅限本人拷贝到服务器使用，切勿外传或提交到 Git！"
    }
} finally {
    if (Test-Path $StageRoot) {
        Remove-Item $StageRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
}
