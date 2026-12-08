"""Read-only retrieval over the two unpacked Steam data deliveries."""

from __future__ import annotations

import ast
from collections import Counter
import csv
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from html import unescape
import json
from math import log
import re
import sqlite3
from pathlib import Path

from config import ROOT_DIR
from . import dataset500


PACK1 = Path("Steam项目_第1包_代码文档与备份/steam-rec-data")
PACK2 = Path("Steam项目_第2包_数据与评论/steam-rec-data/data")
LIVE = PACK1 / "validation/live-data/smoke"
REVIEWS = PACK2 / "player-reviews/570-schinese/reviews.csv"
ALIASES = {
    "570": ("dota", "刀塔"),
    "227300": ("欧卡2", "欧洲卡车模拟", "欧洲卡车模拟器", "euro truck simulator"),
    "4435490": ("使命召唤", "现代战争4", "现代战争 4", "call of duty"),
    "413150": ("星露谷", "星露谷物语", "stardew valley"),
}
DATA_TERMS = re.compile(
    r"资料库|知识库|数据集|数据包|数据字典|第[一二三四1234]包|真实100|test100|评论采集|真实评论|玩家评论|好评率|"
    r"数据质量|数据来源|采集器|模拟数据|真实游戏|真实采集|抽样|快照|字段|"
    r"demo-(?:3|800)|v0\.1|sample game|review_\w+|game_stats|wilson_lower|bayes_ratio|"
    r"collect_reviews|\.py\b|欧洲卡车|刀塔|资料包", re.I
)
EXPLICIT = re.compile(r"^(?:查资料|资料问答|查询资料|问数据集|(?:根据|基于|查阅)(?:这[两个份]*)?(?:本地)?数据集)\s*[，,:：]?\s*")
TASK_COMMAND = re.compile(r"记住|记下|忘掉|忘记|清空|我的画像|查看画像|以后|长期|"
                          r"(?:我|这次|本次|移除|删除|取消).{0,5}(?:拥有|已买|喜欢|偏好)|预算改|取消预算|"
                          r"不要推荐|推荐.{0,6}游戏|推荐一[款个]|给我推荐|帮我推荐|帮我选|重新推荐")
RECOMMENDATION_REQUEST = re.compile(
    r"(?:^|[，,。])\s*(?:请)?只推荐|推荐\s*(?:[一二两三四五六七八九十几数]+|\d+)\s*[款个]|"
    r"(?:有没有|有没|有什么|有哪些|哪些).{0,50}?游戏.{0,8}?推荐(?:一下|以下|吗|呢)?(?=$|[\s，,。！？!?；;])|"
    r"(?:^|\b(?:can|could|would) you\s+(?:please\s+)?|\bplease\s+)"
    r"recommend\b[^.!?\n]{0,90}\b(?:steam|games?)\b",
    re.I,
)
REFERENCE = re.compile(r"^(?:那)?(?:它(?:们)?|这[个款些]|其中|上面|刚才|之前那)|第[一二三四五12345]款|"
                       r"^(?:还有|再说|那(?:价格|评论|口碑|配置|支持)|哪一款(?:支持|可以|能|的))")
REVIEW_WORD = re.compile(r"评论|玩家|差评|好评|口碑|评价|review", re.I)
QUESTION = re.compile(r"什么|哪些|哪[款个些一]|多少|几[款个条]|怎么|如何|为何|为什么|是否|有没有|能否|吗|[？?]|"
                      r"介绍|解释|讲讲|说说|列出|筛选|统计|比较|对比|查一下|查询|谁|排序|最大|最高|最低|最多|最少|最贵|最便宜|一共有")
DATASET_500 = re.compile(r"dataset500|500\s*(?:款|个)?\s*(?:游戏|数据集|数据包)|新(?:导入|下载|增)的?(?:游戏)?数据集", re.I)
DATASET_100 = re.compile(r"真实\s*100|新100|100\s*(?:款|个)\s*游戏|test100", re.I)
DOMAIN = re.compile(r"steam|游戏|库里|库中|数据|资料|第[一二三四1234]包|真实100|test100|评论|好评|差评|口碑|字段|采集|标签|快照|"
                    r"威尔逊|贝叶斯|评分|配置|单机|联机|平台|mac|windows|linux|折扣|免费|中文|英文|"
                    r"策略|动作|模拟|竞速|冒险|独立|解谜|塔防|角色扮演|卡牌|"
                    r"开发商|发行商|售价|发售|appid|ccu|wilson|bayes|dota|刀塔|欧卡|卡车|"
                    r"使命召唤|现代战争|euro truck|call of duty|sample game", re.I)
CONCEPTS = {"威尔逊下界": "wilson_lower", "威尔逊": "wilson_lower", "贝叶斯": "bayes_ratio",
            "好评率": "review_ratio", "评论趋势": "trend_delta", "游玩时长": "avg_playtime_forever"}
GENRES = {"策略": ("策略", "strategy"), "动作": ("动作", "action"), "模拟": ("模拟", "simulation"),
          "竞速": ("竞速", "racing"), "冒险": ("冒险", "adventure"), "独立": ("独立", "indie"),
          "解谜": ("解谜", "puzzle"), "塔防": ("塔防", "tower defense"),
          "角色扮演": ("角色扮演", "rpg"), "卡牌": ("卡牌", "card"), "像素风": ("像素风", "pixel")}
OLD_DATA = re.compile(r"旧(?:版|数据|包|样本)|旧.{0,5}[三3]款|原来.{0,5}[三3]款|"
                      r"以前.{0,5}[三3]款|[三3]款真实|真实[三3]款|smoke", re.I)


def _plain(value: object, limit: int = 400) -> str:
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]*>", " ", str(value or "")))).strip()[:limit]


