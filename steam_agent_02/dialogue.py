"""Persisted clarification choices and deterministic handling of short replies."""

from __future__ import annotations

from decimal import Decimal
import re

from schemas import ClarificationOption, ParseResult, PendingQuestion, Requirements


def legacy_question(prompt: str) -> PendingQuestion:
    """Recover questions already stored as text by earlier versions."""
    if "太肝" in prompt:
        return PendingQuestion("grind_preference", prompt, [
            ClarificationOption(tag, [{"field": "avoided_tags", "operation": "add", "value": tag}])
            for tag in ("重复刷资源", "高强度操作")
        ])
    if "预算" in prompt and "金额" in prompt:
        return PendingQuestion("budget_minor", prompt)
    return PendingQuestion("unknown", prompt)


def _normalized(text: str) -> str:
    return re.sub(r"[\s，。！？、,.!?“”]+", "", text).casefold()


def asks_why(message: str) -> bool:
    return _normalized(message) in {"why", "whythough", "whynot", "为什么", "为啥", "为什么没有推荐", "为什么没有结果"}


def usd_budget_requested(message: str) -> bool:
    amount = r"\d+(?:\.\d+)?"
    unit = r"(?:US\$|\$|\bUSD\b|\bdollars?\b|美元|美金)"
    price = rf"(?:{unit}\s*{amount}|{amount}\s*{unit})"
    return bool(re.fullmatch(price, message.strip(" ?？。"), re.I) or (
        re.search(price, message, re.I)
        and re.search(r"预算|推荐|以内|以下|不超过|\bbudget\b|\bunder\b|\bwithin\b|\brecommend\w*\b", message, re.I)
    ))


def cny_market_question() -> PendingQuestion:
    return PendingQuestion(
        "market_budget",
        "识别到你的预算是美元。目前价格快照覆盖 Steam 中国区，币种为人民币。"
        "请给出人民币预算，或先查看几款游戏的简介和中国区历史价格。",
        [ClarificationOption("按中国区快照介绍游戏（暂不设预算）", [
            {"field": "budget_minor", "operation": "clear", "value": None},
            {"field": "region", "operation": "set", "value": "CN"},
            {"field": "currency", "operation": "set", "value": "CNY"},
        ], aliases=["先介绍游戏", "先介绍几款游戏", "show games first", "show games without a budget"])],
        skippable=False,
    )


def answer_pending(message: str, question: PendingQuestion, mode: str) -> ParseResult | None:
    """Resolve only explicit answers to the active prompt; let the parser handle full requests."""
    answer = _normalized(message)
    if answer in {"跳过", "跳过这个问题", "先跳过", "取消这个要求", "取消这条要求"} and question.skippable:
        return ParseResult(intent="clarify", scope=question.scope, mode=mode)

    option = None
    if question.options:
        position = re.fullmatch(r"(?:选|选择)?(?:第)?([1-9一二三四五六七八九])(?:个|项|种)?", answer)
        if answer in {"前者", "后者"} and len(question.options) == 2:
            option = question.options[0 if answer == "前者" else 1]
        elif position:
            number = position.group(1)
            index = int(number) - 1 if number.isascii() else "一二三四五六七八九".index(number)
            if index < len(question.options):
                option = question.options[index]
        else:
            choice = re.sub(r"^(?:我(?:是)?指|我是说|指的是|是指|就是|选)", "", answer)
            names = {answer, choice}
            matching = [item for item in question.options if _normalized(item.label) in names]
            if not matching:
                matching = [
                    item for item in question.options
                    if names.intersection(_normalized(alias) for alias in item.aliases)
                ]
            if len(matching) > 1:
                return ParseResult(
                    intent="clarify", scope=question.scope, mode=mode,
                    pending_questions=[question], warnings=["这句话对应多个选项，请用序号确认。"],
                )
            option = matching[0] if matching else None
    if option is not None:
        if question.scope == "profile":
            return ParseResult(intent="clarify", scope="profile", profile_updates=option.updates, mode=mode)
        return ParseResult(intent="clarify", updates=option.updates, mode=mode)

    # A bare amount is only interpreted as a budget while answering that question.
    if question.key == "market_budget":
        number = re.fullmatch(
            r"(?:预算(?:改成|改为|为)?\s*|(?:my\s+)?budget(?:\s+is)?\s*|用\s*)?"
            r"(?:[¥￥]|CNY|RMB)?\s*(\d+(?:\.\d{1,2})?)\s*"
            r"(?:人民币|元|块|yuan|CNY|RMB)?[。.!?！？]?",
            message.strip(), flags=re.I,
        )
        if number:
            return ParseResult(intent="clarify", mode=mode, updates=[
                {"field": "budget_minor", "operation": "set", "value": int(Decimal(number.group(1)) * 100)},
                {"field": "region", "operation": "set", "value": "CN"},
                {"field": "currency", "operation": "set", "value": "CNY"},
            ])
    if question.key == "budget_minor":
        number = re.fullmatch(r"[¥￥]?\s*(\d+(?:\.\d{1,2})?)\s*(?:元|块)?[。！？]?", message.strip())
        if number:
            return ParseResult(intent="clarify", mode=mode, updates=[{
                "field": "budget_minor", "operation": "set", "value": int(Decimal(number.group(1)) * 100),
            }])
    if question.key == "owned_appids" and question.scope == "profile" and not question.options:
        appid = re.fullmatch(
            r"(?:appid\s*[:：]?\s*)?([0-9]{1,10})\s*[。.!?！？]?",
            message.strip(), flags=re.IGNORECASE,
        )
        if appid and int(appid.group(1)) > 0:
            game_id = int(appid.group(1))
            if question.reply_operation not in {"add", "remove"}:
                choices = [
                    ClarificationOption(label, [{"field": "owned_appids", "operation": op, "value": game_id}])
                    for label, op in (("加入已拥有列表", "add"), ("从已拥有列表移除", "remove"))
                ]
                confirm = PendingQuestion("owned_appids", f"要如何处理 AppID {game_id}？", choices, scope="profile")
                return ParseResult(intent="clarify", scope="profile", mode=mode, pending_questions=[confirm])
            return ParseResult(intent="clarify", scope="profile", mode=mode, profile_updates=[{
                "field": "owned_appids", "operation": question.reply_operation, "value": game_id,
            }])
    return None


