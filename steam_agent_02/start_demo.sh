#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
if [ -x .venv/bin/python ]; then
    python_cmd=.venv/bin/python
elif [ -f .venv/Scripts/python.exe ]; then
    python_cmd=.venv/Scripts/python.exe
else
    python3 -m venv .venv
    python_cmd=.venv/bin/python
    "$python_cmd" -m pip install -r requirements.txt
fi
export STEAM_AGENT_MODE=demo
exec "$python_cmd" run.py "$@"
