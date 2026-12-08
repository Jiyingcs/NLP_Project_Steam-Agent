"""行构建：把四个源的原始响应映射成五张表的行。

单独成一个模块，是因为字段映射是对外的"契约面"——下游对不上字段时，先查这里。
"""
from __future__ import annotations

import re
from typing import Any

from .clean import (
    bayes_ratio,
    iso_now,
    normalize_tag,
    parse_owners,
    parse_release_date,
    parse_tags,
    suspicion_score,
    tags_to_str,
    ts_to_iso,
    wilson_lower,
)
from .sample import assign_bucket

ADULT_TAGS = {"nsfw", "adult content", "hentai", "sexual content", "nudity"}
VR_TAGS = {"vr", "vr only", "vr supported"}


def _genres(d: dict) -> tuple[str, list[str]]:
    g = d.get("genres") or []
    names = [x.get("description", "") for x in g if isinstance(x, dict)]
    return "|".join(names), names


def _categories(d: dict) -> tuple[str, list[str]]:
    c = d.get("categories") or []
    names = [x.get("description", "") for x in c if isinstance(x, dict)]
    return "|".join(names), names


def _staff(d: dict, key: str) -> str:
    return "|".join(x for x in (d.get(key) or []) if x)


def build_game(appid: int, d: dict, spy: dict | None = None) -> dict[str, Any]:
    """商店详情 → games 表一行。spy 可选，只用来补标签（如果 store 没给）。"""
    price = ((d.get("price_overview") or {}).get("final") or 0) / 100 if d.get("price_overview") else (
        0.0 if d.get("is_free") else None)
    initial = ((d.get("price_overview") or {}).get("initial") or 0) / 100 if d.get("price_overview") else None
    disc = (d.get("price_overview") or {}).get("discount_percent")
    rel_str, rel_year = parse_release_date((d.get("release_date") or {}).get("date", ""))

    tags = parse_tags((spy or {}).get("tags") if spy else None)
    if not tags:
        tags = parse_tags(d.get("tags"))
    names = [n for n, _ in tags]
    lower = {n.lower() for n in names}
    cats_lower = {(x.get("description", "") if isinstance(x, dict) else str(x)).lower()
                  for x in (d.get("categories") or [])}

    langs = d.get("supported_languages") or ""
    lang_n = len(re.findall(r"<strong>|<br>|,", langs)) or 0
    lang_n = max(lang_n, 1) if langs else 0

    desc = d.get("detailed_description") or ""

    return {
        "appid": int(appid),
        "name": d.get("name", ""),
        "type": d.get("type", ""),
        "is_free": bool(d.get("is_free", False)),
        "price_cny": price,
        "price_initial_cny": initial,
        "discount_pct": disc,
        "release_date": rel_str,
        "release_year": rel_year,
        "developers": _staff(d, "developers"),
        "publishers": _staff(d, "publishers"),
        "genres": _genres(d)[0],
        "categories": _categories(d)[0],
        "tags": tags_to_str(tags),
        "tag_names": "|".join(names),
        "tag_count": len(names),
        "tag_top1": names[0] if names else "",
        "supported_languages_n": lang_n,
        "has_schinese": "简体中文" in langs or "schinese" in langs.lower(),
        "metacritic_score": (d.get("metacritic") or {}).get("score"),
        "required_age": int(d.get("required_age") or 0),
        "is_early_access": any("early access" in g.lower() or "抢先体验" in g for g in _genres(d)[1]),
        "is_vr": bool(lower & VR_TAGS) or "vr supported" in cats_lower,
        "is_adult": bool(lower & ADULT_TAGS) or int(d.get("required_age") or 0) >= 18,
        "short_description": (d.get("short_description") or "").replace("\n", " ").strip(),
        "detail_desc_len": len(desc),
        "header_image": d.get("header_image", ""),
        "fetched_at": iso_now(),
    }


