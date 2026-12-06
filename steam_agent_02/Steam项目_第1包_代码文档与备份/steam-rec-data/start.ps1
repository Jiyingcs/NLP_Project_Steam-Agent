# Prefer a normal Python installation; Codex's bundled runtime is a fallback.
param([Parameter(ValueFromRemainingArguments=$true)][string[]]$CliArgs)
$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$candidates = @(
    (Join-Path $projectRoot '.venv/Scripts/python.exe'),
    'C:/Users/lenovo/AppData/Local/Programs/Python/Python314/python.exe',
    'C:/Program Files/WindowsApps/OpenAI.CodexPrimaryRuntime.v26-1117-835-0_26.1117.835.0_x64__3k8sg7r9htsxt/dependencies/python/python.exe'
)
$pythonExe = $candidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $pythonExe) { throw 'Python 3.10+ is required. Create .venv and install this project dependencies.' }
$previousPath = $env:PYTHONPATH
try {
    $env:PYTHONPATH = "$projectRoot/.deps;$projectRoot/src;$projectRoot;$previousPath"
    & $pythonExe (Join-Path $projectRoot 'run.py') @CliArgs
    $result = $LASTEXITCODE
} finally { $env:PYTHONPATH = $previousPath }
exit $result
