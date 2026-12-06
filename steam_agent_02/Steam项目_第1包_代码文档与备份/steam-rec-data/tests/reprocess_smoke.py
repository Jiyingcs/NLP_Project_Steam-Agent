"""Reprocess the captured storefront HTML offline after parser fixes."""
import json
from pathlib import Path
from steamdata.pipeline import Ctx, cmd_export, cmd_report
from steamdata.build import build_stats, build_snapshot
from steamdata.sources import BASE_STORE
from steamdata.storepage import parse_store_page, estimate_positive

ctx = Ctx('config/smoke.json')
for file in ctx.raw.glob('*.json'):
    record = json.loads(file.read_text(encoding='utf-8'))
    appid = record['appid']
    url = f'{BASE_STORE}/app/{appid}/?l={ctx.src.l}&cc={ctx.src.cc}'
    page = json.loads(ctx.http._cache_path(url).read_text(encoding='utf-8'))['_text']
    parsed = parse_store_page(page)
    assert parsed.get('level') == 'aggregate', appid
    positive, negative = estimate_positive(parsed)
    agg = dict(level='aggregate', source='storepage', estimated=True,
               positive=positive, negative=negative, total=parsed['review_count'],
               ratio_pct=parsed['ratio_pct'], review_scope=parsed['review_scope'])
    record['agg'] = agg
    stats = build_stats(appid, agg, None, record['stats']['ccu_now'], record['game'])
    stats['ts'] = record['stats']['ts']
    record['stats'] = stats
    snapshot = build_snapshot(appid, agg)
    snapshot['fetched_at'] = record['snapshot']['fetched_at']
    snapshot['snapshot_date'] = record['snapshot']['snapshot_date']
    record['snapshot'] = snapshot
    file.write_text(json.dumps(record, ensure_ascii=False), encoding='utf-8')
cmd_export(ctx)
cmd_report(ctx)
