"""Enumerate affordable one/two-game bundles using integer minor units."""

from __future__ import annotations

from datetime import datetime, timezone
from itertools import combinations
from typing import Any

from schemas import ToolResult


def plan_purchase_bundle(
    candidates: list[dict[str, Any]],
    prices: list[dict[str, Any]],
    budget_minor: int | None,
    max_items: int = 2,
) -> ToolResult:
    """Compute bundles; missing, mixed-market or mismatched-edition prices fail closed."""
    queried_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if budget_minor is not None and (type(budget_minor) is not int or budget_minor < 0):
        return ToolResult(False, [], "python_budget", queried_at, "预算必须为非负整数分或空值。", "error")
    if type(max_items) is not int or not 1 <= max_items <= 2:
        return ToolResult(False, [], "python_budget", queried_at, "初版只支持购买一款或两款游戏。", "error")
    if budget_minor is None:
        return ToolResult(True, [], "python_budget", queried_at, status="needs_budget")

    price_index: dict[int, dict[str, Any]] = {}
    ambiguous_ids: set[int] = set()
    for snapshot in prices:
        appid = snapshot.get("appid")
        if appid in price_index:
            ambiguous_ids.add(appid)
        else:
            price_index[appid] = snapshot
    eligible: list[tuple[dict[str, Any], dict[str, Any]]] = []
    seen: set[int] = set()
    for candidate in candidates:
        appid = candidate.get("appid")
        snapshot = price_index.get(appid)
        if appid in seen or appid in ambiguous_ids or snapshot is None:
            continue
        seen.add(appid)
        amount = snapshot.get("price_minor")
        if not snapshot.get("available", False) or type(amount) is not int or amount < 0:
            continue
        if not snapshot.get("price_checked_at") or not snapshot.get("currency") or not snapshot.get("region"):
            continue
        if not snapshot.get("edition") or snapshot["edition"] != candidate.get("edition"):
            continue
        if snapshot["currency"] != candidate.get("currency") or snapshot["region"] != candidate.get("region"):
            continue
        if amount <= budget_minor:
            eligible.append((candidate, snapshot))

    bundles = []
    for size in range(1, min(max_items, len(eligible)) + 1):
        for items in combinations(eligible, size):
            markets = {(price["region"], price["currency"]) for _, price in items}
            if len(markets) != 1:
                continue
            total = sum(price["price_minor"] for _, price in items)
            if total > budget_minor:
                continue
            tag_sets = [set(game.get("tags", [])) for game, _ in items]
            diversity = len(tag_sets[0] ^ tag_sets[1]) if len(tag_sets) == 2 else 0
            score = sum(float(game.get("score", 0)) for game, _ in items) + diversity * 0.25
            region, currency = next(iter(markets))
            kinds = {price.get("source_kind", "unknown") for _, price in items}
            bundles.append({
                "appids": [game["appid"] for game, _ in items],
                "names": [game["name"] for game, _ in items],
                "total_minor": total,
                "remaining_minor": budget_minor - total,
                "score": score,
                "currency": currency,
                "region": region,
                "source_kind": "demo" if kinds == {"demo"} else "snapshot",
                "price_checked_at": [price["price_checked_at"] for _, price in items],
            })
    bundles.sort(key=lambda bundle: (-bundle["score"], bundle["total_minor"], bundle["appids"]))
    status = "demo" if all(bundle["source_kind"] == "demo" for bundle in bundles) else "computed"
    return ToolResult(True, bundles, "python_budget", queried_at, status=status)
