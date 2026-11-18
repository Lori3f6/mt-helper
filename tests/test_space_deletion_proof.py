"""Deletion completion proof must not be confused with removal or elapsed time."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from webapp.brush import BrushService
from webapp.drivers.qbittorrent import QBittorrentDriver
from webapp.errors import ApiError
from webapp.settings import SettingsStore
from webapp.storage.brush import BrushStateStore
from tests.test_brush_retention import QBit, GIB


class SpaceDeletionProofTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.settings = SettingsStore(self.root / 'settings.json')
        self.state = BrushStateStore(self.root / 'state.sqlite3')
        self.service = BrushService(self.settings, state=self.state)
        self.retention = self.service.retention
        self.operation = {'task': {'hash': 'old', 'name': 'unique task', 'size': 50 * GIB},
                          'available': 10 * GIB, 'free_bytes': 10 * GIB, 'requested_at': 1000}
        self.budget = {'tasks': [], 'available_bytes': 12 * GIB, 'free_bytes': 12 * GIB}
        self.qbit = QBit()
        self.qbit.content_removed_at = Mock(return_value=1001)
        self.clock = [0]
        self.timer = patch('webapp.brushing.retention.time.monotonic', side_effect=lambda: self.clock[0])
        self.timer.start(); self.addCleanup(self.timer.stop)

    def test_explicit_file_completion_allows_net_growth_less_than_logical_size(self):
        self.assertFalse(self.retention._release_confirmed(self.operation, self.budget, self.qbit))
        self.clock[0] = 5
        self.assertTrue(self.retention._release_confirmed(self.operation, self.budget, self.qbit))
        self.assertEqual(self.operation['snapshot']['release_confirmation']['source'], 'qbit_content_removed_log')
        self.qbit.content_removed_at.assert_called_once_with('unique task', 1000)

    def test_file_completion_does_not_unlock_unchanged_cached_disk_space(self):
        budget = copy.deepcopy(self.budget)
        budget['free_bytes'] = self.operation['free_bytes']
        self.assertFalse(self.retention._release_confirmed(self.operation, budget, self.qbit))
        self.clock[0] = 60
        self.assertFalse(self.retention._release_confirmed(self.operation, budget, self.qbit))
        budget['free_bytes'] += GIB
        self.assertTrue(self.retention._release_confirmed(self.operation, budget, self.qbit))

    def test_elapsed_time_or_task_removal_alone_never_confirms(self):
        self.qbit.content_removed_at.return_value = None
        self.assertFalse(self.retention._release_confirmed(self.operation, self.budget, self.qbit))
        self.clock[0] = 500000
        self.assertFalse(self.retention._release_confirmed(self.operation, self.budget, self.qbit))

    def test_existing_task_and_failed_log_access_do_not_unlock(self):
        budget = copy.deepcopy(self.budget); budget['tasks'] = [{'hash': 'OLD'}]
        self.assertFalse(self.retention._release_confirmed(self.operation, budget, self.qbit))
        self.qbit.content_removed_at.assert_not_called()
        self.qbit.content_removed_at.side_effect = ApiError('logs unavailable')
        self.assertFalse(self.retention._release_confirmed(self.operation, self.budget, self.qbit))

    def test_restart_restarts_fresh_space_grace_period(self):
        self.retention._release_confirmed(self.operation, self.budget, self.qbit)
        self.clock[0] = 500
        reopened = BrushService(self.settings, state=BrushStateStore(self.root / 'state.sqlite3'))
        self.assertFalse(reopened.retention._release_confirmed(self.operation, self.budget, self.qbit))

    def test_reclaim_stops_at_actual_threshold_after_confirmed_partial_allocation_release(self):
        tasks = []
        for identifier, size in [('old', 50), ('new', 10)]:
            task = {'hash': identifier, 'name': identifier, 'size': size * GIB, 'progress': 1,
                    'amount_left': 0, 'category': '刷流', 'added_on': len(tasks)+1}
            tasks.append(task)
            self.state.record_added(mteam_id=identifier, qbit_hash=identifier, name=identifier,
                                    category='刷流', size_bytes=size * GIB, discount='FREE')
        self.qbit.items = tasks; self.qbit.free = 19 * GIB; self.qbit.release_files = False
        self.qbit.content_removed_at.side_effect = lambda name, stamp: stamp
        delete = self.qbit.delete
        def partial_release(*args, **kwargs):
            delete(*args, **kwargs); self.qbit.free += 2 * GIB
        self.qbit.delete = partial_release
        values = {**self.settings.load(), 'common_min_free_space_gb': 20}
        with patch('webapp.brushing.retention.time.sleep'):
            self.retention.reclaim_space(self.qbit, values)
        self.assertEqual(self.qbit.deleted, ['old'])
        self.assertIsNotNone(self.state.pending_space_deletion())
        self.clock[0] = 5
        self.assertEqual(self.retention.reclaim_space(self.qbit, values), (1, 50 * GIB))
        self.assertEqual(self.qbit.deleted, ['old'])
        self.assertIsNone(self.state.pending_space_deletion())


class QBitContentRemovedLogTests(unittest.TestCase):
    def test_only_exact_name_file_completion_after_request_is_valid(self):
        qbit = QBittorrentDriver({'qbit_url': 'http://localhost'})
        logs = [
            {'timestamp': 1000, 'message': 'Torrent removed. Torrent: "wanted"'},
            {'timestamp': 1000, 'message': 'Torrent content removed. Torrent: "other"'},
            {'timestamp': 999, 'message': 'Torrent content removed. Torrent: "wanted"'},
            {'timestamp': 1003, 'message': 'Torrent content removed. Torrent: "wanted"'},
        ]
        import json
        with patch.object(qbit, '_request', return_value=json.dumps(logs)), patch('webapp.drivers.qbittorrent.time.time', return_value=1002):
            self.assertIsNone(qbit.content_removed_at('wanted', 1000.8))
        logs.append({'timestamp': 1001, 'message': 'Torrent content removed. Torrent: "wanted"'})
        with patch.object(qbit, '_request', return_value=json.dumps(logs)), patch('webapp.drivers.qbittorrent.time.time', return_value=1002):
            self.assertEqual(qbit.content_removed_at('wanted', 1000.8), 1001)
