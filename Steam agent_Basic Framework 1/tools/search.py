"""Game catalogue loading, strict filtering and an explainable first ranker.

The local catalogue is deliberately fictional. Replace ``load_games`` with a
verified data provider while keeping the game dictionary contract unchanged.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from schemas import Requirements, ToolResult


CATALOGUE_PATH = Path(__file__).resolve().parents[1] / "data" / "demo_games.json"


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
) -> ToolResult:
    """Filter every hard condition before ranking preferences.

    Unknown hard-condition fields cannot count as a match. When a budget is
    given, a missing or wrong-region price cannot establish affordability.
    """
    queried_at = _now()
    if type(limit) is not int or limit < 1:
        return ToolResult(False, [], "catalogue", queried_at, "候选数量必须为正整数。", "error")
    try:
        catalogue = load_games() if games is None else games
    except (OSError, ValueError) as exc:
        return ToolResult(False, [], "catalogue", queried_at, str(exc), "error")

    required_tags = set(requirements.required_tags)
    excluded_tags = set(requirements.excluded_tags)
    required_languages = set(requirements.required_languages)
    preferred_tags = set(requirements.preferred_tags)
    avoided_tags = set(requirements.avoided_tags)
    owned_appids = set(requirements.owned_appids)
    shared_reasons = []
    if requirements.required_languages:
        shared_reasons.append("支持" + "、".join(requirements.required_languages))
    if requirements.play_mode:
        shared_reasons.append("支持单机" if requirements.play_mode == "singleplayer" else "支持联机")
    if requirements.required_tags:
        shared_reasons.append("符合类型：" + "、".join(requirements.required_tags))

    ranked: list[tuple[int, int, dict[str, Any]]] = []
    kinds = set()
    for game in catalogue:
        appid = game.get("appid")
        if type(appid) is not int or appid in owned_appids:
            continue
        tags = _values(game, "tags")
        if not required_tags.issubset(tags):
            continue
        if excluded_tags and not isinstance(game.get("tags"), list):
            continue
        if excluded_tags & tags:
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

        score = 10 + 4 * len(preferred_tags & tags) - 6 * len(avoided_tags & tags)
        ranked.append((score, appid, game))
        kinds.add(game.get("source_kind", "unknown"))

    ranked.sort(key=lambda item: (-item[0], item[1]))
    candidates = []
    for score, _, game in ranked[:limit]:
        tags = _values(game, "tags")
        preferred = sorted(preferred_tags & tags)
        avoided = sorted(avoided_tags & tags)
        reasons = list(shared_reasons)
        if preferred:
            reasons.append("偏好匹配：" + "、".join(preferred))
        if avoided:
            reasons.append("需留意：包含" + "、".join(avoided))
        if requirements.budget_minor is not None:
            reasons.append("目录中的同地区价格在单款预算内；价格时间见快照")
        candidate = deepcopy(game)
        candidate.update(score=score, match_reasons=reasons)
        candidates.append(candidate)

    status = "demo" if kinds <= {"demo"} else "catalogue"
    return ToolResult(True, candidates, "local_catalogue", queried_at, status=status)
