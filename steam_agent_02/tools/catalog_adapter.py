"""Adapter: real Steam exports (``steam-test100`` / ``steam-rec-data``) -> the game dictionary contract.

The main app expects ``data/demo_games.json``: a JSON array of game dicts with
``appid``, ``name``, ``tags``, ``languages``, ``platforms``, ``modes``,
``price_minor`` (CNY cents), ``price_checked_at``, ``edition``, ``reviews`` and
``source_kind``.  This module converts the CSV/JSON delivery from the data
team into that same shape without changing any consumer code.

Two source formats are auto-detected from ``games.csv``:
* ``steam-test100`` -- 100 real Steam games, split across four ZIPs; real
  store details, real schinese reviews, 19-20 gameplay sample layers.
* ``steam-rec-data`` -- the older aggregate CSV delivery (v0.1 / demo-800).

Honesty rules (do not relax these):
* A field the source does not contain is left empty, never guessed.
* Combat intensity is NOT a source field; it is inferred from tags/layer and
  every record is stamped with an explicit ``combat_source``.
* Synthetic demo data is detected and NEVER labelled as real.
* Every price/review record keeps a traceable source string.

Activation is an environment variable, not a code edit::

    python -m tools.catalog_adapter build --source <数据目录> --out data/catalog_live.json
    STEAM_AGENT_DATA_PATH=data/catalog_live.json python run.py

Standard library only, so it also runs on a clean machine without the venv.
"""

from __future__ import annotations

import argparse
import csv
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
from typing import Any, Iterable, Iterator

# The 12 canonical Chinese gameplay tags understood by the dialogue layer.
CANONICAL_TAGS = (
    "探索", "经营", "塔防", "策略", "剧情", "解谜",
    "动作", "合作", "像素风", "重复刷资源", "高强度操作", "慢节奏",
)

# Steam tag (as delivered in tag_names) -> canonical gameplay tag.
# Tags that cannot be mapped are NOT force-fitted; they are reported instead.
TAG_MAP: dict[str, str] = {
    "metroidvania": "探索", "open world": "探索", "adventure": "探索",
    "exploration": "探索", "sandbox": "探索", "walking simulator": "探索",
    "farming sim": "经营", "colony sim": "经营", "city builder": "经营",
    "simulation": "经营", "management": "经营", "building": "经营",
    "resource management": "经营", "tycoon": "经营", "idler": "经营",
    "tower defense": "塔防", "tower defence": "塔防",
    "strategy": "策略", "rts": "策略", "turn-based": "策略",
    "deckbuilder": "策略", "card game": "策略", "grand strategy": "策略",
    "4x": "策略", "tactical": "策略", "turn-based strategy": "策略",
    "visual novel": "剧情", "story rich": "剧情", "choices matter": "剧情",
    "narrative": "剧情", "interactive fiction": "剧情", "romance": "剧情",
    # Aligned with the dialogue layer's normalisation table (SYSTEM_PROMPT).
    "rpg": "探索", "jrpg": "剧情", "turn-based rpg": "策略",
    "horror": "剧情", "survival horror": "剧情", "psychological horror": "剧情",
    "survival": "探索", "space sim": "探索", "sci-fi": "剧情",
    "crafting": "经营", "base building": "经营", "resource gathering": "经营",
    "puzzle": "解谜", "point & click": "解谜", "hidden object": "解谜",
    "logic": "解谜", "mystery": "解谜", "escape room": "解谜",
    "action": "动作", "shooter": "动作", "fps": "动作", "first-person": "动作",
    "fighting": "动作", "hack and slash": "动作", "platformer": "动作",
    "beat 'em up": "动作", "action rpg": "动作", "beat em up": "动作",
    "third-person shooter": "动作", "arcade": "动作", "bullet hell": "动作",
    "multiplayer": "合作", "co-op": "合作", "cooperative": "合作",
    "online co-op": "合作", "team-based": "合作", "local co-op": "合作",
    "pve": "合作", "mmo": "合作",
    "pixel graphics": "像素风", "retro": "像素风", "2d": "像素风",
    "roguelike": "重复刷资源", "roguelite": "重复刷资源", "loot": "重复刷资源",
    "grinding": "重复刷资源", "looter": "重复刷资源", "replay value": "重复刷资源",
    "souls-like": "高强度操作", "difficult": "高强度操作", "fast-paced": "高强度操作",
    "competitive": "高强度操作", "esports": "高强度操作", "moba": "高强度操作",
    "battle royale": "高强度操作", "precision": "高强度操作",
    "relaxing": "慢节奏", "casual": "慢节奏", "cozy": "慢节奏",
    "slow-paced": "慢节奏", "atmospheric": "慢节奏", "meditative": "慢节奏",
    "turn-based tactics": "慢节奏",
}

# Combat grading is a deterministic inference, NOT source data.
COMBAT_CORE_TAGS = {
    "action", "shooter", "fps", "first-person", "fighting", "hack and slash",
    "souls-like", "moba", "battle royale", "competitive", "esports",
    "beat 'em up", "beat em up", "third-person shooter", "bullet hell",
}
COMBAT_LIGHT_TAGS = {"tower defense", "tower defence", "strategy", "rts", "tactical"}

SIMULATION_NAME = re.compile(r"^sample game\b", re.IGNORECASE)
SIMULATION_DEV = re.compile(r"^dev\d+$", re.IGNORECASE)
SIMULATION_PUB = re.compile(r"^pub\d+$", re.IGNORECASE)
SIMULATION_IMAGE = re.compile(r"example\.(com|org|net)", re.IGNORECASE)
REAL_IMAGE = re.compile(r"(steamstatic\.com|steamcdn|akamai|cdn\.steam)", re.IGNORECASE)

SOURCE_KIND_BY_CLASS = {
    "simulated": "csv_simulated",
    "real": "csv_real",
    "unknown": "csv_unknown",
}

