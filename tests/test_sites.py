"""M-Team site isolation and shared brush space limits."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from webapp.backend import WebBackend
from webapp.errors import WebAppError
from webapp.brushing.policy import BrushPolicy
from webapp.settings import SettingsStore
from webapp.sites import MTEAM_SITE, SiteRegistry
from webapp.storage import schema_brush, schema_magic, schema_messages
from webapp.storage.database import Database
from webapp.storage.messages import MessageStore


class SiteFoundationTests(unittest.TestCase):
    def test_dashboard_status_includes_each_site_without_connection_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = WebBackend(SettingsStore(Path(directory) / "settings.json"))
            backend.settings.update({"mt_api_key": "private-api-key"})
            other = backend.create_site({
                "adapter_type": "generic", "name": "Other PT",
                "settings": {"rss_url": "https://example.test/rss?token=private-rss-token"},
            })
            backend.brush._set_progress(25, "M-Team 候选")
            backend.site_brushes[other["site_id"]]._set_progress(75, "其他站点候选")
            status = backend.brush_status()
            self.assertEqual(status["progress_percent"], 25)
            self.assertEqual([site["site_name"] for site in status["sites"]], ["M-Team", "Other PT"])
            self.assertEqual([site["progress_percent"] for site in status["sites"]], [25, 75])
            self.assertNotIn("private-api-key", str(status))
            self.assertNotIn("private-rss-token", str(status))
            self.assertTrue(all("settings" not in site for site in status["sites"]))

    def test_dashboard_controls_only_change_the_requested_site(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = WebBackend(SettingsStore(Path(directory) / "settings.json"))
            backend.settings.update({"brush_enabled": False})
            other = backend.create_site({
                "adapter_type": "generic", "name": "Other PT",
                "settings": {"rss_url": "https://example.test/rss"},
            })
            site_id = other["site_id"]
            service = backend.site_brushes[site_id]
            with patch.object(service, "_qbit_client", return_value=Mock()):
                self.assertTrue(backend.start_brush(site_id)["enabled"])
            self.assertFalse(backend.brush.status()["enabled"])
            backend.brush.set_enabled(True)
            self.assertFalse(backend.stop_brush(site_id)["enabled"])
            self.assertTrue(backend.brush.status()["enabled"])
            self.assertFalse(service.status()["enabled"])
            backend.stop_brush()
            self.assertFalse(backend.brush.status()["enabled"])
            with self.assertRaises(WebAppError) as raised:
                backend.start_brush("missing-site")
            self.assertEqual(raised.exception.status, 404)

    def test_mteam_policy_keeps_its_discount_and_ratio_rules(self):
        values = {
            "brush_min_torrent_size_gb": 0.1,
            "brush_max_torrent_size_gb": 50,
            "common_free_remaining_hours": 8,
            "brush_downloaders_to_seeders_ratio": 1,
        }
        details = {
            "name": "free candidate",
            "size": 1024**3,
            "status": {"discount": "FREE_2X", "seeders": 10, "leechers": 0},
        }
        candidate = MTEAM_SITE.normalize_candidate("123", details)
        decision = MTEAM_SITE.evaluate_candidate(candidate, values, datetime.now(timezone.utc))
        self.assertEqual(decision.reasons, ())
        self.assertIn("下载/做种 ∞", decision.summary)

        details["status"]["discount"] = "NORMAL"
        decision = MTEAM_SITE.evaluate_candidate(
            MTEAM_SITE.normalize_candidate("123", details), values, datetime.now(timezone.utc)
        )
        self.assertEqual(decision.reasons, ("非免费",))
        self.assertEqual(decision.cacheable_reasons, (("free_status", "非免费"),))
        self.assertIs(SiteRegistry.get(MTEAM_SITE.site_id), MTEAM_SITE)

    def test_global_and_site_space_limits_are_checked_independently(self):
        gib = 1024**3
        values = {
            "common_brush_max_space_gb": 80,
            "brush_max_space_gb": 100,
            "common_min_free_space_gb": 0,
        }
        reason = BrushPolicy._space_rejection_reason(70 * gib, 500 * gib, values, 20 * gib)
        self.assertIn("总刷流空间超出上限", reason)
        self.assertNotIn("本站刷流空间超出上限", reason)
        values["common_brush_max_space_gb"] = 200
        self.assertIn(
            "本站刷流空间超出上限",
            BrushPolicy._space_rejection_reason(90 * gib, 500 * gib, values, 20 * gib),
        )

    def test_existing_records_receive_stable_mteam_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.sqlite3"
            with sqlite3.connect(path) as connection:
                schema_brush.initialize(connection)
                schema_magic.initialize(connection)
                schema_messages.initialize(connection)
                connection.execute(
                    """
                    INSERT INTO brush_torrents (mteam_id, added_at, updated_at, last_seen_at)
                    VALUES ('123', 'now', 'now', 'now')
                    """
                )
                connection.execute("PRAGMA user_version = 1")
            database = Database(path)
            with database.connection() as connection:
                site = connection.execute(
                    "SELECT adapter_type FROM site_instances WHERE site_id = ?",
                    (MTEAM_SITE.site_id,),
                ).fetchone()
                task = connection.execute(
                    "SELECT site_id FROM brush_torrents WHERE mteam_id = '123'"
                ).fetchone()
            self.assertEqual(site["adapter_type"], "mteams")
            self.assertEqual(task["site_id"], MTEAM_SITE.site_id)
            messages = MessageStore(database)
            identifier = messages.record_message(
                source="M-Team 账号信息", event_type="failure", severity="warning",
                title="test", message="offline", site_id=MTEAM_SITE.site_id,
            )
            self.assertEqual(messages.message(identifier)["site_id"], MTEAM_SITE.site_id)

    def test_existing_flat_settings_remain_usable(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = SettingsStore(Path(directory) / "settings.json")
            settings.update({"mt_api_key": "secret", "mt_rss_url_brush": "https://example/rss"})
            values = settings.load()
            self.assertEqual(MTEAM_SITE.missing_brush_configuration(values), [])
            self.assertEqual(MTEAM_SITE.brush_rss_url(values), "https://example/rss")
