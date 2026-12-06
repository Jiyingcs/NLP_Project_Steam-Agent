"""抽样：硬过滤 + 两级分层抽样 + 配额校验。

为什么不能纯随机
----------------
全站游戏按评论数极度长尾，均匀随机抽 800 个大概率全是无人问津的小游戏，
也可能一个热门都抽不到；同时品类按存量分布，Indie/Action 会占掉一半。
两种结果都无法验证"推荐会不会漏掉冷门好游戏"。

所以：先剔除无信号游戏，再按「评论数分档 × 品类」分层取样，长尾配额刻意拉高。
"""
from __future__ import annotations

import logging
import random
from typing import Any

import pandas as pd

from .config import buckets

log = logging.getLogger("steamdata.sample")


def hard_filter(cand: pd.DataFrame, cfg: dict[str, Any]) -> tuple[pd.DataFrame, list[dict]]:
    """剔除不能用的游戏，并把剔除原因记账（质量报告要用）。"""
    f = cfg["filters"]
    reasons: list[dict] = []
    keep = pd.Series(True, index=cand.index)

    def drop(mask: pd.Series, reason: str) -> None:
        nonlocal keep
        hit = mask & keep
        n = int(hit.sum())
        if n:
            reasons.append({"reason": reason, "count": n})
            keep &= ~hit

    if "type" in cand.columns:
        drop(cand["type"].fillna("").str.lower().isin(f["exclude_types"]), "exclude_type")
        drop(cand["type"].fillna("") == "", "type_missing")
    if f.get("exclude_adult") and "is_adult" in cand.columns:
        drop(cand["is_adult"].fillna(False).astype(bool), "exclude_adult")
    if f.get("exclude_vr") and "is_vr" in cand.columns:
        drop(cand["is_vr"].fillna(False).astype(bool), "exclude_vr")
    if "unavailable" in cand.columns:
        drop(cand["unavailable"].fillna(False).astype(bool), "store_unavailable")

    # 无信号：既没评论也没标签，算不出任何东西
    if {"review_count", "tag_count"} <= set(cand.columns):
        no_rc = cand["review_count"].fillna(0) <= 0
        no_tag = cand["tag_count"].fillna(0) <= 0
        drop(no_rc & no_tag, "no_signal_reviews_and_tags")

    out = cand[keep].copy()
    total = len(cand)
    kept = len(out)
    reasons.append({"reason": "kept", "count": kept})
    log.info("hard_filter: %s -> %s (%.1f%%)", total, kept, 100 * kept / max(1, total))
    return out, reasons


def assign_bucket(n: int | float | None) -> str:
    if n is None or pd.isna(n):
        return "unknown"
    n = int(n)
    for b in buckets(_BUCKET_CFG):
        if b.contains(n):
            return b.name
    return "unknown"


_BUCKET_CFG: dict[str, Any] = {"sample": {"review_buckets": []}}


def _init_buckets(cfg: dict[str, Any]) -> None:
    _BUCKET_CFG["sample"]["review_buckets"] = cfg["sample"]["review_buckets"]


