"""配置加载。所有可调参数都在 config/default.json，代码里不写死数字。"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    p = Path(path) if path else project_root() / "config" / "default.json"
    with open(p, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    base = project_root()
    cfg["out_dir"] = str((base / cfg["out_dir"]).resolve())
    cfg["cache_dir"] = str((base / cfg["cache_dir"]).resolve())
    cfg["state_db"] = str((base / cfg["state_db"]).resolve())
    os.makedirs(cfg["out_dir"], exist_ok=True)
    os.makedirs(cfg["cache_dir"], exist_ok=True)
    return cfg


@dataclass
class Bucket:
    name: str
    min: int
    max: int | None
    quota: int

    def contains(self, n: int) -> bool:
        if n < self.min:
            return False
        return self.max is None or n <= self.max


def buckets(cfg: dict[str, Any]) -> list[Bucket]:
    return [Bucket(**b) for b in cfg["sample"]["review_buckets"]]
