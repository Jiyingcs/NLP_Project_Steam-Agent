#!/usr/bin/env bash
set -euo pipefail
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
destination="${1:-"$root/release"}"
if [ "$#" -gt 1 ]; then
    echo "Usage: bash deploy/sync_release.sh [new output directory]" >&2
    exit 2
fi
if [ -e "$destination" ] || [ -L "$destination" ]; then
    echo "Choose a new output directory: $destination" >&2
    exit 2
fi
mkdir -p -- "$destination/data" "$destination/.streamlit"
cp -- "$root/"*.py "$root/requirements.txt" "$root/.env.example" "$root/.dockerignore" "$destination/"
cp -- "$root/.streamlit/config.toml" "$destination/.streamlit/"
for directory in tools deploy evaluation "Steam项目_第1包_代码文档与备份" "Steam项目_第2包_数据与评论"; do
    cp -R -- "$root/$directory" "$destination/"
done
cp -- "$root/data/demo_games.json" "$root/data/steam_test100.sqlite3" "$destination/data/"
if [ -f "$root/data/steam_dataset500.sqlite3" ]; then
    cp -- "$root/data/steam_dataset500.sqlite3" "$destination/data/"
fi
if [ -f "$root/data/catalog_live.json" ]; then
    cp -- "$root/data/catalog_live.json" "$destination/data/"
    if [ -f "$root/data/catalog_live.meta.json" ]; then
        cp -- "$root/data/catalog_live.meta.json" "$destination/data/"
    fi
fi
printf 'Release ready: %s\n' "$destination"
