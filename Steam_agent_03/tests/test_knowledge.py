import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent import SteamAgent
from config import ROOT_DIR, Settings
from tools.knowledge import PACK2, REVIEWS, knowledge_query, retrieve


class KnowledgeRoutingTests(unittest.TestCase):
    def test_questions_do_not_override_explicit_shopping_or_profile_commands(self):
        previous = {"intent": "dataset_qa", "evidence": [{"appid": "570"}]}
        for message in ("推荐一款支持Mac的游戏？", "预算100元，需要中文和单机", "预算改成100元？",
                        "预算100元，需要中文和单机，可以推荐吗？", "能帮我找中文单机吗？",
                        "记住我喜欢探索", "取消中文要求", "???"):
            with self.subTest(message=message):
                self.assertIsNone(knowledge_query(message, previous, []))

    def test_recommendation_wording_takes_priority_over_general_game_questions(self):
        for message in (
            "有没有类原神的游戏推荐以下",
            "有没有类似原神的游戏推荐一下？",
            "只推荐可以在线联机的中文游戏，最多110元。",
            "我只有29元，随便推荐几款能买下的Steam游戏。",
            "Can you recommend Steam games under 82 CNY?",
            "有没有不超过56.5元的游戏推荐？",
        ):
            with self.subTest(message=message):
                self.assertIsNone(knowledge_query(message, None, []))
        query = "有没有类原神的游戏推荐一下"
        self.assertEqual(query, knowledge_query("查资料：" + query, None, []))
        price_question = "星露谷物语现在多少钱？"
        self.assertEqual(price_question, knowledge_query(price_question, None, []))

    def test_fresh_catalogue_question_does_not_inherit_previous_appid(self):
        previous = {"intent": "dataset_qa", "evidence": [{"appid": "570"}]}
        self.assertEqual("哪些游戏支持Mac？", knowledge_query("哪些游戏支持Mac？", previous, []))
        self.assertIn("AppID 570", knowledge_query("那它多少钱？", previous, []))

    def test_recommendation_followup_uses_candidate_identity_without_editing_requirements(self):
        previous = {"intent": "recommend", "candidates": [{"appid": 227300}, {"appid": 570}]}
        self.assertIn("AppID 227300", knowledge_query("第一款原价是多少？", previous, []))
        self.assertIn("AppID 570", knowledge_query("第二款是什么玩法？", previous, []))
        self.assertNotIn("AppID 227300", knowledge_query("第二款是什么玩法？", previous, []))


