import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import pandas as pd

from steamdata.build import build_game
from steamdata.config import load_config
from steamdata.pipeline import Ctx, cmd_profile, cmd_crawl, cmd_pool, cmd_enrich
from steamdata.profile import build_profile
from steamdata.report import field_fill_rate
from steamdata.sample import stratified_sample
from steamdata.sources import Sources
from agent.tools import dispatch
from steamdata.storepage import parse_store_page, estimate_positive


class PipelineTests(unittest.TestCase):
    def test_store_percentage_is_not_ten_point_grade(self):
        html = '''<a data-tooltip-html="过去 30 天内有 60% 为好评。"></a>
        <a itemprop="aggregateRating" data-tooltip-html="您语言的 1,000 篇用户评测中有 96% 为好评。">
        <meta itemprop="reviewCount" content="1000"><meta itemprop="ratingValue" content="10">
        <span class="game_review_summary positive">好评如潮</span></a>'''
        result = parse_store_page(html)
        self.assertEqual(result['ratio_pct'], 96)
        self.assertEqual(result['review_scope'], 'storepage_language')
        self.assertEqual(estimate_positive(result), (960, 40))

    def test_store_grade_without_percentage(self):
        result = parse_store_page('''<div itemprop="aggregateRating">
            <meta itemprop="reviewCount" content="100"><meta itemprop="ratingValue" content="6">
            <span class="game_review_summary mixed">褒贬不一</span></div>''')
        self.assertEqual(result['level'], 'grade')
        self.assertNotIn('ratio_pct', result)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.cfg = load_config()
        self.cfg.update(out_dir=str(root / 'data'), cache_dir=str(root / 'cache'),
                        state_db=str(root / 'state.sqlite'))
        self.config = root / 'config.json'
        self.config.write_text(json.dumps(self.cfg), encoding='utf-8')
        self.ctx = Ctx(str(self.config))
        self.addCleanup(self.ctx.http.session.close)
        self.addCleanup(lambda: self.ctx.state.conn.close())

    def test_profile_pipeline_preserves_coverage_denominator(self):
        d = Path(self.cfg['out_dir']) / self.cfg['dataset_version']
        d.mkdir(parents=True)
        pd.DataFrame({'appid': [1], 'tags': ['RPG:10']}).to_parquet(d / 'games.parquet')
        pd.DataFrame({'appid': [1], 'median_playtime_forever': [pd.NA]}).to_parquet(d / 'game_stats.parquet')
        pd.DataFrame({'appid': [1, 2, 3, 4], 'steamid': ['test'] * 4,
                      'playtime_forever': [600] * 4}).to_parquet(self.ctx.cache / 'library.parquet')
        cmd_profile(self.ctx)
        meta = pd.read_parquet(d / 'profile_meta.parquet').iloc[0]
        self.assertEqual(meta['n_owned'], 4)
        self.assertEqual(meta['coverage'], .25)

    def test_no_catalog_overlap(self):
        profile, meta = build_profile(pd.DataFrame({'appid': [2]}),
            pd.DataFrame({'appid': [1], 'tags': ['RPG:1']}), pd.DataFrame(), {})
        self.assertTrue(profile.empty)
        self.assertEqual(meta['coverage'], 0)
        self.assertEqual(meta['n_owned'], 1)

    def test_fill_rate_keeps_zero_and_false(self):
        self.assertEqual(field_fill_rate(pd.Series(['', '  ', None, 0, False, 'x'])), .5)

    def test_string_required_age(self):
        self.assertTrue(build_game(1, {'required_age': '18'})['is_adult'])

    def test_small_sample_never_exceeds_target(self):
        cfg = copy.deepcopy(self.cfg)
        cfg['sample']['target_n'] = 3
        candidates = pd.DataFrame({'appid': range(30), 'review_count': [20] * 30,
                                   'tag_names': ['RPG|Action'] * 30})
        self.assertEqual(len(stratified_sample(candidates, cfg)), 3)

    def test_empty_pool_is_actionable(self):
        self.ctx.src = Mock()
        self.ctx.src.list_apps_by_search.return_value = []
        with self.assertRaisesRegex(SystemExit, '候选池为空'):
            cmd_pool(self.ctx, 1, None)

    def test_search_tags_reach_candidates(self):
        pd.DataFrame({'appid': [1], 'tagids': [[10]]}).to_parquet(self.ctx.cache / 'pool.parquet')
        self.ctx.src = Mock()
        self.ctx.src.popular_tags.return_value = {'RPG': 10}
        self.ctx.src.appdetails.return_value = {'type': 'game', 'name': 'Real', 'required_age': '0'}
        cmd_enrich(self.ctx, 1)
        row = pd.read_parquet(self.ctx.cache / 'candidates.parquet').iloc[0]
        self.assertEqual(row['tag_names'], 'RPG')

    def test_failed_crawl_remains_retryable(self):
        d = Path(self.cfg['out_dir']) / self.cfg['dataset_version']
        d.mkdir(parents=True)
        pd.DataFrame({'appid': [1]}).to_parquet(d / 'sample_list.parquet')
        self.ctx.src = Mock()
        self.ctx.src.appdetails.return_value = None
        cmd_crawl(self.ctx, 1)
        self.assertFalse(self.ctx.state.is_done('crawl:1'))
        self.assertFalse((self.ctx.raw / '1.json').exists())

    def test_agent_dispatch_imports(self):
        result = dispatch('unknown', {}, str(self.config))
        self.assertFalse(result['ok'])

    def test_review_cursor_quoted_and_repeated_page_stops(self):
        http = Mock()
        http.get_json.side_effect = [
            {'success': 1, 'cursor': 'a+b/=', 'reviews': [{'recommendationid': '1'}]},
            {'success': 1, 'cursor': 'a+b/=', 'reviews': [{'recommendationid': '1'}]}]
        rows = Sources(self.cfg, http).reviews_page(1, 10)
        self.assertEqual(len(rows), 1)
        self.assertIn('cursor=a%2Bb%2F%3D', http.get_json.call_args_list[1].args[0])
        self.assertEqual(http.get_json.call_count, 2)


if __name__ == '__main__':
    unittest.main()
