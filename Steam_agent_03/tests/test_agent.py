"""Behavior checks spanning parsing, tool execution and persisted task state."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent import SteamAgent
from evaluation.run import check_response


class SteamAgentBehaviorTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="steam-agent-tests-")
        self.addCleanup(self.directory.cleanup)
        self.db_path = Path(self.directory.name) / "agent.sqlite3"
        self.agent = SteamAgent(mode="demo", catalogue_source="demo", db_path=self.db_path)
        self.task = self.agent.new_task(user_id="alice")

    def send(self, message):
        return self.agent.run(message, user_id="alice", task_id=self.task.task_id)

    def assert_consistent(self, response):
        self.assertEqual([], check_response(response, {}))

    def test_usd_budget_and_why_clarify_market_without_asking_model(self):
        engine = SteamAgent(mode="deepseek", catalogue_source="demo", db_path=self.db_path)
        with patch.object(engine.parser, "parse", side_effect=AssertionError("expected local handling")):
            first = engine.run("Can you give me a representation within a budget of 100$", user_id="alice")
            self.assertEqual("clarification", first.status)
            self.assertIn("美元", first.message)
            self.assertIsNone(first.state.requirements.budget_minor)
            why = engine.run("WHy", user_id="alice", task_id=first.state.task_id)
            self.assertEqual("clarification", why.status)
            self.assertIn("中国区", why.message)
            result = engine.run("CNY 100", user_id="alice", task_id=first.state.task_id)
        self.assertEqual("ok", result.status)
        self.assertEqual(10000, result.state.requirements.budget_minor)
        self.assertEqual("CNY", result.state.requirements.currency)
        self.assertTrue(result.candidates)

    def test_usd_budget_can_be_followed_by_an_introduction_without_a_cap(self):
        pending = self.send("推荐 USD 100 以内的游戏")
        self.assertEqual("clarification", pending.status)
        result = self.send("先介绍游戏")
        self.assertEqual("ok", result.status)
        self.assertTrue(result.candidates)
        self.assertIsNone(result.state.requirements.budget_minor)
        self.assertEqual([], result.bundles)

    def test_feedback_preserves_conditions_and_recalculates_bundles(self):
        first = self.send("预算150元，需要中文和单机，喜欢探索，不想重复刷资源")
        self.assertEqual("ok", first.status)
        second = self.send("预算改成100元，不要经营类")
        self.assertEqual("ok", second.status)
        requirements = second.state.requirements
        self.assertEqual(10000, requirements.budget_minor)
        self.assertEqual(["简体中文"], requirements.required_languages)
        self.assertEqual("singleplayer", requirements.play_mode)
        self.assertIn("探索", requirements.preferred_tags)
        self.assertIn("重复刷资源", requirements.avoided_tags)
        self.assertIn("经营", requirements.excluded_tags)
        self.assertGreater(second.state.version, first.state.version)
        self.assertTrue(second.bundles)
        self.assert_consistent(second)
        third = self.send("预算改为120元，需要塔防游戏")
        self.assertEqual("ok", third.status)
        self.assertIn("塔防", third.state.requirements.required_tags)
        self.assertIn("经营", third.state.requirements.excluded_tags)
        self.assertEqual("singleplayer", third.state.requirements.play_mode)
        self.assert_consistent(third)

    def test_ambiguous_negative_preference_requires_clarification(self):
        response = self.send("预算150元，需要中文和单机，不要太肝")
        self.assertEqual("clarification", response.status)
        self.assertFalse(response.candidates)
        self.assertFalse(response.bundles)
        self.assertIn("?", response.message.replace("？", "?"))
        response = self.send("我是指重复刷资源")
        self.assertEqual("ok", response.status)
        self.assertIn("重复刷资源", response.state.requirements.avoided_tags)
        self.assertEqual(15000, response.state.requirements.budget_minor)
        self.assertEqual(["简体中文"], response.state.requirements.required_languages)
        self.assert_consistent(response)

    def test_explicit_clears_do_not_erase_other_conditions(self):
        self.send("预算100元，需要中文和单机")
        cleared_budget = self.send("取消预算限制")
        self.assertIsNone(cleared_budget.state.requirements.budget_minor)
        self.assertEqual(["简体中文"], cleared_budget.state.requirements.required_languages)
        self.assertEqual("singleplayer", cleared_budget.state.requirements.play_mode)
        self.assert_consistent(cleared_budget)
        cleared_language = self.send("取消中文要求")
        self.assertEqual([], cleared_language.state.requirements.required_languages)
        self.assertIsNone(cleared_language.state.requirements.budget_minor)
        self.assertEqual("singleplayer", cleared_language.state.requirements.play_mode)
        self.assert_consistent(cleared_language)

    def test_reopening_agent_keeps_history_and_requirements(self):
        first = self.send("预算150元，需要中文和单机")
        reopened = SteamAgent(mode="demo", catalogue_source="demo", db_path=self.db_path)
        loaded = reopened.get_state(self.task.task_id)
        self.assertIsNotNone(loaded)
        self.assertEqual(first.state.requirements.to_dict(), loaded.requirements.to_dict())
        self.assertEqual(first.state.history, loaded.history)
        self.assertEqual(first.state.version, loaded.version)
        next_response = reopened.run("预算改成100元", user_id="alice", task_id=self.task.task_id)
        self.assertEqual(["简体中文"], next_response.state.requirements.required_languages)
        self.assertEqual("singleplayer", next_response.state.requirements.play_mode)
        self.assert_consistent(next_response)

    def test_separate_tasks_do_not_share_preferences(self):
        self.send("预算150元，需要中文和单机，不要经营类")
        second_task = self.agent.new_task(user_id="alice")
        response = self.agent.run("预算120元，需要塔防游戏", user_id="alice", task_id=second_task.task_id)
        self.assertEqual([], response.state.requirements.required_languages)
        self.assertEqual([], response.state.requirements.excluded_tags)
        self.assertIsNone(response.state.requirements.play_mode)
        original = self.agent.get_state(self.task.task_id)
        self.assertEqual(15000, original.requirements.budget_minor)
        self.assertIn("经营", original.requirements.excluded_tags)

    def test_another_user_cannot_update_existing_task(self):
        original = self.send("预算150元，需要中文和单机")
        with self.assertRaises(PermissionError):
            self.agent.run("预算改成1元", user_id="bob", task_id=self.task.task_id)
        persisted = self.agent.get_state(self.task.task_id)
        self.assertEqual(original.state.to_dict(), persisted.to_dict())

    def test_blank_message_is_rejected_without_mutating_state(self):
        original = self.send("预算150元，需要中文和单机")
        with self.assertRaises(ValueError):
            self.send("  \n\t ")
        persisted = self.agent.get_state(self.task.task_id)
        self.assertEqual(original.state.to_dict(), persisted.to_dict())

    def test_negative_budget_does_not_replace_valid_requirements(self):
        original = self.send("预算150元，需要中文和单机")
        response = self.send("预算改为-10元")
        self.assertEqual("error", response.status)
        self.assertEqual(original.state.requirements.to_dict(), response.state.requirements.to_dict())
        self.assertFalse(response.candidates)
        self.assertFalse(response.bundles)

    def test_unknown_input_never_reuses_old_recommendation(self):
        original = self.send("预算150元，需要中文和单机")
        response = self.send("???")
        self.assertEqual("clarification", response.status)
        self.assertEqual(original.state.requirements.to_dict(), response.state.requirements.to_dict())
        self.assertFalse(response.candidates)
        self.assertFalse(response.bundles)
        self.assert_consistent(response)

    def test_no_matches_keeps_hard_conditions(self):
        response = self.send("预算1元，需要中文和单机，必须是塔防")
        self.assertEqual("no_matches", response.status)
        self.assertEqual(100, response.state.requirements.budget_minor)
        self.assertIn("塔防", response.state.requirements.required_tags)
        self.assertFalse(response.candidates)
        self.assertFalse(response.bundles)
        self.assert_consistent(response)


if __name__ == "__main__":
    unittest.main()