DATA_GAPS = (
    "platforms：CSV 无平台列，接入层留空；需要平台硬过滤请在真实数据中提供该列",
    "languages：原始表只有 has_schinese 布尔值，其它语言未标注，未声称支持",
    "edition：原始表无版本/edition 列，统一按「标准版」处理（默认，非原始字段）",
    "combat：战斗强度不是原始字段，由 Steam 标签规则推断，需人工复核",
    "reviews：aspects 仅按标签关键词确定性命中，未做方面级观点抽取，不新增观点",
    "review_ratio：好评率来自 review_snapshot.csv，可能为降级估算（见数据质量报告）",
)

# ---------------------------------------------------------------------------
# steam-test100: the "100 real Steam games" delivery (four split ZIPs)
# ---------------------------------------------------------------------------
# The dialogue layer speaks 12 canonical Chinese gameplay tags. Each real
# sample_layer is mapped to the SAME tag combination the LLM is instructed to
# emit, so natural language ("类银" -> 探索+动作+解谜) hits the real
# Metroidvania titles instead of an approximate demo substitute.
SAMPLE_LAYER_MAP: dict[str, tuple[list[str], str]] = {
    "Roguelike": (["动作", "策略"], "肉鸽"),
    "Roguelite": (["动作", "策略"], "肉鸽"),
    "Deckbuilder": (["策略"], "卡牌构筑"),
    "Metroidvania": (["探索", "动作", "解谜"], "类银"),
    "Souls-like": (["动作", "高强度操作"], "魂类"),
    "Colony Sim": (["经营", "策略"], "殖民模拟"),
    "Farming Sim": (["经营", "慢节奏"], "种田"),
    "City Builder": (["经营", "策略"], "城市建造"),
    "Visual Novel": (["剧情", "慢节奏"], "视觉小说"),
    "Tower Defense": (["塔防", "策略"], "塔防"),
    "Action": (["动作"], "动作"),
    "Adventure": (["探索", "剧情"], "冒险"),
    "RPG": (["探索", "剧情"], "角色扮演"),
    "Strategy": (["策略"], "策略"),
    "Simulation": (["经营"], "模拟"),
    "Indie": ([], "独立"),
    "Puzzle": (["解谜"], "解谜"),
    "Platformer": (["动作", "像素风"], "平台跳跃"),
    "Shooter": (["动作", "高强度操作"], "射击"),
    "Racing": (["动作"], "竞速"),
}

# A layer only supplies combat intensity when the raw Steam tags are silent.
LAYER_COMBAT: dict[str, str] = {
    "Tower Defense": "light",
    "Souls-like": "core", "Action": "core", "Shooter": "core",
    "Metroidvania": "core", "Roguelike": "core", "Roguelite": "core",
    "Platformer": "core", "RPG": "core",
}

# The demo rules treat "strategy"/"tactical" as light combat. That is too loose
# for a real catalogue: a city builder is not a combat game. For the 100-game
# delivery only tower defence counts as "half a combat game", matching the
# project's acceptance criterion.
# "competitive"/"esports" mean competition, not combat: a racing simulator is
# not a combat game. Drop those two weak signals for the real catalogue.
TEST100_COMBAT_CORE_TAGS = (COMBAT_CORE_TAGS - {"competitive", "esports"}) | {
    "combat", "action-adventure", "action rpg", "extraction shooter",
    "dungeon crawler", "hack and slash", "shoot 'em up", "pvp",
    "martial arts", "swords", "gun customization", "top-down shooter",
    "turn-based combat", "turn based combat",
}
TEST100_COMBAT_LIGHT_TAGS = {"tower defense", "tower defence"}


def _infer_combat_test100(normalized: list[str], layer: str) -> str:
    # Tower defence is "half a combat game" in this project's acceptance
    # criteria, even when the title also carries an action tag.
    if layer == "Tower Defense":
        return "light"
    lowered = {tag.lower() for tag in normalized}
    if lowered & TEST100_COMBAT_CORE_TAGS or LAYER_COMBAT.get(layer) == "core":
        return "core"
    if lowered & TEST100_COMBAT_LIGHT_TAGS:
        return "light"
    return "none"


# ---------------------------------------------------------------------------
# galgame (美少女游戏) relevance -- deterministic, auditable inference
# ---------------------------------------------------------------------------
# Trial-user definition: a galgame is a visual novel in which the player can
# pursue / interact with beautiful girls. It is a SUBSET of visual novels, not
# a synonym. Steam does not ship this field, so -- exactly like combat -- the
# grade is inferred from real store tags, the real sample_layer and the real
# Chinese store description, then stamped with an explicit source string.
GALGAME_VN_TAGS = {"visual novel", "interactive fiction", "choose your own adventure"}
GALGAME_STRONG_ROMANCE_TAGS = {
    "dating sim", "romance", "otome", "harem", "bishoujo", "eroge", "ecchi",
}
GALGAME_BRANCH_TAGS = {"multiple endings", "choices matter"}
GALGAME_CHARACTER_TAGS = {"anime", "female protagonist", "life sim"}
GALGAME_EXPLICIT_DESC = re.compile(
    r"攻略.{0,8}美少女|美少女.{0,8}互动|与美少女|和美少女|美少女游戏"
    r"|可攻略.{0,8}(?:角色|少女|女主角)|恋爱冒险|约会.{0,6}(?:少女|角色)"
)


