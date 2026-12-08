"""Read local dataset sizes for the overview without loading full CSV tables."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import sqlite3

from config import ROOT_DIR
from . import dataset500, test100
from .knowledge import LIVE, PACK2, REVIEWS


@dataclass(frozen=True)
class DatasetSize:
    name: str
    games: int | None
    reviews: int | None
    game_source: Path
    review_source: Path


@lru_cache(maxsize=24)
def _count_csv(path: Path, identifier: str, fingerprint: tuple[int, int, int]) -> int:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream, strict=True)
        header = next(rows, [])
        if identifier not in header:
            raise ValueError(f"{path.name} 缺少 {identifier} 列")
        index = header.index(identifier)
        return sum(1 for row in rows if len(row) > index and row[index].strip())


def _count(root: Path, source: Path, identifier: str) -> int | None:
    path = root / source
    try:
        info = path.stat()
        return _count_csv(path, identifier, (info.st_mtime_ns, info.st_size, info.st_ino))
    except (OSError, ValueError, csv.Error):
        return None


def dataset_overview(root: Path = ROOT_DIR, *, legacy: bool = False, combined: bool = False) -> tuple[DatasetSize, ...]:
    """Count SQLite or CSV records, keeping a missing table distinct from zero."""
    if combined and not legacy and dataset500.is_imported(root):
        try:
            games, reviews = dataset500.dataset_counts(root, combined=True)
        except sqlite3.Error:
            games = reviews = None
        result = [DatasetSize("合并真实目录", games, reviews, dataset500.DATABASE, dataset500.DATABASE)]
    elif not legacy and test100.is_imported(root):
        try:
            games, reviews = test100.dataset_counts(root)
        except sqlite3.Error:
            games = reviews = None
        result = [DatasetSize("真实采集", games, reviews, test100.DATABASE, test100.DATABASE)]
    else:
        live_games = LIVE / "games.csv"
        result = [DatasetSize("真实采集", _count(root, live_games, "appid"), _count(root, REVIEWS, "review_id"),
                              live_games, REVIEWS)]
    for name in ("demo-3", "demo-800", "v0.1"):
        folder = PACK2 / name
        games, reviews = folder / "games.csv", folder / "reviews.csv"
        result.append(DatasetSize(name, _count(root, games, "appid"), _count(root, reviews, "review_id"), games, reviews))
    return tuple(result)
