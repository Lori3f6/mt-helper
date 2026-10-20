"""Long-term retention, user ownership and confirmed filesystem reclamation."""

import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from webapp.backend import WebBackend
from webapp.brush import BrushService
from webapp.download_admission import DownloadAdmission
from webapp.settings import SettingsStore
from webapp.storage.brush import BrushStateStore
from webapp.tasks import TaskService

GIB = 1024**3


class QBit:
    def __init__(self):
        self.items = []
        self.free = 100 * GIB
        self.deleted = []
        self.release_files = True
        self.remove_task = True

    def tasks(self):
        return copy.deepcopy(self.items)

    list_tasks = tasks

    def free_space(self):
        return self.free

    def test_connection(self):
        pass

    def login(self):
        pass

    def set_category(self, torrent_hash, category):
        next(task for task in self.items if task['hash'] == torrent_hash)['category'] = category

    def delete(self, torrent_hash, delete_files):
        task = next(task for task in self.items if task['hash'] == torrent_hash)
        self.deleted.append(torrent_hash)
        if self.remove_task:
            self.items.remove(task)
        if self.release_files:
            self.free += task['size']


class BrushRetentionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.settings = SettingsStore(self.root / 'settings.json')
        self.state = BrushStateStore(self.root / 'brush.sqlite3')
        self.service = BrushService(self.settings, state=self.state)
        self.qbit = QBit()
        self.values = {**self.settings.load(), 'common_min_free_space_gb': 20}

    def add(self, name, added_on, *, store=None, progress=1, size=10):
        store = store or self.state
        task = {'hash': name, 'name': name, 'category': '刷流', 'size': size * GIB,
                'progress': progress, 'added_on': added_on, 'amount_left': 0,
                'state': 'uploading' if progress == 1 else 'downloading'}
        self.qbit.items.append(task)
        store.record_added(mteam_id=name, qbit_hash=name, name=name, category='刷流',
                           size_bytes=size * GIB, discount='FREE', task=task)
        return task

    def reclaim(self):
        return self.service._evict_for_space(self.qbit, [], set(), {}, 0, 0, self.values)

    def task_service(self):
        return TaskService(self.settings, lambda *args: self.qbit, Mock(), self.state,
                           Mock(), Mock(), Mock())

    def test_enough_space_keeps_everything_even_over_logical_quota(self):
        self.add('old', 100)
        self.values.update(brush_max_space_gb=1, common_brush_max_space_gb=1)
        self.assertEqual(self.reclaim(), (0, 0))
        self.assertEqual(self.qbit.deleted, [])

    def test_threshold_is_inclusive_and_stops_only_above_threshold(self):
        self.add('new', 300)
        self.add('old', 100)
        self.add('middle', 200)
        self.qbit.free = 10 * GIB
        self.assertEqual(self.reclaim(), (2, 20 * GIB))
        self.assertEqual(self.qbit.deleted, ['old', 'middle'])
        self.assertEqual(self.qbit.free, 30 * GIB)

    def test_selects_global_oldest_across_sites_and_skips_incomplete_and_protected(self):
        other = BrushStateStore(self.root / 'other.sqlite3', site_id='other')
        self.service.runtime.brush_state_provider = lambda: {'first': self.state, 'other': other}
        self.add('local', 400)
        self.add('protected', 50, store=other)
        other.set_protected('protected', True)
        self.add('unfinished', 60, store=other, progress=0.5)
        self.add('global-oldest', 100, store=other)
        self.qbit.free = 15 * GIB
        self.assertEqual(self.reclaim(), (1, 10 * GIB))
        self.assertEqual(self.qbit.deleted, ['global-oldest'])
        self.assertEqual(other.count(), 2)
        self.assertEqual(len(other.logs(0)['items']), 1)

    def test_external_category_change_is_sticky_and_excluded_from_global_quota(self):
        task = self.add('old', 100)
        task['category'] = '长期保种'
        self.assertEqual(self.state.reconcile(self.qbit.tasks()), set())
        task['category'] = '刷流'
        self.state.reconcile(self.qbit.tasks())
        reopened = BrushStateStore(self.root / 'brush.sqlite3')
        self.assertEqual(reopened.rows()[0]['protected'], 1)
        backend = Mock()
        backend._brush_state_map.return_value = {'first': reopened}
        self.assertEqual(WebBackend._all_brush_hashes(backend, self.qbit.tasks()), set())
        self.qbit.free = 0
        self.assertEqual(self.reclaim(), (0, 0))
        self.assertFalse(self.qbit.deleted)

    def test_manual_protection_and_resume_baseline_current_category(self):
        task = self.add('old', 100)
        tasks = self.task_service()
        tasks.protect_brush_tasks(['OLD'], True)
        self.assertEqual(self.state.rows()[0]['protected'], 1)
        task['category'] = 'archive'
        tasks.protect_brush_tasks(['old'], False)
        self.assertEqual(self.state.reconcile(self.qbit.tasks()), {'old'})
        self.assertEqual(self.state.rows()[0]['protected'], 0)
        self.qbit.free = 15 * GIB
        self.reclaim()
        self.assertEqual(self.qbit.deleted, ['old'])

    def test_web_category_change_preserves_task(self):
        self.add('old', 100)
        tasks = self.task_service()
        tasks.set_category('old', 'archive')
        self.assertEqual(self.state.rows()[0]['protected'], 1)
        view = tasks._task_view(self.qbit.items[0], True, self.state.rows()[0])
        self.assertTrue(view['protected'])

    def test_no_cascade_until_filesystem_confirms_release_even_after_restart(self):
        self.add('old', 100)
        self.add('new', 200)
        self.qbit.free = 10 * GIB
        self.qbit.release_files = False
        with patch('webapp.brushing.retention.time.sleep'):
            self.assertEqual(self.reclaim(), (0, 0))
        self.assertEqual(self.qbit.deleted, ['old'])
        self.assertIsNotNone(self.state.pending_space_deletion())
        self.service = BrushService(self.settings, state=BrushStateStore(self.root / 'brush.sqlite3'))
        self.assertEqual(self.reclaim(), (0, 0))
        self.assertEqual(self.qbit.deleted, ['old'])
        self.qbit.free = 25 * GIB
        self.assertEqual(self.reclaim(), (1, 10 * GIB))
        self.assertIsNone(self.state.pending_space_deletion())
        self.assertEqual(self.qbit.deleted, ['old'])

    def test_unconfirmed_qbit_removal_does_not_send_second_delete(self):
        self.add('old', 100)
        self.add('new', 200)
        self.qbit.free = 0
        self.qbit.remove_task = False
        self.qbit.release_files = False
        with patch('webapp.brushing.retention.time.sleep'):
            self.reclaim()
            self.reclaim()
        self.assertEqual(self.qbit.deleted, ['old'])

    def test_category_changed_between_deletions_is_rechecked(self):
        self.add('old', 100)
        new = self.add('new', 200)
        self.qbit.free = 0
        original = self.qbit.delete
        def delete(*args, **kwargs):
            original(*args, **kwargs)
            new['category'] = 'archive'
        self.qbit.delete = delete
        self.assertEqual(self.reclaim(), (1, 10 * GIB))
        self.assertEqual(self.qbit.deleted, ['old'])
        self.assertEqual(self.state.rows()[0]['protected'], 1)

    def test_protected_tasks_do_not_consume_admission_quotas_but_keep_hash_ownership(self):
        self.add('old', 100)
        self.state.set_protected('old', True)
        admission = DownloadAdmission(lambda: [{**row, 'site_id': 'first', 'purpose': 'brush'}
                                               for row in self.state.rows()])
        values = {**self.values, 'brush_max_space_gb': 6, 'common_brush_max_space_gb': 6}
        self.assertEqual(admission.submit(values=values, qbit=self.qbit, site_id='first',
                         purpose='brush', torrent_id='new', size_bytes=6*GIB,
                         info_hashes={'new'}, name='new', add=lambda: 'Ok.'), 'Ok.')
        from webapp.errors import TorrentAlreadyExists
        with self.assertRaises(TorrentAlreadyExists):
            admission.submit(values=values, qbit=self.qbit, site_id='second', purpose='brush',
                             torrent_id='old', size_bytes=10*GIB, info_hashes={'old'},
                             name='old', add=lambda: self.fail('must not add duplicate'))

    def test_background_retention_ignores_legacy_deletion_settings(self):
        self.add('old', 100, progress=0.2)
        self.values.update(brush_check_tracker_status=True, common_stall_dl_timeout_minutes=1,
                           common_incomplete_timeout_hours=1, common_delete_unfinished_not_free=True)
        with patch('webapp.brush.QBitClient', return_value=self.qbit):
            self.assertEqual(self.service._check_retention(self.values)['deleted'], 0)
        self.assertEqual(self.qbit.deleted, [])

    def test_upgrade_existing_v3_database_preserves_tasks_and_adds_protection(self):
        from webapp.storage import migrations
        path = self.root / 'legacy.sqlite3'
        with patch.object(migrations, 'MIGRATIONS', migrations.MIGRATIONS[:3]):
            old = BrushStateStore(path)
            old.record_added(mteam_id='legacy', qbit_hash='legacy', name='legacy',
                             category='刷流', size_bytes=GIB, discount='FREE')
            self.assertNotIn('protected', old.rows()[0])
        upgraded = BrushStateStore(path)
        self.assertEqual(upgraded.rows()[0]['mteam_id'], 'legacy')
        self.assertEqual(upgraded.rows()[0]['protected'], 0)
        upgraded.set_protected('legacy', True)
        self.assertEqual(BrushStateStore(path).rows()[0]['protected'], 1)
        self.assertTrue(list(self.root.glob('legacy.sqlite3.pre-v4-*.bak')))

    def test_two_sites_recheck_space_under_shared_lock(self):
        import concurrent.futures
        other = BrushStateStore(self.root / 'other.sqlite3', site_id='other')
        second = BrushService(self.settings, state=other)
        stores = lambda: {'first': self.state, 'other': other}
        self.service.runtime.brush_state_provider = stores
        second.runtime.brush_state_provider = stores
        self.add('local', 200)
        self.add('global-oldest', 100, store=other)
        self.qbit.free = 15 * GIB
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda service: service.retention.reclaim_space(self.qbit, self.values),
                                    [self.service, second]))
        self.assertEqual(sum(result[0] for result in results), 1)
        self.assertEqual(self.qbit.deleted, ['global-oldest'])

    def test_inflight_downloads_reserve_space_even_when_user_keeps_them(self):
        pending = self.add('protected-download', 50, progress=0.5)
        pending['amount_left'] = 15 * GIB
        self.state.set_protected('protected-download', True)
        self.add('old', 100)
        self.qbit.free = 30 * GIB
        self.assertEqual(self.reclaim(), (1, 10 * GIB))
        self.assertEqual(self.qbit.deleted, ['old'])

    def test_protection_endpoint_rejects_invalid_or_missing_tasks_before_mutating(self):
        from webapp.errors import WebAppError
        self.add('old', 100)
        tasks = self.task_service()
        for hashes, protected in [(['old'], 'false'), ([], True), (['old', 'missing'], True)]:
            with self.subTest(hashes=hashes, protected=protected), self.assertRaises(WebAppError):
                tasks.protect_brush_tasks(hashes, protected)
        self.assertFalse(self.state.rows()[0]['protected'])