def stratified_sample(cand: pd.DataFrame, cfg: dict[str, Any], tag_col: str = "tag_names") -> pd.DataFrame:
    """两级分层：品类定向层（每目标标签固定名额）+ 全域分层层（热度分档）。"""
    _init_buckets(cfg)
    seed = cfg["seed"]
    rng = random.Random(seed)
    s = cfg["sample"]
    df = cand.drop_duplicates("appid").copy()
    target = s["target_n"]
    df["review_bucket"] = df["review_count"].apply(assign_bucket)

    # 标签集合（逗号/竖线分隔都吃）
    if tag_col in df.columns:
        df["_tags"] = df[tag_col].fillna("").str.replace(",", "|").str.split("|")
        df["_tags"] = df["_tags"].apply(lambda xs: [x.strip() for x in xs if x and x.strip()])
    else:
        df["_tags"] = [[] for _ in range(len(df))]

    picked: dict[int, str] = {}   # appid -> sample_layer
    per_tag = s["per_tag_quota"]

    # ---------- 第一级：品类定向 ----------
    for tag in s["target_tags"]:
        if len(picked) >= target:
            break
        pool = df[df["_tags"].apply(lambda xs, t=tag: t in xs)]
        if pool.empty:
            log.warning("tag %s: no candidate", tag)
            continue
        # 桶内轮转，保证这个标签的样本也有冷热梯度，不是全挑热门的
        by_bucket = {b: g.sample(frac=1, random_state=seed) for b, g in pool.groupby("review_bucket")}
        order = ["1-9", "10-49", "50-199", "200-999", "1k-5k", "5k+"]
        take: list[int] = []
        i = 0
        tag_limit = min(per_tag, target - len(picked))
        max_depth = max((len(g) for g in by_bucket.values()), default=0)
        while len(take) < tag_limit and i < max_depth:
            progressed = False
            for b in order:
                g = by_bucket.get(b)
                if g is None or i >= len(g):
                    continue
                appid = int(g.iloc[i]["appid"])
                if appid not in picked:
                    take.append(appid)
                    progressed = True
                if len(take) >= tag_limit:
                    break
            i += 1
            if not progressed and i > 5000:
                break
        for a in take:
            picked[a] = f"tag:{tag}"

    # ---------- 第二级：全域分层填充 ----------
    target = s["target_n"]
    fill_target = max(0, target - len(picked))
    remaining = df[~df["appid"].isin(picked.keys())]
    # 按各桶的标准配额等比缩放，保证填充部分的冷热比例与设计一致
    total_quota = sum(b.quota for b in buckets(cfg)) or 1
    scale = fill_target / total_quota
    for b in buckets(cfg):
        if fill_target <= 0:
            break
        pool = remaining[remaining["review_bucket"] == b.name]
        if pool.empty:
            log.warning("bucket %s: empty pool", b.name)
            continue
        quota = min(int(round(b.quota * scale)), len(pool), fill_target)
        if quota <= 0:
            continue
        for appid in pool.sample(n=quota, random_state=seed)["appid"].astype(int):
            if int(appid) not in picked:
                picked[int(appid)] = "fill"
                fill_target -= 1

    # ---------- 还没满就用剩下的随机补 ----------
    if len(picked) < target:
        rest = df[~df["appid"].isin(picked.keys())]
        need = target - len(picked)
        if not rest.empty:
            for appid in rest.sample(n=min(need, len(rest)), random_state=seed)["appid"].astype(int):
                picked[int(appid)] = "pad"

    out = df[df["appid"].isin(picked.keys())].copy()
    out["sample_layer"] = out["appid"].map(lambda a: picked.get(int(a), "unknown"))
    out = out.sort_values("appid").drop(columns=["_tags"]).reset_index(drop=True)
    log.info("stratified_sample: %s games (target %s)", len(out), target)
    return out


def validate_sample(sample: pd.DataFrame, cfg: dict[str, Any]) -> pd.DataFrame:
    """配额校验，输出报告表：每个桶/每个标签，计划多少、实际多少。"""
    rows: list[dict] = []
    n = len(sample)
    for b in buckets(cfg):
        got = int((sample["review_bucket"] == b.name).sum())
        rows.append({
            "level": "bucket", "key": b.name,
            "planned": b.quota, "actual": got,
            "share": round(got / max(1, n), 4),
            "delta": got - b.quota,
        })
    # 品类层：actual = 通过该标签层被选中的数量；share = 样本中带该标签的覆盖率
    # （一个游戏可能带多个标签，所以覆盖率总和会 > 100%，这是正常的）
    if "sample_layer" in sample.columns:
        layers = sample["sample_layer"].fillna("")
    else:
        layers = pd.Series("", index=sample.index)
    tag_names = sample.get("tag_names", pd.Series("", index=sample.index)).fillna("")
    for tag in cfg["sample"]["target_tags"]:
        via_layer = int((layers == f"tag:{tag}").sum())
        coverage = int(tag_names.str.split("|").apply(lambda names: tag in names).sum())
        rows.append({
            "level": "tag", "key": tag,
            "planned": cfg["sample"]["per_tag_quota"], "actual": via_layer,
            "share": round(coverage / max(1, n), 4),
            "delta": via_layer - cfg["sample"]["per_tag_quota"],
        })
    long_tail = int(sample["review_bucket"].isin(["1-9", "10-49", "50-199"]).sum())
    rows.append({
        "level": "health", "key": "long_tail_share(<200 reviews)",
        "planned": 0, "actual": long_tail,
        "share": round(long_tail / max(1, n), 4), "delta": 0,
    })
    return pd.DataFrame(rows)
