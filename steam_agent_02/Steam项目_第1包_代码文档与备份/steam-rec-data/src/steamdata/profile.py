"""用户画像：从游戏库构建标签向量。

核心是三处校正，缺一个画像就废：

1. **相对时长**：不玩绝对时长，玩"这款游戏里待了多久 / 这款游戏的中位时长"。
   否则一款 2000 小时的 CS2 会把用户其余 200 款游戏全部淹没。
2. **标签按票数分摊**：一个游戏有 20 个标签时，每个标签只分到一部分权重，
   否则标签多的 3A 会系统性压过只有 5 个标签的独立游戏。
3. **IDF 降权**：`Action` / `Indie` 这种出现在八成游戏上的标签贡献巨大但毫无区分度。

另外要分开「长期品味」和「当下兴趣」：前者用 forever 时长，后者用近两周。
"""
from __future__ import annotations

import logging
import math
from typing import Any

import pandas as pd

log = logging.getLogger("steamdata.profile")

CAP_MINUTES = 200 * 60      # 单游戏时长封顶 200 小时，防止单一游戏支配
ZERO_PLAY_DISCOUNT = 0.05   # 拥有但 0 时长：弱信号，不归零
RECENT_HALF_LIFE_DAYS = 14


def _parse_tag_votes(s: Any) -> list[tuple[str, float]]:
    if not isinstance(s, str) or not s:
        return []
    out = []
    for part in s.split("|"):
        if ":" in part:
            name, _, votes = part.rpartition(":")
            try:
                out.append((name, float(votes)))
            except ValueError:
                out.append((name, 0.0))
        elif part:
            out.append((part, 0.0))
    return out


def build_profile(
    owned: pd.DataFrame,
    games: pd.DataFrame,
    stats: pd.DataFrame,
    idf: dict[str, float],
    *,
    prior_weight: float = 50.0,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """返回 (profile_df, meta)。

    profile_df: [tag, weight, weight_recent, n_games, weighted_hours]
    meta: 覆盖率、置信度、样本量——下游必须据此决定要不要用这个画像
    """
    if owned.empty:
        return pd.DataFrame(columns=["tag", "weight", "weight_recent", "n_games", "weighted_hours"]), {
            "coverage": 0.0, "confidence": 0.0, "n_owned": 0, "n_covered": 0, "total_hours": 0.0,
            "note": "空游戏库",
        }

    owned = owned.copy()
    owned = owned.drop_duplicates("appid")
    for column in ("playtime_forever", "playtime_2wks"):
        owned[column] = pd.to_numeric(owned.get(column, pd.Series(0, index=owned.index)), errors="coerce").fillna(0).clip(lower=0)

    # 只算命中我们 catalog 的那部分
    g = games[["appid", "tags"]].copy() if "tags" in games.columns else games[["appid"]].assign(tags="")
    merged = owned.merge(g, on="appid", how="inner")
    n_owned, n_covered = len(owned), len(merged)
    coverage = n_covered / n_owned if n_owned else 0.0

    if merged.empty:
        return pd.DataFrame(columns=["tag", "weight", "weight_recent", "n_games", "weighted_hours"]), {
            "coverage": 0.0, "confidence": 0.0, "n_owned": n_owned, "n_covered": 0,
            "total_hours": 0.0, "note": "游戏库与 catalog 无交集，需扩大 catalog 或改用手动选标签",
        }

    med = stats.set_index("appid")["median_playtime_forever"] if (
        not stats.empty and "median_playtime_forever" in stats.columns) else pd.Series(dtype="float")
    global_med = float(med.median()) if len(med) and med.notna().any() else 8 * 60.0

    acc: dict[str, float] = {}
    acc_recent: dict[str, float] = {}
    tag_games: dict[str, set] = {}

    for row in merged.itertuples():
        tags = _parse_tag_votes(getattr(row, "tags", ""))
        if not tags:
            continue
        pt = float(getattr(row, "playtime_forever", 0) or 0)
        pt2 = float(getattr(row, "playtime_2wks", 0) or 0)
        m = med.get(int(row.appid))
        m = float(m) if m is not None and not pd.isna(m) and m > 0 else global_med

        if pt <= 0:
            ew = ZERO_PLAY_DISCOUNT
        else:
            ew = math.log1p(min(pt, CAP_MINUTES)) / math.log1p(max(m, 1.0))

        total_votes = sum(max(v, 1.0) for _, v in tags)
        for name, votes in tags:
            share = (votes if votes > 0 else 1.0) / total_votes
            w = ew * share * idf.get(name, 1.0)
            acc[name] = acc.get(name, 0.0) + w
            tag_games.setdefault(name, set()).add(int(row.appid))
            if pt2 > 0:
                acc_recent[name] = acc_recent.get(name, 0.0) + (pt2 / max(m, 1.0)) * share * idf.get(name, 1.0)

    if not acc:
        return pd.DataFrame(columns=["tag", "weight", "weight_recent", "n_games", "weighted_hours"]), {
            "coverage": round(coverage, 4), "confidence": 0.0, "n_owned": n_owned,
            "n_covered": n_covered, "total_hours": 0.0, "note": "命中游戏都没有标签",
        }

    norm = math.sqrt(sum(v * v for v in acc.values())) or 1.0
    norm_r = math.sqrt(sum(v * v for v in acc_recent.values())) or 1.0
    rows = [{
        "tag": t,
        "weight": round(v / norm, 6),
        "weight_recent": round(acc_recent.get(t, 0.0) / norm_r, 6),
        "n_games": len(tag_games.get(t, ())),
        "weighted_hours": round(v, 4),
    } for t, v in acc.items()]
    df = pd.DataFrame(rows).sort_values("weight", ascending=False).reset_index(drop=True)

    total_hours = float(merged["playtime_forever"].sum()) / 60.0
    # 置信度：覆盖率 × 样本量 × 总时长，任一维度过低都不可信
    c_cov = min(1.0, coverage / 0.4)          # 覆盖 40% 即满分
    c_n = min(1.0, n_covered / 20.0)          # 命中 20 个游戏即满分
    c_h = min(1.0, total_hours / 100.0)       # 总时长 100 小时即满分
    confidence = round((c_cov * c_n * c_h) ** (1 / 3), 4)

    meta = {
        "coverage": round(coverage, 4),
        "confidence": confidence,
        "n_owned": n_owned,
        "n_covered": n_covered,
        "total_hours": round(total_hours, 1),
        "top_tags": list(df["tag"].head(8)),
        "note": _note(coverage, confidence),
    }
    log.info("profile: %s tags, coverage=%.1f%%, confidence=%.2f",
             len(df), coverage * 100, confidence)
    return df, meta


def _note(coverage: float, confidence: float) -> str:
    if coverage < 0.3:
        return "覆盖率过低：画像只基于用户少部分游戏，结论仅供参考，建议扩大 catalog 或让用户手动选标签"
    if confidence < 0.3:
        return "置信度低：游戏库太小或游玩时长太短，不要把它当强信号用"
    return "画像可用"


def idf_from_tag_stats(tag_stats: pd.DataFrame) -> dict[str, float]:
    if tag_stats.empty or "idf" not in tag_stats.columns:
        return {}
    return dict(zip(tag_stats["tag"], tag_stats["idf"].astype(float)))