@lru_cache(maxsize=2)
def _imported_metadata(root: Path, selection: str, fingerprint: tuple) -> dict:
    """Keep compact normalized facts, not the full HTML in every game document."""
    from . import test100
    database, source_kind, review_kind = {
        "test100": (test100.DATABASE, "真实100游戏采集快照", "真实100游戏评论样本"),
        "dataset500": (dataset500.DATABASE, "500 游戏采集快照", "500 游戏评论样本"),
        "combined": (dataset500.DATABASE, "Steam 合并采集快照", "Steam 合并评论样本"),
    }[selection]
    documents = (test100.game_documents(root) if selection == "test100" else
                 dataset500.game_documents(root, combined=selection == "combined"))
    games, stats, sources, capabilities = [], {}, {}, []
    for document in documents:
        if not isinstance(document, dict):
            raise ValueError("真实100游戏数据库存在非对象详情。")
        game, detail = document.get("game"), document.get("store_details")
        source = document.get("source")
        if not isinstance(game, dict) or not isinstance(detail, dict) or not isinstance(source, str) or not source:
            raise ValueError("真实100游戏详情缺少游戏、商店事实或来源。")
        appid, name = game.get("appid"), game.get("name")
        if type(appid) is not int or appid <= 0 or not isinstance(name, str) or not name.strip():
            raise ValueError("真实100游戏详情的AppID或名称无效。")
        if detail.get("steam_appid") != appid:
            raise ValueError("真实100游戏详情与商店AppID不一致。")
        appid = str(appid)
        if appid in sources:
            raise ValueError("真实100游戏数据库包含重复AppID。")
        overview = detail.get("price_overview")
        overview = overview if isinstance(overview, dict) else {}
        amount = game.get("price")
        currency = game.get("currency")
        if not currency and game.get("is_free") is True and type(amount) is int and amount == 0:
            currency = "CNY"
        valid_money = game.get("price_unit") == "minor_currency_unit" and type(amount) is int and amount >= 0
        categories = detail.get("categories")
        categories = categories if isinstance(categories, list) else []
        labels = [item.get("description", "") for item in categories if isinstance(item, dict) and isinstance(item.get("description"), str)]
        category_ids = {item.get("id") for item in categories if isinstance(item, dict) and type(item.get("id")) is int}
        for category_id, label in ((2, "单人"), (1, "多人"), (9, "合作")):
            if category_id in category_ids and label not in labels:
                labels.append(label)
        languages = detail.get("supported_languages")
        languages = _plain(languages, 700) if isinstance(languages, str) else ""
        chinese = game.get("has_schinese")
        if type(chinese) is not bool:
            chinese = "简体中文" in languages if languages else None
        developers = detail.get("developers")
        developers = "|".join(item for item in developers if isinstance(item, str)) if isinstance(developers, list) else ""
        original = overview.get("initial") if overview.get("currency") == currency else None
        if original is None and currency and currency == game.get("currency"):
            original = game.get("original_price")
        row = dict(appid=appid, name=name.strip(), price_cny=str(Decimal(amount)/100) if valid_money and currency == "CNY" else "",
                   price_minor=str(amount) if valid_money else "", price_unit=game.get("price_unit", ""), currency=currency or "",
                   price_initial_cny=str(Decimal(original)/100) if currency == "CNY" and type(original) is int and original >= 0 else "",
                   discount_pct=str(game["discount_pct"]) if type(game.get("discount_pct")) is int and 0 <= game["discount_pct"] <= 100 else "",
                   is_free=str(game["is_free"]) if type(game.get("is_free")) is bool else "",
                   has_schinese=str(chinese) if chinese is not None else "", supported_languages=languages,
                   genres=game.get("genres", "") if isinstance(game.get("genres"), str) else "",
                   tag_names=game.get("tags", "") if isinstance(game.get("tags"), str) else "",
                   categories="|".join(labels), short_description=_plain(game.get("description")),
                   developers=developers, release_date=game.get("release_date", ""), fetched_at=game.get("fetched_at", ""))
        sources[appid] = source
        games.append(row)
        summary = document.get("api_query_summary")
        summary = summary if isinstance(summary, dict) else {}
        total, positive, negative = (summary.get(key) for key in ("total_reviews", "total_positive", "total_negative"))
        exact = all(type(value) is int and value >= 0 for value in (total, positive, negative)) and positive + negative == total
        query = document.get("review_query")
        query = query if isinstance(query, dict) else {}
        stats[appid] = dict(appid=appid, review_total=str(total) if type(total) is int and total >= 0 else "",
                            review_positive=str(positive) if exact else "", review_negative=str(negative) if exact else "",
                            review_ratio=str(Decimal(positive)/total) if exact and total else "", review_ratio_estimated="False" if exact else "",
                            review_agg_level="exact" if exact else "unknown", review_agg_source="api_query_summary",
                            review_scope=json.dumps(query, ensure_ascii=False),
                            ts="" if "detail_fetched_at" in game else row["fetched_at"])
        facts = dict(appid=appid, platforms=detail.get("platforms") if isinstance(detail.get("platforms"), dict) else None)
        capabilities.append(dict(source=source + f"#appid={appid};appdetails", text=json.dumps(facts, ensure_ascii=False),
                                 source_kind=source_kind, appid=appid))
        for field in ("pc_requirements", "mac_requirements", "linux_requirements"):
            requirements = detail.get(field)
            if isinstance(requirements, dict) and requirements:
                fact = {"appid": appid, field: {key: _plain(value, 450) for key, value in requirements.items() if key in {"minimum", "recommended"} and isinstance(value, str)}}
                capabilities.append(dict(source=source + f"#appid={appid};{field}", text=json.dumps(fact, ensure_ascii=False),
                                         source_kind=source_kind, appid=appid))
    return dict(games=tuple(games), stats=stats, sources=sources, capabilities=tuple(capabilities),
                database=database, selection=selection, source_kind=source_kind, review_kind=review_kind)