@unittest.skipUnless((ROOT_DIR/PACK2).is_dir(), "需要 Steam 项目数据包")
class DatasetWorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        legacy_only = patch("tools.test100.DATABASE", Path(temp.name) / "not-imported.sqlite3")
        legacy_only.start()
        self.addCleanup(legacy_only.stop)
        self.settings = Settings(api_key="test-only", catalogue_source="demo", db_path=Path(temp.name)/"tasks.db")
        self.agent = SteamAgent(settings=self.settings)

    def test_review_counts_and_sources_survive_reopen_and_followup(self):
        response = self.agent.run("查资料：Dota 2 的中文评论有多少条？")
        first = response.evidence[0]
        self.assertIn("200 条评论，推荐 178 条，不推荐 22 条", first["text"])
        self.assertIn("player-reviews/570-schinese/reviews.csv#", first["source"])
        reopened = SteamAgent(settings=self.settings)
        stored = reopened.get_state(response.state.task_id)
        self.assertEqual(response.evidence, stored.last_result["evidence"])
        follow = reopened.run("那它多少钱？", task_id=stored.task_id)
        self.assertTrue(any("price_cny=0.0" in e["text"] for e in follow.evidence))

    def test_qa_during_shopping_preserves_pending_question_and_profile(self):
        first = self.agent.run("预算100元，记住我不想太肝")
        answer = self.agent.run("查资料：资料里有 AppID 999998 吗？", task_id=first.state.task_id)
        self.assertEqual("knowledge", answer.status)
        self.assertFalse(answer.evidence)
        self.assertEqual(first.state.pending_questions, answer.state.pending_questions)
        self.assertIsNone(self.agent.get_profile("local"))
        resumed = self.agent.run("前者", task_id=first.state.task_id)
        self.assertEqual("ok", resumed.status)
        self.assertEqual(10000, resumed.state.requirements.budget_minor)

    def test_dictionary_and_versioned_demo_are_separate(self):
        docs = retrieve("数据字典里的 wilson_lower 有什么用途？")
        self.assertIn("95% 置信下界", docs[0]["text"])
        games = retrieve("查 demo-3 中最便宜的游戏")
        self.assertTrue(all("demo-3/games.csv" in g["source"] for g in games))
        prices = [float(g["text"].split("price_cny=")[1].split("，")[0]) for g in games[1:]]
        self.assertTrue(prices)
        self.assertEqual(sorted(prices), prices)

    def test_api_receives_evidence_and_validates_its_references(self):
        agent = SteamAgent(mode="deepseek", settings=self.settings)
        with patch("llm_client.urlopen") as call:
            def reply(indices):
                content = json.dumps({"answer": "快照价为23.24元。", "sources": indices})
                call.return_value.__enter__.return_value.read.return_value = json.dumps(
                    {"choices": [{"message": {"content": content}}]}).encode()
                return agent.run("查资料：欧卡2的采集价格是多少？")

            result = reply([1])
            payload = json.loads(call.call_args.args[0].data)
            context = json.loads(payload["messages"][1]["content"])
            self.assertIn("price_cny=23.24", context["evidence"][0]["text"])
            self.assertNotIn("recent_dialogue", context)
            self.assertEqual("knowledge", result.status)
            self.assertEqual(1, len(result.evidence))
            self.assertIn("23.24元", result.message)
            invalid = reply([370])
            self.assertTrue(invalid.warnings)
            self.assertIn("本地资料摘录", invalid.message)
            self.assertFalse(invalid.candidates)

    def test_natural_fact_question_routes_without_explicit_prefix(self):
        response = self.agent.run("欧卡2多少钱？")
        self.assertEqual("knowledge", response.status)
        self.assertTrue(any("price_cny=23.24" in row["text"] for row in response.evidence))
        self.assertEqual([], response.state.pending_questions)
        self.assertIsNone(response.state.requirements.budget_minor)

    def test_overview_counts_reference_both_game_and_review_tables(self):
        response = self.agent.run("库里一共有多少款游戏？")
        self.assertEqual("knowledge", response.status)
        self.assertTrue(any("真实采集：游戏 3 款" in row["text"] for row in response.evidence))
        self.assertTrue(any("demo-800：游戏 800 款" in row["text"] for row in response.evidence))
        review = next(row for row in response.evidence if row["source"].startswith(REVIEWS.as_posix()))
        self.assertIn("评论 200 条", review["text"])

    def test_natural_technical_alias_retrieves_its_definition(self):
        response = self.agent.run("威尔逊下界有什么用？")
        self.assertEqual("knowledge", response.status)
        self.assertIn("95% 置信下界", response.evidence[0]["text"])

    def test_greeting_and_unrelated_question_leave_existing_clarification_intact(self):
        first = self.agent.run("预算100元，不想太肝")
        for message in ("你好", "你能做什么？", "明天上海会下雨吗？"):
            response = self.agent.run(message, task_id=first.state.task_id)
            self.assertEqual("conversation", response.status)
            self.assertEqual([], response.evidence)
            self.assertEqual(first.state.pending_questions, response.state.pending_questions)
            self.assertEqual(first.state.requirements, response.state.requirements)
        resumed = self.agent.run("后者", task_id=first.state.task_id)
        self.assertIn("高强度操作", resumed.state.requirements.avoided_tags)

    def test_unanswered_related_fact_query_does_not_create_shopping_questions(self):
        response = self.agent.run("游戏是否支持脑机接口？")
        self.assertEqual("knowledge", response.status)
        self.assertEqual([], response.evidence)
        self.assertEqual([], response.state.pending_questions)
        self.assertIn("未找到对应证据", response.message)

    def test_data_filters_respect_strict_and_inclusive_price_bounds(self):
        inclusive = retrieve("不高于23.24元的中文游戏有哪些？")
        strict = retrieve("低于23.24元的中文游戏有哪些？")
        lower = retrieve("不低于23.24元的中文游戏有哪些？")
        self.assertIn("227300", {row["appid"] for row in inclusive})
        self.assertNotIn("4435490", {row["appid"] for row in inclusive})
        self.assertNotIn("227300", {row["appid"] for row in strict})
        self.assertIn("570", {row["appid"] for row in strict})
        self.assertNotIn("570", {row["appid"] for row in lower})

    def test_platform_filter_includes_cached_platform_facts(self):
        response = self.agent.run("哪些游戏支持Mac？")
        self.assertTrue(any(row["appid"] == "227300" for row in response.evidence))
        facts = [json.loads(row["text"]) for row in response.evidence if ";appdetails" in row["source"]]
        self.assertTrue(facts)
        self.assertTrue(all(fact["platforms"]["mac"] is True for fact in facts))

    def test_negative_platform_filter_requires_known_false_instead_of_inverting_unknown(self):
        records = retrieve("哪些游戏不支持Mac？")
        facts = [json.loads(row["text"]) for row in records if ";appdetails" in row["source"]]
        self.assertTrue(facts)
        self.assertTrue(all(fact["platforms"]["mac"] is False for fact in facts))
        self.assertEqual({"4435490"}, {fact["appid"] for fact in facts})

    def test_model_context_is_bounded_and_has_no_request_without_evidence(self):
        from llm_client import DeepSeekClient, LLMError
        client = DeepSeekClient(self.settings)
        with patch("llm_client.urlopen") as request:
            with self.assertRaises(LLMError):
                client.answer_from_dataset("没有证据", [])
            request.assert_not_called()
            request.return_value.__enter__.return_value.read.return_value = json.dumps({
                "choices": [{"message": {"content": json.dumps({"answer": "仅依据证据回答。", "sources": [1]})}}]
            }).encode()
            evidence = [{"source": "test.csv#1", "source_kind": "测试", "text": "事实" * 10000}] * 40
            client.answer_from_dataset("资料说明", evidence)
            payload = json.loads(request.call_args.args[0].data)
            context = json.loads(payload["messages"][1]["content"])
            self.assertLessEqual(len(context["evidence"]), 12)
            self.assertLessEqual(sum(len(row["text"]) for row in context["evidence"]), 11000)
