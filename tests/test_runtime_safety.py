"""Runtime ownership and settings durability across independent consumers."""
import concurrent.futures
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from webapp.errors import WebAppError
from webapp.process_lock import ProcessLease
from webapp.settings import SettingsStore


class RuntimeSafetyTests(unittest.TestCase):
    def test_second_process_cannot_own_the_same_state_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.sqlite3"
            code = "from webapp.process_lock import ProcessLease; import sys; lease=ProcessLease(sys.argv[1]); lease.__enter__(); lease.__exit__()"
            with ProcessLease(path):
                result = subprocess.run([sys.executable, "-c", code, str(path)], capture_output=True, timeout=10)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("已有服务运行", result.stderr.decode())
            result = subprocess.run([sys.executable, "-c", code, str(path)], capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr.decode())

    def test_corrupt_settings_are_preserved_and_not_replaced_by_defaults(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            path.write_text("{broken", encoding="utf-8")
            with self.assertRaises(WebAppError):
                SettingsStore(path).update({"brush_enabled": False})
            self.assertEqual(path.read_text(), "{broken")

    def test_concurrent_updates_do_not_lose_unrelated_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            updates = [{"brush_enabled": False}, {"magic_enabled": False}, {"qbit_username": "test"}, {"web_host": "127.0.0.1"}]
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(lambda update: SettingsStore(path).update(update), updates))
            saved = json.loads(path.read_text())
            site_settings = saved["site_configs"]["mteam-default"]["settings"]
            for update in updates:
                for key, value in update.items():
                    # v1 persists site-specific fields inside the default site.
                    self.assertEqual(saved[key] if key in saved else site_settings[key], value)

    def test_settings_cache_tracks_atomic_external_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            first, second = SettingsStore(path), SettingsStore(path)
            first.update({"brush_enabled": False})
            self.assertFalse(first.load()["brush_enabled"])
            second.update({"brush_enabled": True})
            self.assertTrue(first.load()["brush_enabled"])
