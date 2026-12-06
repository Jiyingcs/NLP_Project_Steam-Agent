"""入口脚本：把 src/ 加进 sys.path 再调 CLI，免安装。

    uv run python run.py demo
    uv run python run.py doctor
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from steamdata.pipeline import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