def overrides_question(question: PendingQuestion, parsed: ParseResult) -> bool:
    """An explicit edit to the questioned field supersedes the earlier ambiguity."""
    updates = parsed.profile_updates if question.scope == "profile" else parsed.updates
    if question.key == "unknown":
        if question.scope == "profile":
            return bool(parsed.profile_updates)
        return not parsed.pending_questions and parsed.intent in {"recommend", "update_requirements"}
    if question.key == "grind_preference":
        return any(
            update["field"] in {"preferred_tags", "avoided_tags", "excluded_tags"}
            and {"重复刷资源", "高强度操作"} & _values(update.get("value"))
            for update in updates
        )
    if question.key.startswith("tag_conflict:"):
        tag = question.key.split(":", 1)[1]
        return any(
            update["field"] in {"required_tags", "excluded_tags"}
            and (tag in _values(update.get("value")) or update["operation"] in {"clear", "set"})
            for update in updates
        )
    return any(update["field"] == question.key for update in updates)


def _values(value: str | int | list | None) -> set:
    return set(value if isinstance(value, list) else [value])


def defer_tag_conflicts(previous: Requirements, proposed: Requirements) -> list[PendingQuestion]:
    """Retain confirmed classifications and defer only the conflicting tags."""
    questions = []
    for tag in sorted(set(proposed.required_tags) & set(proposed.excluded_tags)):
        fields = ("required_tags", "excluded_tags")
        for field in fields:
            values = getattr(proposed, field)
            if tag not in getattr(previous, field):
                values.remove(tag)
        questions.append(PendingQuestion(
            f"tag_conflict:{tag}", f"“{tag}”同时被要求和排除。请选一个条件。",
            [
                ClarificationOption(f"需要{tag}", [
                    {"field": "excluded_tags", "operation": "remove", "value": tag},
                    {"field": "required_tags", "operation": "add", "value": tag},
                ]),
                ClarificationOption(f"排除{tag}", [
                    {"field": "required_tags", "operation": "remove", "value": tag},
                    {"field": "excluded_tags", "operation": "add", "value": tag},
                ], aliases=[f"不要{tag}"]),
            ],
        ))
    return questions


def format_question(question: PendingQuestion) -> str:
    options = "  ".join(f"{index}. {option.label}" for index, option in enumerate(question.options, start=1))
    return f"{question.prompt}\n{options}" if options else question.prompt
