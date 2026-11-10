"""Brush display samples have bounded volume and cannot grow into an audit log."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from webapp.storage.brush import BrushStateStore
from webapp.storage.database import Database
from webapp.storage import migrations


class BrushMetricsStorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'state.sqlite3'

    @staticmethod
    def add(store, hash_value='ABC', identifier='1'):
        store.record_added(mteam_id=identifier, qbit_hash=hash_value, name='test',
                           category='brush', size_bytes=1000, discount='FREE')

    def test_migration_discards_unused_fields_old_orphan_and_duplicate_samples(self):
        with patch.object(migrations, 'MIGRATIONS', migrations.MIGRATIONS[:4]):
            database = Database(self.path)
        store = BrushStateStore(database=database)
        self.add(store)
        message_id = store.message_store.record_message(source='test', event_type='test', severity='info', title='keep', message='keep')
        with database.connection() as conn:
            for hash_value, observed, uploaded in [('ABC', 9000, 1), ('abc', 9020, 2),
                                                   ('ABC', 6000, 3), ('orphan', 9999, 4)]:
                conn.execute('INSERT INTO brush_torrent_metrics(qbit_hash, observed_at, observed_unix, uploaded_bytes) VALUES (?, ?, ?, ?)',
                             (hash_value, 'unused', observed, uploaded))
        with patch('webapp.storage.migrations.time.time', return_value=10000):
            migrated = BrushStateStore(self.path)
        samples = migrated.metrics('ABC')
        self.assertEqual(len(samples), 1)
        self.assertEqual(samples[0]['uploaded_bytes'], 2)
        self.assertEqual(set(samples[0]), {'qbit_hash', 'observed_unix', 'uploaded_bytes', 'site_id'})
        self.assertEqual(migrated.rows()[0]['mteam_id'], '1')
        self.assertEqual(migrated.message_store.message(message_id)['message'], 'keep')
        self.assertTrue(list(self.path.parent.glob('*.pre-v5-*.bak')))

    def test_per_minute_limit_does_not_skip_latest_display_score(self):
        store = BrushStateStore(self.path); self.add(store)
        record = store.rows()[0]
        store.record_metrics([({'hash': 'ABC', 'uploaded': 1}, record, 10)], now=6000)
        store.record_metrics([({'hash': 'abc', 'uploaded': 2}, record, 20)], now=6059)
        self.assertEqual(len(store.metrics('abc')), 1)
        self.assertEqual(store.rows()[0]['score'], 20)
        store.record_metrics([({'hash': 'ABC', 'uploaded': 3}, record, 30)], now=6060)
        self.assertEqual(len(store.metrics('abc')), 2)

    def test_long_running_sampling_stays_bounded_and_orphans_are_removed(self):
        store = BrushStateStore(self.path); self.add(store)
        for minute in range(180):
            store.record_metrics([({'hash': 'ABC', 'uploaded': minute}, None, None)], now=6000 + minute * 60)
        self.assertLessEqual(len(store.metrics('abc')), 66)
        with store._connection() as conn: conn.execute('DELETE FROM brush_torrents')
        store.record_metrics([], now=17000)
        self.assertEqual(store.metrics('abc'), [])

    def test_unknown_uploads_and_untracked_tasks_are_not_saved(self):
        store = BrushStateStore(self.path); self.add(store)
        store.record_metrics([({'hash': 'ABC'}, None, None),
                              ({'hash': 'orphan', 'uploaded': 1}, None, None)], now=6000)
        self.assertEqual(store.metrics('abc'), [])
        self.assertEqual(store.metrics('orphan'), [])

    def test_batch_history_matches_single_query_and_uses_index(self):
        store = BrushStateStore(self.path); self.add(store)
        store.record_metrics([({'hash': 'ABC', 'uploaded': 1}, None, None)], now=6000)
        store.record_metrics([({'hash': 'abc', 'uploaded': 2}, None, None)], now=6060)
        self.assertEqual(store.metrics_batch(['ABC'], 6000)['abc'], store.metrics('ABC', 6000))
        with store._connection() as conn:
            plan = conn.execute('EXPLAIN QUERY PLAN SELECT * FROM brush_torrent_metrics WHERE qbit_hash = ? AND observed_unix >= ?', ('abc', 6000)).fetchall()
        self.assertTrue(any('SEARCH' in row[3] for row in plan))
