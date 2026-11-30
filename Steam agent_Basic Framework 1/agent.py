"""A single, inspectable Agent workflow with replaceable data/tool adapters."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

from config import Settings, load_settings
from dialogue import answer_pending, defer_tag_conflicts, format_question, legacy_question, overrides_question
from llm_client import DeepSeekClient, DemoParser, LLMError
from schemas import (
    AgentResponse, PROFILE_FIELDS, ParseResult, PendingQuestion, Requirements, TaskState, ToolResult,
    UserProfile, apply_profile_updates, apply_updates, utc_now,
)
from storage import Storage
from tools.budget import plan_purchase_bundle
from tools.prices import get_prices
from tools.reviews import get_review_evidence
from tools.search import load_games, search_games


class SteamAgent:
    def __init__(self, mode: str | None = None, data_path: str | Path | None = None,
                 db_path: str | Path | None = None, *, settings: Settings | None = None):
        settings = settings or load_settings()
        self.mode = mode or settings.mode
        if self.mode not in {"demo", "deepseek"}:
            raise ValueError("运行模式必须为demo或deepseek。")
        self.storage = Storage(db_path or settings.db_path)
        self.games = load_games(data_path or settings.data_path)
        self.parser = DemoParser() if self.mode == "demo" else DeepSeekClient(settings)

    @staticmethod
    def _new_task_state(user_id: str) -> TaskState:
        if not isinstance(user_id, str) or not user_id.strip():
            raise ValueError("用户ID不能为空。")
        return TaskState(task_id=uuid4().hex, user_id=user_id)

    def new_task(self, user_id: str = "local") -> TaskState:
        state = self._new_task_state(user_id)
        self.storage.save_task(state)
        return state

    def get_state(self, task_id: str) -> TaskState | None:
        return self.storage.get_task(task_id)

    def get_profile(self, user_id: str) -> UserProfile | None:
        return self.storage.get_profile(user_id)

    def get_task_context(self, task_id: str, user_id: str) -> tuple[TaskState | None, UserProfile | None]:
        return self.storage.get_task_context(task_id, user_id)

    def effective_requirements(
        self, state: TaskState, profile: UserProfile | None = None, *, load_profile: bool = True,
    ) -> Requirements:
        """Use saved preferences as defaults, reusing a profile already read with the task."""
        requirements = deepcopy(state.requirements)
        if profile is None and load_profile:
            profile = self.get_profile(state.user_id)
        if profile is None or profile.user_id != state.user_id:
            return requirements
        conflicts = {
            "preferred_tags": set(requirements.avoided_tags + requirements.excluded_tags),
            "avoided_tags": set(requirements.preferred_tags + requirements.required_tags),
            "owned_appids": set(),
        }
        for field in PROFILE_FIELDS:
            suppressed = state.profile_exclusions.get(field, [])
            if suppressed is None:
                continue
            own_values = getattr(requirements, field)
            excluded = conflicts[field] | set(suppressed) | set(own_values)
            own_values.extend(value for value in getattr(profile, field) if value not in excluded)
        return requirements

    @staticmethod
    def _apply_task_updates(state: TaskState, updates: list[dict[str, Any]]) -> list[PendingQuestion]:
        proposed = apply_updates(state.requirements, updates)
        for update in updates:
            field = update["field"]
            if field not in PROFILE_FIELDS:
                continue
            operation = update["operation"]
            if operation in {"set", "clear"}:
                state.profile_exclusions[field] = None
            elif operation == "remove" and state.profile_exclusions.get(field, []) is not None:
                value = update["value"]
                removed = value if isinstance(value, list) else [value]
                previous = state.profile_exclusions.get(field, [])
                state.profile_exclusions[field] = list(dict.fromkeys(previous + removed))
        conflicts = defer_tag_conflicts(state.requirements, proposed)
        state.requirements = proposed
        return conflicts

    def run(self, message: str, user_id: str = "local", task_id: str | None = None) -> AgentResponse:
        if not isinstance(message, str) or not message.strip():
            raise ValueError("请输入选购需求。")
        if len(message) > 3000:
            raise ValueError("单条消息请控制在3000字以内。")
        message = message.strip()
        if task_id is None:
            state = self._new_task_state(user_id)
            profile = self.get_profile(user_id)
            expected_task_version = None
        else:
            state, profile = self.get_task_context(task_id, user_id)
            if state is None:
                raise ValueError("任务不存在，请新建选购任务。")
            expected_task_version = state.version
        expected_profile_version = profile.version if profile else None
        changed_profile = None
        parsed = ParseResult(mode=self.mode)
        if not state.pending_questions and state.last_result and "intent" not in state.last_result:
            state.pending_questions = [legacy_question(question) for question in state.last_result.get("questions", [])]
        warning = "游戏、评论和价格均来自虚构演示库，仅用于验证流程。"
        warnings = [warning]
        if self.mode == "demo":
            warnings.append("离线模式使用有限规则解析；复杂表达可切换到DeepSeek需求理解。")
        traces: list[dict[str, Any]] = []

        def finish(status: str, text: str, candidates=None, bundles=None, evidence=None) -> AgentResponse:
            if changed_profile is not None:
                text = f"已更新长期画像。\n{text}"
            state.version += 1
            state.history.extend([
                {"role": "user", "content": message},
                {"role": "assistant", "content": text},
            ])
            response = AgentResponse(
                status=status, message=text, state=state,
                candidates=candidates or [], bundles=bundles or [], evidence=evidence or [],
                tool_calls=traces, mode=self.mode, warnings=warnings,
                intent=parsed.intent, scope=parsed.scope, profile=changed_profile or profile,
            )
            last_result = vars(response).copy()
            del last_result["state"], last_result["profile"]
            last_result["questions"] = [question.prompt for question in state.pending_questions]
            state.last_result = last_result
            self.storage.save_task(
                state, expected_version=expected_task_version, profile=changed_profile,
                expected_profile_version=expected_profile_version if changed_profile is not None else None,
            )
            return response

        pending = state.pending_questions
        active_question = pending[0] if pending else None
        short_answer = answer_pending(message, active_question, self.mode) if active_question else None
        try:
            parsed = short_answer or self.parser.parse(
                message, self.effective_requirements(state, profile, load_profile=False), state.history
            )
            updated_profile = None
            if parsed.profile_updates:
                updated_profile = apply_profile_updates(profile or UserProfile(state.user_id), parsed.profile_updates)
            conflicts = self._apply_task_updates(state, parsed.updates)
        except (LLMError, ValueError) as error:
            return finish("error", str(error))

        changed_profile = updated_profile
        warnings.extend(parsed.warnings)
        next_questions = parsed.pending_questions or [legacy_question(question) for question in parsed.questions]
        retained = {
            (question.scope, question.key): question for question in pending
            if not (
                short_answer is not None and question is active_question and not short_answer.pending_questions
            )
            and not overrides_question(question, parsed)
        }
        for question in next_questions + conflicts:
            if question.scope == "task" and question.key == "unknown" and any(
                scope == "task" and key != "unknown" for scope, key in retained
            ):
                continue
            retained[(question.scope, question.key)] = question
        if any(scope == "task" and key != "unknown" for scope, key in retained):
            retained.pop(("task", "unknown"), None)
        state.pending_questions = list(retained.values())
        if state.pending_questions and (
            parsed.scope == "mixed" or parsed.updates or parsed.intent == "recommend"
            or any(question.scope == "task" and question.key != "unknown" for question in next_questions)
        ):
            state.recommendation_pending = True
        resume_recommendation = state.recommendation_pending and not state.pending_questions
        if resume_recommendation:
            state.recommendation_pending = False

        if parsed.scope == "profile" and not resume_recommendation and not next_questions and short_answer is None:
            selected_profile = changed_profile or profile or UserProfile(state.user_id)
            if changed_profile is not None or parsed.intent == "view_profile":
                fields = [
                    f"喜欢的玩法：{'、'.join(selected_profile.preferred_tags) or '未设置'}",
                    f"尽量避免：{'、'.join(selected_profile.avoided_tags) or '未设置'}",
                    f"已拥有 AppID：{'、'.join(map(str, selected_profile.owned_appids)) or '未设置'}",
                ]
                return finish("profile", "\n".join(fields))
        if state.pending_questions:
            return finish("clarification", format_question(state.pending_questions[0]))
        if parsed.scope == "profile" and not resume_recommendation and short_answer is not None:
            text = "这项偏好会应用到后续推荐。" if changed_profile is not None else "已跳过这个问题。"
            return finish("profile", text)

        def execute(name: str, function: Callable, *args, **kwargs) -> ToolResult:
            try:
                result = function(*args, **kwargs)
            except (ValueError, OSError) as error:
                result = ToolResult(False, [], name, utc_now(), str(error), "error")
            trace = vars(result).copy()
            data = trace.pop("data")
            trace.update(name=name, result_count=len(data) if isinstance(data, list) else None)
            traces.append(trace)
            return result

        requirements = self.effective_requirements(state, changed_profile or profile, load_profile=False)
        search = execute("search_games", search_games, requirements, games=self.games, limit=5)
        if not search.success:
            return finish("error", f"检索失败：{search.error}")
        candidates = search.data
        if not candidates:
            return finish("no_matches", "当前演示库中没有同时满足这些硬条件的游戏。条件已保留，请明确修改预算或玩法后重试。")
        appids = [game["appid"] for game in candidates]
        prices = execute("get_prices", get_prices, appids, region=requirements.region,
                         currency=requirements.currency, games=self.games)
        if not prices.success:
            return finish("error", f"价格查询失败：{prices.error}")
        snapshots = {price["appid"]: price for price in prices.data}
        checked = []
        for candidate in candidates:
            snapshot = snapshots.get(candidate["appid"], {})
            available = snapshot.get("available", False)
            amount = snapshot.get("price_minor")
            valid = (
                available and type(amount) is int and amount >= 0
                and snapshot.get("currency") == requirements.currency
                and snapshot.get("region") == requirements.region
                and snapshot.get("edition") == candidate.get("edition")
            )
            if requirements.budget_minor is not None and (not valid or amount > requirements.budget_minor):
                continue
            candidate["price_minor"] = amount if valid else None
            candidate["price_checked_at"] = snapshot.get("price_checked_at")
            checked.append(candidate)
        candidates = checked
        if not candidates:
            return finish("no_matches", "价格核验后，没有能确认满足预算的候选。原有条件已保留。")
        concerns = requirements.preferred_tags + requirements.required_tags + requirements.avoided_tags
        reviews = execute("get_review_evidence", get_review_evidence,
                          [game["appid"] for game in candidates], concerns, games=self.games)
        evidence = reviews.data if reviews.success else []
        if not reviews.success:
            warnings.append("本轮评论查询失败，不能提供评论依据。")
        if not evidence:
            warnings.append("本轮没有匹配的评论证据，玩法风险仍需确认。")
        bundle_result = execute("plan_purchase_bundle", plan_purchase_bundle,
                                candidates, prices.data, requirements.budget_minor)
        if not bundle_result.success:
            return finish("error", f"预算计算失败：{bundle_result.error}")
        bundles = bundle_result.data[:5]
        names = "、".join(game["name"] for game in candidates[:3])
        text = f"在本地演示库中找到{len(candidates)}款符合硬条件的候选，优先查看：{names}。"
        if bundles:
            best = bundles[0]
            text += f"\n演示组合：{'＋'.join(best['names'])}，合计¥{best['total_minor'] / 100:.2f}，剩余¥{best['remaining_minor'] / 100:.2f}。"
        elif requirements.budget_minor is None:
            text += "\n本轮未设置预算上限，已展示候选；提供预算后可以计算购买组合。"
        text += "\n匹配点、可能不喜欢的玩法和评论证据见结果卡；你可以继续修改条件。"
        return finish("ok", text, candidates=candidates, bundles=bundles, evidence=evidence)
