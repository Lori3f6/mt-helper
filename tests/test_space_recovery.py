"""Automatic recovery keeps uncertainty from becoming another torrent's delete."""
import copy
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from webapp.brush import BrushService
from webapp.errors import ApiError
from webapp.settings import SettingsStore
from webapp.storage.brush import BrushStateStore
from tests.test_brush_retention import QBit, GIB


class SpaceRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.settings = SettingsStore(self.root / 'settings.json')
        self.state = BrushStateStore(self.root / 'state.sqlite3')
        self.service = BrushService(self.settings, state=self.state)
        self.qbit = QBit(); self.qbit.free = 10 * GIB
        self.values = {**self.settings.load(), 'common_min_free_space_gb': 20}
        self.qbit.content_removed_at = Mock(return_value=None)
        for name, size in [('old', 50), ('new', 10)]:
            task = {'hash': name, 'name': name, 'size': size * GIB, 'progress': 1,
                    'amount_left': 0, 'category': '刷流', 'added_on': len(self.qbit.items)+1}
            self.qbit.items.append(task)
            self.state.record_added(mteam_id=name, qbit_hash=name, name=name, category='刷流',
                                    size_bytes=size * GIB, discount='FREE')

    def reclaim(self):
        return self.service.retention.reclaim_space(self.qbit, self.values)

    def pending_request(self):
        self.qbit.remove_task = False; self.qbit.release_files = False
        with patch('webapp.brushing.retention.time.sleep'): self.reclaim()
        return self.state.pending_space_deletion()

    def test_lost_request_retries_only_same_task_and_rebases_budget(self):
        operation = self.pending_request()
        self.qbit.remove_task = True; self.qbit.release_files = True
        with patch('webapp.brushing.retention.time.time', return_value=operation['last_request_at']+61):
            self.reclaim()
        self.assertEqual(self.qbit.deleted, ['old', 'old'])
        self.assertEqual(self.state.pending_space_deletion()['delete_attempts'], 2)
        self.reclaim()
        self.assertIsNone(self.state.pending_space_deletion())
        self.assertEqual(self.qbit.deleted, ['old', 'old'])

    def test_retry_does_not_delete_newly_protected_task(self):
        operation = self.pending_request()
        self.qbit.items[0]['category'] = 'archive'
        with patch('webapp.brushing.retention.time.time', return_value=operation['last_request_at']+61): self.reclaim()
        self.assertEqual(self.qbit.deleted, ['old'])
        self.assertIn('已保留', self.state.pending_space_deletion()['last_probe_error'])

    def test_readded_task_is_not_deleted_again(self):
        operation = self.pending_request()
        self.qbit.items[0]['added_on'] = operation['requested_at'] + 10
        with patch('webapp.brushing.retention.time.time', return_value=operation['last_request_at']+61): self.reclaim()
        self.assertEqual(self.qbit.deleted, ['old'])
        self.assertIn('重新添加', self.state.pending_space_deletion()['last_probe_error'])

    def test_conflicting_task_list_and_completed_files_do_not_replay_delete(self):
        operation = self.pending_request()
        operation['content_removed_at'] = operation['requested_at'] + 1
        self.state.set_pending_space_deletion(operation)
        with patch('webapp.brushing.retention.time.time', return_value=operation['last_request_at']+61): self.reclaim()
        self.assertEqual(self.qbit.deleted, ['old'])
        self.assertIn('不一致', self.state.pending_space_deletion()['last_probe_error'])

    def test_failed_retry_is_persisted_and_uses_backoff(self):
        operation = self.pending_request()
        self.qbit.delete = Mock(side_effect=ApiError('temporarily unreachable'))
        with patch('webapp.brushing.retention.time.time', return_value=operation['last_request_at']+61): self.reclaim()
        saved = self.state.pending_space_deletion()
        self.assertEqual(saved['delete_attempts'], 2)
        self.assertIn('temporarily unreachable', saved['last_delete_error'])
        with patch('webapp.brushing.retention.time.time', return_value=saved['last_request_at']+61): self.reclaim()
        self.assertEqual(self.qbit.delete.call_count, 1)
        with patch('webapp.brushing.retention.time.time', return_value=saved['last_request_at']+121): self.reclaim()
        self.assertEqual(self.qbit.delete.call_count, 2)
        self.assertEqual(self.qbit.deleted, ['old'])

    def test_enough_space_does_not_block_while_old_confirmation_is_uncertain(self):
        self.qbit.release_files = False
        with patch('webapp.brushing.retention.time.sleep'): self.reclaim()
        self.qbit.free = 25 * GIB
        self.reclaim()
        self.assertIsNotNone(self.state.pending_space_deletion())
        self.assertIn('不阻塞', self.service.retention.last_recovery_message)
        self.assertEqual(self.qbit.deleted, ['old'])

    def test_completion_evidence_survives_restart_and_log_rotation(self):
        self.qbit.release_files = False
        clock = [0]
        self.qbit.content_removed_at.side_effect = lambda name, requested: requested
        with patch('webapp.brushing.retention.time.monotonic', side_effect=lambda: clock[0]), patch('webapp.brushing.retention.time.sleep'):
            self.reclaim()
            saved = self.state.pending_space_deletion()
            self.assertIsNotNone(saved['content_removed_at'])
            self.service = BrushService(self.settings, state=BrushStateStore(self.root / 'state.sqlite3'))
            self.qbit.content_removed_at.side_effect = ApiError('old logs rotated away')
            self.qbit.free = 25 * GIB
            self.reclaim()  # Restart requires a fresh grace period, but no old logs.
            self.assertIsNotNone(self.state.pending_space_deletion())
            clock[0] = 5
            self.reclaim()
        self.assertIsNone(self.state.pending_space_deletion())
        self.assertEqual(self.qbit.deleted, ['old'])
