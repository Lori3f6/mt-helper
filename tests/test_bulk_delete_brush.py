"""Explicit, site-scoped bulk deletion with a one-use confirmed snapshot."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from webapp.errors import WebAppError
from webapp.storage.brush import BrushStateStore
from webapp.tasks import TaskService


class BulkDeleteBrushTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.own = BrushStateStore(Path(self.temp.name) / 'own.sqlite3')
        self.other = BrushStateStore(Path(self.temp.name) / 'other.sqlite3', site_id='other')
        self.items = []
        self.qbit = Mock()
        self.qbit.list_tasks.side_effect = lambda: [dict(t) for t in self.items]
        self.deleted = []
        def delete(h, files):
            self.deleted.append((h, files))
            self.items[:] = [t for t in self.items if t['hash'] != h]
        self.qbit.delete_torrent.side_effect = delete
        settings = Mock()
        settings.load.return_value = {'site_configs': {'own': {'name': 'M-Team'}, 'other': {'name': 'KamePT'}}}
        self.service = TaskService(settings, lambda: self.qbit, Mock(), self.own, Mock(), Mock(), Mock(),
                                   brush_states=lambda: {'own': self.own, 'other': self.other})
        self.stop = Mock()

    def add(self, h, *, store=None, protected=False):
        store = store or self.own
        self.items.append({'hash': h, 'name': h, 'category': '刷流', 'size': 123, 'progress': 1})
        store.record_added(mteam_id=h, qbit_hash=h, name=h, category='刷流', size_bytes=123, discount='FREE')
        if protected:
            store.set_protected(h, True)

    def execute(self, preview):
        return self.service.delete_all_brush_tasks(preview['confirmation_token'], '删除', stop_site=self.stop)

    def test_default_skips_preserved_and_foreign_tasks_including_category_changes(self):
        self.add('old')
        self.add('preserved', protected=True)
        self.add('moved')
        self.items[-1]['category'] = 'archive'
        self.add('foreign', store=self.other)
        preview = self.service.preview_delete_brush_tasks('own')
        self.assertEqual((preview['count'], preview['skipped_count']), (1, 2))
        self.assertFalse(self.deleted)
        self.stop.assert_not_called()
        self.stop.side_effect = lambda site: self.assertEqual(self.deleted, [])
        result = self.execute(preview)
        self.assertEqual(self.deleted, [('old', True)])
        self.assertEqual(result['deleted_count'], 1)
        self.stop.assert_called_once_with('own')
        self.assertEqual(self.own.count(), 2)
        self.assertEqual(self.other.count(), 1)

    def test_can_explicitly_include_preserved_and_keep_download_files(self):
        self.add('preserved', protected=True)
        preview = self.service.preview_delete_brush_tasks('own', False, False)
        self.execute(preview)
        self.assertEqual(self.deleted, [('preserved', False)])

    def test_final_confirmation_required_token_one_use_and_expiring(self):
        self.add('old')
        preview = self.service.preview_delete_brush_tasks('own')
        with self.assertRaises(WebAppError):
            self.service.delete_all_brush_tasks(preview['confirmation_token'], '', stop_site=self.stop)
        self.stop.assert_not_called()
        with patch('webapp.tasks.time.monotonic', return_value=10**15):
            with self.assertRaises(WebAppError):
                self.execute(preview)
        self.stop.assert_not_called()
        fresh = self.service.preview_delete_brush_tasks('own')
        self.execute(fresh)
        with self.assertRaises(WebAppError):
            self.execute(fresh)
        self.assertEqual(len(self.deleted), 1)

    def test_new_tasks_and_newly_preserved_tasks_are_not_deleted(self):
        self.add('old')
        self.add('moved')
        preview = self.service.preview_delete_brush_tasks('own')
        self.items[-1]['category'] = 'archive'
        self.add('new-after-preview')
        result = self.execute(preview)
        self.assertEqual(self.deleted, [('old', True)])
        self.assertEqual(result['skipped_count'], 1)
        self.assertEqual(self.own.count(), 2)

    def test_failure_stops_and_reports_completed_requests_without_removing_failed_records(self):
        self.add('first')
        self.add('second')
        self.add('third')
        preview = self.service.preview_delete_brush_tasks('own')
        first = preview['confirmation_token']
        hashes = self.service._bulk_delete_previews[first]['hashes']
        original = self.qbit.delete_torrent.side_effect
        def delete(h, files):
            if h == hashes[1]:
                raise WebAppError('qBittorrent unavailable')
            original(h, files)
        self.qbit.delete_torrent.side_effect = delete
        result = self.execute(preview)
        self.assertEqual(len(self.deleted), 1)
        self.assertEqual(len(result['failures']), 1)
        self.assertEqual(self.own.count(), 2)

    def test_unknown_site_and_non_boolean_options_rejected(self):
        for args in [('missing', True, True), ('own', 'false', True), ('own', True, 1)]:
            with self.assertRaises(WebAppError):
                self.service.preview_delete_brush_tasks(*args)
        self.qbit.delete_torrent.assert_not_called()

    def test_changed_downloader_requires_new_confirmation_without_stopping_site(self):
        self.add('old')
        preview = self.service.preview_delete_brush_tasks('own')
        self.service.settings.load.return_value['qbit_url'] = 'http://another-downloader.test'
        with self.assertRaises(WebAppError):
            self.execute(preview)
        self.stop.assert_not_called()
        self.assertFalse(self.deleted)
