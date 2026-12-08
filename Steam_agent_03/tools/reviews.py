"""Retrieve original review evidence without inventing review claims."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from typing import Any

from schemas import ToolResult
from .search import load_games


def get_review_evidence(
    appids: list[int],
    concerns: list[str],
    games: list[dict[str, Any]] | None = None,
) -> ToolResult:
    """Return up to two source-backed records per game, ranked by concern relevance.

    This is a deterministic evidence retriever, not an aspect extraction model.
    The small demo catalogue already contains manually assigned aspect tags.
    """
    queried_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        catalogue = load_games() if games is None else games
    except (OSError, ValueError) as exc:
        return ToolResult(False, [], "local_reviews", queried_at, str(exc), "error")
    requested = set(appids)
    evidence = []
    for game in catalogue:
        if game["appid"] not in requested:
            continue
        ranked = []
        for review in game.get("reviews", []):
            if not review.get("evidence_id") or not review.get("text") or not review.get("source"):
                continue
            aspects = set(review.get("aspects", [])) if concerns else set()
            relevance = sum(concern in aspects or concern in review["text"] for concern in concerns)
            ranked.append((relevance, review))
        # When source reviews match equally well, prefer a substantive excerpt
        # over reactions such as a single word. Preserve legacy demo ordering.
        is_snapshot = game.get("source_kind") == "snapshot"
        ranked.sort(key=lambda pair: (
            -pair[0],
            -min(len(pair[1]["text"].strip()), 120) if is_snapshot else 0,
            pair[1]["evidence_id"],
        ))
        for relevance, review in ranked[:2]:
            record = deepcopy(review)
            record["appid"] = game["appid"]
            record["source_kind"] = review.get("source_kind", game.get("source_kind", "unknown"))
            record["concern_match"] = relevance > 0
            evidence.append(record)
    status = "demo" if all(item["source_kind"] == "demo" for item in evidence) else "evidence"
    return ToolResult(True, evidence, "local_reviews", queried_at, status=status)
