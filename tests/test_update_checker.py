"""Tests for daily GitHub version update checker."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from webapp.settings import SettingsStore
from webapp.update_checker import UpdateCheckerService, parse_version, seconds_until_next_8am


class UpdateCheckerTests(unittest.TestCase):
    def test_parse_version_and_next_8am_schedule(self) -> None:
        self.assertGreater(parse_version("1.2.0"), parse_version("1.1.1"))
        self.assertGreater(parse_version("v1.1.2"), parse_version("1.1.1"))
        self.assertEqual(parse_version("1.1.1"), parse_version("1.1.1"))

        tz = timezone(timedelta(hours=8))
        before_8 = datetime(2026, 12, 17, 7, 30, 0, tzinfo=tz)
        self.assertEqual(seconds_until_next_8am(before_8), 1800.0)

        after_8 = datetime(2026, 12, 17, 9, 0, 0, tzinfo=tz)
        self.assertEqual(seconds_until_next_8am(after_8), 23 * 3600.0)

    def test_notifies_via_bark_only_once_when_newer_version_found(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            version_file = Path(directory) / "VERSION"
            version_file.write_text("1.1.1\n", encoding="utf-8")
            settings = SettingsStore(Path(directory) / "settings.json")
            settings.update({
                "bark_enabled": True,
                "bark_api_key": "test-bark-key",
                "common_update_check_enabled": True,
            })
            messages = []
            checker = UpdateCheckerService(
                settings,
                record_info=lambda **kwargs: messages.append(kwargs),
                version_file=version_file,
            )

            with patch.object(checker, "_fetch_remote_version", return_value="1.1.2"), \
                patch("webapp.update_checker.send_bark_notification") as bark_mock:
                first = checker.check_once()
                second = checker.check_once()

            self.assertTrue(first["has_update"])
            self.assertTrue(first["notified"])
            self.assertTrue(second["has_update"])
            self.assertFalse(second["notified"])
            bark_mock.assert_called_once()
            self.assertEqual(len(messages), 1)

    def test_no_notification_when_up_to_date(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            version_file = Path(directory) / "VERSION"
            version_file.write_text("1.1.1\n", encoding="utf-8")
            settings = SettingsStore(Path(directory) / "settings.json")
            settings.update({
                "bark_enabled": True,
                "bark_api_key": "test-bark-key",
            })
            checker = UpdateCheckerService(settings, version_file=version_file)
            with patch.object(checker, "_fetch_remote_version", return_value="1.1.1"), \
                patch("webapp.update_checker.send_bark_notification") as bark_mock:
                res = checker.check_once()

            self.assertFalse(res["has_update"])
            self.assertFalse(res["notified"])
            bark_mock.assert_not_called()
