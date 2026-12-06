# Local acceptance run: start the DeepSeek version of the page with a real key.
# The key is read from a file OUTSIDE the project, put ONLY in this process's
# environment, then removed from the PowerShell session. It is never written to
# any project file, never printed, and never shown on the page.
#
# Usage (from anywhere):  powershell -ExecutionPolicy Bypass -File deploy\run_local_api.ps1
# Optional: -KeyFile "C:\path\to\api.txt"  -Port 8501
param(
    [string]$KeyFile = (Join-Path $env:USERPROFILE "Desktop\api.txt"),
    [int]$Port = 8501
)

$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $PSScriptRoot

if (-not (Test-Path -LiteralPath $KeyFile)) {
    throw "Key file not found: $KeyFile"
}
$key = (Get-Content -LiteralPath $KeyFile -Raw -Encoding UTF8).Trim()
if ($key.Length -lt 20 -or -not $key.StartsWith("sk-")) {
    throw "The key file does not look like a valid key. Aborted without printing its contents."
}

$py = Join-Path $ProjectDir ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $py)) {
    throw "Virtualenv not found: $py . Run: python -m venv .venv ; .\.venv\Scripts\python.exe -m pip install -r requirements.txt"
}

# Server-side only. No file is written, nothing is echoed.
$env:DEEPSEEK_API_KEY      = $key
$env:STEAM_AGENT_MODE      = "deepseek"
$env:DEEPSEEK_MODEL        = "deepseek-flash"
$env:STEAM_AGENT_TRIAL_MODE = "1"
Remove-Variable -Name key -ErrorAction SilentlyContinue

Set-Location -LiteralPath $ProjectDir
Write-Host "Steam Agent / DeepSeek mode -> http://localhost:$Port  (Ctrl+C to stop)"
Write-Host "Sidebar should show the DeepSeek mode and model name; the key is not visible anywhere."

& $py -m streamlit run app.py `
    --server.port $Port `
    --server.address 127.0.0.1 `
    --server.headless true `
    --browser.gatherUsageStats false
