"""Regression checks for persistent user memory and resumable clarification."""

from __future__ import annotations

from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from agent import SteamAgent
from schemas import ClarificationOption, PendingQuestion, Requirements, TaskState, UserProfile, apply_profile_updates, apply_updates
from storage import StateConflictError, Storage


class AtomicProfileStorageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="steam-profile-storage-")
        self.addCleanup(directory.cleanup)
        self.db_path = Path(directory.name) / "tasks.sqlite3"
        self.storage = Storage(self.db_path)

    def test_task_only_write_does_not_create_a_profile(self):
        self.storage.save_task(TaskState(task_id="a", user_id="alice"))
        self.assertIsNone(self.storage.get_profile("alice"))
        self.assertIsNone(self.storage.get_profile("bob"))

    def test_task_and_profile_are_saved_and_reopened_together(self):
        profile = UserProfile(
            user_id="alice", preferred_tags=["探索"], avoided_tags=["重复刷资源"],
            owned_appids=[910000001], version=1,
        )
        self.storage.save_task(TaskState(task_id="a", user_id="alice"), profile=profile)
        reopened = Storage(self.db_path)
        loaded = reopened.get_profile("alice")
        self.assertEqual(["探索"], loaded.preferred_tags)
        self.assertEqual(["重复刷资源"], loaded.avoided_tags)
        self.assertEqual([910000001], loaded.owned_appids)
        self.assertEqual(1, loaded.version)
        self.assertTrue(loaded.updated_at)
        self.assertIsNotNone(reopened.get_task("a", user_id="alice"))
        self.assertIsNone(reopened.get_profile("bob"))

    def test_duplicate_profile_insert_rolls_back_new_task(self):
        original = UserProfile(user_id="alice", preferred_tags=["探索"], version=1)
        self.storage.save_task(TaskState(task_id="a", user_id="alice"), profile=original)
        with self.assertRaises(StateConflictError):
            self.storage.save_task(
                TaskState(task_id="b", user_id="alice"),
                profile=UserProfile(user_id="alice", preferred_tags=["经营"], version=1),
            )
        self.assertIsNone(self.storage.get_task("b"))
        self.assertEqual(["探索"], self.storage.get_profile("alice").preferred_tags)
        self.assertEqual(0, self.storage.get_task("a").version)

    def test_accumulated_library_roundtrips_beyond_single_edit_limit(self):
        ids = list(range(1, 151))
        edits = [{"field": "owned_appids", "operation": "add", "value": group}
                 for group in (ids[:100], ids[100:])]
        task = TaskState(task_id="large", user_id="alice", requirements=apply_updates(Requirements(), edits))
        profile = apply_profile_updates(UserProfile("alice"), edits)
        self.storage.save_task(task, profile=profile)
        loaded, saved_profile = self.storage.get_task_context("large", "alice")
        self.assertEqual(ids, loaded.requirements.owned_appids)
        self.assertEqual(ids, saved_profile.owned_appids)

        # A failing second edit must leave the caller's original profile untouched.
        with self.assertRaises(ValueError):
            apply_profile_updates(saved_profile, [
                {"field": "owned_appids", "operation": "clear"},
                {"field": "owned_appids", "operation": "add", "value": ids},
            ])
        self.assertEqual(ids, saved_profile.owned_appids)
        with self.assertRaises(ValueError):
            Requirements.from_dict({"owned_appids": ids + [False]})

    def test_stale_profile_write_rolls_back_task_update(self):
        self.storage.save_task(
            TaskState(task_id="a", user_id="alice"),
            profile=UserProfile(user_id="alice", preferred_tags=["探索"], version=1),
        )
        self.storage.save_task(
            TaskState(task_id="b", user_id="alice"),
            profile=UserProfile(user_id="alice", preferred_tags=["剧情"], version=2),
            expected_profile_version=1,
        )
        stale_task = self.storage.get_task("a")
        stale_task.version = 1
        stale_task.requirements.budget_minor = 100
        with self.assertRaises(StateConflictError):
            self.storage.save_task(
                stale_task, expected_version=0,
                profile=UserProfile(user_id="alice", preferred_tags=["经营"], version=2),
                expected_profile_version=1,
            )
        self.assertEqual(0, self.storage.get_task("a").version)
        self.assertIsNone(self.storage.get_task("a").requirements.budget_minor)
        self.assertEqual(2, self.storage.get_profile("alice").version)
        self.assertEqual(["剧情"], self.storage.get_profile("alice").preferred_tags)

    def test_stale_task_write_cannot_create_a_profile(self):
        self.storage.save_task(TaskState(task_id="a", user_id="alice"))
        stale = self.storage.get_task("a")
        stale.version = 1
        with self.assertRaises(StateConflictError):
            self.storage.save_task(
                stale, expected_version=99,
                profile=UserProfile(user_id="alice", preferred_tags=["探索"], version=1),
            )
        self.assertIsNone(self.storage.get_profile("alice"))
        self.assertEqual(0, self.storage.get_task("a").version)

    def test_owner_mismatch_changes_neither_task_nor_profile(self):
        self.storage.save_task(TaskState(task_id="a", user_id="alice"))
        state = self.storage.get_task("a")
        state.version = 1
        with self.assertRaises(PermissionError):
            self.storage.save_task(
                state, expected_version=0,
                profile=UserProfile(user_id="bob", preferred_tags=["探索"], version=1),
            )
        self.assertEqual(0, self.storage.get_task("a").version)
        self.assertIsNone(self.storage.get_profile("alice"))
        self.assertIsNone(self.storage.get_profile("bob"))

    def test_legacy_task_json_without_memory_fields_loads(self):
        legacy = {
            "task_id": "legacy", "user_id": "alice", "version": 3,
            "requirements": {"budget_minor": 10000, "required_languages": ["简体中文"]},
            "history": [{"role": "user", "content": "预算100元，中文"}],
            "last_result": None,
        }
        with closing(sqlite3.connect(self.db_path)) as connection:
            connection.execute(
                "INSERT INTO tasks VALUES (?, ?, ?, ?, ?)",
                ("legacy", "alice", 3, json.dumps(legacy, ensure_ascii=False), "2026-11-16T00:00:00+00:00"),
            )
            connection.commit()
        loaded = Storage(self.db_path).get_task("legacy", user_id="alice")
        self.assertEqual(10000, loaded.requirements.budget_minor)
        self.assertEqual(["简体中文"], loaded.requirements.required_languages)
        self.assertEqual(3, loaded.version)
        self.assertEqual([], loaded.pending_questions)
        self.assertEqual({}, loaded.profile_exclusions)
        self.assertIsNone(self.storage.get_profile("alice"))


class PersistentMemoryWorkflowTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="steam-memory-workflow-")
        self.addCleanup(directory.cleanup)
        self.db_path = Path(directory.name) / "agent.sqlite3"
        self.agent = SteamAgent(mode="demo", catalogue_source="demo", db_path=self.db_path)
        self.task = self.agent.new_task(user_id="alice")

    def send(self, message, *, user_id="alice", task_id=None, agent=None):
        return (agent or self.agent).run(
            message, user_id=user_id, task_id=task_id or self.task.task_id,
        )

    def profile(self, *, agent=None, user_id="alice"):
        profile = (agent or self.agent).get_profile(user_id)
        self.assertIsNotNone(profile)
        return profile

    def test_profile_only_save_and_view_do_not_create_task_preferences(self):
        saved = self.send("记住我喜欢探索")
        self.assertEqual("profile", saved.status)
        self.assertEqual("profile", saved.scope)
        self.assertEqual([], saved.state.requirements.preferred_tags)
        self.assertEqual([], saved.candidates)
        self.assertEqual([], saved.tool_calls)
        self.assertIn("探索", self.profile().preferred_tags)
        before = deepcopy(self.profile().to_dict())
        viewed = self.send("查看我的画像")
        self.assertEqual("profile", viewed.status)
        self.assertEqual("profile", viewed.scope)
        self.assertEqual(before, self.profile().to_dict())
        self.assertEqual([], viewed.state.requirements.preferred_tags)

    def test_deepseek_profile_lookup_reads_saved_values_without_consuming_clarification(self):
        self.send("记住我喜欢探索")
        self.send("记住我不喜欢重复刷资源")
        self.send("记住我已经拥有 AppID 413150")
        first = self.send("预算130元，不想太肝")
        before = self.profile().to_dict()
        engine = SteamAgent(mode="deepseek", catalogue_source="demo", db_path=self.db_path)
        with patch.object(engine.parser, "parse", side_effect=AssertionError("unexpected model call")) as parse:
            viewed = self.send("能帮我查看一下我的长期画像吗？", agent=engine)
            self.assertEqual("profile", viewed.status)
            self.assertEqual("view_profile", viewed.intent)
            self.assertIn("喜欢的玩法：探索", viewed.message)
            self.assertIn("尽量避免：重复刷资源", viewed.message)
            self.assertIn("已拥有 AppID：413150", viewed.message)
            state = engine.get_state(self.task.task_id)
            self.assertEqual(first.state.requirements, state.requirements)
            self.assertEqual(first.state.pending_questions, state.pending_questions)
            self.assertEqual(first.state.last_result, state.last_result)
            self.assertEqual(before, engine.get_profile("alice").to_dict())
            resumed = self.send("后者", agent=engine)
        parse.assert_not_called()
        self.assertEqual("ok", resumed.status)
        self.assertEqual(13000, resumed.state.requirements.budget_minor)
        self.assertIn("高强度操作", resumed.state.requirements.avoided_tags)

    def test_empty_profile_lookup_leaves_recommendation_available_for_paging(self):
        first = self.send("预算200元，帮我推荐游戏。")
        self.assertEqual("ok", first.status)
        self.assertGreater(first.matched_games, len(first.candidates))
        engine = SteamAgent(mode="deepseek", catalogue_source="demo", db_path=self.db_path)
        with patch.object(engine.parser, "parse", side_effect=AssertionError("unexpected model call")) as parse:
            viewed = self.send("我的画像是什么？", agent=engine)
            self.assertEqual("profile", viewed.status)
            self.assertEqual("尚未保存长期画像。", viewed.message)
            self.assertIsNone(engine.get_profile("alice"))
            self.assertEqual(first.state.last_result, viewed.state.last_result)
            next_page = self.send("换一批", agent=engine)
        parse.assert_not_called()
        self.assertEqual("ok", next_page.status)
        self.assertEqual(5, next_page.candidate_offset)
        self.assertEqual(20000, next_page.state.requirements.budget_minor)

    def test_profile_clarification_waits_then_updates_only_long_term_memory(self):
        pending = self.send("记住我不喜欢太肝")
        self.assertEqual("clarification", pending.status)
        self.assertTrue(pending.state.pending_questions)
        self.assertIsNone(self.agent.storage.get_profile("alice"))
        self.assertEqual([], pending.state.requirements.avoided_tags)
        resolved = self.send("前者")
        self.assertEqual("profile", resolved.status)
        self.assertIn("重复刷资源", self.profile().avoided_tags)
        self.assertEqual([], resolved.state.requirements.avoided_tags)
        self.assertEqual([], resolved.state.pending_questions)

    def test_skipping_profile_clarification_does_not_save_a_preference(self):
        self.send("记住我不喜欢太肝")
        skipped = self.send("跳过这个问题")
        self.assertEqual([], skipped.state.pending_questions)
        self.assertEqual([], skipped.state.requirements.avoided_tags)
        self.assertIsNone(self.agent.storage.get_profile("alice"))

    def test_profile_remove_and_clear_preserve_task_budget(self):
        self.send("预算100元，中文单机")
        self.send("记住我喜欢探索")
        self.send("记住我不喜欢重复刷资源")
        removed = self.send("忘掉我喜欢探索的偏好")
        self.assertEqual("profile", removed.status)
        self.assertNotIn("探索", self.profile().preferred_tags)
        self.assertIn("重复刷资源", self.profile().avoided_tags)
        self.assertEqual(10000, removed.state.requirements.budget_minor)
        cleared = self.send("清空我的画像")
        self.assertEqual("profile", cleared.status)
        self.assertEqual([], self.profile().preferred_tags)
        self.assertEqual([], self.profile().avoided_tags)
        self.assertEqual([], self.profile().owned_appids)
        self.assertEqual(10000, cleared.state.requirements.budget_minor)
        self.assertEqual(["简体中文"], cleared.state.requirements.required_languages)
        self.assertEqual("singleplayer", cleared.state.requirements.play_mode)

    def test_owned_game_removal_by_number_survives_reopen(self):
        self.send("记住我已拥有 AppID 123")
        self.send("记住我已拥有的游戏")
        self.send("456")
        pending = self.send("忘掉我已拥有的游戏")
        self.assertIn("移除", pending.message)
        reopened = SteamAgent(mode="demo", catalogue_source="demo", db_path=self.db_path)
        self.send("123", agent=reopened)
        self.assertEqual([456], self.profile(agent=reopened).owned_appids)

    def test_old_ownership_question_confirms_direction_before_writing(self):
        self.send("记住我已拥有 AppID 123")
        state = self.agent.get_state(self.task.task_id)
        state.pending_questions = [PendingQuestion.from_dict({
            "key": "owned_appids", "prompt": "请输入游戏 AppID。", "scope": "profile",
        })]
        state.version += 1
        self.agent.storage.save_task(state, expected_version=state.version - 1)
        response = self.send("123")
        self.assertEqual("clarification", response.status)
        self.assertEqual([123], self.profile().owned_appids)
        self.send("从已拥有列表移除")
        self.assertEqual([], self.profile().owned_appids)

    def test_negated_clear_and_how_to_question_preserve_saved_memory(self):
        self.send("记住我喜欢探索")
        self.send("记住我不喜欢重复刷资源")
        before = deepcopy(self.profile().to_dict())
        for message in ("不要清空我的画像", "如何清空我的画像？"):
            with self.subTest(message=message):
                self.send(message)
                self.assertEqual(before, self.profile().to_dict())

    def test_open_and_choice_questions_are_answered_in_order(self):
        first = self.send("预算一百元，需要中文，在Windows或Mac上玩")
        self.assertEqual(["budget_minor", "platform"], [item.key for item in first.state.pending_questions])
        second = self.send("110")
        self.assertEqual(11000, second.state.requirements.budget_minor)
        self.assertEqual(["platform"], [item.key for item in second.state.pending_questions])
        third = self.send("后者")
        self.assertEqual("mac", third.state.requirements.platform)
        self.assertEqual(["简体中文"], third.state.requirements.required_languages)
        self.assertEqual([], third.state.pending_questions)

    def test_task_question_does_not_discard_pending_profile_question(self):
        response = self.send("预算一百元，记住我喜欢的玩法")
        self.assertEqual(
            [("task", "budget_minor"), ("profile", "unknown")],
            [(question.scope, question.key) for question in response.state.pending_questions],
        )
        next_turn = self.send("100元")
        self.assertEqual("clarification", next_turn.status)
        self.assertEqual(10000, next_turn.state.requirements.budget_minor)
        self.assertEqual(["profile"], [question.scope for question in next_turn.state.pending_questions])
        finished = self.send("记住我喜欢探索")
        self.assertEqual([], finished.state.pending_questions)
        self.assertEqual("ok", finished.status)
        self.assertTrue(finished.candidates)
        self.assertEqual(["探索"], self.profile().preferred_tags)

    def test_mixed_request_resumes_shopping_after_profile_answer_or_skip(self):
        for answer in ("前者", "跳过"):
            with self.subTest(answer=answer):
                owner = "player-" + answer
                first = self.agent.run("预算100元，记住我不想太肝", user_id=owner)
                self.assertEqual("clarification", first.status)
                self.agent.run("查看我的画像", user_id=owner, task_id=first.state.task_id)
                reopened = SteamAgent(mode="demo", catalogue_source="demo", db_path=self.db_path)
                result = reopened.run(answer, user_id=owner, task_id=first.state.task_id)
                self.assertEqual("ok", result.status)
                self.assertTrue(result.candidates)
                self.assertTrue(all(game["price_minor"] <= 10000 for game in result.candidates))
                self.assertFalse(result.state.recommendation_pending)
                self.assertEqual([], result.state.requirements.avoided_tags)
                if answer == "前者":
                    self.assertEqual(["重复刷资源"], reopened.get_profile(owner).avoided_tags)
                else:
                    self.assertIsNone(reopened.get_profile(owner))

    def test_shared_alias_does_not_fall_through_to_the_main_parser(self):
        self.task.pending_questions = [
            PendingQuestion("play_mode", "请选择一种游玩方式", [
                ClarificationOption(label, [{"field": "play_mode", "operation": "set", "value": mode}], ["单机"])
                for label, mode in [("自己玩", "singleplayer"), ("和朋友玩", "multiplayer")]
            ]),
            PendingQuestion("platform", "使用哪个平台？"),
        ]
        self.task.version = 1
        self.agent.storage.save_task(self.task, expected_version=0)
        response = self.send("单机")
        self.assertEqual("clarification", response.status)
        self.assertIsNone(response.state.requirements.play_mode)
        self.assertEqual(
            ["play_mode", "platform"], [question.key for question in response.state.pending_questions]
        )

    def test_conflicting_tag_is_deferred_alongside_a_confirmed_budget(self):
        self.send("预算150元，必须是塔防")
        conflict = self.send("预算改100元，不要塔防")
        self.assertEqual("clarification", conflict.status)
        self.assertEqual(10000, conflict.state.requirements.budget_minor)
        self.assertEqual(["塔防"], conflict.state.requirements.required_tags)
        self.assertEqual(["tag_conflict:塔防"], [item.key for item in conflict.state.pending_questions])
        resolved = self.send("后者")
        self.assertEqual([], resolved.state.requirements.required_tags)
        self.assertEqual(["塔防"], resolved.state.requirements.excluded_tags)
        self.assertEqual([], resolved.state.pending_questions)

    def test_mixed_budget_and_remember_are_kept_in_separate_scopes(self):
        response = self.send("预算100元，记住我喜欢探索")
        self.assertEqual("mixed", response.scope)
        self.assertEqual(10000, response.state.requirements.budget_minor)
        self.assertEqual([], response.state.requirements.preferred_tags)
        self.assertIn("探索", self.profile().preferred_tags)
        effective = self.agent.effective_requirements(response.state, self.profile())
        self.assertIn("探索", effective.preferred_tags)
        self.assertEqual(10000, effective.budget_minor)
        self.assertFalse(hasattr(self.profile(), "budget_minor"))

    def test_task_only_preference_does_not_change_saved_profile(self):
        self.send("记住我喜欢探索")
        before = deepcopy(self.profile().to_dict())
        response = self.send("这次喜欢剧情，预算100元")
        self.assertEqual("task", response.scope)
        self.assertIn("剧情", response.state.requirements.preferred_tags)
        self.assertEqual(before, self.profile().to_dict())
        effective = self.agent.effective_requirements(response.state)
        self.assertIn("剧情", effective.preferred_tags)
        self.assertIn("探索", effective.preferred_tags)

    def test_new_task_inherits_only_saved_profile_after_reopen(self):
        self.send("预算100元，中文单机，这次喜欢剧情")
        self.send("记住我喜欢探索")
        reopened = SteamAgent(mode="demo", catalogue_source="demo", db_path=self.db_path)
        new_task = reopened.new_task(user_id="alice")
        self.assertIsNone(new_task.requirements.budget_minor)
        self.assertEqual([], new_task.requirements.required_languages)
        self.assertIsNone(new_task.requirements.play_mode)
        self.assertEqual([], new_task.requirements.preferred_tags)
        effective = reopened.effective_requirements(new_task, self.profile(agent=reopened))
        self.assertIn("探索", effective.preferred_tags)
        self.assertNotIn("剧情", effective.preferred_tags)
        self.assertIsNone(effective.budget_minor)
        self.assertEqual([], effective.required_languages)
        self.assertIsNone(effective.play_mode)
        original = reopened.get_state(self.task.task_id)
        self.assertEqual(10000, original.requirements.budget_minor)
        self.assertIn("剧情", original.requirements.preferred_tags)

    def test_users_have_independent_profiles(self):
        self.send("记住我喜欢探索")
        bob_task = self.agent.new_task(user_id="bob")
        bob = self.send("记住我喜欢剧情", user_id="bob", task_id=bob_task.task_id)
        self.assertEqual("profile", bob.status)
        self.assertIn("剧情", self.profile(user_id="bob").preferred_tags)
        self.assertNotIn("探索", self.profile(user_id="bob").preferred_tags)
        self.assertIn("探索", self.profile().preferred_tags)
        self.assertNotIn("剧情", self.profile().preferred_tags)
        bob_effective = self.agent.effective_requirements(bob.state)
        self.assertNotIn("探索", bob_effective.preferred_tags)
        with self.assertRaises(PermissionError):
            self.send("清空我的画像", user_id="bob")
        self.assertIn("探索", self.profile().preferred_tags)

    def test_current_task_can_oppose_profile_defaults_without_rewriting_them(self):
        self.send("记住我喜欢探索")
        self.send("记住我不喜欢动作")
        before = deepcopy(self.profile().to_dict())
        response = self.send("预算150元，这次不要探索，这次喜欢动作")
        effective = self.agent.effective_requirements(response.state, self.profile())
        self.assertIn("探索", effective.excluded_tags)
        self.assertNotIn("探索", effective.preferred_tags)
        self.assertIn("动作", effective.preferred_tags)
        self.assertNotIn("动作", effective.avoided_tags)
        self.assertEqual(before, self.profile().to_dict())
        next_task = self.agent.new_task(user_id="alice")
        inherited = self.agent.effective_requirements(next_task)
        self.assertIn("探索", inherited.preferred_tags)
        self.assertIn("动作", inherited.avoided_tags)
        self.assertNotIn("探索", inherited.excluded_tags)

    def test_relative_choice_resolves_structured_question(self):
        for answer, expected in [("前者", "重复刷资源"), ("后者", "高强度操作"), ("第二种", "高强度操作")]:
            with self.subTest(answer=answer):
                task = self.agent.new_task(user_id="alice")
                pending = self.send("预算150元，中文单机，不要太肝", task_id=task.task_id)
                self.assertEqual("clarification", pending.status)
                self.assertTrue(pending.state.pending_questions)
                resolved = self.send(answer, task_id=task.task_id)
                self.assertEqual("ok", resolved.status)
                self.assertEqual([], resolved.state.pending_questions)
                self.assertIn(expected, resolved.state.requirements.avoided_tags)
                self.assertEqual(15000, resolved.state.requirements.budget_minor)
                self.assertEqual(["简体中文"], resolved.state.requirements.required_languages)
                self.assertEqual("singleplayer", resolved.state.requirements.play_mode)

    def test_pending_question_survives_unrelated_update_and_reopen(self):
        first = self.send("预算150元，中文单机，不要太肝")
        self.assertEqual("clarification", first.status)
        updated = self.send("预算改100元")
        self.assertEqual("clarification", updated.status)
        self.assertEqual(10000, updated.state.requirements.budget_minor)
        self.assertTrue(updated.state.pending_questions)
        self.assertFalse(updated.candidates)
        reopened = SteamAgent(mode="demo", catalogue_source="demo", db_path=self.db_path)
        loaded = reopened.get_state(self.task.task_id)
        self.assertTrue(loaded.pending_questions)
        resolved = self.send("前者", agent=reopened)
        self.assertEqual("ok", resolved.status)
        self.assertIn("重复刷资源", resolved.state.requirements.avoided_tags)
        self.assertEqual(10000, resolved.state.requirements.budget_minor)
        self.assertEqual([], resolved.state.pending_questions)

    def test_viewing_profile_does_not_consume_a_pending_question(self):
        self.send("预算150元，中文单机，不要太肝")
        viewed = self.send("查看我的画像")
        self.assertEqual("profile", viewed.status)
        self.assertTrue(viewed.state.pending_questions)
        resolved = self.send("后者")
        self.assertEqual("ok", resolved.status)
        self.assertIn("高强度操作", resolved.state.requirements.avoided_tags)

    def test_skip_clears_question_without_inventing_a_preference(self):
        self.send("预算150元，中文单机，不要太肝")
        skipped = self.send("跳过这个问题")
        self.assertEqual("ok", skipped.status)
        self.assertEqual([], skipped.state.pending_questions)
        self.assertEqual([], skipped.state.requirements.avoided_tags)
        after = self.send("预算改100元")
        self.assertEqual("ok", after.status)
        self.assertEqual([], after.state.pending_questions)
        profile = self.agent.get_profile("alice")
        self.assertTrue(profile is None or not profile.avoided_tags)

    def test_legacy_taigan_question_can_be_answered_after_reopen(self):
        legacy_prompt = "你说的“太肝”主要指重复刷资源，还是高强度操作？"
        legacy = {
            "task_id": "legacy-question", "user_id": "alice", "version": 1,
            "requirements": {"budget_minor": 15000, "required_languages": ["简体中文"], "play_mode": "singleplayer"},
            "history": [
                {"role": "user", "content": "预算150元，中文单机，不要太肝"},
                {"role": "assistant", "content": legacy_prompt},
            ],
            "last_result": {"status": "clarification", "message": legacy_prompt, "questions": [legacy_prompt]},
        }
        with closing(sqlite3.connect(self.db_path)) as connection:
            connection.execute(
                "INSERT INTO tasks VALUES (?, ?, ?, ?, ?)",
                ("legacy-question", "alice", 1, json.dumps(legacy, ensure_ascii=False), "2026-11-16T00:00:00+00:00"),
            )
            connection.commit()
        reopened = SteamAgent(mode="demo", catalogue_source="demo", db_path=self.db_path)
        resolved = self.send("后者", task_id="legacy-question", agent=reopened)
        self.assertEqual("ok", resolved.status)
        self.assertIn("高强度操作", resolved.state.requirements.avoided_tags)
        self.assertEqual(15000, resolved.state.requirements.budget_minor)
        self.assertEqual([], resolved.state.pending_questions)


if __name__ == "__main__":
    unittest.main()
