"""Run this file directly, or press F5 in VS Code, to launch the web app."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import subprocess
import sys


ROOT_DIR = Path(__file__).resolve().parent


def main() -> int:
    if sys.argv[1:2] == ["evaluate"]:
        from evaluation.run import main as evaluate

        return evaluate(sys.argv[2:])

    parser = argparse.ArgumentParser(
        description="启动 Steam Agent 网页",
        epilog="使用 python run.py evaluate --help 查看离线评估选项。",
    )
    parser.add_argument("--no-browser", action="store_true", help="仅启动服务，由VS Code或用户打开页面")
    parser.add_argument("--port", type=int, help="指定端口；默认自动选择可用端口")
    args = parser.parse_args()
    if args.port is not None and not 1 <= args.port <= 65535:
        parser.error("端口必须在1到65535之间。")

    # The editor may still select Anaconda. Prefer this project's environment.
    environment = ROOT_DIR / ".venv"
    interpreter = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if interpreter.is_file() and Path(sys.prefix).resolve() != environment.resolve():
        child = subprocess.Popen(
            [str(interpreter), "-u", str(Path(__file__).resolve()), *sys.argv[1:]],
            cwd=ROOT_DIR,
        )
        try:
            return child.wait()
        except KeyboardInterrupt:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            return 130

    os.chdir(ROOT_DIR)
    try:
        import streamlit as st
    except ImportError:
        print("缺少Streamlit依赖，请先按README安装requirements.txt。", file=sys.stderr)
        return 1

    settings = {
        "server.address": "127.0.0.1",
        "server.headless": args.no_browser,
        "browser.gatherUsageStats": False,
    }
    if args.port is not None:
        settings["server.port"] = args.port
    try:
        st.App(ROOT_DIR / "app.py").run(config=settings)
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
