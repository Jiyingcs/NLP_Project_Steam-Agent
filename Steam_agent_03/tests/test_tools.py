from copy import deepcopy
import unittest

from config import ROOT_DIR
from schemas import Requirements
from tools.budget import plan_purchase_bundle
from tools.prices import get_prices
from tools.reviews import get_review_evidence
from tools.search import load_games, search_games


LEGACY_CATALOGUE = ROOT_DIR / "data" / "demo_games.json"


class CatalogueToolsTests(unittest.TestCase):
    def setUp(self):
        self.games = load_games(LEGACY_CATALOGUE)

    def test_every_demo_record_is_explicitly_fictional(self):
        self.assertGreaterEqual(len(self.games), 10)
        self.assertEqual(len({game["appid"] for game in self.games}), len(self.games))
        for game in self.games:
            self.assertEqual(game["source_kind"], "demo")
            self.assertFalse(game["store_url"])
            self.assertTrue(game["description"].startswith("虚构演示"))
            self.assertTrue(all(review["source_kind"] == "demo" for review in game["reviews"]))

    def test_all_hard_conditions_are_enforced_together(self):
        requirements = Requirements(
            budget_minor=10000,
            required_languages=["简体中文"],
            platform="windows", play_mode="singleplayer",
            excluded_tags=["经营"], preferred_tags=["探索"],
            owned_appids=[self.games[0]["appid"]],
        )
        result = search_games(requirements, self.games, limit=50)
        self.assertTrue(result.success)
        self.assertTrue(result.data)
        for game in result.data:
            self.assertIn("简体中文", game["languages"])
            self.assertIn("windows", game["platforms"])
            self.assertIn("singleplayer", game["modes"])
            self.assertNotIn("经营", game["tags"])
            self.assertNotIn(game["appid"], requirements.owned_appids)
            self.assertLessEqual(game["price_minor"], 10000)

    def test_missing_or_wrong_market_price_does_not_establish_affordability(self):
        game = deepcopy(self.games[0])
        requirements = Requirements(budget_minor=15000)
        for field, value in [("price_minor", None), ("price_minor", True),
                             ("currency", "USD"), ("region", "US"),
                             ("price_checked_at", None), ("edition", None)]:
            with self.subTest(field=field, value=value):
                malformed = deepcopy(game)
                malformed[field] = value
                self.assertEqual(search_games(requirements, [malformed]).data, [])

    def test_unknown_hard_metadata_cannot_pass(self):
        game = deepcopy(self.games[0])
        game.pop("languages")
        self.assertEqual(search_games(Requirements(required_languages=["简体中文"]), [game]).data, [])
        game["tags"] = None
        self.assertEqual(search_games(Requirements(excluded_tags=["经营"]), [game]).data, [])

    def test_avoided_tag_changes_ranking_without_becoming_hard_filter(self):
        first = deepcopy(self.games[0])
        second = deepcopy(first)
        second.update(appid=first["appid"] + 100, tags=first["tags"] + ["重复刷资源"])
        requirements = Requirements(preferred_tags=["探索"], avoided_tags=["重复刷资源"])
        result = search_games(requirements, [second, first])
        self.assertEqual(len(result.data), 2)
        self.assertEqual(result.data[0]["appid"], first["appid"])
        self.assertGreater(result.data[0]["score"], result.data[1]["score"])

    def test_unavailable_type_and_budget_returns_empty_success(self):
        result = search_games(Requirements(budget_minor=100, required_tags=["塔防"]), self.games)
        self.assertTrue(result.success)
        self.assertEqual(result.data, [])

    def test_combat_condition_returns_only_games_with_combat_and_grades_them(self):
        result = search_games(Requirements(required_tags=["战斗要素"]), self.games, limit=50)
        self.assertTrue(result.success)
        names = [game["name"] for game in result.data]
        self.assertEqual({"赤焰竞技", "遗迹远征", "森林守望", "齿轮堡垒"}, set(names))
        for unrelated in ("雾岛漫游", "星港来信", "静谧书屋", "岛屿手记"):
            self.assertNotIn(unrelated, names)
        # Core combat outranks tower-defence, which only counts as "half".
        self.assertLess(names.index("赤焰竞技"), names.index("森林守望"))
        labels = {game["name"]: game.get("combat_label") for game in result.data}
        self.assertIn("核心战斗", labels["赤焰竞技"])
        self.assertIn("核心战斗", labels["遗迹远征"])
        self.assertIn("轻度战斗", labels["森林守望"])
        self.assertIn("轻度战斗", labels["齿轮堡垒"])
        for game in result.data:
            self.assertTrue(any("战斗" in reason for reason in game["match_reasons"]))

    def test_combat_condition_in_preferred_slot_still_filters(self):
        # The model occasionally files an explicit demand as a soft preference;
        # it must still filter instead of padding the list with unrelated games.
        result = search_games(Requirements(preferred_tags=["战斗要素"]), self.games, limit=50)
        self.assertEqual(4, len(result.data))
        self.assertTrue(all(game.get("combat") in {"core", "light"} for game in result.data))

    def test_soft_preference_never_pads_unrelated_games(self):
        result = search_games(
            Requirements(preferred_tags=["动作", "高强度操作"]), self.games, limit=50
        )
        self.assertTrue(result.data)
        names = [game["name"] for game in result.data]
        for unrelated in ("雾岛漫游", "星港来信", "静谧书屋", "云端拼图"):
            self.assertNotIn(unrelated, names)
        for game in result.data:
            self.assertTrue({"动作", "高强度操作"} & set(game["tags"]))

    def test_price_timestamp_is_not_silently_refreshed(self):
        game = self.games[0]
        result = get_prices([game["appid"]], games=self.games)
        self.assertTrue(result.data[0]["available"])
        self.assertEqual(result.data[0]["price_checked_at"], game["price_checked_at"])
        self.assertEqual(result.data[0]["source_kind"], "demo")

    def test_unknown_id_and_wrong_currency_are_explicitly_unavailable(self):
        unknown = get_prices([999999999], games=self.games).data[0]
        self.assertFalse(unknown["available"])
        self.assertIsNone(unknown["price_minor"])
        wrong_currency = get_prices([self.games[0]["appid"]], currency="USD", games=self.games).data[0]
        self.assertFalse(wrong_currency["available"])
        self.assertEqual(wrong_currency["currency"], "CNY")

    def test_evidence_is_copied_from_original_with_provenance(self):
        game = self.games[0]
        result = get_review_evidence([game["appid"]], ["探索"], self.games)
        originals = {review["evidence_id"]: review for review in game["reviews"]}
        self.assertTrue(result.data)
        for record in result.data:
            self.assertEqual(record["text"], originals[record["evidence_id"]]["text"])
            self.assertEqual(record["source"], originals[record["evidence_id"]]["source"])
            self.assertEqual(record["appid"], game["appid"])
        self.assertIn("negative", {review["sentiment"] for review in result.data})

    def test_returned_candidates_do_not_share_nested_catalogue_data(self):
        original = deepcopy(self.games)
        result = search_games(Requirements(budget_minor=15000), self.games, limit=1)
        self.assertEqual(1, len(result.data))
        result.data[0]["tags"].append("仅属于结果的修改")
        result.data[0]["reviews"][0]["aspects"].append("仅属于结果的修改")
        result.data[0]["reviews"][0]["text"] = "修改后的结果"
        self.assertEqual(original, self.games)

    def test_tied_candidates_use_appid_order_and_report_catalogue_source(self):
        first = deepcopy(self.games[0])
        second = deepcopy(first)
        second.update(appid=first["appid"] + 100, source_kind="catalogue")
        result = search_games(Requirements(), [second, first], limit=1)
        self.assertEqual(first["appid"], result.data[0]["appid"])
        self.assertEqual("catalogue", result.status)
        self.assertNotIn("score", first)
        self.assertNotIn("score", second)

    def test_review_ties_are_ordered_by_evidence_id_and_results_are_isolated(self):
        game = deepcopy(self.games[0])
        review = game["reviews"][0]
        game["reviews"] = [
            {**deepcopy(review), "evidence_id": evidence_id}
            for evidence_id in ["review-c", "review-a", "review-b"]
        ]
        original = deepcopy(game)
        result = get_review_evidence([game["appid"]], ["探索"], [game])
        self.assertEqual(["review-a", "review-b"], [item["evidence_id"] for item in result.data])
        result.data[0]["aspects"].append("仅属于结果的修改")
        result.data[0]["text"] = "修改后的结果"
        self.assertEqual(original, game)

    def test_price_lookup_preserves_requested_order_and_last_catalogue_record(self):
        first, second = deepcopy(self.games[:2])
        replacement = {**deepcopy(first), "price_minor": 1234}
        result = get_prices(
            [second["appid"], first["appid"], second["appid"], 999999999],
            games=[first, second, replacement],
        )
        self.assertEqual(
            [second["appid"], first["appid"], 999999999],
            [snapshot["appid"] for snapshot in result.data],
        )
        self.assertEqual(1234, result.data[1]["price_minor"])
        self.assertFalse(result.data[2]["available"])


