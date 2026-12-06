"""Regression tests for the CSV -> game-catalogue adapter.

All fixtures are synthetic CSVs created in a temp dir, so the suite stays
portable and never depends on the extracted delivery packages.
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
import tempfile
import unittest

from agent import SteamAgent
from llm_client import SYSTEM_PROMPT, build_system_prompt
from schemas import Requirements
from tools.catalog_adapter import (
    DATA_GAPS, _infer_combat_test100, _infer_galgame, _infer_sim_management,
    _parse_languages, build_catalog,
    classify_source, clean_review_text, detect_format, infer_combat,
    inspect_catalog, map_tags, normalize_timestamp, sidecar_path, write_catalog,
)
from tools.search import GALGAME_TAG, SIM_TAG, load_games, search_games


REAL_GAME = {
    "appid": "227300", "name": "Euro Truck Simulator 2", "is_free": "False",
    "price_cny": "23.24", "tag_names": "Open World|Simulation|Driving|Multiplayer",
    "genres": "独立|模拟", "categories": "单人|多人|合作|Steam 成就",
    "has_schinese": "True", "short_description": "像公路之王一样在欧洲穿行",
    "developers": "SCS Software", "publishers": "SCS Software", "release_year": "2012",
    "header_image": "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/227300/header.jpg",
    "fetched_at": "2026-11-20T08:25:29Z",
}

SIM_GAME = {
    "appid": "100007", "name": "Sample Game 100007", "is_free": "False",
    "price_cny": "198.0", "tag_names": "Puzzle|Action|RPG",
    "genres": "动作|模拟", "categories": "单人|Steam 成就",
    "has_schinese": "False", "short_description": "一个用于验证数据链路的占位描述。",
    "developers": "Dev97", "publishers": "Pub177", "release_year": "2023",
    "header_image": "https://example.com/header.jpg", "fetched_at": "2026-11-17T05:45:40Z",
}


def write_csv(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)


class AdapterHelpersTest(unittest.TestCase):
    def test_classify_simulated_by_name_and_placeholder_image(self):
        kind, reasons = classify_source([SIM_GAME], Path("demo-800"))
        self.assertEqual(kind, "simulated")
        self.assertTrue(any("Sample" in item or "example.com" in item for item in reasons))

    def test_classify_real_by_steam_cdn(self):
        kind, reasons = classify_source([REAL_GAME], Path("v0.2"))
        self.assertEqual(kind, "real")
        self.assertTrue(any("Steam CDN" in item for item in reasons))

    def test_classify_unknown_when_no_evidence(self):
        row = dict(REAL_GAME, header_image="", short_description="一款游戏",
                  developers="Studio", publishers="Studio")
        kind, reasons = classify_source([row], Path("export"))
        self.assertEqual(kind, "unknown")
        self.assertTrue(any("人工确认" in item for item in reasons))

    def test_simulated_marker_wins_even_with_real_images_present(self):
        kind, _ = classify_source([REAL_GAME, SIM_GAME], Path("mixed"))
        self.assertEqual(kind, "simulated")

    def test_map_tags_and_report_unmapped(self):
        unmapped: dict[str, int] = {}
        mapped, normalized = map_tags(["Metroidvania", "Puzzle", "Racing"], unmapped)
        self.assertEqual(mapped, ["探索", "解谜"])
        self.assertEqual(normalized, ["Metroidvania", "Puzzle", "Racing"])
        self.assertEqual(unmapped, {"Racing": 1})

    def test_infer_combat(self):
        self.assertEqual(infer_combat(["Action", "Shooter"]), "core")
        self.assertEqual(infer_combat(["Tower Defense"]), "light")
        self.assertEqual(infer_combat(["Cozy", "Puzzle"]), "none")

    def test_timestamp_helpers(self):
        self.assertEqual(normalize_timestamp("2026-11-20T08:25:29Z"), "2026-11-20T08:25:29Z")
        self.assertTrue(normalize_timestamp("1795858349").startswith("2026-"))
        self.assertEqual(normalize_timestamp(""), "")
        self.assertEqual(clean_review_text("'@@@@"), "@@@@")
        self.assertEqual(clean_review_text("  好玩  "), "好玩")


class BuildCatalogTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="catalog-adapter-")
        self.root = Path(self.temp.name) / "v0.2"
        self.root.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def _build(self, rows, reviews=True):
        write_csv(self.root / "games.csv", rows)
        if reviews:
            write_csv(self.root / "reviews.csv", [
                {"review_id": "r1", "appid": rows[0]["appid"], "language": "schinese",
                 "voted_up": "True", "review_text": "很好玩，风景不错", "created_at": "2026-11-20T08:00:00Z"},
                {"review_id": "r2", "appid": rows[0]["appid"], "language": "schinese",
                 "voted_up": "False", "review_text": "优化一般", "created_at": "1795858349"},
                {"review_id": "r3", "appid": "999999", "language": "all",
                 "voted_up": "True", "review_text": "不属于目录", "created_at": "2026-11-20T08:00:00Z"},
            ])
            write_csv(self.root / "review_snapshot.csv", [
                {"appid": rows[0]["appid"], "snapshot_date": "2026-11-20",
                 "total_reviews": "53086", "total_positive": "50963", "ratio_all": "0.96"},
            ])
        return build_catalog(self.root)

    def test_real_catalogue_fields_and_no_invention(self):
        report = self._build([REAL_GAME])
        game = report.games[0]
        self.assertEqual(report.meta["classification"], "real")
        self.assertTrue(report.meta["is_real_data"])
        self.assertEqual(report.meta["source_kind"], "csv_real")
        self.assertFalse(report.meta["requires_human_review"])
        self.assertEqual(game["appid"], 227300)
        self.assertEqual(game["name"], "Euro Truck Simulator 2")
        self.assertEqual(game["price_minor"], 2324)  # 23.24 CNY -> cents
        self.assertEqual(game["region"], "CN")
        self.assertEqual(game["currency"], "CNY")
        self.assertEqual(game["languages"], ["简体中文"])
        self.assertEqual(game["modes"], ["singleplayer", "multiplayer"])
        self.assertEqual(game["platforms"], [])  # CSV has no platform column
        self.assertEqual(game["tags"], ["探索", "经营", "合作"])
        self.assertIn("Driving", game["steam_tags"])
        self.assertEqual(game["combat_source"], "inferred_from_tags")
        self.assertEqual(game["galgame_relevance"], "none")
        self.assertEqual(game["galgame_source"],
                         "inferred_from_steam_tags_description_and_sample_layer")
        self.assertEqual(game["review_ratio"], 0.96)
        self.assertEqual(game["review_total"], 53086)
        self.assertEqual(game["store_url"], "https://store.steampowered.com/app/227300/")
        self.assertTrue(game["price_source"].startswith("csv://"))
        self.assertEqual(report.meta["data_gaps"], list(DATA_GAPS))

    def test_review_evidence_is_traceable_and_never_fabricated(self):
        report = self._build([REAL_GAME])
        reviews = report.games[0]["reviews"]
        self.assertEqual(len(reviews), 2)
        for item in reviews:
            self.assertTrue(item["evidence_id"])
            self.assertTrue(item["text"])
            self.assertTrue(item["source"].startswith("csv://"))
            self.assertTrue(item["created_at"])
            self.assertEqual(item["source_kind"], "csv_real")
        self.assertEqual({item["sentiment"] for item in reviews}, {"positive", "negative"})
        self.assertNotIn("不属于目录", [item["text"] for item in reviews])

    def test_simulated_catalogue_is_never_labelled_real(self):
        report = self._build([SIM_GAME])
        self.assertEqual(report.meta["classification"], "simulated")
        self.assertFalse(report.meta["is_real_data"])
        self.assertTrue(report.meta["requires_human_review"])
        self.assertEqual(report.games[0]["source_kind"], "csv_simulated")

    def test_free_game_price_is_zero(self):
        row = dict(REAL_GAME, is_free="True", price_cny="98.0")
        report = self._build([row])
        self.assertEqual(report.games[0]["price_minor"], 0)

    def test_missing_price_is_none_not_zero(self):
        row = dict(REAL_GAME, is_free="False", price_cny="")
        report = self._build([row])
        self.assertIsNone(report.games[0]["price_minor"])

    def test_missing_games_csv_raises(self):
        with self.assertRaises(ValueError):
            build_catalog(self.root)

    def test_duplicate_appid_is_skipped_with_warning(self):
        report = self._build([REAL_GAME, dict(REAL_GAME)])
        self.assertEqual(report.meta["game_count"], 1)
        self.assertTrue(any("重复" in item for item in report.warnings))

    def test_missing_reviews_file_is_reported(self):
        report = self._build([REAL_GAME], reviews=False)
        self.assertEqual(report.games[0]["reviews"], [])
        self.assertTrue(any("reviews.csv" in item for item in report.warnings))

    def test_write_inspect_and_load_by_existing_consumer(self):
        report = self._build([REAL_GAME, dict(REAL_GAME, appid="570", name="Dota 2",
                                              tag_names="MOBA|Action|Multiplayer", is_free="True",
                                              price_cny="0.0")])
        out, meta_path = write_catalog(report, self.root / "catalog_live.json")
        self.assertEqual(meta_path, sidecar_path(out))
        summary = inspect_catalog(out)
        self.assertEqual(summary["games"], 2)
        self.assertEqual(summary["priced"], 2)
        self.assertTrue(summary["meta"]["is_real_data"])
        records = load_games(out)
        self.assertEqual(len(records), 2)
        result = search_games(Requirements(required_tags=["探索"]), records)
        self.assertTrue(result.success)
        self.assertEqual(len(result.data), 1)
        self.assertEqual(result.data[0]["source_kind"], "csv_real")

    def test_end_to_end_agent_runs_on_adapted_catalogue(self):
        report = self._build([REAL_GAME])
        out, _ = write_catalog(report, self.root / "catalog_live.json")
        agent = SteamAgent(mode="demo", data_path=out, db_path=self.root / "test.sqlite3")
        state = agent.new_task(user_id="adapter-test")
        response = agent.run(
            "预算150元，需要中文和单机", user_id="adapter-test", task_id=state.task_id,
        )
        self.assertIn(response.status, {"ok", "clarification", "no_matches"})
        for candidate in response.candidates:
            self.assertEqual(candidate["source_kind"], "csv_real")
        for item in response.evidence:
            self.assertEqual(item["source_kind"], "csv_real")

    def test_meta_sidecar_is_valid_json_with_activation_note(self):
        report = self._build([REAL_GAME])
        _, meta_path = write_catalog(report, self.root / "catalog_live.json")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        self.assertIn("未激活", meta["activation"])
        self.assertEqual(meta["canonical_tags"][0], "探索")


class TestSteamTest100Format(unittest.TestCase):
    """The 100-real-game delivery: format detection, real fields, strict combat."""

    HEADER = [
        "appid", "name", "sample_layer", "tags", "genres", "is_free", "currency",
        "price", "price_unit", "discount_pct", "release_date", "has_schinese",
        "header_image", "description", "review_count_collected", "review_status",
        "fetched_at",
    ]

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="test100-")
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _row(self, appid, name, layer, tags, price="2500", discount="20"):
        return {
            "appid": appid, "name": name, "sample_layer": layer, "tags": tags,
            "genres": "动作|独立", "is_free": "False", "currency": "CNY",
            "price": price, "price_unit": "minor_currency_unit",
            "discount_pct": discount, "release_date": "2024 年 5 月 1 日",
            "has_schinese": "True",
            "header_image": f"https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/{appid}/header.jpg",
            "description": "真实游戏简介", "review_count_collected": "200",
            "review_status": "ok", "fetched_at": "2026-12-04T00:10:10+00:00",
        }

    def _write(self, rows):
        with (self.root / "games.csv").open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=self.HEADER)
            writer.writeheader()
            for row in rows:
                writer.writerow(row)
        (self.root / "quality_report.json").write_text(
            json.dumps({"games": len(rows), "reviews": len(rows) * 2, "review_failures": []}),
            encoding="utf-8",
        )
        for row in rows:
            folder = self.root / "games" / str(row["appid"])
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "game.json").write_text(json.dumps({
                "game": {"appid": int(row["appid"]), "name": row["name"]},
                "store_details": {
                    "platforms": {"windows": True, "mac": False, "linux": False},
                    "supported_languages": "英语, 日语, 简体中文, 土耳其语",
                    "categories": [{"id": 2, "description": "单人"}],
                    "developers": ["Real Studio"], "publishers": ["Real Publisher"],
                    "price_overview": {"currency": "CNY", "initial": int(row["price"]),
                                       "final": int(row["price"])},
                },
                "api_query_summary": {"total_positive": 800, "total_reviews": 1000},
            }, ensure_ascii=False), encoding="utf-8")
            (folder / "reviews.csv").write_text(
                "review_id,appid,language,review_text,voted_up,created_at,fetched_at\n"
                f"9001,{row['appid']},schinese,画面很好但优化一般,True,1760000000,2026-12-04T00:00:00+00:00\n"
                f"9002,{row['appid']},schinese,不太推荐后期重复度高,False,1760000100,2026-12-04T00:00:00+00:00\n",
                encoding="utf-8",
            )

    def test_format_is_auto_detected(self):
        self._write([self._row("1", "A", "Tower Defense", "Tower Defense|Strategy")])
        self.assertEqual(detect_format(self.root), "steam_test100")

    def test_build_maps_real_fields_and_labels(self):
        self._write([
            self._row("1", "塔防真实游戏", "Tower Defense", "Tower Defense|Strategy"),
            self._row("2", "类银真实游戏", "Metroidvania", "Metroidvania|Action|Puzzle", "1188", "88"),
        ])
        report = build_catalog(self.root)
        self.assertEqual(report.meta["game_count"], 2)
        self.assertTrue(report.meta["is_real_data"])
        self.assertEqual(report.meta["source_kind"], "steam_test100_real")
        self.assertEqual(report.meta["dataset_kind"], "steam_test100")
        self.assertIn("类银", report.meta["gameplay_labels"])
        first = report.games[0]
        self.assertIn("塔防", first["tags"])
        self.assertEqual(first["gameplay_label"], "塔防")
        self.assertIn("简体中文", first["languages"])
        self.assertEqual(first["platforms"], ["windows"])
        self.assertIn("singleplayer", first["modes"])
        self.assertEqual(first["price_minor"], 2500)
        self.assertEqual(first["discount_pct"], 20)
        self.assertAlmostEqual(first["review_ratio"], 0.8)
        self.assertEqual(first["combat"], "light")
        self.assertTrue(first["reviews"])
        self.assertTrue(all(item["source_kind"] == "steam_test100_real" for item in first["reviews"]))
        second = report.games[1]
        for tag in ("探索", "动作", "解谜", "类银"):
            self.assertIn(tag, second["tags"])

    def test_strict_combat_rules(self):
        self.assertEqual(_infer_combat_test100(["Racing", "Competitive"], "Racing"), "none")
        self.assertEqual(_infer_combat_test100(["Farming Sim", "Relaxing"], "Farming Sim"), "none")
        self.assertEqual(_infer_combat_test100(["Racing"], "Tower Defense"), "light")
        self.assertEqual(_infer_combat_test100(["FPS", "Shooter"], "Shooter"), "core")

    def test_synthetic_image_is_rejected_as_real(self):
        bad = self._row("1", "Sample Game 1", "Action", "Action")
        bad["header_image"] = "https://example.com/header.jpg"
        self._write([bad])
        with self.assertRaises(ValueError):
            build_catalog(self.root)

    def test_parse_languages(self):
        self.assertEqual(
            _parse_languages("英语, 日语, 简体中文, 土耳其语"),
            ["英语", "日语", "简体中文", "土耳其语"],
        )
        self.assertEqual(_parse_languages("<b>简体中文</b>（界面）"), ["简体中文"])

    def test_dynamic_prompt_is_inert_without_real_labels(self):
        self.assertEqual(build_system_prompt([]), SYSTEM_PROMPT)
        self.assertEqual(build_system_prompt(None), SYSTEM_PROMPT)
        prompt = build_system_prompt(["类银", "肉鸽"])
        self.assertIn("类银", prompt)
        self.assertIn("当前目录附有玩法分类", prompt)
        self.assertNotIn("虚构演示数据", prompt)

    def test_build_stamps_galgame_relevance(self):
        self._write([
            self._row("1", "普通视觉小说", "Visual Novel",
                      "Visual Novel|Psychological Horror"),
            self._row("2", "恋爱视觉小说", "Visual Novel",
                      "Visual Novel|Romance|Anime"),
        ])
        report = build_catalog(self.root)
        self.assertEqual(report.games[0]["galgame_relevance"], "none")
        self.assertEqual(report.games[1]["galgame_relevance"], "core")
        self.assertEqual(report.meta["galgame_core_count"], 1)
        self.assertIn("恋爱视觉小说", report.meta["galgame_core_games"])
        self.assertIn("galgame", report.meta["data_gaps"][0])

    def test_build_stamps_sim_management(self):
        self._write([
            self._row("1", "经营城市", "City Builder", "Management|Economy|City Builder"),
            self._row("2", "动作游戏", "Action", "Action|Shooter"),
            self._row("3", "带建造的肉鸽", "Roguelite", "Management|Building"),
        ])
        report = build_catalog(self.root)
        self.assertEqual(report.games[0]["sim_management"], "core")
        self.assertEqual(report.games[1]["sim_management"], "none")
        self.assertEqual(report.games[2]["sim_management"], "light")
        self.assertEqual(report.meta["sim_core_count"], 1)
        self.assertEqual(report.meta["sim_core_layers"], {"City Builder": 1})
        self.assertIn("经营城市", report.meta["sim_core_games"])
        self.assertIn("sim_management", report.meta["data_gaps"][1])
        self.assertTrue(all("sim_source" in g for g in report.games))

    def test_galgame_prompt_rules_are_present(self):
        self.assertIn("galgame／美少女游戏是独立硬条件", SYSTEM_PROMPT)
        prompt = build_system_prompt(["视觉小说", "类银"])
        self.assertIn("美少女游戏（galgame）与视觉小说严格区分", prompt)
        self.assertIn('value":"美少女游戏', prompt)
        self.assertIn("绝不要写「视觉小说」", prompt)


class TestGalgameSemantics(unittest.TestCase):
    """galgame is a subset of visual novels, never a synonym for it."""

    @staticmethod
    def _games():
        games = []
        for appid, name, relevance in [
            (1, "真 galgame", "core"),
            (2, "机战 SRPG", "none"),
            (3, "心理恐怖 VN", "none"),
            (4, "养女儿", "light"),
        ]:
            games.append({
                "appid": appid, "name": name, "tags": ["剧情", "视觉小说"],
                "languages": [], "platforms": [], "modes": [],
                "galgame_relevance": relevance, "combat": "none",
                "price_minor": 1000, "region": "CN", "currency": "CNY",
                "edition": "标准版", "price_checked_at": "2026-12-04T00:00:00Z",
                "reviews": [], "source_kind": "steam_test100_real",
            })
        return games

    def test_inference_never_treats_plain_vn_as_galgame(self):
        self.assertEqual(
            _infer_galgame(["Visual Novel", "Psychological Horror", "Puzzle"],
                           "Visual Novel", "心理恐怖游戏")[0], "none")

    def test_dating_sim_outside_vn_is_light_not_core(self):
        relevance, reason = _infer_galgame(
            ["JRPG", "Dating Sim", "Life Sim", "Farming Sim"],
            "Farming Sim", "种田钓鱼，邂逅角色")
        self.assertEqual(relevance, "light")
        self.assertIn("不是可攻略美少女的视觉小说", reason)

    def test_raising_sim_with_multiple_endings_is_light_not_core(self):
        self.assertEqual(
            _infer_galgame(
                ["Life Sim", "Multiple Endings", "Choices Matter",
                 "Anime", "Female Protagonist"],
                "Visual Novel", "扮演父亲养育女儿")[0], "light")

    def test_real_galgame_is_core(self):
        relevance, reason = _infer_galgame(
            ["Visual Novel", "Romance", "Multiple Endings", "Anime"],
            "Visual Novel", "可以攻略美少女的恋爱冒险")
        self.assertEqual(relevance, "core")
        self.assertIn("恋爱/攻略", reason)

    def test_choices_matter_alone_is_not_galgame(self):
        self.assertEqual(
            _infer_galgame(["Choices Matter", "Strategy", "Tower Defense"],
                           "Tower Defense", "塔防布阵")[0], "none")

    def test_galgame_filter_only_passes_core_titles(self):
        result = search_games(
            Requirements(required_tags=[GALGAME_TAG]), self._games(), limit=50)
        self.assertTrue(result.success)
        self.assertEqual([g["name"] for g in result.data], ["真 galgame"])
        self.assertTrue(all("galgame_label" in g for g in result.data))

    def test_galgame_in_preferred_slot_still_filters(self):
        result = search_games(
            Requirements(preferred_tags=[GALGAME_TAG]), self._games(), limit=50)
        self.assertEqual([g["name"] for g in result.data], ["真 galgame"])

    def test_visual_novel_request_is_not_affected(self):
        result = search_games(
            Requirements(required_tags=["视觉小说"]), self._games(), limit=50)
        self.assertEqual(len(result.data), 4)


class TestSimManagementSemantics(unittest.TestCase):
    """模拟经营 is an umbrella concept, never a synonym for 种田."""

    @staticmethod
    def _games():
        games = []
        for appid, name, sim in [
            (1, "经营城市", "core"),
            (2, "种田游戏", "light"),
            (3, "竞速模拟器", "none"),
            (4, "殖民经营", "core"),
        ]:
            games.append({
                "appid": appid, "name": name, "tags": ["经营", "种田"],
                "languages": [], "platforms": [], "modes": [],
                "sim_management": sim, "combat": "none",
                "price_minor": 1000, "region": "CN", "currency": "CNY",
                "edition": "标准版", "price_checked_at": "2026-12-04T00:00:00Z",
                "reviews": [], "source_kind": "steam_test100_real", "steam_tags": [],
            })
        return games

    def test_umbrella_inference_requires_both_signals(self):
        self.assertEqual(_infer_sim_management(["Management", "Economy"], "City Builder")[0], "core")
        self.assertEqual(_infer_sim_management(["Management"], "Roguelite")[0], "light")
        self.assertEqual(_infer_sim_management(["Puzzle"], "City Builder")[0], "light")
        self.assertEqual(_infer_sim_management(["Racing", "Driving"], "Racing")[0], "none")

    def test_inference_reason_is_auditable(self):
        rel, reason = _infer_sim_management(["Management", "Economy"], "City Builder")
        self.assertEqual(rel, "core")
        self.assertIn("City Builder", reason)
        self.assertIn("management", reason)

    def test_sim_filter_only_passes_core_titles(self):
        result = search_games(Requirements(required_tags=[SIM_TAG]), self._games(), limit=50)
        self.assertTrue(result.success)
        self.assertEqual({g["name"] for g in result.data}, {"经营城市", "殖民经营"})
        self.assertTrue(all("sim_label" in g for g in result.data))

    def test_sim_in_preferred_slot_still_filters(self):
        result = search_games(Requirements(preferred_tags=[SIM_TAG]), self._games(), limit=50)
        self.assertEqual({g["name"] for g in result.data}, {"经营城市", "殖民经营"})

    def test_farming_request_is_not_affected(self):
        result = search_games(Requirements(required_tags=["种田"]), self._games(), limit=50)
        self.assertEqual(len(result.data), 4)

    def test_sim_prompt_rules_present_only_for_real_catalogue(self):
        self.assertEqual(build_system_prompt([]), SYSTEM_PROMPT)
        prompt = build_system_prompt(["种田", "城市建造"])
        self.assertIn("模拟经营是上位概念", prompt)
        self.assertIn('value":"模拟经营', prompt)
        self.assertIn("绝不等于「种田」", prompt)
        self.assertNotIn("种田/农场/模拟经营/Farming Sim", prompt)


if __name__ == "__main__":
    unittest.main()
