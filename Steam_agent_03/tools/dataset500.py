"""Import the 500-game delivery and combine its records with the earlier catalogue."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
import sqlite3
from zipfile import BadZipFile

from config import ROOT_DIR
from . import test100


DATABASE = Path("data/steam_dataset500.sqlite3")
ARCHIVES = tuple(f"Steam500游戏数据_第{part:02}包.zip" for part in range(1, 5))
PREFIX = "steam-dataset500/"


def is_imported(root: Path = ROOT_DIR) -> bool:
    return (root / DATABASE).is_file()


def _prepare_document(document: dict, appid: int) -> None:
    game = document["game"]
    price = game["price"]
    if price is not None and (type(price) is not int or price < 0):
        raise ValueError(f"无效的采集价格：AppID {appid}")
    if price == 0 and not (game["is_free"] is True or game["currency"]):
        raise ValueError(f"零价记录缺少币种或免费标记：AppID {appid}")

    # Keep the raw snapshot fields and expose the names used by the Agent.
    game["fetched_at"] = game["detail_fetched_at"]
    document["api_query_summary"] = document["review_query_summary"]
    document["total_matching"] = document["review_total_matching"]


def import_dataset(root: Path = ROOT_DIR) -> tuple[int, int]:
    return test100._write_database(root / DATABASE, lambda connection: test100._load_archives(
        connection, root, archives=ARCHIVES, prefix=PREFIX, games_per_part=125,
        part_width=2, has_shortlist=True, prepare_document=_prepare_document,
    ))


def dataset_counts(root: Path = ROOT_DIR, *, combined: bool = False) -> tuple[int, int]:
    if not combined or not test100.is_imported(root):
        return test100.dataset_counts(root, database=DATABASE)
    with test100._connection(root, DATABASE) as connection:
        earlier = (root / test100.DATABASE).resolve().as_uri() + "?mode=ro"
        connection.execute("ATTACH DATABASE ? AS earlier", (earlier,))
        return connection.execute("""
            SELECT
                (SELECT count(*) FROM (SELECT appid FROM games UNION SELECT appid FROM earlier.games)),
                (SELECT count(*) FROM (SELECT review_id FROM reviews UNION SELECT review_id FROM earlier.reviews))
        """).fetchone()


def game_documents(root: Path = ROOT_DIR, *, combined: bool = False) -> list[dict]:
    latest = test100.game_documents(root, database=DATABASE)
    if not combined or not test100.is_imported(root):
        return latest
    earlier = {doc["game"]["appid"]: doc for doc in test100.game_documents(root)}
    for document in latest:
        appid = document["game"]["appid"]
        previous = earlier.get(appid)
        if previous and previous["game"].get("sample_layer"):
            document["game"]["sample_layer"] = previous["game"]["sample_layer"]
        earlier[appid] = document
    return [earlier[appid] for appid in sorted(earlier)]


def review_documents(
    appids: Iterable[int | str], root: Path = ROOT_DIR, *, combined: bool = False,
) -> list[dict]:
    ids = tuple(appids)
    latest = test100.review_documents(ids, root, database=DATABASE)
    if not combined or not test100.is_imported(root):
        return latest
    earlier = {row["review_id"]: row for row in test100.review_documents(ids, root)}
    earlier.update((row["review_id"], row) for row in latest)
    return list(earlier.values())


if __name__ == "__main__":
    try:
        games, reviews = import_dataset()
    except (OSError, BadZipFile, KeyError, TypeError, ValueError, sqlite3.Error) as error:
        raise SystemExit(f"导入失败：{error}") from None
    print(f"已写入 {ROOT_DIR / DATABASE}，共 {games} 款游戏、{reviews:,} 条评论。")
