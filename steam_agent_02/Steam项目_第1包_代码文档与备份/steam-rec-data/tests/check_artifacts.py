"""Validate generated CSV/Parquet consistency and relational keys, offline."""
import json
from pathlib import Path
import sys
import pandas as pd


def check(folder, expected):
    folder = Path(folder)
    counts = {}
    tables = {}
    for file in sorted(folder.glob('*.parquet')):
        frame = pd.read_parquet(file)
        csv = pd.read_csv(file.with_suffix('.csv'))
        assert list(frame.columns) == list(csv.columns), file.name
        assert len(frame) == len(csv), file.name
        counts[file.stem] = len(frame)
        tables[file.stem] = frame
    games = tables['games']
    assert len(games) == expected
    assert games['appid'].is_unique
    ids = set(games['appid'])
    assert ids == set(tables['game_stats']['appid'])
    assert ids == set(tables['sample_list']['appid'])
    assert ids == set(tables['review_snapshot']['appid'])
    assert set(tables['reviews']['appid']) <= ids
    assert tables['reviews']['review_id'].is_unique
    assert (folder / '数据质量报告.md').exists()
    print(json.dumps({'folder': str(folder), 'checks': 'passed', 'rows': counts}, ensure_ascii=False))


if __name__ == '__main__':
    check(sys.argv[1], int(sys.argv[2]))
