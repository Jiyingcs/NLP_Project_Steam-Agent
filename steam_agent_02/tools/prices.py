"""Look up regional price snapshots in the selected catalogue."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from schemas import ToolResult
from .search import load_games


PRICE_SNAPSHOT_FIELDS = ("price_initial_minor", "discount_pct", "is_free")


def _price_metadata(game: dict[str, Any]) -> dict[str, int | bool | None]:
    """Normalize optional metadata without inferring missing values from price."""
    values: dict[str, int | bool | None] = {}
    for name in PRICE_SNAPSHOT_FIELDS:
        value = game.get(name)
        if name == "price_initial_minor" and value is None:
            value = game.get("initial_price_minor")
        if name == "is_free":
            values[name] = value if type(value) is bool else None
        elif type(value) is int and value >= 0 and (name != "discount_pct" or value <= 100):
            values[name] = value
        else:
            values[name] = None
    return values


def get_prices(
    appids: list[int],
    region: str = "CN",
    currency: str = "CNY",
    games: list[dict[str, Any]] | None = None,
) -> ToolResult:
    """Return one snapshot per requested ID, explicitly flagging unavailable data.

    A future live provider must supply edition, region, currency and capture time
    along with an integer price. This adapter never calls Steam or refreshes the
    stored price time, and does not relabel cached/demo data as a live query.
    """
    queried_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        catalogue = load_games() if games is None else games
    except (OSError, ValueError) as exc:
        return ToolResult(False, [], "local_price_snapshot", queried_at, str(exc), "error")
    requested_appids = dict.fromkeys(appids)
    # A query usually requests only the few search results, not the whole store.
    # Keep the last matching record, matching the previous catalogue index rule.
    index = {game["appid"]: game for game in catalogue if game["appid"] in requested_appids}
    snapshots = []
    for appid in requested_appids:
        game = index.get(appid)
        if game is None:
            snapshots.append({
                "appid": appid,
                "name": "未知游戏",
                "edition": None,
                "region": region,
                "currency": currency,
                "price_minor": None,
                **dict.fromkeys(PRICE_SNAPSHOT_FIELDS),
                "price_checked_at": None,
                "source": "local_price_snapshot",
                "source_kind": "unknown",
                "status": "unavailable",
                "available": False,
                "error": "目录中不存在此游戏。",
            })
            continue
        price = game.get("price_minor")
        same_market = game.get("region") == region and game.get("currency") == currency
        available = (
            same_market
            and type(price) is int
            and price >= 0
            and bool(game.get("edition"))
            and bool(game.get("price_checked_at"))
        )
        snapshots.append({
            "appid": appid,
            "name": game["name"],
            "edition": game.get("edition"),
            "region": game.get("region"),
            "currency": game.get("currency"),
            "price_minor": price if available else None,
            **_price_metadata(game),
            "price_checked_at": game.get("price_checked_at"),
            "source": game.get("price_source", "data/demo_games.json"),
            "source_kind": game.get("source_kind", "unknown"),
            "status": game.get("source_kind", "unknown") if available else "unavailable",
            "available": available,
            "error": None if available else "指定地区/币种的完整价格快照不可用。",
        })
    status = "demo" if all(item["source_kind"] == "demo" for item in snapshots) else "snapshot"
    return ToolResult(True, snapshots, "local_price_snapshot", queried_at, status=status)
