#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
export STEAM_AGENT_TRIAL_MODE="${STEAM_AGENT_TRIAL_MODE:-1}"
if [ -x .venv/bin/python ]; then
    python_cmd=.venv/bin/python
elif [ -f .venv/Scripts/python.exe ]; then
    python_cmd=.venv/Scripts/python.exe
elif command -v python3 >/dev/null 2>&1; then
    python_cmd=python3
else
    python_cmd=python
fi
"$python_cmd" -c 'from config import load_settings; s = load_settings(); raise SystemExit("DeepSeek mode requires a server-side DEEPSEEK_API_KEY" if s.mode == "deepseek" and not s.api_key else 0)'
exec "$python_cmd" -m streamlit run app.py \
    --server.port "${PORT:-8501}" \
    --server.address "${STEAM_AGENT_BIND_ADDRESS:-0.0.0.0}" \
    --server.headless true \
    --browser.gatherUsageStats false
