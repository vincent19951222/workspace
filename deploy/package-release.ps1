<#
.SYNOPSIS
  在开发机一键构建前端并打包出干净、跨平台（Windows Server / Linux 通用）的独立 workbench 部署包（.zip）。
.DESCRIPTION
  自动剔除 .venv、node_modules、__pycache__、.pytest_cache、*.egg-info、data、logs、backups、release、.env 等本地文件。
  内置关键文件完整性校验，并使用标准 POSIX 斜杠（/）写入 zip，保证在 Windows Server 与 Linux 上均可直接解压。
  默认仅携带构建好的 frontend/dist（服务器无需 Node.js）；传入 -IncludeFrontendSource 可一并带上前端源码。
.EXAMPLE
  .\deploy\package-release.ps1
  .\deploy\package-release.ps1 -SkipBuild -OutputPath D:\release\hit-workbench.zip
#>
[CmdletBinding()]
param(
    [switch]$SkipBuild,
    [switch]$IncludeFrontendSource,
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
    $OutputPath = Join-Path $ReleaseDir "hit-workbench-$Stamp.zip"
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
    foreach ($bat in @("START-8081.bat", "INSTALL-SERVICE-8081.bat", "UNINSTALL-SERVICE.bat")) {
        Copy-Item (Join-Path $WorkbenchRoot $bat) (Join-Path $StageApp $bat) -Force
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
        "START-8081.bat",
        "INSTALL-SERVICE-8081.bat",
        "UNINSTALL-SERVICE.bat",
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
    foreach ($rel in $requiredRelPaths) {
        $full = Join-Path $StageApp $rel
        if (-not (Test-Path $full)) {
            throw "发布包自检失败，缺少关键文件：$rel"
        }
    }

    Write-Host "[4/4] 压缩生成跨平台发布包：$OutputPath" -ForegroundColor Cyan
    if (Test-Path $OutputPath) { Remove-Item $OutputPath -Force }

    # 使用 .NET ZipArchive 手动写入 POSIX '/' 路径，避免 PowerShell 5.1 Compress-Archive 写入 '\' 导致 Linux 解压异常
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
} finally {
    if (Test-Path $StageRoot) {
        Remove-Item $StageRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
}
