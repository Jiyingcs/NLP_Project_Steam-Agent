from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from config import Settings, load_settings
from dialogue import answer_pending
from llm_client import DeepSeekClient, DemoParser, LLMError
from schemas import ClarificationOption, PendingQuestion, Requirements, apply_updates


class ParserBehaviorTests(unittest.TestCase):
    def parse(self, text, current=None, history=None):
        current = current or Requirements()
        result = DemoParser().parse(text, current, history)
        return result, apply_updates(current, result.updates)

    def test_negated_language_is_not_required(self):
        result, state = self.parse("不要中文，也不要英文，预算100元")
        self.assertTrue(result.questions)
        self.assertEqual(state.required_languages, [])

    def test_accepting_previous_negative_preference_clears_it(self):
        _, state = self.parse("可以接受重复刷资源", Requirements(avoided_tags=["重复刷资源"]))
        self.assertEqual(state.avoided_tags, [])

    def test_clarification_rejects_one_aspect_and_selects_another(self):
        history = [{"role": "assistant", "content": "太肝是指重复刷资源还是高强度操作？"}]
        _, state = self.parse("不是重复刷资源，是高强度操作", history=history)
        self.assertEqual(state.avoided_tags, ["高强度操作"])

    def test_avoiding_high_operation_intensity_is_negative_preference(self):
        _, state = self.parse("不需要高强度操作，预算100元")
        self.assertEqual(state.avoided_tags, ["高强度操作"])

    def test_unsupported_money_never_silently_drops_budget(self):
        result, state = self.parse("预算一百元，中文单机", Requirements(budget_minor=15000))
        self.assertTrue(result.questions)
        self.assertEqual(state.budget_minor, 15000)

    def test_negated_platform_or_mode_requires_clarification(self):
        for text in ("不要Windows，中文100元", "不要联机，中文100元"):
            with self.subTest(text=text):
                result, state = self.parse(text)
                self.assertTrue(result.questions)
                self.assertIsNone(state.platform)
                self.assertIsNone(state.play_mode)

    def test_first_profile_clause_does_not_capture_following_task_conditions(self):
        parsed, state = self.parse("记住我喜欢探索，中文单机，不要经营类")
        self.assertEqual("mixed", parsed.scope)
        self.assertEqual(["简体中文"], state.required_languages)
        self.assertEqual("singleplayer", state.play_mode)
        self.assertEqual(["经营"], state.excluded_tags)
        self.assertEqual([{
            "field": "preferred_tags", "operation": "add", "value": "探索",
        }], parsed.profile_updates)

    def test_memory_how_to_and_hypothetical_text_never_write_profile(self):
        for message in ("如何记住我喜欢探索", "怎么记住我不喜欢经营", "如果记住我喜欢探索", "假如我说清空我的画像"):
            with self.subTest(message=message):
                parsed, _ = self.parse(message)
                self.assertEqual([], parsed.profile_updates)
                self.assertEqual([], parsed.updates)

    def test_declining_memory_does_not_reverse_the_stated_preference(self):
        parsed, state = self.parse("我不想让你记住我喜欢探索")
        self.assertEqual([], parsed.profile_updates)
        self.assertEqual([], state.avoided_tags)
        self.assertEqual([], state.excluded_tags)
        self.assertEqual(["探索"], state.preferred_tags)

    def test_every_supported_money_spelling_rejects_extra_precision(self):
        for message in ("￥49.999", "¥49.999", "49.999块", "49.999元", "预算49.999元"):
            with self.subTest(message=message), self.assertRaises(ValueError):
                self.parse(message)


class ClarificationReplyTests(unittest.TestCase):
    def test_appid_reply_never_erases_decimal_or_list_punctuation(self):
        question = PendingQuestion("owned_appids", "请输入AppID", scope="profile", reply_operation="add")
        for message in ("123.45", "123,45", "123、45", "AppID: 123.45"):
            with self.subTest(message=message):
                self.assertIsNone(answer_pending(message, question, "demo"))
        answer = answer_pending("AppID: 910000001。", question, "demo")
        self.assertEqual([{"field": "owned_appids", "operation": "add", "value": 910000001}], answer.profile_updates)

    def test_shared_option_alias_requires_clarification_instead_of_first_match(self):
        question = PendingQuestion("play_mode", "单机还是联机？", options=[
            ClarificationOption("单机", [{"field": "play_mode", "operation": "set", "value": "singleplayer"}], ["可以"]),
            ClarificationOption("联机", [{"field": "play_mode", "operation": "set", "value": "multiplayer"}], ["可以"]),
        ])
        ambiguous = answer_pending("可以", question, "demo")
        self.assertEqual([], ambiguous.updates)
        self.assertEqual([question], ambiguous.pending_questions)
        self.assertEqual("multiplayer", answer_pending("后者", question, "demo").updates[0]["value"])


class DeepSeekBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.client = DeepSeekClient(Settings(api_key="unit-test-secret"))

    def mock_response(self, output, reason="stop"):
        body = {"choices": [{"finish_reason": reason, "message": {"content": output}}]}
        patcher = patch("llm_client.urlopen")
        request = patcher.start()
        self.addCleanup(patcher.stop)
        request.return_value.__enter__.return_value.read.return_value = json.dumps(body).encode()
        return request

    def test_valid_model_patch_preserves_unspecified_conditions(self):
        request = self.mock_response(json.dumps({"updates": [
            {"field": "budget_minor", "operation": "set", "value": 10000}
        ], "questions": []}))
        original = Requirements(budget_minor=15000, required_languages=["简体中文"])
        parsed = self.client.parse("预算改100元", original)
        updated = apply_updates(original, parsed.updates)
        self.assertEqual(updated.budget_minor, 10000)
        self.assertEqual(updated.required_languages, ["简体中文"])
        self.assertEqual(original.budget_minor, 15000)
        payload = json.loads(request.call_args.args[0].data)
        self.assertEqual(payload["response_format"], {"type": "json_object"})

    def test_float_money_from_model_is_rejected(self):
        self.mock_response(json.dumps({"updates": [
            {"field": "budget_minor", "operation": "set", "value": 99.99}
        ], "questions": []}))
        with self.assertRaises(LLMError):
            self.client.parse("100元", Requirements())

    def test_owned_game_reply_uses_requested_direction_even_with_model_prompt(self):
        self.mock_response(json.dumps({"updates": [], "questions": ["请给出要添加的 AppID"]}))
        parsed = self.client.parse("忘掉我已拥有的游戏", Requirements())
        self.assertEqual(1, len(parsed.pending_questions))
        question = parsed.pending_questions[0]
        self.assertIn("移除", question.prompt)
        self.assertEqual("remove", answer_pending("123", question, "deepseek").profile_updates[0]["operation"])

    def test_model_cannot_save_a_task_preference_as_profile(self):
        self.mock_response(json.dumps({
            "updates": [], "questions": [], "scope": "profile",
            "profile_updates": [{"field": "preferred_tags", "operation": "add", "value": "探索"}],
        }))
        with self.assertRaises(LLMError):
            self.client.parse("这次想要探索类游戏", Requirements())

    def test_legacy_model_output_keeps_budget_and_profile_updates_separate(self):
        self.mock_response(json.dumps({"updates": [
            {"field": "budget_minor", "operation": "set", "value": 10000},
            {"field": "preferred_tags", "operation": "add", "value": "探索"},
        ], "questions": []}))
        parsed = self.client.parse("预算100元，记住我喜欢探索", Requirements())
        self.assertEqual("mixed", parsed.scope)
        self.assertEqual(["budget_minor"], [patch["field"] for patch in parsed.updates])
        self.assertEqual(["preferred_tags"], [patch["field"] for patch in parsed.profile_updates])

    def test_blank_truncated_and_wrong_contract_responses_are_rejected(self):
        for content, reason in (("   ", "stop"), ("{}", "stop"),
                                ('{"updates":[],"questions":[]}', "length")):
            with self.subTest(content=content, reason=reason):
                self.mock_response(content, reason)
                with self.assertRaises(LLMError):
                    self.client.parse("重新推荐", Requirements())

    def test_missing_key_never_makes_network_request(self):
        with patch("llm_client.urlopen") as request:
            with self.assertRaises(LLMError):
                DeepSeekClient(Settings()).parse("100元", Requirements())
            request.assert_not_called()

    def test_api_error_does_not_expose_key_or_remote_body(self):
        with patch("llm_client.urlopen", side_effect=HTTPError(
            "https://api.deepseek.com", 401, "unit-test-secret", {}, None
        )):
            with self.assertRaises(LLMError) as caught:
                self.client.parse("100元", Requirements())
        self.assertNotIn("unit-test-secret", str(caught.exception))
        self.assertIn("401", str(caught.exception))


class ConfigurationTests(unittest.TestCase):
    def test_default_catalogue_is_packages_and_demo_requires_explicit_selection(self):
        self.assertEqual("packages", Settings().catalogue_source)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            with patch.dict("os.environ", {}, clear=True):
                self.assertEqual("packages", load_settings(path).catalogue_source)
            path.write_text("STEAM_AGENT_CATALOGUE_SOURCE=packages\n", encoding="utf-8")
            with patch.dict("os.environ", {"STEAM_AGENT_CATALOGUE_SOURCE": "demo"}, clear=True):
                self.assertEqual("demo", load_settings(path).catalogue_source)

    def test_unknown_catalogue_source_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            with patch.dict("os.environ", {"STEAM_AGENT_CATALOGUE_SOURCE": "unknown"}, clear=True):
                with self.assertRaises(ValueError):
                    load_settings(path)

    def test_environment_takes_precedence_and_key_is_not_in_repr(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            path.write_text('DEEPSEEK_MODEL="file-model"\nDEEPSEEK_API_KEY=test-secret\n', encoding="utf-8")
            with patch.dict("os.environ", {"DEEPSEEK_MODEL": "environment-model"}, clear=True):
                settings = load_settings(path)
            self.assertEqual(settings.model, "environment-model")
            self.assertEqual(settings.api_key, "test-secret")
            self.assertNotIn("test-secret", repr(settings))


if __name__ == "__main__":
    unittest.main()
