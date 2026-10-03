"""Verified duplicates adopt qBittorrent data without resubmitting downloads."""

import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timezone
from unittest.mock import Mock, patch

from webapp.brush import BrushService
from webapp.errors import TorrentAlreadyExists
from webapp.drivers.mteams import MTeamsDriver
from webapp.settings import SettingsStore


class BrushDuplicateTests(unittest.TestCase):
    def test_existing_hash_is_synced_then_skipped_without_another_download(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = SettingsStore(Path(directory) / "settings.json")
            settings.update({
                "mt_api_key": "test-key", "mt_rss_url_brush": "https://example.test/rss",
                "common_api_delay_min_seconds": 0, "common_api_delay_max_seconds": 0,
                "common_torrent_dir": directory, "common_free_remaining_hours": 0,
            })
            service = BrushService(settings)
            qbit = Mock()
            qbit.tasks.return_value = []
            qbit.free_space.return_value = 10**12
            existing = {"hash": "existing-hash", "name": "Original name", "category": "personal",
                        "size": 1024**3, "progress": .65, "state": "pausedDL", "added_on": 1700000000}
            qbit.add_torrent_file.side_effect = TorrentAlreadyExists(existing)
            site = Mock()
            site.list_candidates.return_value = [{"id": "123", "title": "RSS title"}]
            site.get_torrent.return_value = MTeamsDriver.normalize_torrent("123", {
                "name": "RSS title", "size": 1024**3,
                "createdDate": datetime.now(timezone.utc).isoformat(),
                "status": {"discount": "FREE", "seeders": 1, "leechers": 1},
            })
            (Path(directory) / "test.torrent").write_bytes(b"d4:infod6:lengthi1073741824eee")
            with patch("webapp.brush.QBitClient", return_value=qbit), \
                    patch("webapp.brush.MTeamClient", return_value=site), \
                    patch.object(service.cycle, "_download_torrent", return_value=Path(directory) / "test.torrent") as download:
                result = service._execute_cycle()
            self.assertEqual(result["added"], 0)
            self.assertEqual(result["failed_count"], 0)
            item = service.status()["cycle_report"]["items"][0]
            self.assertEqual(item["result"], "existing")
            self.assertEqual(item["existing_task"]["qbit_hash"], "existing-hash")
            self.assertEqual(result['imported'], 1)
            self.assertEqual(service.state.count(), 1)
            record = service.state.rows()[0]
            self.assertEqual((record['name'], record['category'], record['progress'], record['state']),
                             ('Original name', 'personal', .65, 'pausedDL'))
            self.assertEqual(record['size_bytes'], 1024**3)
            self.assertEqual(datetime.fromisoformat(record['added_at']).timestamp(), 1700000000)
            qbit.tasks.return_value = [existing]
            with patch("webapp.brush.QBitClient", return_value=qbit), \
                    patch("webapp.brush.MTeamClient", return_value=site), \
                    patch.object(service.cycle, "_download_torrent") as later_download:
                second = service._execute_cycle()
            self.assertEqual(second['imported'], 0)
            later_download.assert_not_called()
            download.assert_called_once()
            site.get_torrent.assert_called_once_with('123')
            qbit.add_torrent_file.assert_called_once()
            qbit.set_category.assert_not_called()
            qbit.delete.assert_not_called()
            messages = service.state.messages()
            self.assertTrue(all(item["severity"] != "error" for item in messages["items"]))

    def test_site_named_existing_task_is_imported_before_details_or_download(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = SettingsStore(Path(directory) / 'settings.json')
            settings.update({'mt_api_key': 'fixture', 'mt_rss_url_brush': 'https://example.invalid/rss',
                             'common_api_delay_min_seconds': 0, 'common_api_delay_max_seconds': 0})
            service = BrushService(settings)
            existing = {'hash': 'a'*40, 'name': '[123][刷流][existing]', 'size': 1024**3,
                        'progress': 1, 'state': 'uploading', 'category': '刷流'}
            qbit, site = Mock(), Mock()
            qbit.tasks.return_value = [existing]
            qbit.free_space.return_value = 10**12
            site.list_candidates.return_value = [{'id': '123'}]
            with patch('webapp.brush.QBitClient', return_value=qbit), \
                    patch('webapp.brush.MTeamClient', return_value=site), \
                    patch.object(service.cycle, '_download_torrent') as download:
                result = service._execute_cycle()
            self.assertEqual(result['imported'], 1)
            self.assertEqual(service.state.rows()[0]['progress'], 1)
            self.assertEqual(service.state.rows()[0]['discount'], '')
            download.assert_not_called()
            site.get_torrent.assert_not_called()
            qbit.add_torrent_file.assert_not_called()

    def test_sync_keeps_other_ownership_and_requires_a_verified_hash(self):
        from webapp.brushing.existing import sync_existing_task
        from webapp.errors import ApiError
        with tempfile.TemporaryDirectory() as directory:
            service = BrushService(SettingsStore(Path(directory) / 'settings.json'))
            task = {'hash': 'a'*40, 'name': 'other-site', 'size': 1024**3}
            self.assertFalse(sync_existing_task(service.state, task, '123', owners=[{
                'qbit_hash': 'a'*40, 'site_id': 'other', 'purpose': 'brush',
            }]))
            self.assertEqual(service.state.count(), 0)
            with self.assertRaises(ApiError):
                sync_existing_task(service.state, {'name': 'no-hash'}, '123')

    def test_manual_duplicate_syncs_into_brush_read_model_and_does_not_readd(self):
        from webapp.backend import WebBackend
        with tempfile.TemporaryDirectory() as directory:
            settings = SettingsStore(Path(directory) / 'settings.json')
            settings.update({'mt_api_key': 'fixture', 'qbit_url': 'http://qbit.invalid'})
            backend = WebBackend(settings)
            task = {'hash': 'a'*40, 'name': 'Existing name', 'category': 'personal', 'progress': .5,
                    'state': 'downloading', 'size': 1024**3, 'uploaded': 555, 'downloaded': 333,
                    'upspeed': 444, 'dlspeed': 222, 'added_on': 1700000000}
            qbit, site = Mock(), Mock()
            qbit.list_tasks.return_value = [task]
            qbit.free_space.return_value = 10**12
            site.detail.return_value = {'name': 'Candidate', 'size': 1024**3, 'status': {'discount': 'FREE'}}
            backend.tasks._bt_client = lambda *_: qbit
            backend.tasks._site_driver = lambda *_: site
            backend.tasks.snapshot.client_factory = lambda *_: qbit
            with patch('webapp.tasks.add_site_torrent', side_effect=TorrentAlreadyExists(task)) as add:
                result = backend.add_torrent('123')
            self.assertTrue(result['already_exists'])
            self.assertTrue(result['synced_to_brush'])
            listing = backend.tasks.list_tasks(group='brush')
            self.assertEqual(listing['brush_total'], 1)
            row = listing['items'][0]
            self.assertEqual((row['hash'], row['name'], row['category'], row['progress'], row['uploaded']),
                             (task['hash'], 'Existing name', 'personal', 50, 555))
            qbit.add_torrent_file.assert_not_called()
            # After sync, qBittorrent data remains authoritative, including the original name.
            with patch('webapp.tasks.add_site_torrent') as later_add:
                second = backend.add_torrent('123')
            self.assertTrue(second['already_exists'])
            self.assertFalse(second['synced_to_brush'])
            later_add.assert_not_called()
            add.assert_called_once()

    def test_parallel_sites_cannot_claim_the_same_duplicate_twice(self):
        import threading
        from webapp.download_admission import DownloadAdmission
        from webapp.storage.brush import BrushStateStore
        with tempfile.TemporaryDirectory() as directory:
            states = [BrushStateStore(Path(directory) / f'{index}.sqlite3', site_id=f'site-{index}')
                      for index in range(2)]
            admission = DownloadAdmission(ownership_provider=lambda: [row for state in states for row in state.rows()])
            task = {'hash': 'a'*40, 'name': 'shared', 'size': 1024**3}
            barrier, results = threading.Barrier(2), []
            def sync(index):
                barrier.wait(timeout=3)
                results.append(admission.sync_existing_brush_task(states[index], task, str(index)))
            threads = [threading.Thread(target=sync, args=(index,)) for index in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=3)
                self.assertFalse(thread.is_alive())
            self.assertEqual(sorted(results), [False, True])
            self.assertEqual(sum(state.count() for state in states), 1)
