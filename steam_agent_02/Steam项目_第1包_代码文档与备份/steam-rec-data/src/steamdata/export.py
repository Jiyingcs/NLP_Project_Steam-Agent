"""导出：CSV + Parquet 双份，dtype 与列顺序由 schemas.py 统一。

- Parquet：给 pandas / polars / duckdb 用，类型不丢
- CSV：给 Excel / 不会写代码的同学用，UTF-8 with BOM，避免中文乱码
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pandas as pd

from .schemas import TABLES

log = logging.getLogger("steamdata.export")

DTYPE_MAP = {
    "Int64": "Int64",
    "float": "float64",
    "boolean": "boolean",
    "string": "string",
}


def coerce(df: pd.DataFrame, table: str) -> pd.DataFrame:
    """按 schema 对齐列、顺序和 dtype。缺失的列补空，多余的列丢掉（并记日志）。"""
    spec = TABLES[table]
    extra = [c for c in df.columns if c not in spec]
    if extra:
        log.debug("%s: dropping extra columns %s", table, extra)
    out = pd.DataFrame()
    for col, t in spec.items():
        if col in df.columns:
            s = df[col]
        else:
            s = pd.Series([None] * len(df), index=df.index)
        try:
            out[col] = s.astype(DTYPE_MAP[t])
        except (TypeError, ValueError):
            out[col] = s.astype("string")
    return out


def write_table(df: pd.DataFrame, table: str, out_dir: str | Path, version: str) -> dict[str, str]:
    d = Path(out_dir) / version
    d.mkdir(parents=True, exist_ok=True)
    df = coerce(df, table)
    pq = d / f"{table}.parquet"
    cs = d / f"{table}.csv"
    df.to_parquet(pq, index=False)
    df.to_csv(cs, index=False, encoding="utf-8-sig", na_rep="")
    log.info("wrote %s (%s rows) -> %s", table, len(df), d.name)
    return {"table": table, "rows": str(len(df)), "parquet": str(pq), "csv": str(cs)}


def write_all(data: dict[str, pd.DataFrame], cfg: dict[str, Any]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for table, df in data.items():
        if table not in TABLES:
            continue
        out.append(write_table(df, table, cfg["out_dir"], cfg["dataset_version"]))
    return out
