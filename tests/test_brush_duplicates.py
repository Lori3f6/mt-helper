"""Hash duplicate outcomes must not create ownership or failure records."""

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
    def test_existing_hash_is_reported_without_claiming_the_original_task(self):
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
            existing = {"hash": "existing-hash", "name": "Original name", "category": "personal"}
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
                    patch.object(service.cycle, "_download_torrent", return_value=Path(directory) / "test.torrent"):
                result = service._execute_cycle()
            self.assertEqual(result["added"], 0)
            self.assertEqual(result["failed_count"], 0)
            item = service.status()["cycle_report"]["items"][0]
            self.assertEqual(item["result"], "existing")
            self.assertEqual(item["existing_task"]["qbit_hash"], "existing-hash")
            self.assertEqual(service.state.count(), 0)
            qbit.set_category.assert_not_called()
            qbit.delete.assert_not_called()
            messages = service.state.messages()
            self.assertTrue(all(item["severity"] != "error" for item in messages["items"]))
