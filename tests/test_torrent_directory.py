"""Native temporary cache fallback and configuration reporting."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from webapp.brushing.cycle import BrushCycle
from webapp.errors import WebAppError
from webapp.settings import SettingsStore
from webapp.sites.settings_view import SiteSettingsView
from webapp.torrent_directory import TorrentDirectory


class TorrentDirectoryTests(unittest.TestCase):
    def test_writable_directory_is_created_and_atomically_used(self):
        with tempfile.TemporaryDirectory() as root:
            target = Path(root) / "nested" / "torrents"
            directory = TorrentDirectory()
            saved = directory.write(target, "test.torrent", b"torrent bytes")
            self.assertEqual(saved, target.resolve() / "test.torrent")
            self.assertEqual(saved.read_bytes(), b"torrent bytes")
            self.assertFalse(directory.status(str(target))["fallback"])
            self.assertEqual(list(target.resolve().iterdir()), [saved])

    def test_unwritable_directory_uses_native_temp_and_preserves_settings(self):
        with tempfile.TemporaryDirectory() as root, patch.object(tempfile, "tempdir", root):
            configured = Path(root) / "blocked"
            configured.write_text("not a directory")
            settings = SettingsStore(Path(root) / "settings.json")
            response = settings.update({"common_torrent_dir": str(configured)})
            status = response["torrent_directory_status"]
            self.assertTrue(status["fallback"])
            self.assertTrue(status["available"])
            self.assertEqual(Path(status["effective_path"]).parent, Path(root))
            self.assertIn("系统临时目录", status["warning"])
            self.assertIn(status["effective_path"], status["warning"])
            saved = settings.torrent_directory.write(configured, "test.torrent", b"data")
            self.assertEqual(saved.read_bytes(), b"data")
            persisted = json.loads(settings.path.read_text())
            self.assertEqual(persisted["common_torrent_dir"], str(configured))
            self.assertNotIn("torrent_directory_status", persisted)
            self.assertIs(SiteSettingsView(settings, "mteam-default").torrent_directory, settings.torrent_directory)

    def test_permissions_changing_after_probe_falls_back_on_actual_write(self):
        with tempfile.TemporaryDirectory() as root, patch.object(tempfile, "tempdir", root):
            configured = Path(root) / "configured"
            directory = TorrentDirectory()
            self.assertFalse(directory.status(str(configured))["fallback"])
            original_write = directory._write
            def write(target, filename, content):
                if target == configured.resolve():
                    raise PermissionError("read-only mount")
                return original_write(target, filename, content)
            with patch.object(directory, "_write", side_effect=write):
                saved = directory.write(configured, "test.torrent", b"bytes")
            self.assertNotEqual(saved.parent.resolve(), configured.resolve())
            self.assertEqual(saved.read_bytes(), b"bytes")
            self.assertTrue(directory.status(str(configured))["fallback"])

    def test_directory_recovery_returns_to_configured_path(self):
        with tempfile.TemporaryDirectory() as root, patch.object(tempfile, "tempdir", root):
            configured = Path(root) / "blocked"
            configured.write_text("blocked")
            directory = TorrentDirectory()
            self.assertTrue(directory.status(str(configured))["fallback"])
            configured.unlink()
            status = directory.status(str(configured), force=True)
            self.assertFalse(status["fallback"])
            self.assertEqual(status["warning"], "")
            self.assertEqual(directory.write(configured, "test.torrent", b"data").parent, configured.resolve())

    def test_removed_temporary_cache_is_recreated(self):
        with tempfile.TemporaryDirectory() as root, patch.object(tempfile, "tempdir", root):
            configured = Path(root) / "blocked"
            configured.write_text("blocked")
            directory = TorrentDirectory()
            temporary = Path(directory.status(str(configured))["effective_path"])
            temporary.rmdir()
            saved = directory.write(configured, "test.torrent", b"data")
            self.assertTrue(saved.is_file())
            self.assertNotEqual(saved.parent, temporary)

    def test_both_directories_unwritable_reports_clear_error(self):
        directory = TorrentDirectory()
        with patch.object(directory, "_probe", side_effect=PermissionError("access denied")), \
                patch("webapp.torrent_directory.tempfile.mkdtemp", side_effect=PermissionError("temp denied")):
            status = directory.status("unwritable")
            self.assertFalse(status["available"])
            self.assertIn("均不可写", status["warning"])
            with self.assertRaises(WebAppError):
                directory.write("unwritable", "test.torrent", b"data")

    def test_download_handles_long_unicode_and_windows_reserved_names(self):
        with tempfile.TemporaryDirectory() as root:
            site = Mock()
            site.download_torrent.return_value = b"downloaded torrent"
            for name in ["电影" * 100, "CON", "nul.txt", "bad/name:\x00*"]:
                saved = BrushCycle._download_torrent(site, "https://example.test/torrent", Path(root), name)
                self.assertEqual(saved.read_bytes(), b"downloaded torrent")
                self.assertLessEqual(len(saved.name.encode("utf-8")), 190)
                self.assertNotIn(saved.stem.upper().split(".")[0], {"CON", "NUL"})

    def test_download_succeeds_with_unwritable_configured_cache(self):
        with tempfile.TemporaryDirectory() as root, patch.object(tempfile, "tempdir", root):
            configured = Path(root) / "blocked"
            configured.write_text("blocked")
            site = Mock()
            site.download_torrent.return_value = b"downloaded torrent"
            directory = TorrentDirectory()
            saved = BrushCycle._download_torrent(site, "https://example.test/torrent", configured, "torrent", directory=directory)
            self.assertEqual(saved.read_bytes(), b"downloaded torrent")
            self.assertEqual(str(saved.parent), directory.status(str(configured))["effective_path"])
