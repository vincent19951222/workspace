<#
.SYNOPSIS
  在开发机一键构建前端并打包出干净、可直接拷贝到 Windows Server 的独立 workbench 部署包（.zip）。
.DESCRIPTION
  自动剔除 .venv、node_modules、__pycache__、.pytest_cache、*.egg-info、data、logs、backups、.env 等本地文件。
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
    Write-Host "[1/3] 构建前端静态产物 (npm run build)..." -ForegroundColor Cyan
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

Write-Host "[2/3] 整理干净的独立部署目录..." -ForegroundColor Cyan
try {
    New-Item -ItemType Directory -Force -Path $StageApp | Out-Null

    Copy-Item (Join-Path $WorkbenchRoot ".env.example") (Join-Path $StageApp ".env.example") -Force
    Copy-Item (Join-Path $WorkbenchRoot "README.md") (Join-Path $StageApp "README.md") -Force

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

    Write-Host "[3/3] 压缩生成发布包：$OutputPath" -ForegroundColor Cyan
    if (Test-Path $OutputPath) { Remove-Item $OutputPath -Force }
    Compress-Archive -Path $StageApp -DestinationPath $OutputPath -CompressionLevel Optimal

    $sizeMb = [Math]::Round((Get-Item $OutputPath).Length / 1MB, 2)
    Write-Host "打包成功：$OutputPath ($sizeMb MB)" -ForegroundColor Green
} finally {
    if (Test-Path $StageRoot) {
        Remove-Item $StageRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
}
