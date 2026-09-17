"""Regression tests for background brush lock ownership."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from webapp.backend import SettingsStore
from webapp.brush import BrushService


class BrushLockTests(unittest.TestCase):
    def test_background_cycle_releases_the_lock_it_acquired(self) -> None:
        previous_database_path = os.environ.get("WEB_BRUSH_DATABASE_PATH")
        with tempfile.TemporaryDirectory() as directory:
            os.environ["WEB_BRUSH_DATABASE_PATH"] = str(Path(directory) / "state.sqlite3")
            try:
                settings = SettingsStore(Path(directory) / "settings.json")
                settings.update({"brush_enabled": True})
                service = BrushService(settings)

                with patch.object(service, "_execute_cycle", side_effect=RuntimeError("test failure")):
                    service._run_background_cycle()

                self.assertTrue(service._run_lock.acquire(blocking=False))
                service._run_lock.release()
            finally:
                if previous_database_path is None:
                    os.environ.pop("WEB_BRUSH_DATABASE_PATH", None)
                else:
                    os.environ["WEB_BRUSH_DATABASE_PATH"] = previous_database_path