def _imported(root: Path = ROOT_DIR, *, selection: str = "test100") -> dict | None:
    from . import test100
    database = root / (test100.DATABASE if selection == "test100" else dataset500.DATABASE)
    if not database.is_file():
        return None
    paths = [database]
    if selection == "combined" and test100.is_imported(root):
        paths.append(root / test100.DATABASE)
    try:
        infos = [path.stat() for path in paths]
        fingerprint = tuple((info.st_mtime_ns, info.st_size, info.st_ino) for info in infos)
        return _imported_metadata(root, selection, fingerprint)
    except (sqlite3.Error, KeyError, TypeError) as error:
        raise ValueError("游戏数据库内容无效，请重新导入。") from error


def _imported_names(message: str, *, combined: bool = False) -> bool:
    try:
        data = _imported(selection="combined" if combined else "test100")
    except (OSError, ValueError):
        return False
    return bool(data and any(_name_matches(row["name"], message) for row in data["games"]))


def _name_matches(name: str, query: str) -> bool:
    normalized = lambda text: re.sub(r"[\s®™《》()（）:：/／|]", "", text).casefold()
    title = normalized(name)
    if title and title in normalized(query):
        return True
    # A bilingual title's Chinese segment is still its recorded name, rather
    # than an invented synonym. Short two-character fragments are too broad.
    chinese = re.findall(r"[\u3400-\u9fff]{3,}", name)
    return any(part in query for part in chinese)


def _shopping_command(message: str) -> bool:
    # A question about an aggregate recommendation ratio is informational.
    text = message.replace("推荐率", "好评率")
    if re.match(r"^(?:(?:我(?:的)?|这次|本次)\s*)?预算\s*\d", text) and not re.search(
        r"有哪些|哪些|列出|筛选|数据|库里|资料|一共", text
    ):
        return True
    return bool(TASK_COMMAND.search(text) or RECOMMENDATION_REQUEST.search(text) or re.search(r"重新计算|取消.{0,5}(?:要求|限制)|"
                r"^(?:请)?(?:推荐|我想买|我想玩)|(?:预算|价格)(?:改|降|提高)|"
                r"帮我找|给我找|我想找|我想玩|我想买|我要买|想玩|来点|有(?:什么|没有)推荐|"
                r"^(?:我|这次|本次).{0,8}(?:喜欢|不喜欢|想要|不要)", text))


def conversational_reply(message: str, *, answer_unsupported: bool = True, combined: bool = False) -> str | None:
    """Answer navigation/smalltalk without creating shopping clarification state."""
    text = re.sub(r"[\s，,。.!！?？]+", "", message).casefold()
    if text in {"你好", "您好", "嗨", "hi", "hello", "早上好", "晚上好"}:
        return "你好！可以告诉我选购预算和偏好，也可以直接问本地资料中的游戏、价格快照、评论或数据字段。"
    if text in {"谢谢", "多谢", "谢谢你", "thanks", "thankyou"}:
        return "不客气。可以继续追问资料，或继续修改选购条件。"
    if text in {"帮助", "使用帮助", "你能做什么", "怎么用", "如何使用", "有什么功能"}:
        return "我可以按条件推荐游戏、调整预算、记住明确的长期偏好；也可以查询本地数据包、比较价格快照、检索评论和解释字段。直接提问即可，例如“欧卡2多少钱？”或“威尔逊下界有什么用？”"
    if text in {"你会中文吗", "可以说中文吗", "能用中文吗"}:
        return "可以，我会用中文回答。你可以直接说明选购需求，或询问本地游戏资料。"
    if (answer_unsupported and not _shopping_command(message) and re.search(r"[a-z\u3400-\u9fff]", message, re.I)
            and QUESTION.search(message) and not DOMAIN.search(message) and not _imported_names(message, combined=combined)
            and not any(alias in message.casefold() for aliases in ALIASES.values() for alias in aliases)):
        return "我主要帮助 Steam 游戏选购和本地项目资料问答；当前资料无法支持这个话题。可以询问具体游戏、价格、评论，或说明你的选购需求。"
    return None


def knowledge_query(message: str, previous: dict | None, history: list[dict], *, combined: bool = False) -> str | None:
    message = message.strip()
    if EXPLICIT.match(message):
        return EXPLICIT.sub("", message, count=1) or "数据集有什么"
    if _shopping_command(message):
        return None
    informational = bool(QUESTION.search(message) and DOMAIN.search(message))
    if re.search(r"预算.{0,8}\d", message) and not informational:
        return None
    prior_result = previous or {}
    is_followup = bool(REFERENCE.search(message) and QUESTION.search(message))
    if is_followup and (prior_result.get("intent") == "dataset_qa" or prior_result.get("candidates")):
        prior = prior_result.get("candidates") or prior_result.get("evidence") or []
        ids = list(dict.fromkeys(row["appid"] for row in prior if row.get("appid")))
        ordinal = re.search(r"第([一二三四五12345])款", message)
        if ordinal and prior_result.get("candidates"):
            digit = ordinal.group(1)
            index = int(digit) - 1 if digit.isascii() else "一二三四五".index(digit)
            ids = ids[index:index+1]
        if not re.search(r"\d{3,}|dota|刀塔|欧卡|卡车|使命召唤", message, re.I):
            if ids:
                return message + " " + " ".join(f"AppID {appid}" for appid in ids)
            if history and len(history) >= 2:
                # Carry at most two recent user topics, not the entire dialogue.
                topics = [item.get("content", "") for item in history[-6:] if item.get("role") == "user"]
                return " ".join(topics[-2:])[:320] + " " + message
    if conversational_reply(message, combined=combined) is not None:
        return None
    if (DATA_TERMS.search(message) or DATASET_500.search(message) or re.search(r"appid\s*[:：]?\s*\d+", message, re.I)
            or any(word in message.casefold() for names in ALIASES.values() for word in names)
            or _imported_names(message, combined=combined)
            or informational):
        return message
    return None


def _terms(text: str) -> set[str]:
    text = text.casefold()
    words = set(re.findall(r"[a-z0-9_]+", text))
    for run in re.findall(r"[\u3400-\u9fff]+", text):
        words.update(run[i:i+2] for i in range(len(run)-1))
    return words


def _rows(root: Path, path: Path):
    with (root / path).open(encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream)


