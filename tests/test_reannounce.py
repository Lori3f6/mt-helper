"""Standalone reannounce worker honors task state, age and peer growth."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from webapp.reannounce import ReannounceService
from webapp.storage.database import Database
from webapp.storage.messages import MessageStore
from webapp.storage.reannounce import ReannounceStateStore


class ReannounceTests(unittest.TestCase):
    def test_stalled_task_stops_after_insufficient_growth_and_records_info(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Database(Path(directory) / "state.sqlite3")
            state, messages = ReannounceStateStore(database), MessageStore(database)
            qbit = Mock()
            qbit.tasks.return_value = [
                {"hash": "stalled", "name": "New task", "state": "stalledDL", "added_on": 900, "num_incomplete": 10},
                {"hash": "seeding", "state": "stalledUP", "added_on": 900, "num_incomplete": 10},
                {"hash": "old", "state": "stalledDL", "added_on": 1, "num_incomplete": 10},
            ]
            service = ReannounceService(Mock(), state, messages, Mock(return_value=qbit))
            values = {"common_auto_reannounce_age_minutes": 5, "common_auto_reannounce_interval_min_seconds": 15,
                      "common_auto_reannounce_interval_max_seconds": 15}
            service._run_auto_reannounce_scan(values, now_unix=1000)
            qbit.reannounce_torrent.assert_not_called()
            service._run_auto_reannounce_scan(values, now_unix=1016)
            qbit.reannounce_torrent.assert_called_once_with("stalled")
            qbit.tasks.return_value[0]["num_incomplete"] = 14
            service._run_auto_reannounce_scan(values, now_unix=1032)
            self.assertTrue(state.auto_reannounce_states()["stalled"]["stopped"])
            self.assertEqual(qbit.reannounce_torrent.call_count, 1)
            self.assertEqual(messages.messages()["items"][0]["severity"], "info")
