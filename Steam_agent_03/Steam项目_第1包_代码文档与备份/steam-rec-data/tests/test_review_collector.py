import json
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock

from collect_reviews import collect


class CollectorTests(unittest.TestCase):
    def test_resume_deduplicate_and_export(self):
        with tempfile.TemporaryDirectory() as folder:
            review = {'recommendationid': 42, 'review': 'example', 'language': 'schinese'}
            first = Mock(return_value={'reviews': [review], 'cursor': 'page2'})
            self.assertEqual(collect(570, 'schinese', 1, folder, fetcher=first)['saved_reviews'], 1)
            second = Mock(return_value={'reviews': [review], 'cursor': 'page3'})
            self.assertEqual(collect(570, 'schinese', 1, folder, fetcher=second)['saved_reviews'], 1)
            self.assertEqual(second.call_args.args[2], 'page2')
            empty = Mock(return_value={'reviews': []})
            self.assertTrue(collect(570, 'schinese', 1, folder, fetcher=empty)['exhausted'])
            never = Mock(side_effect=AssertionError('exhausted data must not refetch'))
            collect(570, 'schinese', 1, folder, fetcher=never)

    def test_bad_page_does_not_advance_checkpoint(self):
        with tempfile.TemporaryDirectory() as folder:
            malformed = Mock(return_value={'reviews': [{'review': 'missing ID'}], 'cursor': 'next'})
            with self.assertRaises(ValueError):
                collect(570, 'schinese', 1, folder, fetcher=malformed)
            with closing(sqlite3.connect(Path(folder) / '570-schinese/reviews.sqlite')) as db:
                self.assertEqual(db.execute('SELECT cursor FROM checkpoint').fetchone()[0], '*')
                self.assertEqual(db.execute('SELECT COUNT(*) FROM reviews').fetchone()[0], 0)

    def test_repeated_cursor_not_marked_complete(self):
        with tempfile.TemporaryDirectory() as folder:
            stuck = Mock(return_value={'reviews': [{'recommendationid': 1, 'review': 'x'}], 'cursor': '*'})
            with self.assertRaises(RuntimeError):
                collect(570, 'schinese', 1, folder, fetcher=stuck)