@lru_cache(maxsize=16)
def _table(path: Path, modified: int, size: int) -> tuple[dict, ...]:
    # Only small metadata tables are cached. Review CSVs remain streamed.
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return tuple(csv.DictReader(stream))


def _metadata(root: Path, path: Path) -> tuple[dict, ...]:
    full = root / path
    stat = full.stat()
    return _table(full, stat.st_mtime_ns, stat.st_size)


def _item(path: Path, location: str, text: str, kind: str, appid: str = "") -> dict:
    return {"source": f"{path.as_posix()}#{location}", "text": text[:1500],
            "source_kind": kind, "appid": appid}


@lru_cache(maxsize=2)
def _documents(root: Path):
    records = []
    documents = [PACK1 / "交付说明.md", PACK1 / "README.md",
                 *(p.relative_to(root) for p in sorted((root / PACK1 / "docs").glob("*.md")))]
    documents += [folder / "数据质量报告.md" for folder in (LIVE, PACK2/"demo-3", PACK2/"demo-800", PACK2/"v0.1")]
    for path in documents:
        if not (root / path).is_file():
            continue
        heading, chunk, first = "", [], 1
        def flush():
            if chunk:
                text = "\n".join(chunk)
                record = _item(path, f"L{first}", heading + "\n" + text, "项目文档" if path.parent not in
                               (PACK2/"demo-3", PACK2/"demo-800", PACK2/"v0.1") else "模拟数据报告")
                records.append((record, _terms(heading + " " + path.stem), _terms(text)))
        for line_no, line in enumerate((root / path).read_text(encoding="utf-8-sig").splitlines(), 1):
            if line.startswith("#") or sum(map(len, chunk)) + len(line) > 1100:
                flush()
                chunk, first = [], line_no
            if line.startswith("#"):
                heading = line.strip("# ")
            elif line.strip() and not re.search(r"[a-zA-Z]:[\\/]", line):
                chunk.append(line)
        flush()
    # Index module/function descriptions without importing the delivered programs.
    modules = [PACK1 / "collect_reviews.py", PACK1 / "agent/tools.py"]
    modules.extend(p.relative_to(root) for p in sorted((root/PACK1/"src/steamdata").glob("*.py")))
    for path in modules:
        if not (root/path).is_file():
            continue
        module = ast.parse((root/path).read_text(encoding="utf-8-sig"))
        parts = [ast.get_docstring(module) or ""]
        for node in module.body:
            if isinstance(node, (ast.ClassDef, ast.FunctionDef)) and not node.name.startswith("_"):
                parts.append(node.name + " " + (ast.get_docstring(node) or "")[:140])
        text = "\n".join(parts).strip()
        if text:
            records.append((_item(path, "模块说明", text, "项目代码说明"), _terms(path.name), _terms(text)))
    frequency = Counter(term for _, title, body in records for term in title | body)
    weights = {term: log(1 + len(records) / count) for term, count in frequency.items()}
    return records, weights


def _describe(row: dict, columns: str) -> str:
    return "，".join(f"{key}={row[key]}" for key in columns.split() if row.get(key))


def _decimal(value: str | None) -> Decimal | None:
    try:
        number = Decimal(value or "")
        return number if number.is_finite() and number >= 0 else None
    except InvalidOperation:
        return None


def _capability_evidence(root: Path, appids: set[str], include_requirements: bool = False) -> list[dict]:
    # Local import avoids a cycle: the catalogue adapter uses our path constants.
    from .catalogue import _details
    result = []
    for appid, (detail, path) in _details(root, appids).items():
        platforms = detail.get("platforms")
        facts = {"appid": appid, "platforms": platforms if isinstance(platforms, dict) else None}
        result.append(_item(Path(path), f"appid={appid};appdetails", json.dumps(facts, ensure_ascii=False),
                            "真实采集快照", appid))
        for name in (("pc_requirements", "mac_requirements", "linux_requirements") if include_requirements else ()):
            requirements = detail.get(name)
            if isinstance(requirements, dict) and requirements:
                facts = {"appid": appid, name: {key: re.sub(r"<[^>]*>", " ", str(value))[:350]
                         for key, value in requirements.items() if key in {"minimum", "recommended"}}}
                result.append(_item(Path(path), f"appid={appid};{name}", json.dumps(facts, ensure_ascii=False),
                                    "真实采集快照", appid))
    return result


