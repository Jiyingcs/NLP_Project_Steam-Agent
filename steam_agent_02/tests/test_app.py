"""UI integration checks; skipped when the optional Streamlit package is absent."""

from __future__ import annotations

import os
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

try:
    from streamlit.testing.v1 import AppTest
except ImportError:
    AppTest = None

from agent import SteamAgent
from schemas import UserProfile
from storage import Storage
from config import ROOT_DIR
from tools.knowledge import LIVE, PACK2, REVIEWS


@unittest.skipIf(AppTest is None, "Streamlit is optional; install requirements.txt to test the UI")
class StreamlitWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory(prefix="steam-agent-ui-")
        self.db_path = Path(self.temp.name) / "ui.sqlite3"
        self.legacy_only = patch("tools.test100.DATABASE", Path(self.temp.name) / "not-imported.sqlite3")
        self.legacy_only.start()
        self.addCleanup(self.legacy_only.stop)
        self.environment = patch.dict(os.environ, {
            "STEAM_AGENT_MODE": "demo",
            "STEAM_AGENT_CATALOGUE_SOURCE": "demo",
            "DEEPSEEK_API_KEY": "",
            "STEAM_AGENT_DB_PATH": str(self.db_path),
        })
        self.environment.start()
        self.addCleanup(self.temp.cleanup)
        self.addCleanup(self.environment.stop)

    def create_app(self):
        path = Path(__file__).resolve().parents[1] / "app.py"
        app = AppTest.from_file(str(path), default_timeout=15).run()
        self.assertFalse(app.exception, repr(app.exception))
        return app

    def send(self, app, message):
        app.chat_input[0].set_value(message).run()
        self.assertFalse(app.exception, repr(app.exception))

    @unittest.skipUnless((ROOT_DIR / REVIEWS).is_file(), "需要 Steam 项目数据包")
    def test_dataset_question_renders_source_and_returns_to_shopping(self):
        app = self.create_app()
        self.send(app, "Dota 2 的中文评论样本有多少条？")
        self.assertTrue(any("570-schinese/reviews.csv" in item.label for item in app.expander))
        self.assertTrue(any("200 条评论" in item.value for item in app.text))
        self.send(app, "预算150元，需要中文和单机")
        self.assertTrue(any(item.value == "候选游戏" for item in app.subheader))

    def test_three_turn_workflow_and_new_task(self):
        app = self.create_app()
        self.assertEqual(len(app.chat_input), 1)
        user_id = app.session_state["steam_user_id"]
        task_id = app.session_state["steam_task_id"]
        engine = SteamAgent(mode="demo", catalogue_source="demo", db_path=self.db_path)

        self.send(app, "预算150元，需要中文和单机，喜欢探索，不想反复刷资源。")
        first = engine.get_state(task_id)
        self.assertEqual(first.requirements.budget_minor, 15000)
        self.assertIn("简体中文", first.requirements.required_languages)
        self.assertEqual(first.requirements.play_mode, "singleplayer")
        self.assertTrue(first.last_result["candidates"])

        self.send(app, "预算改成100元，不要经营类。")
        second = engine.get_state(task_id)
        self.assertEqual(second.requirements.budget_minor, 10000)
        self.assertIn("简体中文", second.requirements.required_languages)
        self.assertEqual(second.requirements.play_mode, "singleplayer")
        self.assertIn("经营", second.requirements.excluded_tags)
        self.assertTrue(second.last_result["candidates"])
        self.assertTrue(all("经营" not in game["tags"] for game in second.last_result["candidates"]))

        self.send(app, "预算改成120元，需要塔防游戏。")
        third = engine.get_state(task_id)
        self.assertEqual(third.requirements.budget_minor, 12000)
        self.assertIn("塔防", third.requirements.required_tags)
        self.assertTrue(third.last_result["candidates"])
        self.assertTrue(all("塔防" in game["tags"] for game in third.last_result["candidates"]))
        self.assertEqual(len(third.history), 6)

        reset = next(button for button in app.button if button.label == "新建选购任务")
        reset.click().run()
        self.assertFalse(app.exception, repr(app.exception))
        self.assertNotEqual(app.session_state["steam_task_id"], task_id)
        self.assertEqual(app.session_state["steam_user_id"], user_id)
        fresh = engine.get_state(app.session_state["steam_task_id"])
        self.assertIsNone(fresh.requirements.budget_minor)
        self.assertEqual(fresh.history, [])

    def test_missing_api_key_is_visible_without_network_request(self):
        app = self.create_app()
        app.selectbox[0].set_value("deepseek").run()
        self.assertFalse(app.exception, repr(app.exception))
        self.assertTrue(any("DEEPSEEK_API_KEY" in warning.value for warning in app.warning))
        self.assertEqual(len(app.chat_input), 0)

    def test_older_messages_can_be_revealed_without_changing_saved_history(self):
        app = self.create_app()
        storage = Storage(self.db_path)
        task = storage.get_task(app.session_state["steam_task_id"])
        task.history = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"消息 {i}"}
                        for i in range(85)]
        task.version += 1
        storage.save_task(task, expected_version=0)
        app.run()
        for start in (45, 5, 0):
            self.assertFalse(app.exception, repr(app.exception))
            visible = [message.markdown[0].value for message in app.chat_message]
            self.assertEqual([item["content"] for item in task.history[start:]], visible)
            buttons = [button for button in app.button if button.label.startswith("查看更早")]
            if start:
                buttons[0].click().run()
            else:
                self.assertFalse(buttons)
        self.assertEqual(task.history, storage.get_task(task.task_id).history)
        next(button for button in app.button if button.label == "新建选购任务").click().run()
        self.assertEqual(40, app.session_state["steam_history_limit"])
        self.assertFalse(app.chat_message)

    def test_browser_sessions_have_separate_task_owners(self):
        first = self.create_app()
        second = self.create_app()
        self.assertNotEqual(first.session_state["steam_user_id"], second.session_state["steam_user_id"])
        self.assertNotEqual(first.session_state["steam_task_id"], second.session_state["steam_task_id"])

    def test_reruns_reuse_engine_but_read_fresh_private_task_and_profile(self):
        original_init = SteamAgent.__init__
        builds = []

        def tracked_init(engine, *args, **kwargs):
            builds.append(1)
            original_init(engine, *args, **kwargs)

        with patch.object(SteamAgent, "__init__", new=tracked_init):
            app = self.create_app()
            self.assertEqual(len(builds), 1)
            task_id = app.session_state["steam_task_id"]
            owner = app.session_state["steam_user_id"]
            storage = Storage(self.db_path)
            state = storage.get_task(task_id, owner)
            previous_version = state.version
            state.version += 1
            state.requirements.budget_minor = 7300
            storage.save_task(
                state, expected_version=previous_version,
                profile=UserProfile(owner, preferred_tags=["探索"], version=1),
            )
            # A rerun uses one owned context read; it must not return cached
            # user state or re-fetch either half.
            with patch.object(Storage, "get_task", side_effect=AssertionError("redundant task read")), \
                 patch.object(Storage, "get_profile", side_effect=AssertionError("redundant profile read")):
                app.run()
            self.assertFalse(app.exception, repr(app.exception))
            self.assertEqual(len(builds), 1)
            self.assertEqual(app.session_state["steam_task_id"], task_id)
            self.assertTrue(any(item.label == "预算上限" and item.value == "¥73.00" for item in app.metric))
            self.assertTrue(any("探索" in item.value for item in app.markdown))

            anonymous = self.create_app()
            self.assertEqual(len(builds), 1)
            self.assertNotEqual(anonymous.session_state["steam_user_id"], owner)
            other = storage.get_task(anonymous.session_state["steam_task_id"])
            self.assertIsNone(other.requirements.budget_minor)
            with patch.object(Storage, "get_profile", side_effect=AssertionError("absent profile was re-fetched")):
                anonymous.run()
            self.assertFalse(anonymous.exception, repr(anonymous.exception))
            self.assertEqual(len(builds), 1)

    def test_engine_reload_tracks_catalogue_and_effective_configuration(self):
        source = Path(__file__).resolve().parents[1] / "data" / "demo_games.json"
        catalogue = Path(self.temp.name) / "catalogue.json"
        records = json.loads(source.read_text(encoding="utf-8"))
        catalogue.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
        original_init = SteamAgent.__init__
        builds = []

        def tracked_init(engine, *args, **kwargs):
            builds.append(1)
            original_init(engine, *args, **kwargs)

        with patch.dict(os.environ, {"STEAM_AGENT_DATA_PATH": str(catalogue)}), \
             patch.object(SteamAgent, "__init__", new=tracked_init):
            app = self.create_app()
            task_id = app.session_state["steam_task_id"]
            app.run()
            self.assertFalse(app.exception, repr(app.exception))
            self.assertEqual(len(builds), 1)

            with patch.dict(os.environ, {"DEEPSEEK_MODEL": "updated-test-model"}):
                app.run()
                self.assertFalse(app.exception, repr(app.exception))
                self.assertEqual(len(builds), 2)
                self.assertEqual(app.session_state["steam_task_id"], task_id)
                for record in records:
                    record["name"] = "已刷新-" + record["name"]
                catalogue.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
                self.send(app, "预算150元，需要中文和单机")
                self.assertEqual(len(builds), 3)
                state = Storage(self.db_path).get_task(task_id)
                self.assertTrue(state.last_result["candidates"])
                self.assertTrue(all(item["name"].startswith("已刷新-") for item in state.last_result["candidates"]))

                secret = "fixture-key-for-ui-redaction-test"
                with patch.dict(os.environ, {"DEEPSEEK_API_KEY": secret}):
                    app.run()
                    self.assertFalse(app.exception, repr(app.exception))
                    self.assertEqual(len(builds), 4)
                    self.assertNotIn(secret, str(app))

    @unittest.skipUnless((ROOT_DIR / LIVE / "games.csv").is_file() and (ROOT_DIR / REVIEWS).is_file(),
                         "需要已交付的真实游戏快照和评论CSV")
    def test_catalogue_source_switch_rebuilds_engine_and_uses_real_candidates(self):
        original_init = SteamAgent.__init__
        builds = []

        def tracked_init(engine, *args, **kwargs):
            builds.append(1)
            original_init(engine, *args, **kwargs)

        with patch.object(SteamAgent, "__init__", new=tracked_init):
            app = self.create_app()
            task_id = app.session_state["steam_task_id"]
            self.assertEqual(1, len(builds))
            metrics = {item.label: item.value for item in app.metric}
            self.assertEqual("3", metrics["真实游戏"])
            self.assertEqual("200", metrics["真实玩家评论"])
            if all((ROOT_DIR / PACK2 / "demo-800" / table).is_file() for table in ("games.csv", "reviews.csv")):
                self.assertTrue(any(
                    "demo-800：800 款 / 125,040 条评论" in item.value for item in app.caption
                ))
            with patch.dict(os.environ, {"STEAM_AGENT_CATALOGUE_SOURCE": "packages"}):
                app.run()
                self.assertFalse(app.exception, repr(app.exception))
                self.assertEqual(2, len(builds))
                self.assertEqual(task_id, app.session_state["steam_task_id"])
                self.send(app, "预算30元，需要中文和单机")
                result = Storage(self.db_path).get_task(task_id).last_result
                self.assertEqual([227300], [game["appid"] for game in result["candidates"]])
                self.assertTrue(all(game["source_kind"] == "snapshot" for game in result["candidates"]))
                price = result["candidates"][0]
                self.assertEqual((9299, 75, False), (price["price_initial_minor"], price["discount_pct"], price["is_free"]))
                self.assertTrue(any(item.label == "快照价格" and item.value == "¥23.24" for item in app.metric))
                self.assertTrue(any("原价 ¥92.99 · 降价 75%" in item.value for item in app.caption))
                self.assertTrue(any(
                    "Steam项目_第1包_代码文档与备份" in item.value and "games.csv#appid=227300" in item.value
                    for item in app.caption
                ))
                # Simulate an earlier persisted result before the extra fields
                # were introduced. The page can recover the matching snapshot.
                storage = Storage(self.db_path)
                state = storage.get_task(task_id)
                for key in ("price_initial_minor", "discount_pct", "is_free"):
                    state.last_result["candidates"][0].pop(key)
                previous_version = state.version
                state.version += 1
                storage.save_task(state, expected_version=previous_version)
                app.run()
                self.assertFalse(app.exception, repr(app.exception))
                self.assertTrue(any("原价 ¥92.99 · 降价 75%" in item.value for item in app.caption))
                self.send(app, "预算改成0元，改成联机")
                result = Storage(self.db_path).get_task(task_id).last_result
                self.assertEqual([570], [game["appid"] for game in result["candidates"]])
                self.assertTrue(any(item.label == "快照价格" and item.value == "¥0.00" for item in app.metric))
                self.assertTrue(any("原价 未记录 · 降价 未记录 · 免费游玩" in item.value for item in app.caption))
                self.assertTrue(any(
                    "Steam项目_第2包_数据与评论" in item.value
                    and "player-reviews/570-schinese/reviews.csv#review_id=" in item.value
                    for item in app.caption
                ))
                self.assertEqual(2, len(builds))

    def test_resume_code_restores_profile_in_a_new_browser_session(self):
        app = self.create_app()
        create = next(button for button in app.button if button.label == "创建新的可恢复档案")
        create.click().run()
        self.assertFalse(app.exception, repr(app.exception))
        code = app.session_state["steam_profile_code"]
        owner = app.session_state["steam_user_id"]
        task_id = app.session_state["steam_task_id"]
        self.send(app, "记住我喜欢探索")
        self.send(app, "预算150元，需要中文和单机")
        self.assertEqual(app.session_state["steam_task_id"], task_id)

        recovered = self.create_app()
        self.assertNotEqual(recovered.session_state["steam_user_id"], owner)
        code_field = next(item for item in recovered.text_input if item.label == "档案恢复码")
        code_field.set_value(code)
        resume = next(button for button in recovered.button if button.label == "使用恢复码")
        resume.click().run()
        self.assertFalse(recovered.exception, repr(recovered.exception))
        self.assertEqual(recovered.session_state["steam_user_id"], owner)
        self.assertNotEqual(recovered.session_state["steam_task_id"], task_id)
        engine = SteamAgent(mode="demo", catalogue_source="demo", db_path=self.db_path)
        profile = engine.get_profile(owner)
        self.assertIn("探索", profile.preferred_tags)
        state = engine.get_state(recovered.session_state["steam_task_id"])
        self.assertIsNone(state.requirements.budget_minor)
        self.assertIn("探索", engine.effective_requirements(state, profile).preferred_tags)
        self.assertNotIn(code.encode("utf-8"), self.db_path.read_bytes())

        new_task = next(button for button in recovered.button if button.label == "新建选购任务")
        new_task.click().run()
        self.assertFalse(recovered.exception, repr(recovered.exception))
        self.assertEqual(recovered.session_state["steam_user_id"], owner)
        self.assertIn("探索", engine.get_profile(owner).preferred_tags)

    def test_leaving_profile_starts_a_separate_anonymous_task(self):
        app = self.create_app()
        create = next(button for button in app.button if button.label == "创建新的可恢复档案")
        create.click().run()
        self.assertFalse(app.exception, repr(app.exception))
        profile_owner = app.session_state["steam_user_id"]
        self.send(app, "记住我喜欢探索")
        leave = next(button for button in app.button if button.label == "退出档案，使用新的匿名会话")
        leave.click().run()
        self.assertFalse(app.exception, repr(app.exception))
        anonymous_owner = app.session_state["steam_user_id"]
        self.assertNotEqual(anonymous_owner, profile_owner)
        self.assertTrue(anonymous_owner.startswith("browser-"))
        engine = SteamAgent(mode="demo", catalogue_source="demo", db_path=self.db_path)
        state = engine.get_state(app.session_state["steam_task_id"])
        self.assertEqual(state.user_id, anonymous_owner)
        self.assertEqual(state.history, [])
        profile = engine.get_profile(anonymous_owner)
        self.assertFalse(profile and profile.preferred_tags)
        self.assertIn("探索", engine.get_profile(profile_owner).preferred_tags)

    def test_clarification_buttons_answer_or_skip_the_pending_question(self):
        app = self.create_app()
        self.send(app, "预算150元，需要中文和单机，不想太肝")
        engine = SteamAgent(mode="demo", catalogue_source="demo", db_path=self.db_path)
        task_id = app.session_state["steam_task_id"]
        state = engine.get_state(task_id)
        self.assertTrue(state.pending_questions)
        question = state.pending_questions[0]
        self.assertTrue(question.options)
        label = question.options[0].label
        answer = next(button for button in app.button if button.label == label)
        answer.click().run()
        self.assertFalse(app.exception, repr(app.exception))
        answered = engine.get_state(task_id)
        self.assertFalse(answered.pending_questions)
        self.assertTrue(answered.requirements.avoided_tags)
        self.assertEqual(answered.requirements.budget_minor, 15000)
        self.assertIn("简体中文", answered.requirements.required_languages)

        new_task = next(button for button in app.button if button.label == "新建选购任务")
        new_task.click().run()
        self.send(app, "预算100元，中文单机，不想太肝")
        skip = next(button for button in app.button if button.label == "跳过这个问题")
        skip.click().run()
        self.assertFalse(app.exception, repr(app.exception))
        skipped = engine.get_state(app.session_state["steam_task_id"])
        self.assertFalse(skipped.pending_questions)
        self.assertEqual(skipped.requirements.budget_minor, 10000)
        self.assertFalse(skipped.requirements.avoided_tags)


if __name__ == "__main__":
    unittest.main()
