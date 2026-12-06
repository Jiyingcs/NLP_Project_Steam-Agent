$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

$projectPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $projectPython)) {
    $projectPython = "python"
}

& $projectPython -m streamlit run (Join-Path $PSScriptRoot "app.py") --server.address 127.0.0.1 --server.headless true --browser.gatherUsageStats false
exit $LASTEXITCODE
