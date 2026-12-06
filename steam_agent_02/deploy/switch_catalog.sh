#!/usr/bin/env bash
# Build a CSV catalogue, validate it, and point STEAM_AGENT_DATA_PATH at it.
# Does NOT touch .env, release/ or the published link.
#
#   bash deploy/switch_catalog.sh "/path/to/data/v0.2"
#   source deploy/switch_catalog.sh "/path/to/data/v0.2"   # keeps the env var
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

SOURCE="${1:-}"
OUT="${2:-data/catalog_live.json}"
PY="$ROOT/.venv/Scripts/python.exe"
if [ ! -f "$PY" ]; then PY="$ROOT/.venv/bin/python"; fi
if [ ! -f "$PY" ]; then PY="python3"; fi

if [ -z "$SOURCE" ]; then
    echo "用法: source deploy/switch_catalog.sh <CSV目录> [输出JSON路径]" >&2
    exit 1
fi

"$PY" -m tools.catalog_adapter build --source "$SOURCE" --out "$OUT"
"$PY" -m tools.catalog_adapter inspect --catalog "$OUT"

ABS="$(cd "$(dirname "$OUT")" && pwd)/$(basename "$OUT")"
export STEAM_AGENT_DATA_PATH="$ABS"
export STEAM_AGENT_CATALOGUE_SOURCE=demo
echo ""
echo "已设置 STEAM_AGENT_DATA_PATH=$ABS"
echo "启动: python run.py   （用 source 执行本脚本可把变量保留在当前 shell）"
