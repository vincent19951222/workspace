<#
.SYNOPSIS
  在完整 HIT 公众号主仓库中运行时，一键将上级 .agents/skills、media 与 drafts 示例同步进独立 workbench 包。
.EXAMPLE
  .\deploy\sync-from-repo.ps1
#>
[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"

$WorkbenchRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$RepoRoot = (Resolve-Path (Join-Path $WorkbenchRoot "..")).Path

$copies = @(
    @{ Src = ".agents\skills\limiantiao-writing\scripts\check_prose.py"; Dst = "backend\vendor\check_prose.py" },
    @{ Src = ".agents\skills\wechat-publish\scripts\article_images.py"; Dst = "backend\vendor\wechat_publish\article_images.py" },
    @{ Src = ".agents\skills\wechat-publish\scripts\wechat_api.py"; Dst = "backend\vendor\wechat_publish\wechat_api.py" },
    @{ Src = ".agents\skills\wechat-publish\scripts\layouts\__init__.py"; Dst = "backend\vendor\wechat_publish\layouts\__init__.py" },
    @{ Src = ".agents\skills\wechat-publish\scripts\layouts\hit_style.py"; Dst = "backend\vendor\wechat_publish\layouts\hit_style.py" },
    @{ Src = ".agents\skills\wechat-publish\scripts\layouts\pixel.py"; Dst = "backend\vendor\wechat_publish\layouts\pixel.py" },
    @{ Src = "media\icon.jpg"; Dst = "assets\icon.jpg" },
    @{ Src = "media\ip\character-sheet-v1.png"; Dst = "assets\ip\character-sheet-v1.png" },
    @{ Src = "media\ip\elder-45.png"; Dst = "assets\ip\elder-45.png" },
    @{ Src = "media\ip\hero-tea-welcome.png"; Dst = "assets\ip\hero-tea-welcome.png" },
    @{ Src = "media\ip\ip-style.md"; Dst = "assets\ip\ip-style.md" },
    @{ Src = "media\ip\robot-45.png"; Dst = "assets\ip\robot-45.png" },
    @{ Src = "drafts\hl7-v2-basics\article.md"; Dst = "assets\samples\hl7-article.md" }
)

foreach ($item in $copies) {
    $srcPath = Join-Path $RepoRoot $item.Src
    $dstPath = Join-Path $WorkbenchRoot $item.Dst
    if (-not (Test-Path $srcPath)) {
        throw "未找到主仓库源文件：$srcPath（请确认在完整主仓库中运行此脚本）"
    }
    $dstDir = Split-Path -Parent $dstPath
    New-Item -ItemType Directory -Force -Path $dstDir | Out-Null
    Copy-Item -Path $srcPath -Destination $dstPath -Force
    Write-Host "已同步：$($item.Src) -> $($item.Dst)"
}

Write-Host "全部依赖同步完成。" -ForegroundColor Green
