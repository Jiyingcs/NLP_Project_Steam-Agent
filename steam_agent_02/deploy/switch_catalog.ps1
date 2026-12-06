<#
.SYNOPSIS
    把 steam-rec-data 的 CSV 目录转换为游戏目录 JSON，并可选启动应用。

.DESCRIPTION
    只做「构建 + 校验 + 设置当前进程的环境变量」，不会修改 .env、
    不会写入 release/、不会重新发布线上链接。

.EXAMPLE
    .\deploy\switch_catalog.ps1 -Source "D:\data\v0.2"

.EXAMPLE
    .\deploy\switch_catalog.ps1 -Source "D:\data\v0.2" -Launch

.NOTES
    若希望环境变量保留在当前 PowerShell 会话，请用点源执行：
    . .\deploy\switch_catalog.ps1 -Source "D:\data\v0.2"
#>
param(
    [Parameter(Mandatory = $true)][string]$Source,
    [string]$Out = "data/catalog_live.json",
    [string]$ReviewsExtra,
    [switch]$Launch
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) { $Python = "python" }

Push-Location $Root
try {
    $buildArgs = @("-m", "tools.catalog_adapter", "build", "--source", $Source, "--out", $Out)
    if ($ReviewsExtra) { $buildArgs += @("--reviews-extra", $ReviewsExtra) }
    & $Python @buildArgs
    if ($LASTEXITCODE -ne 0) { throw "构建失败，已停止。" }

    & $Python -m tools.catalog_adapter inspect --catalog $Out
    if ($LASTEXITCODE -ne 0) { throw "目录校验失败，已停止。" }

    $resolved = (Resolve-Path $Out).Path
    $env:STEAM_AGENT_DATA_PATH = $resolved
    $env:STEAM_AGENT_CATALOGUE_SOURCE = "demo"
    Write-Host ""
    Write-Host "已设置 STEAM_AGENT_DATA_PATH=$resolved"
    if ($Launch) {
        & $Python run.py
    }
    else {
        Write-Host "启动命令： python run.py"
        Write-Host "（普通执行时环境变量只在本脚本内有效；用 '. .\\deploy\\switch_catalog.ps1 -Source ...' 点源可保留）"
    }
}
finally { Pop-Location }