def _catalogue_examples(query: str, root: Path, folder: Path, *, imported: dict | None = None) -> list[dict]:
    """Apply only constraints supported by the selected, explicitly labelled table."""
    games = imported["games"] if imported is not None else _metadata(root, folder / "games.csv")
    stats = imported["stats"] if imported is not None else {row["appid"]: row for row in _metadata(root, folder / "game_stats.csv")}
    cap = re.search(r"(?P<op>预算|不超过|不高于|(?<!不)低于|最多)\s*(?P<upper>\d+(?:\.\d+)?)|(?P<suffix>\d+(?:\.\d+)?)\s*元(?:以内|以下)", query)
    upper = _decimal(cap.group("upper") or cap.group("suffix")) if cap else None
    upper_strict = bool(cap and cap.group("op") == "低于")
    floor = re.search(r"(?P<op>至少|不低于|(?<!不)超过|(?<!不)高于)\s*(?P<lower>\d+(?:\.\d+)?)\s*元", query)
    lower = _decimal(floor.group("lower")) if floor else None
    lower_strict = bool(floor and floor.group("op") in {"超过", "高于"})
    interval = re.search(r"(\d+(?:\.\d+)?)\s*(?:到|至|[-~～])\s*(\d+(?:\.\d+)?)\s*元", query)
    if interval:
        lower, upper = _decimal(interval.group(1)), _decimal(interval.group(2))
        lower_strict = upper_strict = False
    positive, negative = [], []
    for tag, aliases in GENRES.items():
        position = next((query.find(alias) for alias in aliases if alias in query), -1)
        if position < 0:
            continue
        prefix = re.split(r"[，,。；;]|但是|不过|但", query[:position])[-1]
        negated = bool(re.search(r"(?:不要|排除|不含|不包括|非)\s*$|(?:不要|排除|不含|不包括)[^，。；]*(?:和|或|、)$", prefix))
        (negative if negated else positive).append(tag)
    genre_or = bool(re.search(r"策略|动作|模拟|竞速|冒险|独立|解谜|塔防|角色扮演|卡牌", query)
                    and re.search(r"或者|或|任一", query))
    require_chinese = "中文" in query
    exclude_chinese = bool(re.search(r"不支持中文|没有中文|无中文", query))
    require_english = bool(re.search(r"英文|英语|english", query, re.I))
    require_single = bool(re.search(r"单机|单人", query))
    require_multi = bool(re.search(r"联机|多人", query))
    require_coop = "合作" in query
    platform = next((name for name in ("windows", "mac", "linux") if name in query.casefold()), None)
    platform_expected = not bool(platform and re.search(
        r"(?:不支持|无法支持|不能运行|排除|不要)\s*" + re.escape(platform), query, re.I,
    ))
    if platform and imported is not None:
        capabilities = [row for row in imported["capabilities"] if ";appdetails" in row["source"]]
    else:
        capabilities = _capability_evidence(root, {row["appid"] for row in games}) if platform and folder == LIVE else []
    platform_lookup = {item["appid"]: json.loads(item["text"]).get("platforms") for item in capabilities}
    ratio_limit = re.search(r"好评率\s*(?:至少|不低于|高于|超过)?\s*(\d+(?:\.\d+)?)\s*[%％]", query)
    minimum_ratio = Decimal(ratio_limit.group(1)) / 100 if ratio_limit else None
    require_discount = bool(re.search(r"打折|折扣|促销", query))
    eligible = []
    for row in games:
        price = _decimal(row.get("price_cny"))
        if "免费" in query and row.get("is_free", "").casefold() != "true":
            continue
        if upper is not None and (price is None or price > upper or (upper_strict and price == upper)):
            continue
        if lower is not None and (price is None or price < lower or (lower_strict and price == lower)):
            continue
        chinese = row.get("has_schinese", "").casefold()
        if require_chinese and chinese != ("false" if exclude_chinese else "true"):
            continue
        if require_english and not re.search(r"英语|english", row.get("supported_languages", ""), re.I):
            continue
        categories = set(row.get("categories", "").split("|"))
        if require_single and "单人" not in categories:
            continue
        if require_multi and "多人" not in categories:
            continue
        if require_coop and not any("合作" in category for category in categories):
            continue
        combined = (row.get("genres", "") + "|" + row.get("tag_names", "")).casefold()
        hits = {tag for tag, aliases in GENRES.items() if any(alias in combined for alias in aliases)}
        if set(negative) & hits or (positive and not (bool(set(positive) & hits) if genre_or else set(positive).issubset(hits))):
            continue
        if platform and (not isinstance(platform_lookup.get(row["appid"]), dict)
                         or platform_lookup[row["appid"]].get(platform) is not platform_expected):
            continue
        stat = stats.get(row["appid"], {})
        ratio = _decimal(stat.get("review_ratio"))
        if minimum_ratio is not None and (ratio is None or ratio < minimum_ratio):
            continue
        discount = _decimal(row.get("discount_pct"))
        if require_discount and (discount is None or discount <= 0):
            continue
        eligible.append(row)
    sort_field = None
    descending = False
    if re.search(r"最便宜|最低价|最贵|最高价|价格.*(?:排序|从低到高|从高到低)", query):
        sort_field, descending = "price_cny", bool(re.search(r"最贵|最高价|从高到低", query))
    elif re.search(r"好评率最高|好评率.*(?:排序|从高到低)", query):
        sort_field, descending = "review_ratio", True
    elif re.search(r"折扣最高|折扣最大", query):
        sort_field, descending = "discount_pct", True
    if sort_field:
        def sort_value(row):
            value = stats.get(row["appid"], {}).get(sort_field) if sort_field == "review_ratio" else row.get(sort_field)
            return _decimal(value)
        eligible = [row for row in eligible if sort_value(row) is not None]
        eligible.sort(key=sort_value, reverse=descending)
    kind = imported["source_kind"] if imported is not None else ("真实采集快照" if folder == LIVE else f"模拟数据 {folder.name}")
    unverified = [term for term in ("低配置", "帧率", "不太肝", "适合新手", "剧情好", "耐玩") if term in query]
    note = (" 这些要求缺少直接可验证的筛选字段：" + "、".join(unverified) + "；不能据此确认满足。") if unverified else ""
    if platform and folder != LIVE and imported is None:
        note += " 此模拟表没有平台支持事实，未把未知视为支持。"
    summary_source = imported["database"] if imported is not None else folder / "games.csv"
    result = [_item(summary_source, "games;筛选统计", f"此表有 {len(games)} 款游戏，按已识别的价格、"
                    f"免费、中文、玩法、类型、折扣或好评率条件筛出 {len(eligible)} 款。以下最多列举 5 款。" + note, kind)]
    for row in eligible[:5]:
        source = Path(imported["sources"][row["appid"]]) if imported is not None else folder / "games.csv"
        result.append(_item(source, "appid=" + row["appid"],
                            _describe(row, "appid name price_cny price_minor price_unit currency discount_pct is_free genres tag_names categories has_schinese supported_languages fetched_at"),
                            kind, row["appid"]))
        if minimum_ratio is not None or sort_field == "review_ratio":
            stat_source = source if imported is not None else folder / "game_stats.csv"
            result.append(_item(stat_source, "api_query_summary;appid=" + row["appid"], _describe(stats.get(row["appid"], {}),
                                "appid review_ratio review_agg_level review_agg_source review_ratio_estimated review_scope ts"), kind, row["appid"]))
    if platform:
        shown = {row["appid"] for row in eligible[:5]}
        result.extend(item for item in capabilities if item["appid"] in shown)
    return result


