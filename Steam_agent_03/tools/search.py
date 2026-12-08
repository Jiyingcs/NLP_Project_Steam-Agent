"""Load JSON and filter a Steam catalogue against buying requirements."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from schemas import Requirements, ToolResult


CATALOGUE_PATH = Path(__file__).resolve().parents[1] / "data" / "demo_games.json"

# "战斗要素" is a special hard condition, not an ordinary gameplay tag. The
# demo catalogue grades every title with a combat intensity so a request like
# "有战斗要素" can be answered without pretending that "动作" means "战斗".
COMBAT_TAG = "战斗要素"
COMBAT_LEVELS = {
    "core": "核心战斗（明确以战斗为主要玩法）",
    "light": "轻度战斗（塔防布阵，算半个）",
}

# A galgame is a SUBSET of visual novels (visual novels where the player can
# pursue / interact with beautiful girls), not a synonym for "visual novel".
# Only an explicitly graded core title may satisfy this special hard condition.
GALGAME_TAG = "美少女游戏"
GALGAME_LABEL = "美少女游戏（可攻略美少女／与美少女互动的视觉小说）"

# "模拟经营" is an umbrella concept covering several real sample layers.
# Only a title explicitly graded core (management layer + real store signal)
# may satisfy this special hard condition; this keeps racing/action noise out.
SIM_TAG = "模拟经营"
SIM_LABEL = "模拟经营（跨种田／城市建造／殖民模拟／策略等玩法层的上位概念）"
SIM_STRONG_TAGS = {
    "management", "economy", "tycoon", "idler", "automation",
    "resource management", "trading", "capitalism",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_games(path: str | Path | None = None) -> list[dict[str, Any]]:
    """Read a catalogue; an invalid ID or duplicate is a data preparation error."""
    with Path(path or CATALOGUE_PATH).open(encoding="utf-8") as handle:
        records = json.load(handle)
    if not isinstance(records, list):
        raise ValueError("游戏目录必须为 JSON 数组。")
    seen: set[int] = set()
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("游戏目录中的每一项必须为对象。")
        appid = record.get("appid")
        if type(appid) is not int or appid <= 0 or appid in seen:
            raise ValueError("游戏目录的 AppID 必须为不重复的正整数。")
        if not isinstance(record.get("name"), str) or not record["name"].strip():
            raise ValueError("游戏名称不能为空。")
        seen.add(appid)
    return records


def _values(game: dict[str, Any], field: str) -> set[str]:
    values = game.get(field)
    if not isinstance(values, list):
        return set()
    return {value for value in values if isinstance(value, str)}


def _valid_price(value: Any) -> bool:
    return type(value) is int and value >= 0


def search_games(
    requirements: Requirements,
    games: list[dict[str, Any]] | None = None,
    limit: int = 5,
    *,
    include_reviews: bool = True,
    offset: int = 0,
) -> ToolResult:
    """Filter every hard condition before ranking preferences.

    Unknown hard-condition fields cannot count as a match. When a budget is
    given, a missing or wrong-region price cannot establish affordability.
    A soft preference must be visible on the game itself: otherwise unrelated
    titles are padded into the top-N list and a "有战斗要素" request returns
    games that contain no combat at all.
    """
    queried_at = _now()
    if type(limit) is not int or limit < 1:
        return ToolResult(False, [], "catalogue", queried_at, "候选数量必须为正整数。", "error")
    if type(offset) is not int or offset < 0:
        return ToolResult(False, [], "catalogue", queried_at, "候选起点必须为非负整数。", "error")
    try:
        catalogue = load_games() if games is None else games
    except (OSError, ValueError) as exc:
        return ToolResult(False, [], "catalogue", queried_at, str(exc), "error")

    required_tags = set(requirements.required_tags)
    preferred_tags = set(requirements.preferred_tags)
    # Accept the combat condition in either slot: the model occasionally files
    # an explicit gameplay demand as a soft preference. Both must filter.
    combat_required = COMBAT_TAG in required_tags
    combat_filter = combat_required or COMBAT_TAG in preferred_tags
    required_tags.discard(COMBAT_TAG)
    preferred_tags.discard(COMBAT_TAG)
    # Accept the galgame condition in either slot, like combat. It is a special
    # hard condition, not an ordinary gameplay tag, so it must be removed from
    # the tag sets before the subset/soft-preference checks below.
    galgame_filter = GALGAME_TAG in required_tags or GALGAME_TAG in preferred_tags
    required_tags.discard(GALGAME_TAG)
    preferred_tags.discard(GALGAME_TAG)
    sim_filter = SIM_TAG in required_tags or SIM_TAG in preferred_tags
    required_tags.discard(SIM_TAG)
    preferred_tags.discard(SIM_TAG)
    excluded_tags = set(requirements.excluded_tags)
    required_languages = set(requirements.required_languages)
    avoided_tags = set(requirements.avoided_tags)
    owned_appids = set(requirements.owned_appids)
    shared_reasons = []
    if requirements.required_languages:
        shared_reasons.append("支持" + "、".join(requirements.required_languages))
    if requirements.play_mode:
        shared_reasons.append("支持单机" if requirements.play_mode == "singleplayer" else "支持联机")
    if combat_filter:
        shared_reasons.append("含战斗要素（按强度分级）")
    if galgame_filter:
        shared_reasons.append("美少女游戏（非全部视觉小说）")
    if sim_filter:
        shared_reasons.append("模拟经营（上位概念，跨玩法层）")
    special_tags = {COMBAT_TAG, GALGAME_TAG, SIM_TAG}
    other_required = [tag for tag in requirements.required_tags if tag not in special_tags]
    if other_required:
        shared_reasons.append("符合类型：" + "、".join(other_required))

    ranked: list[tuple[int, int, dict[str, Any]]] = []
    kinds = set()
    for game in catalogue:
        appid = game.get("appid")
        if type(appid) is not int or appid in owned_appids:
            continue
        tags = _values(game, "tags")
        combat = game.get("combat", "none")
        if combat_filter and combat not in COMBAT_LEVELS:
            continue
        # Only an explicitly graded galgame core title may pass. Ordinary
        # visual novels (SRPG, psychological horror, school-life sim, raising
        # sim, card battler ...) are NOT galgame and must never be padded in.
        if galgame_filter and game.get("galgame_relevance") != "core":
            continue
        # Only an explicitly graded management-sim title may pass. The wide
        # base tag "经营" covers 48 titles across 15 layers and must not be
        # used to pad an umbrella request with racing/action games.
        if sim_filter and game.get("sim_management") != "core":
            continue
        if not required_tags.issubset(tags):
            continue
        if excluded_tags and not isinstance(game.get("tags"), list):
            continue
        classified_tags = set(tags)
        if combat in COMBAT_LEVELS:
            classified_tags.add(COMBAT_TAG)
        if game.get("galgame_relevance") == "core":
            classified_tags.add(GALGAME_TAG)
        if game.get("sim_management") == "core":
            classified_tags.add(SIM_TAG)
        if excluded_tags & classified_tags:
            continue
        if required_languages and not required_languages.issubset(_values(game, "languages")):
            continue
        if requirements.platform and requirements.platform not in _values(game, "platforms"):
            continue
        if requirements.play_mode and requirements.play_mode not in _values(game, "modes"):
            continue
        price = game.get("price_minor")
        if requirements.budget_minor is not None:
            if game.get("region") != requirements.region or game.get("currency") != requirements.currency:
                continue
            if not _valid_price(price) or price > requirements.budget_minor:
                continue
            if not game.get("edition") or not game.get("price_checked_at"):
                continue

        # A soft preference must be reflected by at least one tag on the game,
        # but only while no gameplay hard condition is doing the filtering:
        # "需要塔防" plus an older "喜欢探索" must still return tower defence.
        if (preferred_tags and not (required_tags or combat_filter or galgame_filter or sim_filter)
                and not (preferred_tags & tags)):
            continue

        score = 10 + 4 * len(preferred_tags & tags) - 6 * len(avoided_tags & tags)
        if combat_filter:
            score += 6 if combat == "core" else 2
        if galgame_filter:
            score += 8
        if sim_filter:
            strong = len({str(t).lower() for t in game.get("steam_tags", [])} & SIM_STRONG_TAGS)
            score += 8 + min(strong, 3) * 2
        ranked.append((score, appid, game))
        kinds.add(game.get("source_kind", "unknown"))

    ranked.sort(key=lambda item: (-item[0], item[1]))
    candidates = []
    for score, _, game in ranked[offset:offset + limit]:
        tags = _values(game, "tags")
        combat = game.get("combat", "none")
        preferred = sorted(preferred_tags & tags)
        avoided = sorted(avoided_tags & tags)
        reasons = list(shared_reasons)
        if combat_filter:
            reasons.append(COMBAT_LEVELS[combat])
        if galgame_filter:
            reasons.append(GALGAME_LABEL)
        if sim_filter:
            reasons.append(SIM_LABEL)
        if preferred:
            reasons.append("偏好匹配：" + "、".join(preferred))
        if avoided:
            reasons.append("需留意：包含" + "、".join(avoided))
        if requirements.budget_minor is not None:
            reasons.append("目录中的同地区价格在单款预算内；价格时间见快照")
        candidate = deepcopy(game if include_reviews else {
            name: value for name, value in game.items() if name != "reviews"
        })
        candidate.update(score=score, match_reasons=reasons)
        if combat_filter:
            candidate["combat_label"] = COMBAT_LEVELS[combat]
        if galgame_filter:
            candidate["galgame_label"] = GALGAME_LABEL
        if sim_filter:
            candidate["sim_label"] = SIM_LABEL
        candidates.append(candidate)

    status = "demo" if kinds <= {"demo"} else "catalogue"
    return ToolResult(True, candidates, "local_catalogue", queried_at, status=status, total_matches=len(ranked))