def build_stats(appid: int, agg: dict | None, spy: dict | None, ccu: int | None,
                game_row: dict | None) -> dict[str, Any]:
    """评论聚合 + SteamSpy + CCU → game_stats 表一行。

    agg 由 Sources.review_aggregates() 给出，自带 level/source/estimated，
    所以这里能如实标注"好评率是精确值还是估算值"。
    """
    agg = agg or {}
    level = agg.get("level", "none")
    pos = agg.get("positive")
    neg = agg.get("negative")
    total = agg.get("total")
    if total is None and pos is not None and neg is not None:
        total = pos + neg

    owners = parse_owners((spy or {}).get("owners", ""))
    mid = None
    if owners[0] is not None and owners[1] is not None:
        mid = (owners[0] * owners[1]) ** 0.5 if owners[0] > 0 else float(owners[1])

    median_pt = (spy or {}).get("median_forever")
    price = (game_row or {}).get("price_cny")
    if median_pt and median_pt > 0 and price is not None:
        # 免费游戏 = 0 元/小时（有意义的真实值），未定价才是 NULL
        pph = round(price / (median_pt / 60), 2)
    else:
        pph = None

    ok, bad = [], []
    if level in ("exact", "aggregate", "grade"):
        ok.append(agg.get("source") or "reviews")
    else:
        bad.append("reviews")
    if spy:
        ok.append("spy")
    else:
        bad.append("spy")
    if ccu is not None:
        ok.append("ccu")
    else:
        bad.append("ccu")

    ratio = None
    if pos is not None and total:
        ratio = round(pos / total, 4)
    elif agg.get("ratio_pct") is not None:
        ratio = round(float(agg["ratio_pct"]) / 100, 4)

    return {
        "appid": int(appid),
        "ts": iso_now(),
        "owners_min": owners[0],
        "owners_max": owners[1],
        "owners_mid": mid,
        "ccu_now": ccu,
        "review_total": total,
        "review_positive": pos,
        "review_negative": neg,
        "review_ratio": ratio,
        # prior 由 pipeline 在用完全部样本后统一回填（同标签均值），这里先留空
        "bayes_ratio": None,
        "wilson_lower": round(wilson_lower(pos, total), 4) if (pos is not None and total) else None,
        "review_agg_level": level,
        "review_agg_source": agg.get("source", "none"),
        "review_scope": agg.get("review_scope", "unspecified"),
        "review_ratio_estimated": bool(agg.get("estimated", True)) if level != "exact" else False,
        "avg_playtime_forever": (spy or {}).get("average_forever"),
        "median_playtime_forever": median_pt,
        "price_per_hour": pph,
        "sources_ok": "|".join(ok),
        "sources_failed": "|".join(bad),
    }


def build_review(r: dict) -> dict[str, Any]:
    """单条评论 → reviews 表一行。"""
    author = r.get("author") or {}
    text = r.get("review") or ""
    return {
        "review_id": str(r.get("recommendationid", "")),
        "appid": int(r.get("_appid") or r.get("appid") or 0),
        "language": r.get("language", ""),
        "voted_up": bool(r.get("voted_up", False)),
        "playtime_forever": int(author.get("playtime_forever", 0) or 0),
        "playtime_at_review": int(author.get("playtime_at_review", 0) or 0),
        "votes_up": int(r.get("votes_up", 0) or 0),
        "votes_funny": int(r.get("votes_funny", 0) or 0),
        "weighted_vote_score": _f(r.get("weighted_vote_score")),
        "written_during_early_access": bool(r.get("written_during_early_access", False)),
        "steam_purchase": bool(r.get("steam_purchase", True)),
        "received_for_free": bool(r.get("received_for_free", False)),
        "review_len": len(text),
        "review_text": text,
        "created_at": ts_to_iso(r.get("timestamp_created")),
        "updated_at": ts_to_iso(r.get("timestamp_updated")),
        "suspicion_score": suspicion_score(r),
        "fetched_at": iso_now(),
    }


def build_snapshot(appid: int, agg: dict | None) -> dict[str, Any]:
    """评论聚合 → review_snapshot 表一行（按天一条，攒趋势）。

    「近 30 天」只有 exact 级才拿得到；其余粒度下 recent_* 留空，
    trend_delta 也留空——不要用历史值假装近期值。
    """
    from datetime import datetime, timezone
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    agg = agg or {}
    pa = agg.get("positive")
    na = agg.get("negative")
    ta = agg.get("total")
    if ta is None and pa is not None and na is not None:
        ta = pa + na
    pr, nr = agg.get("recent_positive"), agg.get("recent_negative")
    tr = (pr + nr) if (pr is not None and nr is not None) else None
    ra = round(pa / ta, 4) if (pa is not None and ta) else None
    rr = round(pr / tr, 4) if (pr is not None and tr) else None
    return {
        "appid": int(appid),
        "snapshot_date": today,
        "total_reviews": ta,
        "total_positive": pa,
        "total_negative": na,
        "ratio_all": ra,
        "recent_total": tr,
        "recent_positive": pr,
        "ratio_recent": rr,
        "trend_delta": round(rr - ra, 4) if (ra is not None and rr is not None) else None,
        "fetched_at": iso_now(),
    }


def _f(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None
