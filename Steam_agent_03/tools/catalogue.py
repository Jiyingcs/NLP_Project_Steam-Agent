"""Adapt the delivered real Steam snapshots to the recommendation tool schema."""

from __future__ import annotations

import csv
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from html import unescape
import json
from pathlib import Path
import re

from config import ROOT_DIR
from . import dataset500, test100
from .catalog_adapter import SAMPLE_LAYER_MAP, classify_test100_game, split_pipe
from .knowledge import LIVE, PACK1, REVIEWS


GAME_FILE = LIVE / "games.csv"
DETAIL_CACHE = PACK1 / "validation/live-cache"
TAG_ALIASES = {
    "动作": {"action"},
    "策略": {"strategy"},
    "塔防": {"tower defense"},
    "解谜": {"puzzle"},
    "剧情": {"story rich", "interactive fiction"},
    "探索": {"open world", "exploration"},
    "经营": {"management", "farming sim", "city builder", "colony sim"},
    "合作": {"co-op", "online co-op", "local co-op", "合作", "在线合作", "线上合作", "本地合作"},
    "像素风": {"pixel graphics"},
    "慢节奏": {"relaxing"},
}


def _detail_paths(root: Path) -> list[Path]:
    return sorted((root / DETAIL_CACHE).glob("[0-9a-f][0-9a-f]/*.json"))


def package_fingerprint(root: Path = ROOT_DIR, *, combined: bool = False) -> tuple:
    """Invalidate the UI's cached catalogue when a delivery changes."""
    entries = []
    database = root / test100.DATABASE
    paths = (database,) if test100.is_imported(root) else (database, root / GAME_FILE, root / REVIEWS, *_detail_paths(root))
    if combined:
        paths = (root / dataset500.DATABASE, *paths)
    for path in paths:
        try:
            info = path.stat()
            entries.append((str(path), info.st_mtime_ns, info.st_size, info.st_ino))
        except OSError:
            entries.append((str(path), None))
    return tuple(entries)


def _read_csv(root: Path, path: Path, fields: set[str]) -> list[dict]:
    with (root / path).open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if not fields.issubset(reader.fieldnames or ()):
            raise ValueError(f"数据包字段缺失：{path.as_posix()}")
        return list(reader)


def _details(root: Path, appids: set[str]) -> dict:
    """Use only appdetails envelopes for games in the exported catalogue."""
    result = {}
    for path in _detail_paths(root):
        # Cache files are supplementary. Missing details leave platform and
        # extra language constraints unknown for the affected game.
        try:
            body = json.loads(path.read_text(encoding="utf-8-sig"))
        except (ValueError, OSError):
            continue
        if not isinstance(body, dict):
            continue
        for appid in appids.intersection(body):
            envelope = body[appid]
            if not isinstance(envelope, dict) or envelope.get("success") is not True:
                continue
            data = envelope.get("data")
            if isinstance(data, dict) and str(data.get("steam_appid")) == appid:
                result[appid] = data, path.relative_to(root).as_posix()
    return result


def _price_minor(value: str | None) -> int | None:
    try:
        cents = Decimal(value or "") * 100
        if cents.is_finite() and cents >= 0 and cents == cents.to_integral_value():
            return int(cents)
    except InvalidOperation:
        pass
    return None


def _discount_percent(value: str | None) -> int | None:
    """Steam's whole-number percentage; missing or invalid is not zero."""
    try:
        percent = Decimal(value or "")
        if percent.is_finite() and 0 <= percent <= 100 and percent == percent.to_integral_value():
            return int(percent)
    except InvalidOperation:
        pass
    return None


def _optional_bool(value: str | None) -> bool | None:
    return {"true": True, "false": False, "1": True, "0": False}.get((value or "").strip().casefold())


