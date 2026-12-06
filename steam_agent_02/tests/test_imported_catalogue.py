"""Regressions for the imported four-archive, 100-game default catalogue."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from agent import SteamAgent
from config import ROOT_DIR, Settings
from evaluation.run import check_response
from tools import test100
from tools.dataset_overview import dataset_overview


ARCHIVES_PRESENT = all((ROOT_DIR / name).is_file() for name in test100.ARCHIVES)


@unittest.skipUnless(ARCHIVES_PRESENT, "需要用户提供的四个Steam真实100游戏ZIP包")
class ImportedCatalogueWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.original_games = {}
        cls.original_reviews = {}
        for archive_name in test100.ARCHIVES:
            with ZipFile(ROOT_DIR / archive_name) as archive:
                for member in archive.namelist():
                    if not member.endswith("/game.json"):
                        continue
                    document = json.loads(archive.read(member).decode("utf-8-sig"))
                    appid = document["game"]["appid"]
                    cls.original_games[appid] = {
                        "document": document,
                        "source": f"{archive_name}!/{member}",
                    }
                    reviews_member = member.rsplit("/", 1)[0] + "/reviews.jsonl"
                    for line in archive.read(reviews_member).splitlines():
                        if line.strip():
                            review = json.loads(line.decode("utf-8-sig"))
                            cls.original_reviews[review["review_id"]] = {
                                "document": review,
                                "source": f"{archive_name}!/{reviews_member}#review_id={review['review_id']}",
                            }

    def setUp(self):
        self.assertTrue(test100.is_imported(), "四包已提供，但默认SQLite数据库尚未成功导入")
        directory = tempfile.TemporaryDirectory(prefix="steam-test100-regression-")
        self.addCleanup(directory.cleanup)
        self.settings = Settings(mode="demo", db_path=Path(directory.name) / "tasks.sqlite3")
        self.no_api = patch("llm_client.urlopen", side_effect=AssertionError("离线数据包回归禁止联网"))
        self.no_api.start()
        self.addCleanup(self.no_api.stop)
        self.agent = SteamAgent(settings=self.settings)

    def assert_snapshot_response(self, response):
        self.assertEqual([], check_response(response, {}, source_kind="snapshot"))
        self.assertEqual("steam_test100", response.catalogue_dataset)
        for candidate in response.candidates:
            original = self.original_games[candidate["appid"]]
            game = original["document"]["game"]
            self.assertEqual(game["name"], candidate["name"])
            self.assertEqual(game["price"], candidate["price_minor"])
            self.assertEqual(game["fetched_at"], candidate["price_checked_at"])
            self.assertEqual(original["source"], candidate["source"])
            self.assertEqual(original["source"], candidate["price_source"])
            self.assertEqual("CN", candidate["region"])
            self.assertEqual("CNY", candidate["currency"])
            self.assertNotIn(candidate["appid"], {570, 227300, 4435490})
        for evidence in response.evidence:
            original = self.original_reviews[str(evidence["evidence_id"])]
            review = original["document"]
            self.assertEqual(review["appid"], evidence["appid"])
            self.assertEqual(review["review_text"], evidence["text"])
            self.assertEqual(original["source"], evidence["source"])
            created = datetime.fromtimestamp(review["created_at"], timezone.utc).isoformat()
            self.assertEqual(created, evidence["created_at"])

    def test_database_has_exactly_the_delivered_unique_games_and_reviews(self):
        self.assertEqual((100, 19592), test100.dataset_counts())
        self.assertEqual(100, len(self.original_games))
        self.assertEqual(19592, len(self.original_reviews))
        self.assertEqual("steam_test100", self.agent.catalogue_dataset)
        self.assertEqual(set(self.original_games), {game["appid"] for game in self.agent.games})
        self.assertEqual(100, len(self.agent.games))
        self.assertTrue(all(game["source_kind"] == "snapshot" for game in self.agent.games))
        for document in test100.game_documents():
            original = self.original_games[document["game"]["appid"]]
            self.assertEqual(original["source"], document["source"])
            self.assertEqual(original["document"], {key: value for key, value in document.items() if key != "source"})

    def test_tower_defense_mac_recommendation_uses_new_price_and_review_evidence(self):
        response = self.agent.run("预算20元，需要中文和单机，必须是塔防，在Mac上玩")
        self.assertEqual("ok", response.status)
        self.assertEqual([701160], [game["appid"] for game in response.candidates])
        self.assert_snapshot_response(response)
        game = response.candidates[0]
        self.assertEqual(1520, game["price_minor"])
        self.assertEqual(7600, game["price_initial_minor"])
        self.assertEqual(80, game["discount_pct"])
        self.assertTrue(response.evidence)
        self.assertEqual(1520, response.bundles[0]["total_minor"])
        self.assertEqual(480, response.bundles[0]["remaining_minor"])

    def test_similarity_request_uses_recommendations_in_both_modes(self):
        message = "有没有类原神的游戏推荐以下"
        model_engine = SteamAgent(settings=replace(self.settings, mode="deepseek", api_key="test-only"))
        with patch.object(model_engine.parser, "_complete", return_value='{"updates":[],"questions":[]}'):
            for engine in (self.agent, model_engine):
                with self.subTest(mode=engine.mode):
                    response = engine.run(message)
                    self.assertEqual("ok", response.status)
                    self.assertIn("近似匹配", response.message)
                    self.assertIn("Open World", response.state.requirements.preferred_tags)
                    self.assertIn("RPG", response.state.requirements.preferred_tags)
                    self.assertEqual("search_games", response.tool_calls[0]["name"])
                    self.assertTrue(response.candidates)
                    self.assert_snapshot_response(response)

    def test_model_failure_preserves_budget_before_platform_clarification(self):
        settings = replace(self.settings, mode="deepseek", api_key="test-only")
        invalid = json.dumps({"updates": [
            {"field": "budget_minor", "operation": "set", "value": 99900},
            {"field": "platform", "operation": "set", "value": ["mac", "linux"]},
        ], "questions": []})
        engine = SteamAgent(settings=settings)
        with patch.object(engine.parser, "_complete", return_value=invalid) as completion:
            first = engine.run("预算130元，需要Mac或Linux，帮我推荐。")
        self.assertEqual(2, completion.call_count)
        self.assertEqual("clarification", first.status)
        self.assertIn("已保存本轮可确认的条件", first.message)
        self.assertFalse(first.candidates)
        self.assertEqual(13000, first.state.requirements.budget_minor)
        self.assertIsNone(first.state.requirements.platform)
        self.assertEqual(["Mac", "Linux"], [option.label for option in first.state.pending_questions[0].options])

        reopened = SteamAgent(settings=settings)
        result = reopened.run("选Mac", task_id=first.state.task_id)
        self.assertEqual("ok", result.status)
        self.assertEqual(13000, result.state.requirements.budget_minor)
        self.assertEqual("mac", result.state.requirements.platform)
        self.assertTrue(result.candidates)
        self.assertTrue(all(g["price_minor"] <= 13000 and "mac" in g["platforms"] for g in result.candidates))
        self.assert_snapshot_response(result)

    def test_model_failure_can_set_zero_without_touching_other_conditions(self):
        first = self.agent.run("预算120元，需要中文和联机")
        engine = SteamAgent(settings=replace(self.settings, mode="deepseek", api_key="test-only"))
        with patch.object(engine.parser, "_complete", return_value="{}"):
            result = engine.run("上限变成0元，保留其他条件。", task_id=first.state.task_id)
        self.assertEqual("ok", result.status)
        self.assertEqual(0, result.state.requirements.budget_minor)
        self.assertEqual(["简体中文"], result.state.requirements.required_languages)
        self.assertEqual("multiplayer", result.state.requirements.play_mode)
        self.assertTrue(result.candidates)
        self.assertTrue(all(game["price_minor"] == 0 for game in result.candidates))

    def test_model_failure_keeps_unconfirmed_conditions_pending(self):
        engine = SteamAgent(settings=replace(self.settings, mode="deepseek", api_key="test-only"))
        with patch.object(engine.parser, "_complete", return_value="{}"):
            first = engine.run("预算85元，需要Mac或Linux，必须支持手柄。")
            ambiguous = engine.run("预算100元或者150元，帮我推荐。")
        self.assertEqual(8500, first.state.requirements.budget_minor)
        second = engine.run("选Mac", task_id=first.state.task_id)
        self.assertEqual("clarification", second.status)
        self.assertFalse(second.candidates)
        self.assertEqual("remaining_requirements", second.state.pending_questions[0].key)
        self.assertEqual("clarification", ambiguous.status)
        self.assertIsNone(ambiguous.state.requirements.budget_minor)
        self.assertEqual("budget_minor", ambiguous.state.pending_questions[0].key)
        self.assertFalse(ambiguous.candidates)

    def test_model_failure_preserves_budget_before_grind_clarification(self):
        engine = SteamAgent(settings=replace(self.settings, mode="deepseek", api_key="test-only"))
        with patch.object(engine.parser, "_complete", return_value="{}"):
            first = engine.run("预算110元，不想太肝，推荐游戏。")
        self.assertEqual("clarification", first.status)
        self.assertEqual(11000, first.state.requirements.budget_minor)
        self.assertEqual("grind_preference", first.state.pending_questions[0].key)
        result = engine.run("重复刷资源", task_id=first.state.task_id)
        self.assertEqual("ok", result.status)
        self.assertEqual(11000, result.state.requirements.budget_minor)
        self.assertEqual(["重复刷资源"], result.state.requirements.avoided_tags)

    def test_budget_revision_keeps_constraints_and_never_uses_old_catalogue(self):
        first = self.agent.run("预算20元，需要中文和单机，必须是塔防，在Mac上玩")
        response = self.agent.run("预算改成10元", task_id=first.state.task_id)
        self.assertEqual("no_matches", response.status)
        self.assertEqual(1000, response.state.requirements.budget_minor)
        self.assertEqual(["简体中文"], response.state.requirements.required_languages)
        self.assertEqual("singleplayer", response.state.requirements.play_mode)
        self.assertEqual("mac", response.state.requirements.platform)
        self.assertIn("塔防", response.state.requirements.required_tags)
        self.assertEqual([], response.candidates)
        self.assertEqual([], response.bundles)
        self.assertEqual("steam_test100", response.catalogue_dataset)

    def test_free_multiplayer_records_are_explicitly_free_with_traceable_evidence(self):
        response = self.agent.run("预算0元，需要中文和联机，在Windows上玩")
        self.assertEqual("ok", response.status)
        self.assertTrue(response.candidates)
        self.assert_snapshot_response(response)
        for candidate in response.candidates:
            game = self.original_games[candidate["appid"]]["document"]["game"]
            self.assertIs(True, game["is_free"])
            self.assertEqual(0, candidate["price_minor"])
        self.assertTrue(response.bundles)
        self.assertTrue(all(bundle["total_minor"] == 0 for bundle in response.bundles))

    def test_unknown_prices_are_not_changed_to_zero_during_import(self):
        # All delivered games currently have prices, so exercise the missing-
        # price boundary with an in-memory document; leave the real DB untouched.
        original = self.original_games[701160]
        document = dict(deepcopy(original["document"]), source=original["source"])
        document["game"]["price"] = None
        with patch("tools.test100.game_documents", return_value=[document]):
            engine = SteamAgent(settings=self.settings)
        self.assertIsNone(engine.games[0]["price_minor"])
        response = engine.run("预算20元，需要中文和单机，必须是塔防，在Mac上玩")
        self.assertEqual("no_matches", response.status)
        self.assertEqual([], response.candidates)
        self.assertEqual([], response.bundles)

    def test_stardew_price_qa_references_the_new_archive(self):
        response = self.agent.run("查资料：AppID 413150 的价格是多少？")
        self.assertEqual("knowledge", response.status)
        self.assertEqual([], response.candidates)
        self.assertTrue(response.evidence)
        source = self.original_games[413150]["source"]
        records = [record for record in response.evidence if record.get("appid") in {413150, "413150"}]
        self.assertTrue(records)
        self.assertTrue(any(record["source"].startswith(source) for record in records))
        self.assertTrue(any("Stardew Valley" in record["text"] for record in records))
        self.assertTrue(any("48" in record["text"] for record in records))
        self.assertTrue(all("Steam真实100游戏_第" in record["source"] for record in records))

    def test_stardew_review_qa_keeps_original_text_and_review_locator(self):
        response = self.agent.run("查资料：AppID 413150 的中文评论原文举几个例子")
        self.assertEqual("knowledge", response.status)
        reviews = [record for record in response.evidence if "/reviews.jsonl#review_id=" in record["source"]]
        self.assertTrue(reviews)
        for record in reviews:
            review_id = record["source"].split("#review_id=", 1)[1]
            original = self.original_reviews[review_id]
            self.assertEqual(413150, original["document"]["appid"])
            self.assertEqual(original["source"], record["source"])
            self.assertIn(original["document"]["review_text"].strip()[:100], record["text"])

    def test_overview_and_count_qa_report_the_imported_database(self):
        rows = [row for row in dataset_overview() if row.games == 100 and row.reviews == 19592]
        self.assertEqual(1, len(rows))
        response = self.agent.run("库里一共有多少款真实游戏和多少条评论？")
        self.assertEqual("knowledge", response.status)
        imported = [row for row in response.evidence if "steam_test100.sqlite3" in row["source"]]
        self.assertTrue(any("游戏 100 款" in row["text"] for row in imported))
        self.assertTrue(any("评论 19592 条" in row["text"] or "评论 19,592 条" in row["text"] for row in imported))


if __name__ == "__main__":
    unittest.main()
