"""Shared data contracts. Money is stored in minor units (CNY cents)."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class Requirements:
    budget_minor: int | None = None
    currency: str = "CNY"
    region: str = "CN"
    required_languages: list[str] = field(default_factory=list)
    platform: str | None = None
    play_mode: str | None = None
    required_tags: list[str] = field(default_factory=list)
    excluded_tags: list[str] = field(default_factory=list)
    preferred_tags: list[str] = field(default_factory=list)
    avoided_tags: list[str] = field(default_factory=list)
    owned_appids: list[int] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Requirements:
        value = cls()
        for key, item in data.items():
            _apply_update(value, {"field": key, "operation": "set", "value": item}, from_snapshot=True)
        return value


LIST_FIELDS = {
    "required_languages", "required_tags", "excluded_tags", "preferred_tags",
    "avoided_tags", "owned_appids",
}
OPTIONAL_FIELDS = {"budget_minor", "platform", "play_mode"}
PROFILE_FIELDS = ("preferred_tags", "avoided_tags", "owned_appids")
INTENTS = {"recommend", "update_requirements", "clarify", "update_profile", "view_profile", "unknown"}
SCOPES = {"task", "profile", "mixed"}
SCALAR_VALUES = {
    "platform": {"windows", "mac", "linux"},
    "play_mode": {"singleplayer", "multiplayer"},
}


def apply_updates(current: Requirements, updates: list[dict[str, Any]]) -> Requirements:
    """Validate the entire patch before returning a new state; never mutate current."""
    if not isinstance(updates, list) or len(updates) > 50:
        raise ValueError("需求更新必须是最多50项的列表。")
    result = deepcopy(current)
    for update in updates:
        _apply_update(result, update)
    return result


def _apply_update(result: Requirements, update: dict[str, Any], *, from_snapshot: bool = False) -> None:
    """Apply one validated edit to a private working copy. Only incoming patches have a size limit."""
    if not isinstance(update, dict):
        raise ValueError("每项需求更新必须是对象。")
    name = update.get("field")
    operation = update.get("operation")
    value = update.get("value")
    if not isinstance(name, str) or name not in Requirements.__dataclass_fields__:
        raise ValueError(f"未知需求字段：{name}")
    if not isinstance(operation, str) or operation not in {"set", "add", "remove", "clear"}:
        raise ValueError(f"不支持的更新操作：{operation}")
    if name in LIST_FIELDS:
        if operation == "clear":
            setattr(result, name, [])
            return
        values = value if isinstance(value, list) else [value]
        if name == "owned_appids":
            if any(type(item) is not int or item <= 0 for item in values):
                raise ValueError("已拥有游戏必须使用正整数AppID。")
        elif any(not isinstance(item, str) or not item.strip() or len(item) > 100 for item in values):
            raise ValueError(f"{name}必须包含非空文本。")
        if not from_snapshot and len(values) > 100:
            raise ValueError("单项列表更新过长。")
        old = getattr(result, name)
        if operation == "set":
            new = list(dict.fromkeys(values))
        elif operation == "add":
            new = list(dict.fromkeys(old + values))
        else:
            new = [item for item in old if item not in values]
        setattr(result, name, new)
    else:
        if operation not in {"set", "clear"}:
            raise ValueError(f"{name}仅支持set或clear。")
        if operation == "clear":
            if name not in OPTIONAL_FIELDS:
                raise ValueError(f"{name}不能清空。")
            value = None
        if name == "budget_minor" and value is not None:
            if type(value) is not int or not 0 <= value <= 1_000_000_000:
                raise ValueError("预算必须是非负整数分。")
        elif name in SCALAR_VALUES and value is not None:
            if not isinstance(value, str) or value not in SCALAR_VALUES[name]:
                raise ValueError(f"{name}的取值无效。")
        elif name in {"currency", "region"}:
            size = 3 if name == "currency" else 2
            if not isinstance(value, str) or len(value) != size or not value.isascii() or not value.isalpha():
                raise ValueError(f"{name}必须使用标准英文代码。")
            value = value.upper()
        setattr(result, name, value)


def find_conflicts(requirements: Requirements) -> list[str]:
    overlap = set(requirements.required_tags) & set(requirements.excluded_tags)
    return [f"“{tag}”同时被要求和排除，请确认保留哪一个条件。" for tag in sorted(overlap)]


@dataclass
class UserProfile:
    user_id: str
    preferred_tags: list[str] = field(default_factory=list)
    avoided_tags: list[str] = field(default_factory=list)
    owned_appids: list[int] = field(default_factory=list)
    version: int = 0
    updated_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> UserProfile:
        preferences = Requirements.from_dict({name: data.get(name, []) for name in PROFILE_FIELDS})
        return cls(
            user_id=data["user_id"], preferred_tags=preferences.preferred_tags,
            avoided_tags=preferences.avoided_tags, owned_appids=preferences.owned_appids,
            version=data.get("version", 0), updated_at=data.get("updated_at"),
        )


def apply_profile_updates(profile: UserProfile, updates: list[dict[str, Any]]) -> UserProfile:
    preferences = Requirements.from_dict({name: getattr(profile, name) for name in PROFILE_FIELDS})
    if not isinstance(updates, list) or len(updates) > 50:
        raise ValueError("画像更新必须是最多50项的列表。")
    for update in updates:
        if not isinstance(update, dict) or update.get("field") not in PROFILE_FIELDS:
            raise ValueError("画像仅保存长期喜好、负偏好和已拥有游戏。")
        _apply_update(preferences, update)
        field_name = update["field"]
        if field_name in {"preferred_tags", "avoided_tags"} and update["operation"] in {"set", "add"}:
            values = update.get("value")
            changed = set(values if isinstance(values, list) else [values])
            opposite = "avoided_tags" if field_name == "preferred_tags" else "preferred_tags"
            setattr(preferences, opposite, [value for value in getattr(preferences, opposite) if value not in changed])
    return UserProfile(
        user_id=profile.user_id, preferred_tags=preferences.preferred_tags,
        avoided_tags=preferences.avoided_tags, owned_appids=preferences.owned_appids,
        version=profile.version + 1, updated_at=utc_now(),
    )


@dataclass
class ClarificationOption:
    label: str
    updates: list[dict[str, Any]] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)


@dataclass
class PendingQuestion:
    key: str
    prompt: str
    options: list[ClarificationOption] = field(default_factory=list)
    skippable: bool = True
    scope: str = "task"
    # Older stored questions did not record whether a bare AppID should be added or removed.
    reply_operation: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PendingQuestion:
        return cls(
            key=data["key"], prompt=data["prompt"],
            options=[ClarificationOption(**option) for option in data.get("options", [])],
            skippable=data.get("skippable", True), scope=data.get("scope", "task"),
            reply_operation=data.get("reply_operation"),
        )


@dataclass
class ParseResult:
    updates: list[dict[str, Any]] = field(default_factory=list)
    questions: list[str] = field(default_factory=list)
    recognized: bool = True
    mode: str = "demo"
    warnings: list[str] = field(default_factory=list)
    intent: str = "unknown"
    scope: str = "task"
    profile_updates: list[dict[str, Any]] = field(default_factory=list)
    pending_questions: list[PendingQuestion] = field(default_factory=list)
    reply: str | None = None


@dataclass
class ToolResult:
    success: bool
    data: Any
    source: str
    queried_at: str
    error: str | None = None
    status: str = "demo"
    total_matches: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TaskState:
    task_id: str
    user_id: str
    version: int = 0
    requirements: Requirements = field(default_factory=Requirements)
    history: list[dict[str, str]] = field(default_factory=list)
    last_result: dict[str, Any] | None = None
    pending_questions: list[PendingQuestion] = field(default_factory=list)
    # A null value suppresses the entire inherited field; a list suppresses those entries.
    profile_exclusions: dict[str, list | None] = field(default_factory=dict)
    recommendation_pending: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TaskState:
        return cls(
            task_id=data["task_id"], user_id=data["user_id"],
            version=data.get("version", 0),
            requirements=Requirements.from_dict(data.get("requirements", {})),
            history=data.get("history", []), last_result=data.get("last_result"),
            pending_questions=[PendingQuestion.from_dict(question) for question in data.get("pending_questions", [])],
            profile_exclusions=data.get("profile_exclusions", {}),
            recommendation_pending=data.get("recommendation_pending", bool(
                data.get("pending_questions") and
                (data.get("last_result") or {}).get("scope") in {"task", "mixed"}
            )),
        )


@dataclass
class AgentResponse:
    status: str
    message: str
    state: TaskState
    candidates: list[dict[str, Any]] = field(default_factory=list)
    bundles: list[dict[str, Any]] = field(default_factory=list)
    evidence: list[dict[str, Any]] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    mode: str = "demo"
    warnings: list[str] = field(default_factory=list)
    intent: str = "unknown"
    scope: str = "task"
    profile: UserProfile | None = None
    catalogue_source: str = "demo"
    catalogue_dataset: str = "demo"
    matched_games: int | None = None
    candidate_offset: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
