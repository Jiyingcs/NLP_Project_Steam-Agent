param(
    [int]$AppId = 570,
    [string]$Language = 'schinese',
    [int]$Pages = 2,
    [string]$Proxy = ''
)
$ErrorActionPreference = 'Stop'
$candidates = @(
    (Join-Path $PSScriptRoot '.venv/Scripts/python.exe'),
    'C:/Program Files/WindowsApps/OpenAI.CodexPrimaryRuntime.v26-1123-915-0_26.1123.915.0_x64__3k8sg7r9htsxt/dependencies/python/python.exe'
)
$pythonExe = $candidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $pythonExe) { throw 'Python 3.10+ is required; create .venv or run collect_reviews.py with Python.' }
$collectorArgs = @((Join-Path $PSScriptRoot 'collect_reviews.py'), '--appid', "$AppId", '--language', $Language, '--pages', "$Pages")
if ($Proxy) { $collectorArgs += @('--proxy', $Proxy) }
& $pythonExe @collectorArgs
exit $LASTEXITCODE
