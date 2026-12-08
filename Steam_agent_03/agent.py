"""A single, inspectable Agent workflow with replaceable data/tool adapters."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import sqlite3
from typing import Any, Callable
from uuid import uuid4

import dialogue
from config import Settings, load_settings
from dialogue import answer_pending, defer_tag_conflicts, format_question, legacy_question, overrides_question
from llm_client import DeepSeekClient, DemoParser, InvalidRequirementResponse, LLMError, is_profile_view_command
from schemas import (
    AgentResponse, PROFILE_FIELDS, ParseResult, PendingQuestion, Requirements, TaskState, ToolResult,
    UserProfile, apply_profile_updates, apply_updates, utc_now,
)
from storage import Storage
from tools import dataset500, test100
from tools import prices as price_tools
from tools.budget import plan_purchase_bundle
from tools.catalogue import load_package_games, test100_review_games
from tools import knowledge as knowledge_tools
from tools.prices import get_prices
from tools.reviews import get_review_evidence
from tools.search import COMBAT_TAG, GALGAME_TAG, SIM_TAG, load_games, search_games


CANDIDATE_PAGE_SIZE = 5
PAGE_COMMANDS = {"换一批": 1, "下一批": 1, "再推荐几款": 1, "还有别的吗": 1, "上一批": -1}


def _profile_summary(profile: UserProfile | None) -> str:
    if profile is None:
        return "尚未保存长期画像。"
    return "\n".join([
        f"喜欢的玩法：{'、'.join(profile.preferred_tags) or '未设置'}",
        f"尽量避免：{'、'.join(profile.avoided_tags) or '未设置'}",
        f"已拥有 AppID：{'、'.join(map(str, profile.owned_appids)) or '未设置'}",
    ])


class SteamAgent:
    def __init__(self, mode: str | None = None, data_path: str | Path | None = None,
                 db_path: str | Path | None = None, *, settings: Settings | None = None,
                 catalogue_source: str | None = None):
        settings = settings or load_settings()
        self.mode = mode or settings.mode
        if self.mode not in {"demo", "deepseek"}:
            raise ValueError("运行模式必须为demo或deepseek。")
        self.storage = Storage(db_path or settings.db_path)
        self.catalogue_source = catalogue_source or ("demo" if data_path is not None else settings.catalogue_source)
        if self.catalogue_source not in {"combined", "packages", "demo"}:
            raise ValueError("游戏数据源应为 combined、packages 或 demo。")
        self.catalogue_warning = None
        self.catalogue_dataset = "demo"
        if self.catalogue_source in {"combined", "packages"}:
            combined = self.catalogue_source == "combined" and dataset500.is_imported()
            if combined:
                self.catalogue_dataset = "steam_combined"
            else:
                self.catalogue_dataset = "steam_test100" if test100.is_imported() else "legacy_packages"
            try:
                self.games = load_package_games(combined=combined) if combined else load_package_games()
            except (OSError, ValueError, sqlite3.Error) as error:
                self.games = []
                self.catalogue_warning = f"项目数据包加载失败：{error}"
        else:
            self.games = load_games(data_path or settings.data_path)
            if any(game.get("source_kind") != "demo" for game in self.games):
                self.catalogue_dataset = "custom_catalogue"
        labels = sorted({game["gameplay_label"] for game in self.games if game.get("gameplay_label")})
        self.parser = DemoParser(labels) if self.mode == "demo" else DeepSeekClient(settings, labels)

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
        use_packages = self.catalogue_source in {"combined", "packages"}
        use_combined = self.catalogue_dataset == "steam_combined"
        use_snapshots = use_combined or self.catalogue_dataset == "steam_test100"
        catalogue_label = {
            "steam_test100": "Steam 真实 100 游戏数据库",
            "steam_combined": "Steam 合并游戏数据库",
            "legacy_packages": "旧项目数据包的 Steam 采集快照",
            "demo": "本地演示库",
            "custom_catalogue": "当前外部游戏目录",
        }[self.catalogue_dataset]
        warning = {
            "steam_test100": "游戏、价格和评论来自 Steam 真实 100 游戏数据库。价格以中国区采集时间为准，评论为简体中文样本。",
            "steam_combined": "游戏和中文评论来自新 500 游戏样本及原 100 游戏样本。各款价格以其中国区采集时间为准。",
            "legacy_packages": "游戏和价格来自第一包的中国区采集快照，评论依据来自第二包的玩家评论样本。价格以采集时间为准。",
            "demo": "游戏、评论和价格均来自虚构演示库，仅用于验证流程。",
            "custom_catalogue": "候选使用外部目录。价格及评论的来源与采集时间见各条记录。",
        }[self.catalogue_dataset]
        warnings = [warning]
        if self.mode == "demo":
            warnings.append("离线模式使用有限规则解析；复杂表达可切换到DeepSeek需求理解。")
        traces: list[dict[str, Any]] = []

        def finish(status: str, text: str, candidates=None, bundles=None, evidence=None, *,
                   matched_games: int | None = None, candidate_offset: int = 0,
                   keep_last_result: bool = False) -> AgentResponse:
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
                catalogue_source=self.catalogue_source,
                catalogue_dataset=self.catalogue_dataset, matched_games=matched_games, candidate_offset=candidate_offset,
            )
            if not keep_last_result:
                last_result = vars(response).copy()
                del last_result["state"], last_result["profile"]
                last_result["questions"] = [question.prompt for question in state.pending_questions]
                state.last_result = last_result
            self.storage.save_task(
                state, expected_version=expected_task_version, profile=changed_profile,
                expected_profile_version=expected_profile_version if changed_profile is not None else None,
            )
            return response

        if is_profile_view_command(message):
            parsed = ParseResult(intent="view_profile", scope="profile", mode=self.mode)
            warnings.clear()
            # Keep the active recommendation available for pagination and follow-up questions.
            return finish("profile", _profile_summary(profile), keep_last_result=True)

        pending = state.pending_questions
        active_question = pending[0] if pending else None
        previous = state.last_result or {}
        why = dialogue.asks_why(message)
        prior_usd_budget = False
        if why and previous.get("status") in {"error", "no_matches", "clarification"}:
            prior_question = next((
                turn["content"] for turn in reversed(state.history[-6:])
                if turn.get("role") == "user" and not dialogue.asks_why(turn["content"])
            ), "")
            prior_usd_budget = dialogue.usd_budget_requested(prior_question)
        if (dialogue.usd_budget_requested(message) or prior_usd_budget) and self.games and not any(
            game.get("currency") == "USD" for game in self.games
        ):
            question = dialogue.cny_market_question()
            state.pending_questions = [
                question, *(item for item in pending if item.key not in {"market_budget", "budget_minor", "region"})
            ]
            state.recommendation_pending = True
            parsed = ParseResult(intent="clarify", mode=self.mode)
            return finish("clarification", format_question(question))
        if why:
            parsed = ParseResult(intent="conversation", mode=self.mode)
            warnings.clear()
            if active_question:
                return finish("clarification", format_question(active_question))
            if previous.get("status") == "no_matches":
                return finish("conversation", previous.get("message") or "上轮没有符合当前条件的记录。")
            if previous.get("status") == "error":
                return finish("conversation", previous.get("message") or "上轮未能完成查询。")
            return finish("conversation", "你想了解上轮的推荐理由、筛选条件，还是价格来源？")

        short_answer = answer_pending(message, active_question, self.mode) if active_question else None
        candidate_offset = 0
        page_direction = PAGE_COMMANDS.get(message.rstrip("。！!？?").strip())
        if page_direction and not short_answer:
            if active_question:
                return finish("clarification", format_question(active_question))
            if (
                previous.get("status") != "ok" or not previous.get("candidates")
                or previous.get("catalogue_source") != self.catalogue_source
                or previous.get("catalogue_dataset") != self.catalogue_dataset
            ):
                return finish("conversation", "请先按当前目录完成一次推荐，再浏览其他候选。")
            current_offset = previous.get("candidate_offset", 0)
            candidate_offset = max(0, current_offset + page_direction * CANDIDATE_PAGE_SIZE)
            total = previous.get("matched_games")
            short_answer = ParseResult(intent="recommend", mode=self.mode)
            if page_direction == 1 and total is not None and candidate_offset >= total:
                parsed = short_answer
                return finish(
                    "ok", "已显示最后一批符合当前条件的游戏。", previous["candidates"],
                    previous.get("bundles"), previous.get("evidence"),
                    matched_games=total, candidate_offset=current_offset,
                )
        query = None if short_answer else knowledge_tools.knowledge_query(
            message, state.last_result, state.history, combined=use_combined,
        )
        if query is not None:
            parsed = ParseResult(intent="dataset_qa", mode=self.mode)
            warnings.clear()
            try:
                records = knowledge_tools.retrieve(query, combined=True) if use_combined else knowledge_tools.retrieve(query)
            except (OSError, ValueError) as error:
                return finish("error", f"读取数据包失败：{error}")
            traces.append(dict(name="search_dataset", source="本地 Steam 项目数据包", success=True,
                               result_count=len(records), status="ok", queried_at=utc_now()))
            if not records:
                return finish("knowledge", "两个数据包中未找到对应证据。可以补充游戏名、AppID 或具体字段。")
            answer = ""
            if self.mode == "deepseek":
                try:
                    answer, records = self.parser.answer_from_dataset(query, records)
                except LLMError as error:
                    warnings.append(f"DeepSeek 未生成回答：{error}")
            if not answer:
                answer = "本地资料摘录\n" + "\n".join(f"• {item['text'][:500]}" for item in records[:4])
                if warnings:
                    answer = warnings[-1] + "\n" + answer
            sources = "\n".join(f"【{item['source_kind']}】{item['source']}" for item in records)
            return finish("knowledge", answer + "\n\n资料来源\n" + sources, evidence=records)
        chat_reply = knowledge_tools.conversational_reply(
            message, answer_unsupported=self.mode == "demo", combined=use_combined,
        ) if short_answer is None else None
        if chat_reply is not None:
            parsed = ParseResult(intent="conversation", mode=self.mode)
            warnings.clear()
            return finish("conversation", chat_reply)
        used_local_recovery = False
        try:
            current = self.effective_requirements(state, profile, load_profile=False)
            try:
                parsed = short_answer or self.parser.parse(message, current, state.history)
            except InvalidRequirementResponse as error:
                recovered = self.parser.local_parser.recover_task(message, current)
                if recovered is None:
                    return finish("error", str(error))
                parsed = recovered
                parsed.mode = self.mode
                used_local_recovery = True
            if parsed.reply and parsed.intent == "unknown" and not (
                parsed.updates or parsed.profile_updates or parsed.pending_questions or parsed.questions
            ):
                warnings.clear()
                return finish("chat", parsed.reply)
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
            if changed_profile is not None or parsed.intent == "view_profile":
                return finish("profile", _profile_summary(changed_profile or profile))
        if state.pending_questions:
            prompt = format_question(state.pending_questions[0])
            if used_local_recovery and parsed.updates:
                prompt = f"已保存本轮可确认的条件。\n{prompt}"
            return finish("clarification", prompt)
        if parsed.scope == "profile" and not resume_recommendation and short_answer is not None:
            text = "这项偏好会应用到后续推荐。" if changed_profile is not None else "已跳过这个问题。"
            return finish("profile", text)

        def execute(name: str, function: Callable, *args, **kwargs) -> ToolResult:
            try:
                result = function(*args, **kwargs)
            except (ValueError, OSError, sqlite3.Error) as error:
                result = ToolResult(False, [], name, utc_now(), str(error), "error")
            trace = vars(result).copy()
            data = trace.pop("data")
            trace.update(name=name, result_count=len(data) if isinstance(data, list) else None)
            traces.append(trace)
            return result

        requirements = self.effective_requirements(state, changed_profile or profile, load_profile=False)
        if self.catalogue_warning:
            return finish("error", self.catalogue_warning)

        def find_candidates(offset: int) -> ToolResult:
            return execute("search_games", search_games, requirements, games=self.games,
                           limit=CANDIDATE_PAGE_SIZE, include_reviews=False, offset=offset)

        search = find_candidates(candidate_offset)
        if search.success and not search.data and candidate_offset and search.total_matches:
            # The current filter may have fewer matches after a catalogue or profile change.
            candidate_offset = 0
            search = find_candidates(candidate_offset)
        if not search.success:
            return finish("error", f"检索失败：{search.error}")
        candidates = search.data
        if not candidates:
            market = (requirements.region, requirements.currency)
            available_markets = {(game.get("region"), game.get("currency")) for game in self.games
                                 if type(game.get("price_minor")) is int and game.get("price_checked_at")}
            if requirements.budget_minor is not None and available_markets and market not in available_markets:
                labels = "、".join(f"{region}/{currency}" for region, currency in sorted(
                    (str(region), str(currency)) for region, currency in available_markets
                ))
                return finish("no_matches", f"当前预算需要 {market[0]}/{market[1]} 的价格快照。"
                              f"项目现有价格覆盖 {labels}。如需按中国区推荐，请给出人民币预算和地区。")
            gameplay_conditions = set(requirements.required_tags + requirements.preferred_tags)
            for tag, field in (
                (GALGAME_TAG, "galgame_relevance"), (SIM_TAG, "sim_management"), (COMBAT_TAG, "combat"),
            ):
                levels = {"core", "light"} if tag == COMBAT_TAG else {"core"}
                if tag in gameplay_conditions and not any(game.get(field) in levels for game in self.games):
                    return finish("no_matches", f"{catalogue_label}暂无可确认符合「{tag}」的游戏。"
                                  "已保留本次条件，可切换玩法或接入该玩法的数据。")
            return finish("no_matches", f"{catalogue_label}中没有可确认同时满足这些硬条件的游戏。"
                          "条件已保留，可以修改后重试。")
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
            candidate["price_source"] = snapshot.get("source") or candidate.get("price_source")
            candidate["price_error"] = snapshot.get("error") if not valid else None
            for field in price_tools.PRICE_SNAPSHOT_FIELDS:
                candidate[field] = snapshot.get(field)
            checked.append(candidate)
        candidates = checked
        if not candidates:
            return finish("no_matches", "价格核验后，没有能确认满足预算的候选。原有条件已保留。")
        concerns = requirements.preferred_tags + requirements.required_tags + requirements.avoided_tags
        def candidate_reviews():
            ids = [game["appid"] for game in candidates]
            review_games = test100_review_games(ids, combined=use_combined) if use_snapshots else self.games
            return get_review_evidence(ids, concerns, games=review_games)

        reviews = execute("get_review_evidence", candidate_reviews)
        evidence = reviews.data if reviews.success else []
        if not reviews.success:
            warnings.append("本轮评论查询失败，不能提供评论依据。")
        if not evidence:
            warnings.append("本轮没有匹配的评论证据，玩法风险仍需确认。")
        elif use_packages and len({item["appid"] for item in evidence}) < len(candidates):
            warnings.append("数据集仅包含部分候选的玩家评论，其余候选暂无评论样本。")
        bundle_result = execute("plan_purchase_bundle", plan_purchase_bundle,
                                candidates, prices.data, requirements.budget_minor)
        if not bundle_result.success:
            return finish("error", f"预算计算失败：{bundle_result.error}")
        bundles = bundle_result.data[:5]
        names = "、".join(game["name"] for game in candidates[:3])
        total = search.total_matches if search.total_matches is not None else len(candidates)
        text = (f"在{catalogue_label}中找到{total}款符合当前条件的游戏。"
                f"本批显示第{candidate_offset + 1}–{candidate_offset + len(candidates)}款，包括：{names}。")
        if bundles:
            best = bundles[0]
            bundle_label = "演示组合" if self.catalogue_dataset == "demo" else "按目录价格计算的组合"
            currency = "¥" if best["currency"] == "CNY" else f"{best['currency']} "
            text += (f"\n{bundle_label}：{'＋'.join(best['names'])}，"
                     f"合计{currency}{best['total_minor'] / 100:.2f}，"
                     f"剩余{currency}{best['remaining_minor'] / 100:.2f}。")
        elif requirements.budget_minor is None:
            text += "\n本轮未设置预算上限，已展示候选；提供预算后可以计算购买组合。"
        text += "\n匹配点、可能不喜欢的玩法和评论证据见结果卡；你可以继续修改条件。"
        if candidate_offset + len(candidates) < total:
            text += "\n输入「换一批」可继续查看。"
        if parsed.reply:
            text = f"{parsed.reply}\n{text}"
        return finish("ok", text, candidates=candidates, bundles=bundles, evidence=evidence,
                      matched_games=total, candidate_offset=candidate_offset)