def _review_groups(root: Path, appids: set[str]) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = {}
    seen = set()
    fields = {"appid", "review_id", "review_text", "created_at", "voted_up", "language"}
    for row in _read_csv(root, REVIEWS, fields):
        appid, review_id = row["appid"], row["review_id"]
        text = (row["review_text"] or "").strip()
        if appid not in appids or not review_id or not text or (appid, review_id) in seen:
            continue
        try:
            created = datetime.fromtimestamp(int(row["created_at"]), tz=timezone.utc).isoformat()
        except (ValueError, TypeError, OSError, OverflowError):
            continue
        seen.add((appid, review_id))
        # The delivered CSV prefixes formula-like review text with an apostrophe.
        if text.startswith("'") and text[1:].lstrip().startswith(("=", "+", "-", "@")):
            text = text[1:]
        groups.setdefault(appid, []).append({
            "evidence_id": review_id,
            "text": text,
            "created_at": created,
            "source": f"{REVIEWS.as_posix()}#review_id={review_id}",
            "source_kind": "snapshot",
            "language": row["language"],
            "voted_up": {"true": True, "false": False}.get((row["voted_up"] or "").casefold()),
            "aspects": [],
        })
    return groups


def _game_metadata(detail: dict, categories: set[str], tags: list[str], has_schinese: bool) -> dict:
    platforms = detail.get("platforms") or {}
    enabled = [key for key in ("windows", "mac", "linux") if isinstance(platforms, dict) and platforms.get(key) is True]
    language_html = detail.get("supported_languages") or ""
    listed = {label.strip().strip("*").strip().casefold() for label in
              unescape(re.sub(r"<[^>]+>", "", language_html)).split(",")}
    languages = []
    if has_schinese or listed & {"简体中文", "simplified chinese"}:
        languages.append("简体中文")
    if listed & {"英语", "英文", "english"}:
        languages.append("英语")
    modes = []
    if categories & {"单人", "单机", "Single-player"}:
        modes.append("singleplayer")
    if categories & {"多人", "联机", "合作", "线上合作", "在线合作", "本地合作", "局域网合作",
                     "同屏/分屏合作", "大型多人在线", "线上玩家对战", "Multi-player", "Co-op",
                     "Online Co-op", "Local Co-op"}:
        modes.append("multiplayer")
    tags = list(dict.fromkeys(tag for tag in tags if tag))
    terms = {tag.casefold() for tag in tags} | {label.casefold() for label in categories}
    tags.extend(label for label, aliases in TAG_ALIASES.items() if terms & aliases and label not in tags)
    return {"languages": languages, "platforms": enabled, "modes": modes, "tags": tags}


_DELIVERY_LAYERS = {layer.casefold(): layer for layer in SAMPLE_LAYER_MAP}
_DELIVERY_LAYERS.update({
    "deckbuilding": "Deckbuilder", "deck building": "Deckbuilder", "deck builder": "Deckbuilder",
    "roguelike deckbuilder": "Deckbuilder", "soulslike": "Souls-like",
    "tower defence": "Tower Defense", "fps": "Shooter",
})


def _imported_games(documents: list[dict]) -> list[dict]:
    games = []
    for document in documents:
        game, details = document["game"], document["store_details"]
        source = document["source"]
        categories = {item["description"] for item in details.get("categories", [])}
        genres, raw_tags = split_pipe(game.get("genres")), split_pipe(game.get("tags"))
        metadata = _game_metadata(details, categories, genres + raw_tags, game.get("has_schinese") is True)
        source_layer = game.get("sample_layer") or ""
        layers = []
        if "detail_fetched_at" in game:
            layers = sorted({_DELIVERY_LAYERS[tag.casefold()] for tag in raw_tags
                             if tag.casefold() in _DELIVERY_LAYERS},
                            key=lambda layer: (layer in {"Action", "Adventure", "Indie", "RPG", "Strategy"},
                                               layer))
        layer = source_layer or (layers[0] if layers else "")
        classification = classify_test100_game(raw_tags, genres, layer, game.get("description") or "")
        classification["sample_layer"] = source_layer
        additional_labels = [SAMPLE_LAYER_MAP[item][1] for item in layers]
        classification["tags"] = list(dict.fromkeys(metadata["tags"] + classification["tags"] + additional_labels))
        is_free = game.get("is_free")
        currency = game.get("currency") or ("CNY" if is_free is True else None)
        price = game.get("price")
        overview = details.get("price_overview") or {}
        original = overview.get("initial") if overview.get("currency") == currency else None
        if original is None and currency and currency == game.get("currency"):
            original = game.get("original_price")
        games.append({
            "appid": game["appid"], "name": game["name"], "description": game.get("description", ""),
            **metadata, **classification,
            "header_image": game.get("header_image"), "release_date": game.get("release_date"),
            "developers": details.get("developers") or [], "publishers": details.get("publishers") or [],
            "store_url": f"https://store.steampowered.com/app/{game['appid']}/",
            "price_minor": price if type(price) is int and price >= 0 else None,
            "price_initial_minor": original if type(original) is int and original >= 0 else None,
            "discount_pct": game.get("discount_pct"), "is_free": is_free,
            "region": "CN", "currency": currency, "edition": "Steam 商店记录",
            "price_checked_at": game.get("fetched_at"), "source_kind": "snapshot",
            "source": source, "price_source": source, "capability_source": source,
        })
    return games


