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
        return client

    def test_readers_share_snapshot_and_mutations_invalidate_it(self):
        client = self.client()
        snapshot = TaskSnapshot(Mock(return_value=client))
        values = {"qbit_url": "http://localhost"}
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: snapshot.get(values), range(16)))
        self.assertEqual(client.list_tasks.call_count, 1)
        results[0][0][0]["name"] = "changed"
        self.assertEqual(snapshot.get(values)[0][0]["name"], "test")
        snapshot.invalidate()
        snapshot.get(values)
        self.assertEqual(client.list_tasks.call_count, 2)
        snapshot.get({**values, "qbit_password": "changed"})
        self.assertEqual(client.list_tasks.call_count, 3)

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
