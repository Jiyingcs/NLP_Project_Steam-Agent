"""Offline integration checks using only the delivered real Steam snapshots."""

from __future__ import annotations

import csv
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent import SteamAgent
from config import ROOT_DIR, Settings
from evaluation.run import check_response
from tools.knowledge import LIVE, REVIEWS


GAMES_PATH = ROOT_DIR / LIVE / "games.csv"
REVIEWS_PATH = ROOT_DIR / REVIEWS
PACKAGES_PRESENT = GAMES_PATH.is_file() and REVIEWS_PATH.is_file()


@unittest.skipUnless(PACKAGES_PRESENT, "需要已交付的真实游戏快照和Dota 2评论CSV")
class PackageRecommendationWorkflowTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="steam-packages-integration-")
        self.addCleanup(directory.cleanup)
        self.db_path = Path(directory.name) / "tasks.sqlite3"
        legacy_only = patch("tools.test100.DATABASE", Path(directory.name) / "not-imported.sqlite3")
        legacy_only.start()
        self.addCleanup(legacy_only.stop)
        # Use defaults from the typed configuration, independent of a developer's
        # local .env. Only language parsing is offline; the catalogue is packages.
        self.settings = Settings(mode="demo", db_path=self.db_path)
        self.agent = SteamAgent(settings=self.settings)
        self.no_api = patch("llm_client.urlopen", side_effect=AssertionError("离线集成测试不允许联网"))
        self.no_api.start()
        self.addCleanup(self.no_api.stop)
        with GAMES_PATH.open(encoding="utf-8-sig", newline="") as stream:
            self.source_games = {int(row["appid"]): row for row in csv.DictReader(stream)}
        with REVIEWS_PATH.open(encoding="utf-8-sig", newline="") as stream:
            self.source_reviews = {
                row["review_id"]: row for row in csv.DictReader(stream)
                if row["appid"] == "570" and row.get("review_text", "").strip()
            }

    def assert_real_response(self, response):
        self.assertEqual([], check_response(response, {}, source_kind="snapshot"))
        for candidate in response.candidates:
            appid = candidate["appid"]
            self.assertIn(appid, self.source_games)
            row = self.source_games[appid]
            self.assertEqual(row["name"], candidate["name"])
            self.assertEqual("snapshot", candidate["source_kind"])
            self.assertIn("validation/live-data/smoke/games.csv", candidate["source"].replace("\\", "/"))
            self.assertIn(f"appid={appid}", candidate["source"])
            self.assertEqual(candidate["source"], candidate["price_source"])
            self.assertEqual(row["fetched_at"], candidate["price_checked_at"])
            expected_price = int(Decimal(row["price_cny"]) * 100)
            self.assertEqual(expected_price, candidate["price_minor"])
            self.assertNotIn("虚构演示", candidate["description"])
        for bundle in response.bundles:
            self.assertEqual("snapshot", bundle["source_kind"])
            self.assertTrue(set(bundle["appids"]).issubset(self.source_games))

    def test_default_budgeted_singleplayer_selects_real_euro_truck(self):
        self.assertEqual("packages", self.settings.catalogue_source)
        response = self.agent.run("预算30元，需要中文和单机")
        self.assertEqual("ok", response.status)
        self.assertEqual([227300], [game["appid"] for game in response.candidates])
        self.assert_real_response(response)
        self.assertTrue(response.bundles)
        self.assertEqual(2324, response.bundles[0]["total_minor"])
        self.assertEqual(676, response.bundles[0]["remaining_minor"])
        # The delivered smoke reviews CSV is empty for this game; unrelated or
        # synthetic reviews must not be invented to fill the evidence section.
        self.assertEqual([], response.evidence)

    def test_zero_budget_multiplayer_returns_dota_with_original_review_evidence(self):
        response = self.agent.run("预算0元，需要中文和联机")
        self.assertEqual("ok", response.status)
        self.assertEqual([570], [game["appid"] for game in response.candidates])
        self.assert_real_response(response)
        self.assertTrue(response.evidence)
        for evidence in response.evidence:
            self.assertEqual(570, evidence["appid"])
            self.assertEqual("snapshot", evidence["source_kind"])
            source = evidence["source"].replace("\\", "/")
            self.assertIn("player-reviews/570-schinese/reviews.csv#review_id=", source)
            review_id = source.split("#review_id=", 1)[1]
            self.assertIn(review_id, self.source_reviews)
            original = self.source_reviews[review_id]["review_text"].strip()
            # CSV exports escape formula-like content for spreadsheet safety.
            # Either the stored form or its unescaped original is traceable.
            allowed_texts = {original}
            if original.startswith("'") and original[1:].lstrip().startswith(("=", "+", "-", "@")):
                allowed_texts.add(original[1:])
            self.assertIn(evidence["text"], allowed_texts)
        self.assertTrue(all(bundle["total_minor"] == 0 for bundle in response.bundles))

    def test_feedback_replaces_mode_and_budget_without_mixing_demo_records(self):
        first = self.agent.run("预算30元，需要中文和单机")
        response = self.agent.run("预算改成0元，改成联机", task_id=first.state.task_id)
        self.assertEqual("ok", response.status)
        self.assertEqual(["简体中文"], response.state.requirements.required_languages)
        self.assertEqual("multiplayer", response.state.requirements.play_mode)
        self.assertEqual(0, response.state.requirements.budget_minor)
        self.assertEqual([570], [game["appid"] for game in response.candidates])
        self.assert_real_response(response)
        self.assertTrue(all(game["appid"] in {570, 227300, 4435490} for game in self.agent.games))
        self.assertEqual(3, len(self.agent.games))

    def test_known_platform_and_english_constraints_use_real_appdetails(self):
        for message, expected_appid in (
            ("预算30元，需要英文和单机，在Mac上玩", 227300),
            ("预算0元，需要英文和联机，在Linux上玩", 570),
        ):
            with self.subTest(message=message):
                response = self.agent.run(message)
                self.assertEqual("ok", response.status)
                self.assertEqual([expected_appid], [game["appid"] for game in response.candidates])
                self.assertIn("英语", response.state.requirements.required_languages)
                self.assert_real_response(response)

    def test_missing_genre_never_falls_back_to_fictional_tower_games(self):
        response = self.agent.run("预算120元，需要中文和单机，必须是塔防")
        self.assertEqual("no_matches", response.status)
        self.assertIn("塔防", response.state.requirements.required_tags)
        self.assertEqual([], response.candidates)
        self.assertEqual([], response.bundles)
        self.assertEqual([], response.evidence)

    def test_explicit_legacy_json_path_preserves_the_demo_catalogue(self):
        engine = SteamAgent(
            settings=self.settings,
            data_path=ROOT_DIR / "data" / "demo_games.json",
        )
        self.assertGreaterEqual(len(engine.games), 10)
        self.assertTrue(all(game["source_kind"] == "demo" for game in engine.games))
        self.assertFalse(set(self.source_games).intersection(game["appid"] for game in engine.games))

    def test_missing_package_is_visible_and_never_falls_back_but_qa_still_works(self):
        with patch("agent.load_package_games", side_effect=FileNotFoundError("测试：真实数据包不存在")):
            engine = SteamAgent(settings=self.settings)
        response = engine.run("预算30元，需要中文和单机")
        self.assertEqual("error", response.status)
        self.assertEqual([], response.candidates)
        self.assertEqual([], response.bundles)
        self.assertEqual([], response.evidence)
        self.assertTrue("数据" in response.message or "数据" in " ".join(response.warnings))
        answer = engine.run("查资料：Dota 2 的中文评论有多少条？", task_id=response.state.task_id)
        self.assertEqual("knowledge", answer.status)
        self.assertTrue(answer.evidence)
        self.assertTrue(any("200 条评论" in record["text"] for record in answer.evidence))
        self.assertEqual([], answer.candidates)


if __name__ == "__main__":
    unittest.main()
