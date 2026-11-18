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

    def test_reclaims_only_own_site_even_when_another_site_has_older_seeds(self):
        other = BrushStateStore(self.root / 'other.sqlite3', site_id='other')
        self.service.runtime.brush_state_provider = lambda: {'first': self.state, 'other': other}
        self.add('local', 400)
        self.add('protected', 50, store=other)
        other.set_protected('protected', True)
        self.add('unfinished', 60, store=other, progress=0.5)
        self.add('global-oldest', 100, store=other)
        self.qbit.free = 15 * GIB
        self.assertEqual(self.reclaim(), (1, 10 * GIB))
        self.assertEqual(self.qbit.deleted, ['local'])
        self.assertEqual(other.count(), 3)
        self.assertEqual(len(other.logs(0)['items']), 0)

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
        self.assertTrue(list(self.root.glob('legacy.sqlite3.pre-v5-*.bak')))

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
        def reclaim(service, allowed_hash):
            client = Mock(wraps=self.qbit)
            def delete(torrent_hash, delete_files):
                self.assertEqual(torrent_hash, allowed_hash)
                self.qbit.delete(torrent_hash, delete_files)
            client.delete.side_effect = delete
            return service.retention.reclaim_space(client, self.values)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda args: reclaim(*args),
                                    [(self.service, 'local'), (second, 'global-oldest')]))
        self.assertEqual(sum(result[0] for result in results), 1)
        self.assertEqual(len(self.qbit.deleted), 1)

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

    def run_candidate(self, *, size=20, discount='FREE', payload_size=None, on_fetch=None, shared_admission=False, quota=0, site_states=None, global_quota=0):
        from datetime import datetime, timezone
        from webapp.drivers.base import SiteDriver, TorrentCandidate
        from webapp.drivers.torrent_metadata import torrent_info_hashes
        self.settings.update({'mt_api_key': 'fixture', 'mt_rss_url_brush': 'https://site.test/rss',
                              'common_min_free_space_gb': 20, 'brush_max_space_gb': quota,
                              'common_brush_max_space_gb': global_quota, 'common_free_remaining_hours': 0,
                              'common_api_delay_min_seconds': 0, 'common_api_delay_max_seconds': 0,
                              'common_torrent_dir': str(self.root)})
        payload = f'd4:infod6:lengthi{(payload_size or size)*GIB}eee'.encode()
        hashes = torrent_info_hashes(payload)
        driver = Mock(spec=SiteDriver)
        driver.list_candidates.return_value = [{'id': '123', 'title': 'new candidate', 'size': size*GIB}]
        driver.get_torrent.return_value = TorrentCandidate(
            '123', 'new candidate', size*GIB, discount=discount,
            download_multiplier=0 if discount == 'FREE' else 1, seeders=1, leechers=2,
            published_at=datetime.now(timezone.utc).isoformat(),
        )
        def fetch(_candidate):
            if on_fetch:
                on_fetch()
            return payload
        driver.fetch_torrent.side_effect = fetch
        def add_file(_path, category, _tags, name, _save_path):
            self.qbit.items.append({'hash': next(iter(hashes)), 'name': name, 'category': category,
                                    'size': size*GIB, 'amount_left': size*GIB, 'progress': 0})
            return 'Ok.'
        self.qbit.add_torrent_file = Mock(side_effect=add_file)
        service = BrushService(self.settings, state=self.state, site_client_factory=lambda *_: driver)
        if site_states is not None:
            service.runtime.brush_state_provider = lambda: site_states
        if shared_admission:
            service.runtime.download_admission = DownloadAdmission(lambda: [
                {**row, 'site_id': service.runtime.site_policy.site_id, 'purpose': 'brush'}
                for row in self.state.rows()])
        with patch('webapp.brush.QBitClient', return_value=self.qbit):
            result = service._execute_cycle()
        return result, service.status()['cycle_report']['items'][0], driver

    def test_qualifying_new_candidate_reclaims_oldest_then_downloads(self):
        self.add('newer', 200)
        self.add('oldest', 100)
        self.qbit.free = 35*GIB
        result, item, _ = self.run_candidate(shared_admission=True)
        self.assertEqual(self.qbit.deleted, ['oldest'])
        self.assertEqual(result['added'], 1)
        self.assertEqual(result['deleted'], 1)
        self.assertEqual(item['space_budget']['after_add_bytes'], 25*GIB)
        self.qbit.add_torrent_file.assert_called_once()

    def test_candidate_size_is_included_until_enough_old_tasks_are_reclaimed(self):
        self.add('third', 300)
        self.add('second', 200)
        self.add('first', 100)
        self.qbit.free = 35*GIB
        result, _, _ = self.run_candidate(size=30)
        self.assertEqual(self.qbit.deleted, ['first', 'second'])
        self.assertEqual(result['added'], 1)

    def test_nonqualifying_candidate_never_reclaims_old_tasks(self):
        self.add('old', 100)
        self.qbit.free = 35*GIB
        result, _, driver = self.run_candidate(discount='NORMAL')
        self.assertEqual(result['added'], 0)
        self.assertEqual(self.qbit.deleted, [])
        driver.fetch_torrent.assert_not_called()

    def test_real_torrent_size_limit_is_checked_before_reclamation(self):
        self.add('old', 100)
        self.qbit.free = 35*GIB
        result, item, _ = self.run_candidate(payload_size=200)
        self.assertEqual(result['added'], 0)
        self.assertEqual(self.qbit.deleted, [])
        self.assertIn('种子大小超过最大限制', item['reason'])

    def test_duplicate_hash_does_not_reclaim_old_tasks(self):
        from webapp.drivers.torrent_metadata import torrent_info_hashes
        duplicate_hash = next(iter(torrent_info_hashes(f'd4:infod6:lengthi{20*GIB}eee'.encode())))
        self.add(duplicate_hash, 100)
        self.qbit.free = 35*GIB
        result, item, _ = self.run_candidate()
        self.assertEqual(self.qbit.deleted, [])
        self.assertEqual(result['added'], 0)
        self.assertEqual(item['result'], 'existing')

    def test_latest_space_is_used_if_space_recovers_during_fetch(self):
        self.add('old', 100)
        self.qbit.free = 35*GIB
        result, item, _ = self.run_candidate(on_fetch=lambda: setattr(self.qbit, 'free', 100*GIB))
        self.assertEqual(result['added'], 1)
        self.assertEqual(self.qbit.deleted, [])
        self.assertEqual(item['space_budget']['free_bytes'], 100*GIB)

    def test_no_eligible_old_task_reports_complete_budget_and_does_not_add(self):
        self.add('protected', 100)
        self.state.set_protected('protected', True)
        self.qbit.free = 35*GIB
        result, item, _ = self.run_candidate()
        self.assertEqual(result['added'], 0)
        self.assertEqual(self.qbit.deleted, [])
        for text in ['qBittorrent 实际剩余 35.00 GB', '现有任务待下载 0 B',
                     '待确认预留 0 B', '本种大小 20.00 GB', '添加后 15.00 GB',
                     '剩余空间下限 20.00 GB', '没有可清理的已完成任务']:
            self.assertIn(text, item['reason'])

    def test_candidate_waits_for_confirmed_space_release_before_adding(self):
        self.add('oldest', 100)
        self.add('newer', 200)
        self.qbit.free = 35*GIB
        self.qbit.release_files = False
        with patch('webapp.brushing.retention.time.sleep'):
            result, item, _ = self.run_candidate()
        self.assertEqual(result['added'], 0)
        self.assertEqual(self.qbit.deleted, ['oldest'])
        self.assertIn('等待删除任务及磁盘空间释放', item['reason'])
        self.qbit.add_torrent_file.assert_not_called()

    def test_quota_replaces_oldest_only_for_verified_new_candidate(self):
        self.add('old', 100)
        self.qbit.free = 35*GIB
        result, item, driver = self.run_candidate(quota=25)
        self.assertEqual(result['added'], 1)
        self.assertEqual(self.qbit.deleted, ['old'])
        driver.fetch_torrent.assert_called_once()

    def test_real_torrent_exceeding_quota_does_not_trigger_reclamation(self):
        self.add('old', 100)
        self.qbit.free = 35*GIB
        result, item, _ = self.run_candidate(size=20, payload_size=40, quota=35)
        self.assertEqual(result['added'], 0)
        self.assertEqual(self.qbit.deleted, [])
        self.assertIn('本站刷流空间超出上限', item['reason'])

    def test_candidate_fitting_exactly_at_reserve_does_not_delete_any_seed(self):
        self.add('oldest', 100)
        self.add('newer', 200)
        self.qbit.free = 40*GIB
        result, item, _ = self.run_candidate(size=20)
        self.assertEqual(result['added'], 1)
        self.assertEqual(self.qbit.deleted, [])
        self.assertEqual(item['space_budget']['after_add_bytes'], 20*GIB)

    def test_stops_after_first_delete_when_candidate_exactly_fits_reserve(self):
        self.add('oldest', 100)
        self.add('newer', 200)
        self.qbit.free = 35*GIB
        result, item, _ = self.run_candidate(size=25, shared_admission=True)
        self.assertEqual(result['added'], 1)
        self.assertEqual(result['deleted'], 1)
        self.assertEqual(self.qbit.deleted, ['oldest'])
        self.assertEqual(item['space_budget']['after_add_bytes'], 20*GIB)

    def test_free_space_is_read_between_every_individual_delete(self):
        self.add('oldest', 100)
        self.add('middle', 200)
        self.add('newest', 300)
        self.qbit.free = 35*GIB
        events = []
        delete, free_space = self.qbit.delete, self.qbit.free_space
        def checked_delete(torrent_hash, delete_files):
            self.assertNotIn('|', torrent_hash)
            events.append(('delete', torrent_hash))
            delete(torrent_hash, delete_files)
        def measured_free():
            current = free_space()
            events.append(('free', current))
            return current
        self.qbit.delete = checked_delete
        self.qbit.free_space = measured_free
        result, _, _ = self.run_candidate(size=30)
        self.assertEqual(result['added'], 1)
        self.assertEqual(self.qbit.deleted, ['oldest', 'middle'])
        first, second = [i for i, event in enumerate(events) if event[0] == 'delete']
        self.assertIn(('free', 45*GIB), events[first+1:second])
        self.assertIn(('free', 55*GIB), events[second+1:])

    def test_space_increase_without_task_removal_cannot_trigger_next_delete(self):
        self.add('oldest', 100)
        self.add('newer', 200)
        self.qbit.free = 35*GIB
        self.qbit.remove_task = False
        with patch('webapp.brushing.retention.time.sleep'):
            result, _, _ = self.run_candidate(size=30)
        self.assertEqual(result['added'], 0)
        self.assertEqual(self.qbit.deleted, ['oldest'])

    def test_stopping_uses_actual_free_space_instead_of_deleted_logical_size(self):
        self.add('oldest', 100, size=1)
        self.add('newer', 200)
        self.qbit.free = 35*GIB
        delete = self.qbit.delete
        def actual_release(torrent_hash, delete_files):
            delete(torrent_hash, delete_files)
            self.qbit.free += 19*GIB
        self.qbit.delete = actual_release
        result, _, _ = self.run_candidate(size=30)
        self.assertEqual(result['added'], 1)
        self.assertEqual(self.qbit.deleted, ['oldest'])

    def test_new_candidate_cannot_delete_another_sites_seed(self):
        other = BrushStateStore(self.root / 'kamept.sqlite3', site_id='kamept')
        self.add('kamept-oldest', 50, store=other)
        self.add('mteam-old', 100)
        # run_candidate creates the worker; the provider is irrelevant to ownership.
        self.qbit.free = 35*GIB
        result, _, _ = self.run_candidate(size=25, site_states={'mteam': self.state, 'kamept': other})
        self.assertEqual(result['added'], 1)
        self.assertEqual(self.qbit.deleted, ['mteam-old'])
        self.assertEqual(other.count(), 1)

    def test_no_deletable_local_seed_does_not_fall_back_to_other_site(self):
        other = BrushStateStore(self.root / 'kamept.sqlite3', site_id='kamept')
        self.service.runtime.brush_state_provider = lambda: {'mteam': self.state, 'kamept': other}
        self.add('kamept-oldest', 50, store=other)
        self.add('protected-local', 100)
        self.state.set_protected('protected-local', True)
        self.qbit.free = 15*GIB
        self.assertEqual(self.reclaim(), (0, 0))
        self.assertEqual(self.qbit.deleted, [])
        self.assertIn('本站没有可清理', self.service.retention.last_recovery_message)
        self.assertEqual(other.count(), 1)

    def test_foreign_pending_delete_is_never_finalized_by_local_reclaimer(self):
        other = BrushStateStore(self.root / 'kamept.sqlite3', site_id='kamept')
        self.service.runtime.brush_state_provider = lambda: {'mteam': self.state, 'kamept': other}
        task = self.add('kamept-oldest', 50, store=other)
        self.add('mteam-old', 100)
        other.set_pending_space_deletion({'task': task, 'available': 15*GIB})
        self.qbit.free = 15*GIB
        self.assertEqual(self.reclaim(), (0, 0))
        self.assertEqual(self.qbit.deleted, [])
        self.assertIsNotNone(other.pending_space_deletion())
        self.assertEqual(other.count(), 1)

    def test_candidate_waits_when_only_another_sites_seed_could_free_space(self):
        other = BrushStateStore(self.root / 'kamept.sqlite3', site_id='kamept')
        self.add('kamept-oldest', 50, store=other)
        self.add('protected-mteam', 100)
        self.state.set_protected('protected-mteam', True)
        self.qbit.free = 35*GIB
        result, item, _ = self.run_candidate(size=25, site_states={'mteam': self.state, 'kamept': other})
        self.assertEqual(result['added'], 0)
        self.assertEqual(self.qbit.deleted, [])
        self.assertEqual(other.count(), 1)
        self.assertIn('本站没有可清理', item['reason'])

    def test_800gb_quota_keeps_exactly_800_after_one_replacement(self):
        self.add('oldest', 100, size=10)
        self.add('newer', 200, size=780)
        result, _, _ = self.run_candidate(size=20, quota=800, shared_admission=True)
        self.assertEqual(result['added'], 1)
        self.assertEqual(self.qbit.deleted, ['oldest'])
        self.assertEqual(sum(t['size'] for t in self.qbit.items), 800*GIB)

    def test_800gb_quota_does_not_delete_when_candidate_already_fits(self):
        self.add('oldest', 100, size=10)
        self.add('newer', 200, size=770)
        result, _, _ = self.run_candidate(size=20, quota=800)
        self.assertEqual(result['added'], 1)
        self.assertEqual(self.qbit.deleted, [])

    def test_download_progress_with_stale_free_space_cannot_unlock_next_delete(self):
        self.add('oldest', 100, size=10)
        self.add('newer', 200, size=10)
        downloading = self.add('downloading', 300, progress=0.5, size=100)
        downloading['amount_left'] = 50*GIB
        self.qbit.free = 65*GIB
        self.qbit.release_files = False
        delete = self.qbit.delete
        def progress_during_delete(*args, **kwargs):
            delete(*args, **kwargs)
            downloading['amount_left'] -= 12*GIB
        self.qbit.delete = progress_during_delete
        with patch('webapp.brushing.retention.time.sleep'):
            self.reclaim()
            self.reclaim()
        self.assertEqual(self.qbit.deleted, ['oldest'])
        self.assertIsNotNone(self.state.pending_space_deletion())
        # The later disk sample includes both 10 GB freed and 12 GB downloaded.
        self.qbit.free = 63*GIB
        self.reclaim()
        self.assertEqual(self.qbit.deleted, ['oldest'])
        self.assertIsNone(self.state.pending_space_deletion())

    def test_partial_release_waits_across_restart_instead_of_deleting_more(self):
        self.add('oldest', 100, size=50)
        self.add('newer', 200, size=10)
        self.qbit.free = 5*GIB
        self.qbit.release_files = False
        delete = self.qbit.delete
        def partial(*args, **kwargs):
            delete(*args, **kwargs)
            self.qbit.free += GIB
        self.qbit.delete = partial
        with patch('webapp.brushing.retention.time.sleep'):
            self.reclaim()
        self.service = BrushService(self.settings, state=BrushStateStore(self.root / 'brush.sqlite3'))
        self.reclaim()
        self.assertEqual(self.qbit.deleted, ['oldest'])
        self.qbit.free = 55*GIB
        self.reclaim()
        self.assertEqual(self.qbit.deleted, ['oldest'])
        self.assertIsNone(self.state.pending_space_deletion())

    def test_new_download_while_waiting_does_not_hide_confirmed_release(self):
        self.add('oldest', 100, size=10)
        self.add('newer', 200, size=10)
        self.qbit.free = 15*GIB
        self.qbit.release_files = False
        with patch('webapp.brushing.retention.time.sleep'):
            self.reclaim()
        self.qbit.free = 25*GIB
        task = self.add('new-download', 300, progress=0, size=4)
        task['amount_left'] = 4*GIB
        self.reclaim()
        self.assertEqual(self.qbit.deleted, ['oldest'])
        self.assertIsNone(self.state.pending_space_deletion())

    def test_global_800gb_quota_replaces_only_local_oldest(self):
        other = BrushStateStore(self.root / 'kamept.sqlite3', site_id='kamept')
        self.add('foreign-oldest', 50, store=other, size=780)
        self.add('local-oldest', 100, size=10)
        result, _, _ = self.run_candidate(size=20, global_quota=800,
                                          site_states={'local': self.state, 'foreign': other})
        self.assertEqual(result['added'], 1)
        self.assertEqual(self.qbit.deleted, ['local-oldest'])
        self.assertEqual(sum(t['size'] for t in self.qbit.items), 800*GIB)

    def test_impossible_global_quota_does_not_empty_local_site(self):
        other = BrushStateStore(self.root / 'kamept.sqlite3', site_id='kamept')
        self.add('foreign-oldest', 50, store=other, size=790)
        self.add('local-oldest', 100, size=10)
        result, item, _ = self.run_candidate(size=20, global_quota=800,
                                             site_states={'local': self.state, 'foreign': other})
        self.assertEqual(result['added'], 0)
        self.assertEqual(self.qbit.deleted, [])
        self.assertIn('本站可清理任务不足', item['reason'])

    def test_generic_site_uses_same_quota_and_release_policy(self):
        from webapp.sites.generic import GenericSite
        self.add('oldest', 100, size=10)
        self.add('newer', 200, size=780)
        service = BrushService(self.settings, state=self.state,
                               site_policy=GenericSite('generic-test', 'RSS'))
        deleted, _ = service.retention.reclaim_space(
            self.qbit, {**self.values, 'brush_max_space_gb': 800}, required_bytes=20*GIB)
        self.assertEqual(deleted, 1)
        self.assertEqual(self.qbit.deleted, ['oldest'])
