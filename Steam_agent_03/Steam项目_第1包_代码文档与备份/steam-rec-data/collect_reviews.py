"""Public Steam reviews via IUserReviewsService, with transactional checkpoints.

python collect_reviews.py --appid 570 --language schinese --pages 2
Only the Python standard library is required. No API key or Steam login needed.
"""
import argparse
import csv
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, build_opener, ProxyHandler

ENDPOINT = 'https://api.steampowered.com/IUserReviewsService/GetAppReviews/v1/'
FIELDS = ['review_id', 'appid', 'language', 'review_text', 'voted_up',
          'playtime_forever', 'playtime_at_review', 'votes_up', 'votes_funny',
          'created_at', 'updated_at', 'steam_purchase', 'received_for_free',
          'fetched_at']


def fetch_page(appid, language, cursor, proxy=None):
    params = dict(appid=appid, languages=[language], filter=1, review_type=0,
                  purchase_type=1, num_per_page=100, cursor=cursor)
    url = ENDPOINT + '?' + urlencode({'input_json': json.dumps(params)})
    opener = build_opener(ProxyHandler({'http': proxy, 'https': proxy})) if proxy else build_opener()
    for attempt in range(3):
        try:
            with opener.open(Request(url, headers={'User-Agent': 'SteamRecData/0.2',
                                                  'Accept': 'application/json'}), timeout=15) as response:
                content_type = response.headers.get('Content-Type', '')
                if 'json' not in content_type:
                    raise RuntimeError(f'Expected JSON, received {content_type}; checkpoint retained')
                payload = json.load(response)
            data = payload.get('response', payload) if isinstance(payload, dict) else None
            if not isinstance(data, dict) or not isinstance(data.get('reviews'), list):
                raise RuntimeError('Invalid review response; checkpoint retained')
            return data
        except HTTPError as error:
            if error.code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise RuntimeError(f'HTTP {error.code}; checkpoint retained') from error
            retry_after = error.headers.get('Retry-After', '')
            delay = float(retry_after) if retry_after.isdigit() else 2 ** (attempt + 1)
            if delay > 30:
                raise RuntimeError(f'Rate limited; retry after {retry_after} seconds') from error
            time.sleep(delay)
        except (URLError, TimeoutError) as error:
            if attempt == 2:
                raise RuntimeError(f'Network failure: {error}; checkpoint retained') from error
            time.sleep(2 ** (attempt + 1))


def normalize(review, appid):
    if not review.get('recommendationid') or not isinstance(review.get('review'), str):
        raise ValueError('Review missing ID or text; refusing to advance cursor')
    author = review.get('author') or {}
    return dict(review_id=str(review['recommendationid']), appid=appid,
                language=review.get('language'), review_text=review['review'],
                voted_up=review.get('voted_up'), playtime_forever=author.get('playtime_forever'),
                playtime_at_review=author.get('playtime_at_review'), votes_up=review.get('votes_up'),
                votes_funny=review.get('votes_funny'), created_at=review.get('timestamp_created'),
                updated_at=review.get('timestamp_updated'), steam_purchase=review.get('steam_purchase'),
                received_for_free=review.get('received_for_free'),
                fetched_at=datetime.now(timezone.utc).isoformat())


def collect(appid, language, pages, out_dir, proxy=None, fetcher=fetch_page):
    folder = Path(out_dir) / f'{appid}-{language}'
    folder.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(folder / 'reviews.sqlite')) as db:
        db.execute('CREATE TABLE IF NOT EXISTS reviews (id TEXT PRIMARY KEY, data TEXT NOT NULL)')
        db.execute('CREATE TABLE IF NOT EXISTS checkpoint (id INTEGER PRIMARY KEY, cursor TEXT, done INTEGER)')
        db.execute("INSERT OR IGNORE INTO checkpoint VALUES (1, '*', 0)")
        db.commit()
        cursor, done = db.execute('SELECT cursor,done FROM checkpoint WHERE id=1').fetchone()
        fetched_pages = 0
        for _ in range(pages):
            if done:
                break
            data = fetcher(appid, language, cursor, proxy)
            batch = data['reviews']
            following = data.get('cursor')
            if batch and (not following or following == cursor):
                raise RuntimeError('Non-empty page without advancing cursor; checkpoint retained')
            rows = [normalize(review, appid) for review in batch]
            done = not batch
            with db:
                db.executemany('INSERT OR REPLACE INTO reviews VALUES (?,?)',
                               [(r['review_id'], json.dumps(r, ensure_ascii=False)) for r in rows])
                db.execute('UPDATE checkpoint SET cursor=?,done=? WHERE id=1',
                           (following or cursor, int(done)))
            cursor = following or cursor
            fetched_pages += 1
            if not done and fetched_pages < pages:
                time.sleep(1.0)
        csv_file = folder / 'reviews.csv'
        temporary = folder / 'reviews.csv.tmp'
        with temporary.open('w', encoding='utf-8-sig', newline='') as output:
            writer = csv.DictWriter(output, fieldnames=FIELDS)
            writer.writeheader()
            for (serialized,) in db.execute('SELECT data FROM reviews ORDER BY id'):
                row = json.loads(serialized)
                # Preserve raw text in SQLite, prevent spreadsheet formula execution in CSV.
                text = row['review_text']
                if text.lstrip().startswith(('=', '+', '-', '@')):
                    row['review_text'] = "'" + text
                writer.writerow(row)
        temporary.replace(csv_file)
        count = db.execute('SELECT COUNT(*) FROM reviews').fetchone()[0]
        result = dict(appid=appid, language=language, pages_this_run=fetched_pages,
                      saved_reviews=count, exhausted=bool(done), csv=str(csv_file),
                      source=ENDPOINT, filter='recent', purchase_type='all',
                      off_topic_filtered=True)
        (folder / 'summary.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--appid', type=int, required=True)
    parser.add_argument('--language', default='schinese')
    parser.add_argument('--pages', type=int, default=2, help='Additional pages this run, 100 reviews/page')
    parser.add_argument('--out-dir', default=str(Path(__file__).parent / 'data' / 'player-reviews'))
    parser.add_argument('--proxy')
    args = parser.parse_args()
    if args.appid <= 0 or not 1 <= args.pages <= 100 or not re.fullmatch(r'[a-z_]+', args.language):
        parser.error('appid must be positive, pages must be 1..100, language must be an API language code')
    try:
        result = collect(args.appid, args.language, args.pages, args.out_dir, args.proxy)
    except (RuntimeError, ValueError) as error:
        parser.exit(1, f'{error}\n')
    print(json.dumps(result, ensure_ascii=True))


if __name__ == '__main__':
    main()
