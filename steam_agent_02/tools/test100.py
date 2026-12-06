"""Import the four Steam test100 archives into a read-only runtime database."""

from __future__ import annotations

from collections.abc import Iterable
from contextlib import closing
import csv
from hashlib import sha256
import io
import json
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile, ZipFile

from config import ROOT_DIR


DATABASE = Path("data/steam_test100.sqlite3")
ARCHIVES = tuple(f"Steam真实100游戏_第{part}包.zip" for part in range(1, 5))
PREFIX = "steam-test100/"


def is_imported(root: Path = ROOT_DIR) -> bool:
    return (root / DATABASE).is_file()


def _connection(root: Path):
    return closing(sqlite3.connect((root / DATABASE).resolve().as_uri() + "?mode=ro", uri=True))


def _verified_file(zip_file: ZipFile, manifest: dict, name: str) -> bytes:
    data = zip_file.read(PREFIX + name)
    if sha256(data).hexdigest() != manifest.get(name):
        raise ValueError(f"文件校验失败：{name}")
    return data


def _json(data: bytes) -> dict:
    result = json.loads(data.decode("utf-8-sig"))
    if not isinstance(result, dict):
        raise ValueError("数据包中的 JSON 记录必须是对象。")
    return result


def _load_archives(connection: sqlite3.Connection, root: Path) -> tuple[int, int]:
    expected_ids: set[int] = set()
    seen_ids: set[int] = set()
    review_count = 0
    games_with_reviews = 0
    common_files: tuple[bytes, bytes] | None = None
    for part, archive in enumerate(ARCHIVES, 1):
        with ZipFile(root / archive) as zipped:
            manifest = _json(zipped.read(f"{PREFIX}PART_{part}_MANIFEST.json"))
            index = _verified_file(zipped, manifest, "games.csv")
            report = _verified_file(zipped, manifest, "quality_report.json")
            if common_files is None:
                common_files = index, report
                rows = list(csv.DictReader(io.StringIO(index.decode("utf-8-sig"))))
                expected_ids = {int(row["appid"]) for row in rows}
                if len(rows) != 100 or len(expected_ids) != len(rows):
                    raise ValueError("总索引应包含 100 个不重复的 AppID。")
            elif common_files != (index, report):
                raise ValueError(f"第 {part} 包的总索引或报告与第 1 包不一致。")

            members = [name for name in manifest if re.fullmatch(r"games/[0-9]+/game\.json", name)]
            if len(members) != 25:
                raise ValueError(f"第 {part} 包应包含 25 个游戏详情文件。")
            for member in sorted(members):
                appid = int(member.split("/")[1])
                document = _json(_verified_file(zipped, manifest, member))
                game, details = document["game"], document["store_details"]
                if (appid not in expected_ids or appid in seen_ids or game["appid"] != appid
                        or details["steam_appid"] != appid or details["type"] != "game"
                        or not isinstance(game["name"], str) or not game["name"].strip()
                        or game["price_unit"] != "minor_currency_unit"):
                    raise ValueError(f"游戏详情与索引不一致：AppID {appid}")
                seen_ids.add(appid)
                connection.execute("INSERT INTO games VALUES (?, ?, ?)", (
                    appid, json.dumps(document, ensure_ascii=False), f"{archive}!/{PREFIX}{member}",
                ))

                review_member = f"games/{appid}/reviews.jsonl"
                reviews = [_json(line) for line in _verified_file(zipped, manifest, review_member).splitlines() if line.strip()]
                if len(reviews) != game["review_count_collected"] or len(reviews) > 200:
                    raise ValueError(f"评论数量与索引不一致：AppID {appid}")
                for review in reviews:
                    review_id = review["review_id"]
                    if (review["appid"] != appid or not isinstance(review_id, str) or not review_id
                            or review["language"] != "schinese" or not isinstance(review["review_text"], str)):
                        raise ValueError(f"评论字段无效：AppID {appid}")
                    connection.execute("INSERT INTO reviews VALUES (?, ?, ?)", (
                        review_id, appid, json.dumps(review, ensure_ascii=False),
                    ))
                review_count += len(reviews)
                games_with_reviews += bool(reviews)

    quality = _json(report)
    if (seen_ids != expected_ids or len(seen_ids) != quality["games"]
            or review_count != quality["reviews"] or games_with_reviews != quality["games_with_reviews"]):
        raise ValueError("导入结果与数据包质量报告不一致。")
    return len(seen_ids), review_count


def import_test100(root: Path = ROOT_DIR) -> tuple[int, int]:
    """Build and validate a replacement database before publishing it."""
    destination = root / DATABASE
    destination.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=destination.parent, prefix=".steam-test100-", suffix=".sqlite3", delete=False) as file:
        staging = Path(file.name)
    try:
        with closing(sqlite3.connect(staging)) as connection, connection:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.executescript("""
                CREATE TABLE games (appid INTEGER PRIMARY KEY, payload TEXT NOT NULL, source TEXT NOT NULL);
                CREATE TABLE reviews (review_id TEXT PRIMARY KEY, appid INTEGER NOT NULL REFERENCES games(appid),
                                      payload TEXT NOT NULL);
                CREATE INDEX reviews_appid ON reviews(appid);
            """)
            counts = _load_archives(connection, root)
        staging.replace(destination)
        return counts
    finally:
        staging.unlink(missing_ok=True)


def dataset_counts(root: Path = ROOT_DIR) -> tuple[int, int]:
    with _connection(root) as connection:
        games, reviews = connection.execute(
            "SELECT (SELECT COUNT(*) FROM games), (SELECT COUNT(*) FROM reviews)"
        ).fetchone()
    return games, reviews


def game_documents(root: Path = ROOT_DIR) -> list[dict]:
    with _connection(root) as connection:
        return [
            dict(json.loads(payload), source=source)
            for payload, source in connection.execute("SELECT payload, source FROM games ORDER BY appid")
        ]


def review_documents(appids: Iterable[int | str], root: Path = ROOT_DIR) -> list[dict]:
    ids = tuple(dict.fromkeys(int(appid) for appid in appids))
    if not ids:
        return []
    with _connection(root) as connection:
        rows = connection.execute(
            f"SELECT r.payload, g.source, r.review_id FROM reviews r JOIN games g ON g.appid=r.appid "
            f"WHERE r.appid IN ({','.join('?' for _ in ids)}) ORDER BY r.appid, r.review_id", ids,
        )
        return [
            dict(json.loads(payload), source=f"{source.rsplit('/', 1)[0]}/reviews.jsonl#review_id={review_id}")
            for payload, source, review_id in rows
        ]


if __name__ == "__main__":
    try:
        games, reviews = import_test100()
    except (OSError, BadZipFile, KeyError, TypeError, ValueError, sqlite3.Error) as error:
        raise SystemExit(f"导入失败：{error}") from None
    print(f"已写入 {ROOT_DIR / DATABASE}，共 {games} 款游戏、{reviews:,} 条评论。")
