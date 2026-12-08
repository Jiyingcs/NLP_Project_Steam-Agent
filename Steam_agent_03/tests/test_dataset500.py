"""Coverage for the newly delivered catalogue through the normal Agent entry point."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent import SteamAgent
from config import Settings
from tools import dataset500, test100


@unittest.skipUnless(dataset500.is_imported() and test100.is_imported(), "需要两份真实游戏数据库")
class CombinedCatalogueTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="steam-combined-")
        self.addCleanup(temp.cleanup)
        self.settings = Settings(catalogue_source="combined", db_path=Path(temp.name) / "tasks.sqlite3")

    def test_dataset_counts_and_explicit_knowledge_scopes(self):
        self.assertEqual((500, 59592), dataset500.dataset_counts())
        self.assertEqual((100, 19592), test100.dataset_counts())
        self.assertEqual((591, 77384), dataset500.dataset_counts(combined=True))
        agent = SteamAgent(settings=self.settings)
        self.assertEqual(591, len({game["appid"] for game in agent.games}))
        for message, games, reviews in (
            ("查资料：当前数据库有多少款游戏和评论？", "591", "77384"),
            ("查资料：500游戏数据集中有多少款游戏和评论？", "500", "59592"),
            ("查资料：真实100游戏数据集中有多少款游戏和评论？", "100", "19592"),
        ):
            with self.subTest(message=message):
                response = agent.run(message)
                self.assertEqual("knowledge", response.status)
                content = " ".join(row["text"] for row in response.evidence)
                self.assertIn(games, content)
                self.assertIn(reviews, content)

    def test_new_title_is_recommended_with_its_price_and_comment_source(self):
        for mode in ("demo", "deepseek"):
            with self.subTest(mode=mode):
                engine = SteamAgent(settings=replace(self.settings, mode=mode, api_key="test-only"))
                if mode == "deepseek":
                    output = (
                        '{"updates":[{"field":"budget_minor","operation":"set","value":6000},'
                        '{"field":"required_tags","operation":"add","value":"卡牌构筑"},'
                        '{"field":"required_languages","operation":"add","value":"简体中文"}],"questions":[]}'
                    )
                    with patch.object(engine.parser, "_complete", return_value=output):
                        result = engine.run("预算60元，需要中文，想玩卡牌构筑。")
                else:
                    result = engine.run("预算60元，需要中文，想玩卡牌构筑。")
                self.assertEqual("ok", result.status)
                self.assertEqual("steam_combined", result.catalogue_dataset)
                sample = next(game for game in result.candidates if game["appid"] == 2501600)
                self.assertEqual(4800, sample["price_minor"])
                self.assertEqual(4800, sample["price_initial_minor"])
                self.assertIn("Steam500游戏数据_第03包.zip", sample["price_source"])
                self.assertTrue(any(row["appid"] == 2501600 and "Steam500游戏数据_第03包.zip" in row["source"]
                                    for row in result.evidence))


if __name__ == "__main__":
    unittest.main()