def _review_evidence(root: Path, path: Path, appid: str, kind: str, query: str) -> list[dict]:
    keywords = _terms(query)
    count_only = bool(re.search(r"多少|几条|占比|比例|好评率|总数|样本量", query)
                      and not re.search(r"举例|原文|举几|说了|怎么说", query))
    examples = []
    count = positive = 0
    for row in _rows(root, path):
        if row["appid"] != appid:
            continue
        count += 1
        liked = row["voted_up"].lower() == "true"
        positive += liked
        if count_only:
            continue
        text = row["review_text"].strip()
        if not text or ("差评" in query and liked) or ("好评" in query and "差评" not in query and not liked):
            continue
        excerpt = text[:320]
        score = len(keywords & _terms(excerpt))
        examples.append((score, min(len(excerpt), 120), row["review_id"], liked, excerpt))
    if not count:
        return []
    summary = f"AppID {appid}，文件内共 {count} 条评论，推荐 {positive} 条，不推荐 {count-positive} 条。统计仅限此样本。"
    result = [_item(path, f"appid={appid}", summary, kind, appid)]
    ordered = sorted(examples, reverse=True)
    selected = ordered[:3]
    if len(selected) == 3 and all(item[3] == selected[0][3] for item in selected):
        opposite = next((item for item in ordered[3:] if item[3] != selected[0][3]), None)
        if opposite:
            selected[-1] = opposite
    for _, _, rid, liked, excerpt in selected:
        result.append(_item(path, f"review_id={rid}", ("推荐" if liked else "不推荐") + " · " + excerpt, kind, appid))
    return result


def _imported_reviews(root: Path, data: dict, appids: set[str], query: str) -> list[dict]:
    from . import test100
    groups = {appid: [] for appid in appids}
    try:
        ids = sorted(appids)
        rows = (test100.review_documents(ids, root) if data["selection"] == "test100" else
                dataset500.review_documents(ids, root, combined=data["selection"] == "combined"))
        for row in rows:
            if isinstance(row, dict) and str(row.get("appid")) in groups:
                groups[str(row["appid"])].append(row)
    except (sqlite3.Error, KeyError, TypeError) as error:
        raise ValueError("真实100游戏的评论数据无效。") from error
    terms = _terms(query)
    count_only = bool(re.search(r"多少|几条|占比|比例|好评率|总数|样本量", query)
                      and not re.search(r"举例|原文|举几|说了|怎么说", query))
    result = []
    for appid in sorted(groups):
        rows = groups[appid]
        positive = sum(row.get("voted_up") is True for row in rows)
        negative = sum(row.get("voted_up") is False for row in rows)
        unknown = len(rows) - positive - negative
        if data["selection"] == "combined":
            files = sorted({row["source"].split("#", 1)[0] for row in rows})
            source = " + ".join(files) if files else data["database"].as_posix()
            scope = "合并采集"
        else:
            source = data["sources"][appid].rsplit("/", 1)[0] + "/reviews.jsonl"
            scope = "本次采集"
        summary = f"AppID {appid}，{scope}样本共 {len(rows)} 条评论，推荐 {positive} 条，不推荐 {negative} 条。仅限此样本，不代表全部玩家。"
        if unknown:
            summary += f"其中 {unknown} 条没有明确推荐状态。"
        result.append(dict(source=source + f"#appid={appid};样本统计", text=summary,
                           source_kind=data["review_kind"], appid=appid))
        if count_only:
            continue
        examples = []
        for row in rows:
            text, location = row.get("review_text"), row.get("source")
            if not isinstance(text, str) or not text.strip() or not isinstance(location, str) or not location:
                continue
            liked = row.get("voted_up")
            if "差评" in query and liked is not False:
                continue
            if "好评" in query and "差评" not in query and liked is not True:
                continue
            excerpt = text.strip()[:500]
            score = len(terms & _terms(excerpt))
            examples.append((score, min(len(excerpt), 120), str(row.get("review_id", "")), row, excerpt))
        examples.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
        selected = examples[:3]
        if len(selected) == 3 and type(selected[0][3].get("voted_up")) is bool and all(item[3].get("voted_up") is selected[0][3].get("voted_up") for item in selected):
            opposite = next((item for item in examples[3:] if type(item[3].get("voted_up")) is bool and item[3]["voted_up"] is not selected[0][3]["voted_up"]), None)
            if opposite:
                selected[-1] = opposite
        for _, _, _, row, excerpt in selected:
            label = "推荐" if row.get("voted_up") is True else ("不推荐" if row.get("voted_up") is False else "推荐状态未知")
            result.append(dict(source=row["source"], text=label + " · " + excerpt,
                               source_kind=data["review_kind"], appid=appid))
    return result


def _imported_facts(query: str, root: Path, data: dict, requested: set[str]) -> list[dict]:
    matches = [row for row in data["games"] if row["appid"] in requested or _name_matches(row["name"], query)]
    if not matches:
        return []
    matches = matches[:4]
    appids = {row["appid"] for row in matches}
    result = _imported_reviews(root, data, appids, query) if REVIEW_WORD.search(query) else []
    for row in matches:
        appid = row["appid"]
        source = Path(data["sources"][appid])
        result.append(_item(source, f"appid={appid}", _describe(row,
            "appid name price_cny price_initial_cny price_minor price_unit currency discount_pct is_free has_schinese supported_languages "
            "release_date developers genres tag_names categories short_description fetched_at"), data["source_kind"], appid))
        if REVIEW_WORD.search(query):
            result.append(_item(source, f"appid={appid};api_query_summary", _describe(data["stats"][appid],
                "appid review_total review_positive review_negative review_ratio review_agg_source review_scope ts"), data["source_kind"], appid))
    if re.search(r"平台|mac|windows|linux|配置|系统要求", query):
        want_requirements = bool(re.search(r"配置|系统要求", query))
        facts = [item for item in data["capabilities"] if item["appid"] in appids and (want_requirements or ";appdetails" in item["source"])]
        result = facts + result
    return result[:12]