class BudgetToolTests(unittest.TestCase):
    def setUp(self):
        games = load_games(LEGACY_CATALOGUE)
        self.candidates = search_games(Requirements(budget_minor=15000), games=games, limit=12).data
        self.prices = get_prices([game["appid"] for game in self.candidates], games=games).data

    def test_every_bundle_has_exact_amount_and_no_duplicate_game(self):
        result = plan_purchase_bundle(self.candidates, self.prices, 15000)
        self.assertTrue(result.success)
        self.assertTrue(result.data)
        amounts = {price["appid"]: price["price_minor"] for price in self.prices}
        for bundle in result.data:
            self.assertEqual(bundle["total_minor"], sum(amounts[appid] for appid in bundle["appids"]))
            self.assertEqual(bundle["remaining_minor"], 15000 - bundle["total_minor"])
            self.assertLessEqual(bundle["total_minor"], 15000)
            self.assertEqual(len(bundle["appids"]), len(set(bundle["appids"])))
            self.assertIn(len(bundle["appids"]), [1, 2])

    def test_unknown_budget_does_not_invent_a_budget(self):
        result = plan_purchase_bundle(self.candidates, self.prices, None)
        self.assertTrue(result.success)
        self.assertEqual(result.data, [])
        self.assertEqual(result.status, "needs_budget")

    def test_invalid_money_and_bundle_size_are_rejected(self):
        for amount in [-1, True, 100.5, "100"]:
            self.assertFalse(plan_purchase_bundle(self.candidates, self.prices, amount).success)
        self.assertFalse(plan_purchase_bundle(self.candidates, self.prices, 10000, max_items=3).success)

    def test_mixed_markets_never_appear_in_one_bundle(self):
        first, second = deepcopy(self.candidates[:2])
        second.update(region="US", currency="USD")
        prices = get_prices([first["appid"]], games=[first]).data
        prices += get_prices([second["appid"]], region="US", currency="USD", games=[second]).data
        result = plan_purchase_bundle([first, second], prices, 20000)
        self.assertTrue(result.data)
        self.assertTrue(all(len(bundle["appids"]) == 1 for bundle in result.data))

    def test_missing_snapshot_and_mismatched_edition_cannot_be_bought(self):
        candidate = self.candidates[0]
        self.assertEqual(plan_purchase_bundle([candidate], [], 15000).data, [])
        price = deepcopy(self.prices[0])
        price["edition"] = "豪华版"
        self.assertEqual(plan_purchase_bundle([candidate], [price], 15000).data, [])

    def test_duplicate_candidate_does_not_create_self_bundle(self):
        candidate = self.candidates[0]
        result = plan_purchase_bundle([candidate, candidate], self.prices[:1], 15000)
        self.assertEqual(len(result.data), 1)
        self.assertEqual(result.data[0]["appids"], [candidate["appid"]])

    def test_duplicate_price_is_ambiguous_and_rejected(self):
        candidate = self.candidates[0]
        result = plan_purchase_bundle([candidate], [self.prices[0], self.prices[0]], 15000)
        self.assertEqual(result.data, [])

    def test_free_price_is_valid_but_missing_price_is_not_free(self):
        candidate = deepcopy(self.candidates[0])
        price = deepcopy(self.prices[0])
        price["price_minor"] = 0
        result = plan_purchase_bundle([candidate], [price], 0)
        self.assertEqual(result.data[0]["total_minor"], 0)
        price["price_minor"] = None
        self.assertEqual(plan_purchase_bundle([candidate], [price], 0).data, [])


if __name__ == "__main__":
    unittest.main()