def _infer_galgame(normalized: list[str], layer: str, description: str) -> tuple[str, str]:
    """Return (core|light|none, auditable reason). Never widen galgame to all VNs."""
    lowered = {str(tag).strip().lower() for tag in normalized}
    is_vn = layer == "Visual Novel" or bool(lowered & GALGAME_VN_TAGS)
    strong = sorted(lowered & GALGAME_STRONG_ROMANCE_TAGS)
    explicit = bool(GALGAME_EXPLICIT_DESC.search(str(description or "")))
    if is_vn and (strong or explicit):
        evidence = "、".join(strong) if strong else "简介明确提到攻略/互动美少女"
        return "core", f"视觉小说且含恋爱/攻略要素（{evidence}）"
    branch = sorted(lowered & GALGAME_BRANCH_TAGS)
    characters = sorted(lowered & GALGAME_CHARACTER_TAGS)
    if strong:
        return "light", (
            f"含 {'、'.join(strong)}，但玩法层为 {layer or '未标注'}，"
            "不是可攻略美少女的视觉小说"
        )
    if branch and characters:
        return "light", (
            f"含 {'、'.join(branch)} 与 {'、'.join(characters)}，"
            f"但玩法层为 {layer or '未标注'}，属于分支/养成而非 galgame"
        )
    if is_vn:
        return "none", "视觉小说层，但无恋爱/攻略美少女标签，玩法与 galgame 无关"
    return "none", "无恋爱/攻略美少女要素，且不是视觉小说玩法"


# "模拟经营" is an UMBRELLA concept: it contains farming, city building,
# colony sim, shop/tycoon management and more. It is NOT a synonym for
# "种田" (Farming Sim) and must never be collapsed into one sub-layer.
# Grade each title from the real sample_layer + real store tags so the
# dialogue layer can filter on one auditable special hard condition.
SIM_MANAGEMENT_LAYERS = {
    "City Builder", "Colony Sim", "Farming Sim", "Simulation", "Strategy",
}
SIM_SIGNAL_TAGS = {
    "management", "economy", "tycoon", "automation", "idler",
    "resource management", "base building", "building", "trading",
    "capitalism", "business sim", "shopkeeper", "shop keeper",
    "store management", "restaurant", "crafting", "agriculture",
    "colony sim", "city builder", "farming sim", "resource gathering",
    "factory", "logistics", "base-building",
}
SIM_STRONG_TAGS = {
    "management", "economy", "tycoon", "idler", "automation",
    "resource management", "trading", "capitalism",
}


def _infer_sim_management(normalized: list[str], layer: str) -> tuple[str, str]:
    """Return (core|light|none, auditable reason) for the umbrella concept.

    core  = a management-related gameplay layer AND a real store tag that
            signals managing/building/producing something.
    light = only one of the two signals (adjacent, not recommended alone).
    none  = neither.
    """
    lowered = {str(tag).strip().lower() for tag in normalized}
    signals = sorted(lowered & SIM_SIGNAL_TAGS)
    in_layer = layer in SIM_MANAGEMENT_LAYERS
    if in_layer and signals:
        return "core", (
            f"玩法层 {layer} 属经营相关层，且真实标签含 {'、'.join(signals)}"
        )
    if signals:
        return "light", (
            f"真实标签含 {'、'.join(signals)}，但玩法层为 {layer or '未标注'}，"
            "不是经营模拟主玩法"
        )
    if in_layer:
        return "light", f"玩法层 {layer} 属经营相关层，但真实标签无经营/建造信号"
    return "none", "既非经营相关玩法层，真实标签也无经营/建造信号"


GENRE_MAP: dict[str, list[str]] = {
    "动作": ["动作"], "冒险": ["探索"], "角色扮演": ["探索", "剧情"],
    "模拟": ["经营"], "策略": ["策略"], "休闲": ["慢节奏"],
    "独立": [], "竞速": ["动作"], "体育": ["动作"],
    "大型多人在线": ["合作"], "解谜": ["解谜"],
}

TEST100_SOURCE_KIND = "steam_test100_real"

DATA_GAPS_TEST100 = (
    "galgame：美少女游戏（可攻略美少女／与美少女互动的视觉小说）不是 Steam 原始字段，按真实标签+简介+玩法层严格推断；当前目录 core=0 款，问 galgame 会如实说明数据缺口，绝不等同于全部视觉小说",
    "sim_management：模拟经营是含种田／城市建造／殖民模拟／店铺经营等的上位概念，不是 Steam 原始字段，按真实 sample_layer + steam_tags 经营信号推断 core/light/none；当前目录未覆盖「店铺经营 / Tycoon」专门子类，问模拟经营只返回跨层 core 游戏并如实说明边界",
    "edition：原始表无版本/edition 列，统一按「标准版」处理（默认值，非原始字段）",
    "combat：战斗强度不是原始字段，按 Steam 战斗标签 + sample_layer 严格规则推断（仅塔防计为轻度战斗，策略/经营/竞技不算），需人工复核",
    "review_ratio：好评率由 api_query_summary 的 total_positive / total_reviews 计算，是全站汇总值，不是抽样评论比例",
    "reviews：每款最多保留 8 条证据（正负各半），原文来自最新中文评论抽样，未做方面级观点抽取",
    "prices：价格与折扣均为 2026-12-04 抓取快照，非实时价格，不构成实际购买建议",
    "languages / platforms / modes：取自 store_details 的 supported_languages / platforms / categories 真实字段",
    "抽样边界：标签覆盖测试集，目标 20 个玩法标签各取商店搜索前 50 条候选、固定种子轮流取样；不代表 Steam 全站随机分布，不保证长尾比例",
    "标签来自商店搜索结果，未包含真实投票数；不含 SteamSpy 拥有量与真实用户游戏库；封面仅提供链接",
)