def _imported_summary(root: Path, data: dict) -> list[dict]:
    from . import test100
    selection = data["selection"]
    try:
        games, reviews = (test100.dataset_counts(root) if selection == "test100" else
                          dataset500.dataset_counts(root, combined=selection == "combined"))
    except sqlite3.Error as error:
        raise ValueError("游戏数据库统计读取失败。") from error
    times = sorted({row["fetched_at"] for row in data["games"] if isinstance(row["fetched_at"], str) and row["fetched_at"]})
    label = {"test100": "真实100游戏", "dataset500": "500 游戏", "combined": "合并 Steam 游戏"}[selection]
    text = f"{label}目录有 {games} 款游戏、{reviews} 条简体中文评论样本。游戏价格为历史采集快照。"
    if selection == "combined":
        text += " 原 100 游戏与新 500 游戏按 AppID 合并，评论按评论 ID 去重。"
    if times:
        text += f" 游戏记录采集时间从 {times[0]} 到 {times[-1]}。"
    result = [_item(data["database"], "games+reviews;导入统计", text, data["source_kind"])]
    if selection == "dataset500":
        result.append(_item(Path(dataset500.ARCHIVES[0]), "steam-dataset500/README.txt",
                            "500 款游戏来自审核名单，商店详情来自 Steam appdetails。简体中文评论按最新评论采集，每款上限 200 条。",
                            data["source_kind"]))
    return result


