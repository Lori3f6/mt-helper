"""Tests for the standalone web service runtime defaults."""

from __future__ import annotations

import unittest
import os

from webapp.backend import (
    DEFAULT_BRUSH_DATABASE_PATH,
    DEFAULT_DATA_PATH,
    DEFAULT_SETTINGS,
    DEFAULT_SETTINGS_PATH,
)


class RuntimeDefaultsTests(unittest.TestCase):
    def test_web_runtime_files_default_to_data_directory(self) -> None:
        self.assertEqual(DEFAULT_DATA_PATH.name, "data")
        self.assertEqual(DEFAULT_SETTINGS_PATH, DEFAULT_DATA_PATH / "web_settings.json")
        self.assertEqual(DEFAULT_BRUSH_DATABASE_PATH, DEFAULT_DATA_PATH / "brush_state.sqlite3")

    def test_web_host_defaults_to_all_interfaces(self) -> None:
        self.assertEqual(DEFAULT_SETTINGS["web_host"], os.environ.get("WEB_HOST", "0.0.0.0"))

    def test_brush_numeric_defaults_are_explicit(self) -> None:
        expected = {
            "brush_interval_seconds": 900,
            "brush_min_torrent_size_gb": 0.1,
            "brush_max_torrent_size_gb": 50.0,
            "brush_seed_free_time_hours": 8,
            "brush_seed_publish_before_hours": 24,
            "brush_incomplete_timeout_hours": 8,
            "brush_downloaders_to_seeders_ratio": 1.0,
            "brush_disk_space_limit_gb": 60.0,
            "brush_max_space_gb": 100.0,
            "brush_max_unfinished_downloads": 50,
            "brush_api_request_delay_min": 90.0,
            "brush_api_request_delay_max": 120.0,
            "common_api_delay_min_seconds": 90.0,
            "common_api_delay_max_seconds": 120.0,
            "brush_candidate_reject_cache_minutes": 480,
            "brush_retention_downloaders_to_seeders_ratio": 0.01,
            "brush_retention_upload_mb_per_hour": 1.0,
            "brush_retention_min_seeding_hours": 0,
            "brush_retention_stall_dl_minutes": 10,
            "brush_retention_stall_dl_cooldown_hours": 8,
            "brush_score_min": 0.0,
            "brush_score_min_minutes": 30,
            "brush_max_score_deletes_per_cycle": 5,
            "brush_log_retention_days": 30,
        }
        for key, value in expected.items():
            self.assertEqual(DEFAULT_SETTINGS[key], value, key)
        self.assertFalse(DEFAULT_SETTINGS["brush_rss_cache_reset_daily"])
        self.assertTrue(DEFAULT_SETTINGS["brush_rss_cache_reset_on_start"])


if __name__ == "__main__":
    unittest.main()
