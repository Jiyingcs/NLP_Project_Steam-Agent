"""UI smoke coverage for the new imported catalogue, independent of legacy data."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

try:
    from streamlit.testing.v1 import AppTest
except ImportError:
    AppTest = None

from config import ROOT_DIR
from storage import Storage
from tools import test100


ARCHIVES_PRESENT = all((ROOT_DIR / name).is_file() for name in test100.ARCHIVES)


@unittest.skipIf(AppTest is None, "Streamlit is optional; install requirements.txt to test the UI")
@unittest.skipUnless(ARCHIVES_PRESENT, "需要用户提供的四个Steam真实100游戏ZIP包")
class ImportedCatalogueAppTests(unittest.TestCase):
    def test_default_ui_counts_recommendation_and_qa_use_the_imported_database(self):
        self.assertTrue(test100.is_imported(), "四包已提供，但默认SQLite数据库尚未成功导入")
        with tempfile.TemporaryDirectory(prefix="steam-test100-ui-") as directory, patch.dict(os.environ, {
            "STEAM_AGENT_MODE": "demo",
            "STEAM_AGENT_CATALOGUE_SOURCE": "packages",
            "DEEPSEEK_API_KEY": "",
            "STEAM_AGENT_DB_PATH": str(Path(directory) / "tasks.sqlite3"),
        }):
            app = AppTest.from_file(str(ROOT_DIR / "app.py"), default_timeout=15).run()
            self.assertFalse(app.exception, repr(app.exception))
            metrics = {item.label: item.value for item in app.metric}
            self.assertEqual("100", metrics["真实游戏"])
            self.assertEqual("19,592", metrics["真实玩家评论"])
            app.chat_input[0].set_value("预算20元，需要中文和单机，必须是塔防，在Mac上玩").run()
            self.assertFalse(app.exception, repr(app.exception))
            storage = Storage(Path(directory) / "tasks.sqlite3")
            task_id = app.session_state["steam_task_id"]
            response = storage.get_task(task_id).last_result
            self.assertEqual("steam_test100", response["catalogue_dataset"])
            self.assertEqual([701160], [game["appid"] for game in response["candidates"]])
            self.assertTrue(any(item.label == "快照价格" and item.value == "¥15.20" for item in app.metric))
            self.assertTrue(any("原价 ¥76.00 · 降价 80%" in item.value for item in app.caption))
            self.assertTrue(any(
                "Steam真实100游戏_第2包.zip!/steam-test100/games/701160/game.json" in item.value
                for item in app.caption
            ))
            self.assertTrue(any(
                "Steam真实100游戏_第2包.zip!/steam-test100/games/701160/reviews.jsonl#review_id=" in item.value
                for item in app.caption
            ))
            app.chat_input[0].set_value("查资料：AppID 413150 的价格是多少？").run()
            self.assertFalse(app.exception, repr(app.exception))
            response = storage.get_task(task_id).last_result
            self.assertEqual("knowledge", response["status"])
            self.assertTrue(any(
                "Steam真实100游戏_第3包.zip!/steam-test100/games/413150/game.json" in item.label
                for item in app.expander
            ))


    def test_candidate_pages_show_more_matches_with_the_same_budget(self):
        with tempfile.TemporaryDirectory(prefix="steam-test100-pages-") as directory, patch.dict(os.environ, {
            "STEAM_AGENT_MODE": "demo",
            "STEAM_AGENT_CATALOGUE_SOURCE": "packages",
            "DEEPSEEK_API_KEY": "",
            "STEAM_AGENT_DB_PATH": str(Path(directory) / "tasks.sqlite3"),
        }):
            app = AppTest.from_file(str(ROOT_DIR / "app.py"), default_timeout=15).run()
            app.chat_input[0].set_value("预算150元，请推荐游戏。").run()
            self.assertFalse(app.exception, repr(app.exception))
            storage = Storage(Path(directory) / "tasks.sqlite3")
            task_id = app.session_state["steam_task_id"]
            first = storage.get_task(task_id).last_result
            self.assertGreater(first["matched_games"], 5)
            self.assertEqual(5, len(first["candidates"]))
            self.assertTrue(any(f"共 {first['matched_games']} 款" in item.value for item in app.caption))

            app.button(key="next_candidates").click().run()
            self.assertFalse(app.exception, repr(app.exception))
            state = storage.get_task(task_id)
            second = state.last_result
            self.assertEqual(first["matched_games"], second["matched_games"])
            self.assertEqual(5, second["candidate_offset"])
            self.assertEqual(15000, state.requirements.budget_minor)
            first_ids = {game["appid"] for game in first["candidates"]}
            self.assertTrue(first_ids.isdisjoint(game["appid"] for game in second["candidates"]))
            self.assertTrue(all(game["price_minor"] <= 15000 for game in second["candidates"]))

            app.button(key="previous_candidates").click().run()
            self.assertFalse(app.exception, repr(app.exception))
            state = storage.get_task(task_id)
            self.assertEqual(0, state.last_result["candidate_offset"])
            self.assertEqual(first_ids, {game["appid"] for game in state.last_result["candidates"]})


if __name__ == "__main__":
    unittest.main()
