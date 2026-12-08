@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    python -m venv .venv
    if errorlevel 1 exit /b 1
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 exit /b 1
)
set "STEAM_AGENT_MODE=demo"
".venv\Scripts\python.exe" run.py %*
exit /b %ERRORLEVEL%
