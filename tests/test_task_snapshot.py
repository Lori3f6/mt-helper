"""Concurrent readers share qB snapshots and never reconcile task ownership."""
import concurrent.futures
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from webapp.task_snapshot import TaskSnapshot
from webapp.tasks import TaskService


class TaskSnapshotTests(unittest.TestCase):
    def client(self):
        client = Mock()
        client.test_connection.return_value = SimpleNamespace(version="5.0")
        client.list_tasks.return_value = [{"hash": "abc", "name": "test", "added_on": 1}]
        client.transfer_info.return_value = {}
        client.free_space.return_value = 100 * 1024**3
        return client

    def test_readers_share_snapshot_and_mutations_invalidate_it(self):
        client = self.client()
        snapshot = TaskSnapshot(Mock(return_value=client))
        values = {"qbit_url": "http://localhost"}
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: snapshot.get(values), range(16)))
        self.assertEqual(client.list_tasks.call_count, 1)
        self.assertEqual(client.free_space.call_count, 1)
        results[0][0][0]["name"] = "changed"
        self.assertEqual(snapshot.get(values)[0][0]["name"], "test")
        snapshot.invalidate()
        snapshot.get(values)
        self.assertEqual(client.list_tasks.call_count, 2)
        self.assertEqual(client.free_space.call_count, 2)
        snapshot.get({**values, "qbit_password": "changed"})
        self.assertEqual(client.list_tasks.call_count, 3)
        self.assertEqual(client.free_space.call_count, 3)

    def test_dashboard_counts_running_states_and_old_and_new_paused_states(self):
        client = self.client()
        states = [
            "downloading", "stalledDL", "forcedDL", "metaDL", "forcedMetaDL", "allocating",
            "uploading", "stalledUP", "forcedUP",
            "pausedUP", "pausedDL", "stoppedUP", "stoppedDL",
            "queuedUP", "queuedDL", "checkingUP", "checkingDL", "checkingResumeData",
            "error", "missingFiles", "moving", "unknown",
        ]
        client.list_tasks.return_value = [
            {"hash": str(index), "state": state, "num_seeds": 2, "num_leechs": 3}
            for index, state in enumerate(states)
        ]
        client.transfer_info.return_value = {
            "up_info_speed": 10, "dl_info_speed": 20,
            "up_info_data": 30, "dl_info_data": 40, "connection_status": "connected",
        }
        tasks, status = TaskSnapshot(Mock(return_value=client)).get({})
        self.assertEqual(len(tasks), len(states))
        self.assertEqual(status["task_count"], len(states))
        self.assertEqual(status["downloading_count"], 6)
        self.assertEqual(status["seeding_count"], 3)
        self.assertEqual(status["paused_count"], 4)
        self.assertEqual(status["seeds"], 2 * len(states))
        self.assertEqual(status["peers"], 3 * len(states))
        self.assertTrue(status["free_space_available"])
        self.assertEqual(status["free_space_bytes"], 100 * 1024**3)
        self.assertEqual((status["uploaded"], status["downloaded"]), (30, 40))

    def test_optional_statistics_fail_independently_without_hiding_tasks(self):
        for transfer_failed, space_failed in ((True, False), (False, True), (True, True)):
            with self.subTest(transfer_failed=transfer_failed, space_failed=space_failed):
                client = self.client()
                if transfer_failed:
                    client.transfer_info.side_effect = RuntimeError("transfer unavailable")
                if space_failed:
                    client.free_space.side_effect = RuntimeError("disk statistics unavailable")
                tasks, status = TaskSnapshot(Mock(return_value=client)).get({})
                self.assertEqual(len(tasks), 1)
                self.assertTrue(status["connected"])
                self.assertEqual(status["task_count"], 1)
                self.assertEqual(status["stats_available"], not transfer_failed)
                self.assertEqual(status["free_space_available"], not space_failed)
                client.free_space.assert_called_once_with()

    def test_missing_statistics_are_not_presented_as_zero(self):
        client = self.client()
        client.transfer_info.return_value = {"up_info_speed": 1024}
        for remaining in (None, -1, "unavailable"):
            with self.subTest(remaining=remaining):
                client.free_space.return_value = remaining
                _, status = TaskSnapshot(Mock(return_value=client)).get({})
                self.assertFalse(status["free_space_available"])
                self.assertIsNone(status["free_space_bytes"])
                self.assertIsNone(status["download_speed"])
                self.assertIsNone(status["uploaded"])
                self.assertIsNone(status["downloading_count"])
                self.assertEqual(status["upload_speed"], 1024)
                self.assertEqual(status["task_count"], 1)
        client.list_tasks.return_value = []
        client.free_space.return_value = 0
        _, status = TaskSnapshot(Mock(return_value=client)).get({})
        self.assertTrue(status["free_space_available"])
        self.assertEqual(status["free_space_bytes"], 0)
        self.assertEqual(status["task_count"], 0)
        self.assertEqual(status["downloading_count"], 0)
        self.assertEqual(status["seeding_count"], 0)
        self.assertEqual(status["paused_count"], 0)

    def test_browser_reads_do_not_reconcile_or_delete_state(self):
        settings, brush, magic = Mock(), Mock(), Mock()
        settings.load.return_value = {"qbit_url": "http://localhost"}
        brush.rows.return_value = [{"qbit_hash": "abc"}]
        magic.record_map.return_value = {}
        magic.replacement_rows.return_value = []
        service = TaskService(settings, Mock(return_value=self.client()), Mock(), brush, magic, Mock(), Mock())
        result = service.list_tasks()
        self.assertEqual(result["brush_total"], 1)
        brush.reconcile.assert_not_called()
        magic.reconcile.assert_not_called()
