"""清洗与派生指标：标签归一、语言识别、刷评可疑度、平滑好评率。"""
from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from typing import Any, Iterable

# ---------------------------------------------------------------- 标签归一
# Steam 用户标签是自由打标，同一个概念会分裂成多种写法，不合并画像就全是碎片。
# 这张表需要持续补，初期先覆盖高频易错项。
TAG_ALIAS_MAP: dict[str, str] = {
    "rogue-like": "Roguelike",
    "roguelikes": "Roguelike",
    "rogue like": "Roguelike",
    "rogue-lite": "Roguelite",
    "roguelites": "Roguelite",
    "rogue lite": "Roguelite",
    "deck building": "Deckbuilder",
    "deck-building": "Deckbuilder",
    "deckbuilder": "Deckbuilder",
    "card game": "Card Game",
    "soulslike": "Souls-like",
    "souls like": "Souls-like",
    "metroidvania": "Metroidvania",
    "metroid-vania": "Metroidvania",
    "visual novel": "Visual Novel",
    "vn": "Visual Novel",
    "city builder": "City Builder",
    "city-building": "City Builder",
    "colony sim": "Colony Sim",
    "colony-sim": "Colony Sim",
    "farming sim": "Farming Sim",
    "farming": "Farming Sim",
    "tower defense": "Tower Defense",
    "tower-defence": "Tower Defense",
    "base building": "Base Building",
    "base-building": "Base Building",
    "open world": "Open World",
    "open-world": "Open World",
    "early access": "Early Access",
    "free to play": "Free to Play",
    "f2p": "Free to Play",
    "co-op": "Co-op",
    "coop": "Co-op",
    "co operative": "Co-op",
    "multi-player": "Multiplayer",
    "multiplayer": "Multiplayer",
    "single player": "Singleplayer",
    "single-player": "Singleplayer",
    "point & click": "Point & Click",
    "point and click": "Point & Click",
    "science fiction": "Sci-fi",
    "sci fi": "Sci-fi",
    "sci-fi": "Sci-fi",
    "post-apocalyptic": "Post-apocalyptic",
    "post apocalyptic": "Post-apocalyptic",
}


def normalize_tag(name: str) -> str:
    if not name:
        return ""
    key = re.sub(r"\s+", " ", name.strip()).lower()
    return TAG_ALIAS_MAP.get(key, name.strip())


def parse_tags(raw: Any) -> list[tuple[str, int]]:
    """把 SteamSpy / 商店页的标签结构统一成 [(标准名, 票数)]，按票数降序。"""
    out: list[tuple[str, int]] = []
    if isinstance(raw, dict):
        for k, v in raw.items():
            try:
                votes = int(v)
            except (TypeError, ValueError):
                votes = 0
            out.append((normalize_tag(str(k)), votes))
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                out.append((normalize_tag(str(item.get("name", ""))), int(item.get("votes", 0) or 0)))
            elif isinstance(item, str):
                out.append((normalize_tag(item), 0))
    return sorted(out, key=lambda x: -x[1])


def tags_to_str(tags: Iterable[tuple[str, int]]) -> str:
    return "|".join(f"{n}:{v}" for n, v in tags)


def tag_names_str(tags: Iterable[tuple[str, int]]) -> str:
    return "|".join(n for n, _ in tags)


# ---------------------------------------------------------------- 好评率
def wilson_lower(positive: int, total: int, z: float = 1.96) -> float:
    """好评率 95% 置信下界。小样本会被显著压低——这是有意的，但不要用它淘汰长尾。"""
    if total <= 0:
        return float("nan")
    p = positive / total
    n = total
    denom = 1 + z * z / n
    centre = p + z * z / (2 * n)
    margin = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return max(0.0, (centre - margin) / denom)


def bayes_ratio(positive: int, total: int, prior_mean: float, prior_weight: float = 50.0) -> float:
    """向先验收缩的好评率。

    关键：prior_mean 必须是**同标签/同品类**的均值，不能用全站均值，
    否则冷门品类会被系统性压低。
    """
    if total <= 0:
        return float("nan")
    if prior_mean != prior_mean:  # NaN
        prior_mean = 0.8
    return (positive + prior_mean * prior_weight) / (total + prior_weight)


# ---------------------------------------------------------------- 刷评可疑度
_CJK = re.compile(r"[\u4e00-\u9fff]")


def suspicion_score(review: dict[str, Any]) -> float:
    """0~1，越高越可疑。纯规则，不做黑箱，便于向下游解释。"""
    s = 0.0
    text = review.get("review", "") or ""
    pt = int(review.get("author", {}).get("playtime_forever", 0) or 0)
    if len(text) < 20:
        s += 0.30
    if pt < 30:
        s += 0.30          # 半小时内就写评论
    if review.get("written_during_early_access"):
        s += 0.05
    if review.get("received_for_free"):
        s += 0.20
    if review.get("steam_purchase") is False:
        s += 0.15          # 用 key 激活，可能是评测号
    return round(min(1.0, s), 3)


# ---------------------------------------------------------------- 杂项
def iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ts_to_iso(ts: Any) -> str:
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return ""


def parse_release_date(raw: str) -> tuple[str, int | None]:
    """Steam 的日期有 '2021 年 3 月 4 日' / '4 Mar, 2021' / '即将推出' 等格式。"""
    if not raw:
        return "", None
    s = raw.strip()
    m = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return f"{y:04d}-{mo:02d}-{d:02d}", y
    m = re.search(r"(\d{1,2})\s+([A-Za-z]{3,9}),?\s+(\d{4})", s)
    if m:
        months = {m2: i for i, m2 in enumerate(
            ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
        mo = months.get(m.group(2)[:3].lower())
        if mo:
            return f"{int(m.group(3)):04d}-{mo:02d}-{int(m.group(1)):02d}", int(m.group(3))
    m = re.search(r"(\d{4})", s)
    if m:
        return "", int(m.group(1))
    return "", None


def parse_owners(s: str) -> tuple[int | None, int | None]:
    """SteamSpy 的 '20,000,000 .. 50,000,000' → (20000000, 50000000)。"""
    if not s:
        return None, None
    nums = [int(x.replace(",", "")) for x in re.findall(r"[\d,]+", s) if x.replace(",", "").isdigit()]
    if len(nums) >= 2:
        return nums[0], nums[1]
    if len(nums) == 1:
        return nums[0], nums[0]
    return None, None