def retrieve(query: str, root: Path = ROOT_DIR, *, combined: bool = False) -> list[dict]:
    """Return bounded excerpts with source locators. Archived duplicate formats are not read."""
    explicit_100, explicit_500 = bool(DATASET_100.search(query)), bool(DATASET_500.search(query))
    selection = "test100" if explicit_100 else "dataset500" if explicit_500 else "combined" if combined else "test100"
    imported = _imported(root, selection=selection)
    if explicit_500 and imported is None:
        return []
    if imported is None and (not (root / PACK1).is_dir() or not (root / PACK2).is_dir()):
        raise FileNotFoundError("请导入真实100游戏数据库，或放入旧第1包和第2包的解压目录。")
    q = query.casefold()
    for alias, canonical in CONCEPTS.items():
        if alias in q and canonical not in q:
            q += " " + canonical
    explicit_new = explicit_100 or (selection == "test100" and bool(re.search(r"新(?:数据|库|资料|样本)", q)))
    if selection == "dataset500" and imported is not None and not re.search(r"appid", q):
        part = re.search(r"第\s*0?([1-4])\s*包", q)
        if part and re.search(r"包含|里面|什么|哪些|多少|几款", q):
            archive = dataset500.ARCHIVES[int(part[1])-1]
            count = sum(source.startswith(archive + "!/") for source in imported["sources"].values())
            return [_item(Path(archive), "games;分包筛选统计",
                          f"该分包包含 {count} 款游戏。总索引与其他分包相同。", imported["source_kind"])]
        if re.search(r"来源|从哪里采集|怎么采集|多少|几款|总数|数量", q):
            return _imported_summary(root, imported)
    if explicit_new and imported is not None and re.search(r"包|导入|包含|里面|什么|哪些", q) and re.search(r"第[一二三四1234]包|四[个份]包", q):
        part = re.search(r"第([一二三四1234])包", q)
        games = list(imported["games"])
        if part:
            index = part.group(1)
            digit = str("一二三四".index(index) + 1) if not index.isascii() else index
            games = [row for row in games if f"第{digit}包.zip!" in imported["sources"][row["appid"]]]
        summary = _item(imported["database"], "games;分包筛选统计", f"真实100游戏资料中，本次指定分包包含 {len(games)} 款游戏；以下最多列举5款。", "真实100游戏采集快照")
        examples = [_item(Path(imported["sources"][row["appid"]]), "游戏资料", _describe(row, "appid name price_cny fetched_at"), "真实100游戏采集快照", row["appid"]) for row in games[:5]]
        return [summary, *examples]
    if not explicit_new and re.search(r"第\s*[一二12]\s*包|两个包", q) and re.search(r"包含|里面|什么|哪些|区别|分别", q):
        path = PACK1.parent / "分包解压说明.txt"
        if (root/path).is_file():
            return [_item(path, "分包内容", (root/path).read_text(encoding="utf-8-sig"), "项目文档")]
    about_collection = bool(re.search(r"采集器|如何采集|怎么采集|如何抓|怎么抓|采集.{0,4}接口|哪个接口", q))
    version = next((name for name in ("demo-800", "demo-3", "v0.1") if name in q), "demo-800")
    demo = PACK2 / version
    catalogues = (LIVE, demo)
    count_request = re.search(r"(?:库里|库中|数据集|数据包|游戏库|demo-3|demo-800|v0\.1).{0,12}"
                              r"(?:一共|多少|几款|规模|总数|数量)", q)
    current_game_count = re.search(r"(?:新数据|新库|数据库|当前目录).{0,12}(?:多少|几)\s*(?:款|个)?\s*游戏", q)
    if count_request or current_game_count:
        from .dataset_overview import dataset_overview
        if imported is not None and selection == "combined" and version not in q and not OLD_DATA.search(q):
            return _imported_summary(root, imported)
        overview = dataset_overview(root, legacy=bool(OLD_DATA.search(q)))
        selected = [row for row in overview if version in str(row.game_source)] if version in q else overview
        if OLD_DATA.search(q):
            selected = [row for row in selected if row.game_source == LIVE / "games.csv"]
        result = []
        for row in selected:
            kind = "真实采集快照" if "真实" in row.name else "模拟数据报告"
            result.append(_item(row.game_source, "games;表格行数统计", f"{row.name}：游戏 {row.games if row.games is not None else '未知'} 款；各版本分别统计，不能当作不重复游戏合计。", kind))
            result.append(_item(row.review_source, "reviews;表格行数统计", f"{row.name}：评论 {row.reviews if row.reviews is not None else '未知'} 条。仅统计此评论样本文件。", kind))
        return result
    requested = set(re.findall(r"(?:appid\s*[:：]?\s*|sample game\s+)(\d+)", q))
    numbers = set(re.findall(r"(?<![\d.])(\d{3,})(?![\d.])(?=\s*(?:的|评论|价格|多少钱))", q))
    if q.strip().isdigit():
        numbers.add(q.strip())
    requested.update(appid for appid, names in ALIASES.items() if any(name in q for name in names))
    explicit_demo = bool(re.search(r"模拟(?:数据|样本|资料|版本|游戏库)|demo-(?:3|800)|v0\.1", q))
    use_imported = imported is not None and not explicit_demo and not OLD_DATA.search(q)
    if use_imported and not about_collection:
        facts = _imported_facts(q, root, imported, requested | numbers)
        if facts:
            return facts
        if (requested or numbers) and explicit_new:
            return []
    if use_imported and not requested and not numbers and re.search(
        r"评论.{0,8}(?:多少|几条|总数|样本量)|真实评论|数据质量|数据来源|采集时间|采集日期", q
    ):
        return _imported_summary(root, imported)
    if (not requested and ("中文评论" in q or "真实评论" in q) and not numbers and not use_imported
            and not re.search(r"采集器|如何采集|怎么采集|代码|接口", q)):
        requested.add("570")
    result = []
    if ("570" in requested or "评论" in q) and about_collection:
        path = REVIEWS.with_name("summary.json")
        summary = json.loads((root/path).read_text(encoding="utf-8-sig"))
        facts = {key: summary.get(key) for key in (
            "appid", "language", "pages_this_run", "saved_reviews", "exhausted",
            "source", "filter", "purchase_type", "off_topic_filtered",
        )}
        if not requested or "570" in requested:
            result.append(_item(path, "采集摘要", json.dumps(facts, ensure_ascii=False), "真实采集快照", "570"))
    for folder in catalogues:
        if not (root / folder / "games.csv").is_file():
            continue
        games = _metadata(root, folder / "games.csv")
        match_ids = requested | numbers
        matches = [row for row in games if row["appid"] in match_ids or row["name"].casefold() in q]
        if not matches or about_collection:
            continue
        stats = {row["appid"]: row for row in _metadata(root, folder / "game_stats.csv")}
        if folder == LIVE and re.search(r"平台|mac|windows|linux|配置|系统要求", q):
            result.extend(_capability_evidence(root, {row["appid"] for row in matches[:4]}, bool(re.search(r"配置|系统要求", q))))
        for row in matches[:4]:
            appid = row["appid"]
            kind = "真实采集快照" if folder == LIVE else f"模拟数据 {version}"
            if REVIEW_WORD.search(q) and (folder != LIVE or appid == "570"):
                path = REVIEWS if folder == LIVE else folder / "reviews.csv"
                result.extend(_review_evidence(root, path, appid, kind, q))
            result.append(_item(folder/"games.csv", f"appid={appid}", _describe(row,
                "appid name price_cny price_initial_cny discount_pct is_free has_schinese release_date developers "
                "genres tag_names categories short_description fetched_at"), kind, appid))
            if appid in stats:
                result.append(_item(folder/"game_stats.csv", f"appid={appid}", _describe(stats[appid],
                    "appid ts ccu_now review_total review_ratio review_agg_source review_ratio_estimated "
                    "review_scope avg_playtime_forever bayes_ratio wilson_lower"), kind, appid))
    if not about_collection and (result or requested):
        return result[:12]
    if re.search(r"哪些.{0,8}游戏|有什么游戏|几款真实|真实游戏|真实采集.{0,6}游戏|"
                 r"推荐.*游戏|最便宜|最贵|最低价|最高价", q) or (
        QUESTION.search(q) and (re.search(r"免费|中文|单机|单人|联机|多人|合作|折扣|打折|好评率|价格|[0-9]+元", q)
                                or any(tag in q for tag in GENRES))
        and not re.search(r"字段|含义|定义|什么是|有什么用|如何计算|怎么算", q)
    ):
        folder = demo if explicit_demo else LIVE
        result.extend(_catalogue_examples(q, root, folder, imported=imported if use_imported else None))
        if not REVIEW_WORD.search(q):
            return result
    for table in ("tag_stats", "tag_cooccur", "profile_meta", "user_profile"):
        if table in q and ("字段" not in q and "定义" not in q):
            path = demo / (table + ".csv")
            rows = list(_rows(root, path))
            rows.sort(key=lambda row: -sum(value.casefold() in q for value in row.values() if len(value) > 2))
            for row in rows[:2]:
                result.append(_item(path, "示例记录", _describe(row, " ".join(row)), f"模拟数据 {version}"))
    overview = re.search(r"(?:数据集|资料包|数据包|项目).*?(?:包含|什么内容|有什么|有哪些)|介绍.{0,5}数据集", q)
    words = _terms(q) - {"资料", "数据", "据集", "什么", "有什", "里的", "请问", "哪些", "多少", "游戏", "怎么", "如何", "一下", "是什", "意思", "样的", "支持", "接口", "功能", "是否", "这个", "这款", "那个"}
    ranked = []
    docs, weights = _documents(root)
    for record, title, body in docs:
        if record["source_kind"] == "模拟数据报告" and version not in record["source"]:
            continue
        score = sum(weights[t] * 2 for t in words & title) + sum(weights[t] for t in words & body)
        if ("_" in q or ".py" in q) and any(t in body | title for t in words if "_" in t):
            score += 12
        if version in q and version in record["source"] and "规模概览" in record["text"]:
            score += 10
        if overview and "交付说明" in record["source"] and record["text"].startswith(("当前状态", "文件位置")):
            score += 25
        matches = words & (title | body)
        significant = bool(words & title) or len(matches) >= 2 or any("_" in word and word in matches for word in words)
        if score and significant:
            ranked.append((score, record))
    result.extend(record for _, record in sorted(ranked, key=lambda pair: -pair[0])[:4])
    return result[:10]
