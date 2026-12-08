"""合成数据：不联网验证 schema / 导出 / 报告全链路。

用途：下游同学可以在真实数据抓回来之前，先按这个格式把读数据的代码写好。
"""
from __future__ import annotations

import random
from typing import Any

import pandas as pd

from .build import build_game, build_review, build_snapshot, build_stats
from .clean import iso_now

TAGS = ["Roguelike", "Roguelite", "Deckbuilder", "Metroidvania", "Souls-like", "Colony Sim",
        "Farming Sim", "City Builder", "Visual Novel", "Tower Defense", "Action", "Adventure",
        "RPG", "Strategy", "Simulation", "Indie", "Puzzle", "Platformer", "Shooter", "Racing"]
GENRES = ["动作", "冒险", "角色扮演", "策略", "模拟", "休闲", "独立"]
LANGS = ["简体中文", "英语", "日语", "俄语"]


def _fake_details(rng: random.Random, appid: int, n_tags: int) -> dict:
    tags = rng.sample(TAGS, k=min(n_tags, len(TAGS)))
    return {
        "type": "game",
        "name": f"Sample Game {appid}",
        "is_free": rng.random() < 0.15,
        "price_overview": {"final": rng.choice([0, 1800, 4800, 9800, 19800]),
                           "initial": rng.choice([0, 1800, 4800, 9800, 19800]),
                           "discount_percent": rng.choice([0, 0, 0, 20, 50])},
        "developers": [f"Dev{rng.randint(1, 400)}"],
        "publishers": [f"Pub{rng.randint(1, 200)}"],
        "genres": [{"description": g} for g in rng.sample(GENRES, k=2)],
        "categories": [{"description": "单人"}, {"description": "Steam 成就"}],
        "supported_languages": "".join(f"<strong>{l}</strong>" for l in rng.sample(LANGS, k=rng.randint(1, 4))),
        "metacritic": {"score": rng.randint(50, 95)} if rng.random() < 0.2 else None,
        "release_date": {"date": f"{rng.randint(2015, 2026)} 年 {rng.randint(1, 12)} 月 {rng.randint(1, 28)} 日"},
        "short_description": "一个用于验证数据链路的占位描述。",
        "detailed_description": "占位长描述 " * rng.randint(10, 200),
        "header_image": "https://example.com/header.jpg",
        "required_age": 0,
        "tags": {t: rng.randint(10, 500) for t in tags},
        "recommendations": {"total": 0},
    }


def synth(cfg: dict[str, Any], rng: random.Random, n_pool: int, n_sample: int) -> tuple[pd.DataFrame, dict]:
    """生成候选池；同时把每个游戏的详情留在 details 里，供抽样后按需构建原始记录。

    返回 (candidates_df, details_map)
    """
    rows: list[dict] = []
    details: dict[int, dict] = {}
    appid = 100000
    # 制造出合理的冷热分布：多数冷门，少数热门
    for i in range(n_pool):
        appid += rng.randint(1, 30)
        n_tags = rng.choice([0, 3, 5, 8, 12, 16])
        d = _fake_details(rng, appid, n_tags)
        # 幂律分布：绝大多数游戏评论很少
        rc = int(10 ** rng.uniform(0, 5.3)) if rng.random() > 0.25 else 0
        d["recommendations"]["total"] = rc
        g = build_game(appid, d)
        rows.append({
            "appid": appid, "name": g["name"], "type": g["type"], "review_count": rc,
            "tag_count": g["tag_count"], "tag_names": g["tag_names"],
            "is_adult": rng.random() < 0.03, "is_vr": rng.random() < 0.05,
            "has_schinese": g["has_schinese"], "price_cny": g["price_cny"],
            "genres": g["genres"], "unavailable": rng.random() < 0.05,
        })
        details[appid] = {"game": g, "review_count": rc}
    return pd.DataFrame(rows), details


def make_record(details: dict, appid: int, seed: int) -> dict:
    """抽样后按 appid 生成对应的原始记录（可复现）。"""
    rng = random.Random(seed * 7919 + int(appid))
    info = details[int(appid)]
    return _fake_record(rng, int(appid), info["game"], info["review_count"])


def _fake_record(rng: random.Random, appid: int, game: dict, rc: int) -> dict:
    pos = int(rc * rng.uniform(0.4, 0.95))
    neg = rc - pos
    # 模拟三种数据粒度，让下游能见到 agg_level 的全部取值
    level = rng.choices(["exact", "grade", "total"], weights=[7, 2, 1])[0]
    if level == "exact":
        agg = {"level": "exact", "source": "appreviews", "estimated": False,
               "positive": pos, "negative": neg, "total": rc,
               "recent_positive": int(pos * 0.05), "recent_negative": int(neg * 0.05),
               "grade": None, "ratio_pct": None}
    elif level == "grade":
        agg = {"level": "grade", "source": "storepage", "estimated": True,
               "positive": pos, "negative": neg, "total": rc,
               "recent_positive": None, "recent_negative": None,
               "grade": "特别好评", "ratio_pct": None}
    else:
        agg = {"level": "total", "source": "appdetails", "estimated": True,
               "positive": None, "negative": None, "total": rc,
               "recent_positive": None, "recent_negative": None,
               "grade": None, "ratio_pct": None}

    summary = {"total_positive": pos, "total_negative": neg, "total_reviews": rc}
    recent = {"total_positive": int(pos * 0.05), "total_negative": int(neg * 0.05)}
    spy = {"owners": f"{max(1000, rc * 30):,} .. {max(2000, rc * 90):,}",
           "average_forever": rng.randint(60, 3000), "median_forever": rng.randint(30, 1500),
           "userscore": rng.randint(40, 95)}
    stats = build_stats(appid, agg, spy, rng.randint(0, 5000), game)
    n_rev_rows = min(rc, rng.choice([20, 60, 200, 1000]))
    reviews = []
    for _ in range(n_rev_rows):
        up = rng.random() < (pos / max(1, rc))
        pt = int(abs(rng.gauss(120, 300)))
        r = {
            "recommendationid": f"{appid}-{rng.randint(1, 10**9)}",
            "language": rng.choices(["schinese", "english", "russian"], weights=[5, 4, 1])[0],
            "voted_up": up,
            "review": "很好玩，剧情不错。" * rng.randint(1, 3) if up else "优化太差了，不推荐。",
            "votes_up": rng.randint(0, 300),
            "votes_funny": rng.randint(0, 40),
            "weighted_vote_score": round(rng.random(), 3),
            "written_during_early_access": rng.random() < 0.1,
            "steam_purchase": rng.random() > 0.05,
            "received_for_free": rng.random() < 0.05,
            "timestamp_created": rng.randint(1500000000, 1770000000),
            "timestamp_updated": rng.randint(1500000000, 1770000000),
            "author": {"playtime_forever": pt, "playtime_at_review": pt},
            "_appid": appid,
        }
        reviews.append(build_review(r))
    return {
        "appid": appid,
        "game": game,
        "stats": stats,
        "snapshot": build_snapshot(appid, agg),
        "reviews": reviews,
        "review_coverage": round(n_rev_rows / rc, 4) if rc else 0.0,
        "fetched_at": iso_now(),
    }