def test100_review_games(
    appids: list[int], root: Path = ROOT_DIR, *, combined: bool = False,
) -> list[dict]:
    groups = {appid: [] for appid in appids}
    rows = dataset500.review_documents(appids, root, combined=True) if combined else test100.review_documents(appids, root)
    for row in rows:
        if not row["review_text"].strip():
            continue
        stamp = row.get("created_at")
        created = datetime.fromtimestamp(stamp, tz=timezone.utc).isoformat() if type(stamp) is int else None
        groups[row["appid"]].append({
            "evidence_id": row["review_id"], "text": row["review_text"], "created_at": created,
            "source": row["source"], "source_kind": "snapshot", "language": row["language"],
            "voted_up": row.get("voted_up"), "aspects": [],
        })
    return [{"appid": appid, "source_kind": "snapshot", "reviews": reviews} for appid, reviews in groups.items()]


def load_package_games(root: Path = ROOT_DIR, *, combined: bool = False) -> list[dict]:
    """Load the selected snapshots, keeping older packages usable on their own."""
    if combined and dataset500.is_imported(root):
        return _imported_games(dataset500.game_documents(root, combined=True))
    if test100.is_imported(root):
        return _imported_games(test100.game_documents(root))
    fields = {"appid", "name", "type", "price_cny", "fetched_at", "has_schinese",
              "categories", "tag_names", "genres", "short_description"}
    rows = [row for row in _read_csv(root, GAME_FILE, fields) if row["type"] == "game"]
    appids = {row["appid"] for row in rows}
    if not rows or len(rows) != len(appids) or any(
        not appid or not appid.isascii() or not appid.isdecimal() or int(appid) <= 0 for appid in appids
    ):
        raise ValueError("第一包游戏表需要有效且不重复的 Steam AppID。")
    details = _details(root, appids)
    review_groups = _review_groups(root, appids)
    result = []
    for row in rows:
        appid = row["appid"]
        if not row["name"] or not row["name"].strip():
            raise ValueError(f"第一包游戏表缺少游戏名称，AppID {appid}。")
        source = f"{GAME_FILE.as_posix()}#appid={appid}"
        detail, capability_source = details.get(appid, ({}, None))

        categories = set((row["categories"] or "").split("|"))
        tags = (row["genres"] or "").split("|") + (row["tag_names"] or "").split("|")
        result.append({
            "appid": int(appid), "name": row["name"].strip(), "description": row["short_description"] or "",
            **_game_metadata(detail, categories, tags, _optional_bool(row["has_schinese"]) is True),
            "price_minor": _price_minor(row["price_cny"]), "region": "CN", "currency": "CNY",
            "price_initial_minor": _price_minor(row.get("price_initial_cny")),
            "discount_pct": _discount_percent(row.get("discount_pct")),
            "is_free": _optional_bool(row.get("is_free")),
            "edition": "Steam 商店记录", "price_checked_at": row["fetched_at"] or None,
            "source": source, "price_source": source, "source_kind": "snapshot",
            "capability_source": capability_source, "reviews": review_groups.get(appid, []),
        })
    return result