def classify_test100_game(
    raw_tags: list[str], genres: list[str], layer: str, description: str,
    unmapped: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Apply the same gameplay rules to imported SQLite and external files."""
    tags, steam_tags = map_tags(raw_tags, unmapped if unmapped is not None else {})
    layer_tags, label = SAMPLE_LAYER_MAP.get(layer, ([], layer))
    genre_tags = [tag for genre in genres for tag in GENRE_MAP.get(genre, [])]
    tags = list(dict.fromkeys(tags + layer_tags + genre_tags + ([label] if label else [])))
    galgame, galgame_reason = _infer_galgame(steam_tags, layer, description)
    sim, sim_reason = _infer_sim_management(steam_tags, layer)
    return {
        "tags": tags, "steam_tags": steam_tags, "genres": genres,
        "gameplay_label": label, "sample_layer": layer,
        "combat": _infer_combat_test100(steam_tags, layer),
        "combat_source": "inferred_from_tags_and_sample_layer",
        "galgame_relevance": galgame, "galgame_reason": galgame_reason,
        "galgame_source": "inferred_from_steam_tags_description_and_sample_layer",
        "sim_management": sim, "sim_reason": sim_reason,
        "sim_source": "inferred_from_steam_tags_and_sample_layer",
    }


@dataclass
class BuildReport:
    games: list[dict[str, Any]] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# small parsing helpers
# ---------------------------------------------------------------------------

def iter_csv(path: Path) -> Iterator[dict[str, str]]:
    """Stream CSV rows; reviews.csv can be >1e5 rows, so never build a list."""
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        yield from csv.DictReader(handle)


def split_pipe(value: str | None) -> list[str]:
    if not value:
        return []
    return [part.strip() for part in value.split("|") if part.strip()]


def as_bool(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"true", "1", "yes"}


def as_float(value: str | None) -> float | None:
    try:
        return float(str(value or "").strip())
    except (TypeError, ValueError):
        return None


def as_int(value: str | None) -> int | None:
    try:
        return int(str(value or "").strip())
    except (TypeError, ValueError):
        return None


def normalize_timestamp(value: str | None) -> str:
    """ISO strings pass through; Unix seconds become ISO-8601 UTC. No invention."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    if raw.isdigit():
        try:
            return datetime.fromtimestamp(int(raw), timezone.utc).isoformat(timespec="seconds")
        except (OSError, OverflowError, ValueError):
            return ""
    return raw


def clean_review_text(value: str | None) -> str:
    """CSV formula-escaping adds a leading apostrophe; strip only that."""
    text = str(value or "").strip()
    if text.startswith("'") and len(text) > 1:
        text = text[1:]
    return text.strip()


# ---------------------------------------------------------------------------
# source classification -- the anti-impersonation guard
# ---------------------------------------------------------------------------

def classify_source(rows: list[dict[str, str]], source_dir: Path) -> tuple[str, list[str]]:
    """Return ('simulated'|'real'|'unknown', evidence).

    Any synthetic marker wins: a simulated export is never reported as real.
    """
    reasons: list[str] = []
    simulated = False
    for row in rows:
        name = str(row.get("name", ""))
        image = str(row.get("header_image", ""))
        desc = str(row.get("short_description", ""))
        dev = str(row.get("developers", ""))
        pub = str(row.get("publishers", ""))
        if SIMULATION_NAME.search(name):
            reasons.append(f"名称含合成占位前缀：{name[:40]}")
            simulated = True
        if SIMULATION_IMAGE.search(image):
            reasons.append("header_image 使用 example.com 占位域名")
            simulated = True
        if "占位描述" in desc or "验证数据链路" in desc:
            reasons.append("short_description 为占位文本")
            simulated = True
        if SIMULATION_DEV.match(dev) or SIMULATION_PUB.match(pub):
            reasons.append(f"开发商/发行商为合成编号：{dev[:30]}/{pub[:30]}")
            simulated = True
        if simulated:
            break

    real_hits = sum(bool(REAL_IMAGE.search(str(row.get("header_image", "")))) for row in rows)
    if real_hits:
        reasons.append(f"{real_hits} 条 header_image 指向 Steam CDN")
    dir_name = source_dir.name.lower()
    if "live-" in dir_name or "player-reviews" in str(source_dir).lower():
        reasons.append("目录名为真实采集产物（live-*/player-reviews）")

    if simulated:
        return "simulated", reasons
    if real_hits or "live-" in dir_name:
        return "real", reasons
    reasons.append("未检出明确的真实来源特征，需人工确认")
    return "unknown", reasons


def map_tags(raw_tags: list[str], unmapped: dict[str, int]) -> tuple[list[str], list[str]]:
    """Map Steam tags into the 12 canonical tags; report anything unmapped."""
    mapped: list[str] = []
    normalized: list[str] = []
    for raw in raw_tags:
        key = raw.strip().lower()
        normalized.append(raw.strip())
        canonical = TAG_MAP.get(key)
        if canonical and canonical not in mapped:
            mapped.append(canonical)
        elif not canonical:
            unmapped[raw.strip()] = unmapped.get(raw.strip(), 0) + 1
    return mapped, normalized


def infer_combat(normalized_tags: list[str]) -> str:
    lowered = {tag.lower() for tag in normalized_tags}
    if lowered & COMBAT_CORE_TAGS:
        return "core"
    if lowered & COMBAT_LIGHT_TAGS:
        return "light"
    return "none"


def parse_modes(categories: str | None) -> list[str]:
    text = str(categories or "")
    modes: list[str] = []
    if "单人" in text:
        modes.append("singleplayer")
    if any(word in text for word in ("多人", "合作", "在线合作", "在线 PvP", "PvP")):
        modes.append("multiplayer")
    return modes


# ---------------------------------------------------------------------------
# review collection
# ---------------------------------------------------------------------------

def _review_buckets(
    paths: Iterable[Path], max_per_game: int,
) -> tuple[dict[int, dict[str, list[dict[str, str]]]], int]:
    buckets: dict[int, dict[str, list[dict[str, str]]]] = {}
    scanned = 0
    for path in paths:
        if not path.is_file():
            continue
        for row in iter_csv(path):
            scanned += 1
            appid = as_int(row.get("appid"))
            if appid is None:
                continue
            text = clean_review_text(row.get("review_text"))
            if not text:
                continue
            created = normalize_timestamp(row.get("created_at"))
            if not created:
                continue  # never invent a review timestamp
            sentiment = "positive" if as_bool(row.get("voted_up")) else "negative"
            bucket = buckets.setdefault(appid, {"positive": [], "negative": []})
            target = bucket[sentiment]
            if len(target) >= max_per_game:
                continue
            target.append({
                "review_id": str(row.get("review_id") or "").strip(),
                "text": text,
                "created_at": created,
                "voted_up": str(row.get("voted_up", "")),
                "source_file": f"{path.parent.name}/{path.name}",
            })
    return buckets, scanned


def _build_evidence(
    appid: int, bucket: dict[str, list[dict[str, str]]],
    source_kind: str, aspects: list[str], max_per_game: int,
) -> list[dict[str, Any]]:
    half = max(1, max_per_game // 2)
    chosen = bucket.get("positive", [])[:half] + bucket.get("negative", [])[:half]
    evidence: list[dict[str, Any]] = []
    for index, item in enumerate(chosen[:max_per_game], start=1):
        evidence_id = item["review_id"] or f"{appid}-{index}"
        evidence.append({
            "evidence_id": f"{source_kind}-{evidence_id}",
            "appid": appid,
            "text": item["text"],
            "aspects": list(aspects[:3]),
            "sentiment": "positive" if as_bool(item["voted_up"]) else "negative",
            "created_at": item["created_at"],
            "source": f"csv://{item['source_file']}#{evidence_id}",
            "source_kind": source_kind,
        })
    return evidence


# ---------------------------------------------------------------------------
# steam-test100 format (100 real Steam games, four split ZIPs merged)
# ---------------------------------------------------------------------------

def detect_format(root: Path) -> str:
    """Distinguish the 100-game delivery from the older steam-rec-data CSV."""
    games_path = root / "games.csv"
    if not games_path.is_file():
        raise ValueError(f"缺少必需文件：{games_path}（目录需含 games.csv）")
    with games_path.open("r", encoding="utf-8-sig", newline="") as handle:
        header = [cell.strip() for cell in next(csv.reader(handle), [])]
    if "sample_layer" in header and "price_unit" in header:
        return "steam_test100"
    return "steam_rec_csv"


def _parse_languages(value: str | None) -> list[str]:
    """Real store_details.supported_languages is a comma-separated Chinese list."""
    text = re.sub(r"<[^>]+>", "", str(value or ""))
    result: list[str] = []
    for part in text.replace("、", ",").split(","):
        part = re.sub(r"[（(].*?[)）]", "", part).strip(" *\t")
        if part and part not in result:
            result.append(part)
    return result


def _load_store_details(root: Path, appid: int) -> tuple[dict[str, Any], dict[str, Any]]:
    path = root / "games" / str(appid) / "game.json"
    if not path.is_file():
        return {}, {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, json.JSONDecodeError):
        return {}, {}
    details = payload.get("store_details")
    summary = payload.get("api_query_summary")
    return (
        details if isinstance(details, dict) else {},
        summary if isinstance(summary, dict) else {},
    )


def _build_from_test100(root: Path, max_reviews_per_game: int) -> BuildReport:
    rows = list(iter_csv(root / "games.csv"))
    if not rows:
        raise ValueError("games.csv 为空。")

    # Anti-impersonation guard: a synthetic export must never be called real.
    for row in rows:
        name = str(row.get("name", ""))
        image = str(row.get("header_image", ""))
        if SIMULATION_NAME.search(name) or SIMULATION_IMAGE.search(image):
            raise ValueError("该目录含合成占位数据（Sample Game / example.com），拒绝标记为真实来源。")
        if not REAL_IMAGE.search(image):
            raise ValueError(f"游戏 {name[:30]} 的封面未指向 Steam CDN，拒绝标记为真实来源。")

    quality_path = root / "quality_report.json"
    quality: dict[str, Any] = {}
    if quality_path.is_file():
        try:
            quality = json.loads(quality_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, json.JSONDecodeError):
            quality = {}

    layer_counts = Counter(str(row.get("sample_layer", "")).strip() for row in rows)
    review_paths = sorted((root / "games").glob("*/reviews.csv"))
    buckets, scanned = _review_buckets(review_paths, max_reviews_per_game)

    reasons = [
        f"{len(rows)} 款游戏的名称、AppID、价格与商店详情来自 Steam appdetails 接口",
        "全部 header_image 指向 Steam CDN（shared.akamai.steamstatic.com）",
        f"quality_report.json 声明 games={quality.get('games', '未知')} / "
        f"reviews={quality.get('reviews', '未知')} / review_failures={len(quality.get('review_failures', []))}",
        "每款含 games/<appid>/game.json 原始商店详情与真实中文评论（review_id / voted_up / playtime）",
        "四个分包的 MANIFEST sha256 已在合并阶段逐文件校验通过",
    ]

    unmapped: dict[str, int] = {}
    warnings: list[str] = []
    games: list[dict[str, Any]] = []
    seen: set[int] = set()

    for row in rows:
        appid = as_int(row.get("appid"))
        name = str(row.get("name", "")).strip()
        if appid is None or appid <= 0 or not name:
            warnings.append(f"跳过无效行：appid={appid!r} name={name!r}")
            continue
        if appid in seen:
            warnings.append(f"跳过重复 AppID：{appid}")
            continue
        seen.add(appid)

        raw_tags = split_pipe(row.get("tags"))
        classification = classify_test100_game(
            raw_tags, split_pipe(row.get("genres")), str(row.get("sample_layer", "")).strip(),
            str(row.get("description", "")), unmapped,
        )

        store, api_summary = _load_store_details(root, appid)
        platforms_value = store.get("platforms")
        platforms = (
            [key for key, value in platforms_value.items() if value]
            if isinstance(platforms_value, dict) else []
        )
        languages = _parse_languages(store.get("supported_languages"))
        categories = store.get("categories")
        category_text = "|".join(
            str(item.get("description", "")) for item in categories
            if isinstance(item, dict)
        ) if isinstance(categories, list) else ""
        modes = parse_modes(category_text)

        is_free = as_bool(row.get("is_free"))
        raw_price = as_int(row.get("price"))
        price_minor = 0 if is_free else (raw_price if raw_price is not None and raw_price >= 0 else None)
        price_overview = store.get("price_overview")
        initial_price = (
            as_int(price_overview.get("initial"))
            if isinstance(price_overview, dict) else None
        )
        discount_pct = as_int(row.get("discount_pct")) or 0
        fetched_at = normalize_timestamp(row.get("fetched_at"))

        total_positive = as_int(api_summary.get("total_positive"))
        total_reviews = as_int(api_summary.get("total_reviews"))
        review_ratio = (
            round(total_positive / total_reviews, 4)
            if total_positive is not None and total_reviews and total_reviews > 0 else None
        )
        developers = store.get("developers")
        publishers = store.get("publishers")

        record: dict[str, Any] = {
            "appid": appid,
            "name": name,
            "description": str(row.get("description", "")).strip(),
            **classification,
            "languages": languages,
            "platforms": platforms,
            "modes": modes,
            "store_url": f"https://store.steampowered.com/app/{appid}/",
            "edition": "标准版",
            "region": "CN",
            "currency": str(row.get("currency") or "CNY").strip(),
            "price_minor": price_minor,
            "price_checked_at": fetched_at or None,
            "price_source": f"steam_test100://games/{appid}/game.json#price_overview",
            "source_kind": TEST100_SOURCE_KIND,
            "reviews": _build_evidence(
                appid, buckets.get(appid, {"positive": [], "negative": []}),
                TEST100_SOURCE_KIND, classification["tags"] + classification["steam_tags"],
                max_reviews_per_game,
            ),
            "developers": developers if isinstance(developers, list) else [],
            "publishers": publishers if isinstance(publishers, list) else [],
            "release_date": str(row.get("release_date", "")).strip(),
            "header_image": str(row.get("header_image", "")).strip(),
            "has_schinese": as_bool(row.get("has_schinese")),
            "is_free": is_free,
            "discount_pct": discount_pct,
            "initial_price_minor": initial_price,
            "review_total": total_reviews,
            "review_ratio": review_ratio,
            "review_count_collected": as_int(row.get("review_count_collected")),
            "supported_languages_raw": str(store.get("supported_languages", "")).strip(),
        }
        games.append(record)

    if not games:
        raise ValueError("games.csv 中没有可用的游戏记录。")
    if not review_paths:
        warnings.append("未找到 games/<appid>/reviews.csv，生成的目录不含评论证据。")
    if not any(game["tags"] for game in games):
        warnings.append("所有游戏都未能映射到 12 类玩法标签，请检查 tags / sample_layer 词表。")

    meta: dict[str, Any] = {
        "schema": "steam-agent-catalog/1",
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source_dir": str(root),
        "source_dir_name": root.name,
        "dataset_kind": "steam_test100",
        "dataset_name": "100 款真实 Steam 游戏测试集（2026-12-04）",
        "classification": "real",
        "is_real_data": True,
        "classification_reasons": reasons,
        "source_kind": TEST100_SOURCE_KIND,
        "requires_human_review": False,
        "game_count": len(games),
        "review_rows_scanned": scanned,
        "review_files": [path.relative_to(root).as_posix() for path in review_paths],
        "reviews_attached": sum(len(game["reviews"]) for game in games),
        "source_review_count": quality.get("reviews"),
        "sample_layers": dict(sorted(layer_counts.items())),
        "sample_layer_count": len(layer_counts),
        "gameplay_labels": sorted({g["gameplay_label"] for g in games if g.get("gameplay_label")}),
        "data_source_urls": [
            "https://store.steampowered.com/api/appdetails",
            "https://api.steampowered.com/IUserReviewsService/GetAppReviews/v1/",
        ],
        "sampling_note": (
            "标签覆盖测试集：目标 20 个玩法标签（本次字典匹配 19 个），各取商店搜索前 50 条候选，"
            "固定随机种子 20261204 轮流取样，去重并过滤非游戏、未发行及部分成人内容；"
            "不代表 Steam 全站随机分布，也不保证长尾比例。标签来自搜索结果，未包含真实投票数。"
        ),
        "canonical_tags": list(CANONICAL_TAGS),
        "combat_source": "inferred_from_tags_and_sample_layer",
        "galgame_source": "inferred_from_steam_tags_description_and_sample_layer",
        "sim_source": "inferred_from_steam_tags_and_sample_layer",
        "sim_core_count": sum(g["sim_management"] == "core" for g in games),
        "sim_light_count": sum(g["sim_management"] == "light" for g in games),
        "sim_core_games": [g["name"] for g in games if g["sim_management"] == "core"],
        "sim_core_layers": dict(sorted(Counter(
            g["sample_layer"] for g in games if g["sim_management"] == "core").items())),
        "galgame_core_count": sum(g["galgame_relevance"] == "core" for g in games),
        "galgame_light_count": sum(g["galgame_relevance"] == "light" for g in games),
        "galgame_core_games": [g["name"] for g in games if g["galgame_relevance"] == "core"],
        "galgame_light_games": [g["name"] for g in games if g["galgame_relevance"] == "light"],
        "unmapped_tags": dict(sorted(unmapped.items(), key=lambda item: -item[1])[:40]),
        "unmapped_tag_total": sum(unmapped.values()),
        "price_unit": "CNY 分（原始 price 字段已是最小货币单位）",
        "declared_market": {"cc": "cn", "language": "schinese", "region": "CN", "currency": "CNY"},
        "data_gaps": list(DATA_GAPS_TEST100),
        "activation": (
            "设置 STEAM_AGENT_DATA_PATH 指向本目录 JSON 后重启应用；"
            "未设置时使用 data/demo_games.json 虚构演示库。"
        ),
        "warnings": warnings,
    }
    return BuildReport(games=games, meta=meta, warnings=warnings)


# ---------------------------------------------------------------------------
# main build
# ---------------------------------------------------------------------------

def build_catalog(
    source_dir: str | Path,
    *,
    reviews_extra: str | Path | None = None,
    max_reviews_per_game: int = 8,
) -> BuildReport:
    root = Path(source_dir).expanduser().resolve()
    if max_reviews_per_game < 1:
        raise ValueError("每款游戏的评论数必须为正整数。")

    fmt = detect_format(root)
    if fmt == "steam_test100":
        return _build_from_test100(root, max_reviews_per_game)

    games_path = root / "games.csv"
    rows = list(iter_csv(games_path))
    if not rows:
        raise ValueError("games.csv 为空。")
    classification, reasons = classify_source(rows, root)
    source_kind = SOURCE_KIND_BY_CLASS[classification]

    # Optional aggregate tables -------------------------------------------------
    snapshot: dict[int, dict[str, str]] = {}
    snapshot_path = root / "review_snapshot.csv"
    if snapshot_path.is_file():
        for row in iter_csv(snapshot_path):
            appid = as_int(row.get("appid"))
            if appid is not None:
                snapshot[appid] = row

    stats: dict[int, dict[str, str]] = {}
    stats_path = root / "game_stats.csv"
    if stats_path.is_file():
        for row in iter_csv(stats_path):
            appid = as_int(row.get("appid"))
            if appid is not None:
                stats[appid] = row

    # Reviews ------------------------------------------------------------------
    review_paths: list[Path] = [root / "reviews.csv"]
    if reviews_extra:
        extra = Path(reviews_extra).expanduser().resolve()
        if extra.is_dir():
            review_paths.extend(sorted(extra.glob("*/reviews.csv")))
            review_paths.extend(sorted(extra.glob("reviews.csv")))
        elif extra.is_file():
            review_paths.append(extra)
    buckets, scanned = _review_buckets(review_paths, max_reviews_per_game)
    review_files = [str(path) for path in review_paths if path.is_file()]

    unmapped: dict[str, int] = {}
    warnings: list[str] = []
    games: list[dict[str, Any]] = []
    seen: set[int] = set()

    for row in rows:
        appid = as_int(row.get("appid"))
        name = str(row.get("name", "")).strip()
        if appid is None or appid <= 0 or not name:
            warnings.append(f"跳过无效行：appid={appid!r} name={name!r}")
            continue
        if appid in seen:
            warnings.append(f"跳过重复 AppID：{appid}")
            continue
        seen.add(appid)

        raw_tags = split_pipe(row.get("tag_names"))
        mapped, normalized = map_tags(raw_tags, unmapped)
        genres = split_pipe(row.get("genres"))
        categories_text = str(row.get("categories", ""))
        is_free = as_bool(row.get("is_free"))
        price_cny = as_float(row.get("price_cny"))
        price_minor: int | None
        if is_free:
            price_minor = 0
        elif price_cny is not None and price_cny >= 0:
            price_minor = int(round(price_cny * 100))
        else:
            price_minor = None
        fetched_at = normalize_timestamp(row.get("fetched_at"))
        galgame_rel, galgame_reason = _infer_galgame(
            normalized, "", str(row.get("short_description", ""))
        )
        sim_rel, sim_reason = _infer_sim_management(normalized, "")
        snap = snapshot.get(appid, {})
        stat = stats.get(appid, {})

        record: dict[str, Any] = {
            "appid": appid,
            "name": name,
            "description": str(row.get("short_description", "")).strip(),
            "tags": mapped,
            "languages": ["简体中文"] if as_bool(row.get("has_schinese")) else [],
            "platforms": [],  # not present in the CSV delivery
            "modes": parse_modes(categories_text),
            "store_url": f"https://store.steampowered.com/app/{appid}/",
            "edition": "标准版",
            "region": "CN",
            "currency": "CNY",
            "price_minor": price_minor,
            "price_checked_at": fetched_at or None,
            "price_source": f"csv://{root.name}/games.csv#{appid}",
            "source_kind": source_kind,
            "reviews": _build_evidence(
                appid, buckets.get(appid, {"positive": [], "negative": []}),
                source_kind, mapped + normalized, max_reviews_per_game,
            ),
            "combat": infer_combat(normalized),
            "combat_source": "inferred_from_tags",
            "galgame_relevance": galgame_rel,
            "galgame_reason": galgame_reason,
            "galgame_source": "inferred_from_steam_tags_description_and_sample_layer",
            "sim_management": sim_rel,
            "sim_reason": sim_reason,
            "sim_source": "inferred_from_steam_tags_and_sample_layer",
            # Preserved source columns, exposed for display/audit only.
            "steam_tags": normalized,
            "genres": genres,
            "developers": split_pipe(row.get("developers")),
            "publishers": split_pipe(row.get("publishers")),
            "release_year": as_int(row.get("release_year")),
            "header_image": str(row.get("header_image", "")).strip(),
            "has_schinese": as_bool(row.get("has_schinese")),
            "is_free": is_free,
            "review_total": as_int(snap.get("total_reviews") or stat.get("review_total")),
            "review_ratio": as_float(snap.get("ratio_all") or stat.get("review_ratio")),
        }
        games.append(record)

    if not games:
        raise ValueError("games.csv 中没有可用的游戏记录。")
    if not any(game["tags"] for game in games):
        warnings.append("所有游戏都未能映射到 12 类玩法标签，请检查 tag_names 词表。")
    if not review_files:
        warnings.append("未找到 reviews.csv，生成的目录不含评论证据。")

    meta: dict[str, Any] = {
        "schema": "steam-agent-catalog/1",
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source_dir": str(root),
        "source_dir_name": root.name,
        "classification": classification,
        "is_real_data": classification == "real",
        "classification_reasons": reasons,
        "source_kind": source_kind,
        "requires_human_review": classification != "real",
        "game_count": len(games),
        "review_rows_scanned": scanned,
        "review_files": review_files,
        "reviews_attached": sum(len(game["reviews"]) for game in games),
        "unmapped_tags": dict(sorted(unmapped.items(), key=lambda item: -item[1])[:40]),
        "unmapped_tag_total": sum(unmapped.values()),
        "canonical_tags": list(CANONICAL_TAGS),
        "combat_source": "inferred_from_tags",
        "galgame_source": "inferred_from_steam_tags_description_and_sample_layer",
        "price_unit": "CNY cents (price_minor = round(price_cny * 100))",
        "declared_market": {"cc": "cn", "language": "schinese", "region": "CN", "currency": "CNY"},
        "data_gaps": list(DATA_GAPS),
        "activation": (
            "未激活。设置 STEAM_AGENT_DATA_PATH 指向本目录 JSON 后重启应用；"
            "线上试用版默认仍使用 data/demo_games.json。"
        ),
        "warnings": warnings,
    }
    return BuildReport(games=games, meta=meta, warnings=warnings)


def sidecar_path(catalog_path: Path) -> Path:
    return catalog_path.with_suffix(".meta.json")


def write_catalog(report: BuildReport, out_path: str | Path) -> tuple[Path, Path]:
    out = Path(out_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report.games, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    meta_path = sidecar_path(out)
    meta_path.write_text(json.dumps(report.meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out, meta_path


def inspect_catalog(catalog_path: str | Path) -> dict[str, Any]:
    """Validate structure and return a human-readable summary (no invented data)."""
    path = Path(catalog_path).expanduser().resolve()
    records = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(records, list):
        raise ValueError("目录文件必须为 JSON 数组。")
    seen: set[int] = set()
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("目录中的每一项必须为对象。")
        appid = record.get("appid")
        if type(appid) is not int or appid <= 0 or appid in seen:
            raise ValueError("游戏目录的 AppID 必须为不重复的正整数。")
        seen.add(appid)
        if not isinstance(record.get("name"), str) or not record["name"].strip():
            raise ValueError("游戏名称不能为空。")
    meta_path = sidecar_path(path)
    meta = json.loads(meta_path.read_text(encoding="utf-8-sig")) if meta_path.is_file() else {}
    return {
        "catalog": str(path),
        "games": len(records),
        "reviews": sum(len(item.get("reviews", [])) for item in records),
        "priced": sum(type(item.get("price_minor")) is int for item in records),
        "tagged": sum(bool(item.get("tags")) for item in records),
        "meta": meta,
    }


def _print_build(report: BuildReport, out: Path, meta_path: Path) -> None:
    meta = report.meta
    print(f"构建完成：{out}")
    print(f"  来源目录   : {meta['source_dir']}")
    print(f"  来源判定   : {meta['classification']}  (is_real_data={meta['is_real_data']})")
    for reason in meta["classification_reasons"]:
        print(f"    - {reason}")
    if meta.get("dataset_kind") == "steam_test100":
        print(f"  数据集     : {meta['dataset_name']}")
        print(f"  真实评论   : {meta.get('source_review_count')} 条 / "
              f"{meta.get('sample_layer_count')} 个玩法层")
    print(f"  游戏数     : {meta['game_count']}，附评论 {meta['reviews_attached']} 条"
          f"（扫描 {meta['review_rows_scanned']} 行）")
    print(f"  有价格     : {sum(type(g['price_minor']) is int for g in report.games)} 款")
    print(f"  有玩法标签 : {sum(bool(g['tags']) for g in report.games)} 款")
    if meta.get("dataset_kind") == "steam_test100":
        print(f"  galgame    : core={meta.get('galgame_core_count')} 款 / "
              f"light={meta.get('galgame_light_count')} 款"
              "（推断值，非原始数据；core=0 时问 galgame 会如实返回数据缺口）")
    if "unmapped_tag_total" in meta:
        print(f"  未映射标签 : {meta['unmapped_tag_total']} 次，前 10："
              + "、".join(list(meta.get("unmapped_tags", {}))[:10]))
    print(f"  元数据     : {meta_path}")
    for warning in report.warnings:
        print(f"  [警告] {warning}")
    if meta["requires_human_review"]:
        print("  [重要] 该目录未被判定为真实来源，禁止作为「真实数据正式版」上线。")
    print("\n切换命令（当前线上试用版不受影响）：")
    print(f"  PowerShell: $env:STEAM_AGENT_DATA_PATH=\"{out}\"; python run.py")
    print(f"  bash      : STEAM_AGENT_DATA_PATH=\"{out}\" python run.py")


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="真实 Steam 数据 / steam-rec-data CSV → 游戏目录 JSON 适配层")
    sub = parser.add_subparsers(dest="command", required=True)

    build = sub.add_parser("build", help="把 CSV 数据目录转换为游戏目录 JSON")
    build.add_argument("--source", required=True, help="含 games.csv 的数据目录")
    build.add_argument("--out", default="data/catalog_live.json", help="输出 JSON 路径")
    build.add_argument("--reviews-extra", help="可选：附加真实评论目录或 reviews.csv")
    build.add_argument("--max-reviews", type=int, default=8, help="每款游戏最多保留评论数")

    inspect = sub.add_parser("inspect", help="校验目录 JSON 并打印摘要")
    inspect.add_argument("--catalog", required=True, help="目录 JSON 路径")

    args = parser.parse_args(argv)
    try:
        if args.command == "build":
            report = build_catalog(
                args.source, reviews_extra=args.reviews_extra,
                max_reviews_per_game=args.max_reviews,
            )
            out, meta_path = write_catalog(report, args.out)
            _print_build(report, out, meta_path)
        else:
            summary = inspect_catalog(args.catalog)
            print(f"目录校验通过：{summary['catalog']}")
            print(f"  游戏 {summary['games']} 款 / 评论 {summary['reviews']} 条 / "
                  f"有价格 {summary['priced']} 款 / 有玩法标签 {summary['tagged']} 款")
            if summary["meta"]:
                meta = summary["meta"]
                print(f"  来源判定：{meta.get('classification')}  "
                      f"is_real_data={meta.get('is_real_data')}  "
                      f"source_kind={meta.get('source_kind')}")
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
