"""Regression tests for background brush lock ownership."""

from __future__ import annotations

import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from webapp.backend import SettingsStore
from webapp.brush import BrushService, BrushStopped
from webapp.drivers import MTeamsDriver


class BrushLockTests(unittest.TestCase):
    def test_stop_brush_cancels_active_http_scope(self) -> None:
        previous_database_path = os.environ.get("WEB_BRUSH_DATABASE_PATH")
        with tempfile.TemporaryDirectory() as directory:
            os.environ["WEB_BRUSH_DATABASE_PATH"] = str(Path(directory) / "state.sqlite3")
            try:
                settings = SettingsStore(Path(directory) / "settings.json")
                settings.update({"brush_enabled": True})
                service = BrushService(settings)

                with service._http_cancellation_scope() as cancellation:
                    result = service.set_enabled(False)
                    self.assertFalse(result["enabled"])
                    self.assertTrue(cancellation.cancelled)
                    with self.assertRaises(BrushStopped):
                        cancellation.raise_if_cancelled()
            finally:
                if previous_database_path is None:
                    os.environ.pop("WEB_BRUSH_DATABASE_PATH", None)
                else:
                    os.environ["WEB_BRUSH_DATABASE_PATH"] = previous_database_path

    def test_stop_during_rss_read_skips_later_brush_actions(self) -> None:
        previous_database_path = os.environ.get("WEB_BRUSH_DATABASE_PATH")
        with tempfile.TemporaryDirectory() as directory:
            os.environ["WEB_BRUSH_DATABASE_PATH"] = str(Path(directory) / "state.sqlite3")
            try:
                settings = SettingsStore(Path(directory) / "settings.json")
                settings.update({
                    "brush_enabled": True,
                    "qbit_url": "http://qbit.test",
                    "qbit_username": "user",
                    "qbit_password": "password",
                    "mt_host": "https://mteam.test",
                    "mt_api_key": "api-key",
                    "mt_rss_url_brush": "https://mteam.test/rss",
                    "common_api_delay_min_seconds": 0,
                    "common_api_delay_max_seconds": 0,
                })
                service = BrushService(settings)
                qbit = Mock()
                qbit.tasks.return_value = []
                qbit.free_space.return_value = 100 * 1024 ** 3
                read_started = threading.Event()
                socket_shutdown = threading.Event()
                cycle_errors: list[Exception] = []

                class FakeSocket:
                    @staticmethod
                    def shutdown(_how: int) -> None:
                        socket_shutdown.set()

                class FakeRawStream:
                    _sock = FakeSocket()

                class FakeStream:
                    raw = FakeRawStream()

                class HangingResponse:
                    status = 200
                    fp = FakeStream()

                    def __enter__(self) -> "HangingResponse":
                        return self

                    def __exit__(self, *_args: object) -> None:
                        return None

                    def read(self) -> bytes:
                        read_started.set()
                        if not socket_shutdown.wait(5):
                            raise AssertionError("stop did not interrupt the RSS read")
                        raise OSError("socket shut down")

                class FakeOpener:
                    @staticmethod
                    def open(_request: object, timeout: int) -> HangingResponse:
                        return HangingResponse()

                def create_mteam(values: dict[str, object], cancellation: object) -> MTeamsDriver:
                    driver = MTeamsDriver(values, cancellation=cancellation)
                    driver.session.opener = FakeOpener()
                    return driver

                def run_cycle() -> None:
                    try:
                        service._execute_cycle()
                    except Exception as exc:
                        cycle_errors.append(exc)

                with patch("webapp.brush.QBitClient", return_value=qbit), \
                    patch("webapp.brush.MTeamClient", side_effect=create_mteam), \
                    patch.object(MTeamsDriver, "throttle"):
                    cycle_thread = threading.Thread(target=run_cycle, daemon=True)
                    cycle_thread.start()
                    self.assertTrue(read_started.wait(2), "RSS response read did not start")
                    service.set_enabled(False)
                    cycle_thread.join(1)

                self.assertFalse(cycle_thread.is_alive(), "brush cycle remained blocked after Stop Brush")
                self.assertTrue(cycle_errors)
                self.assertIsInstance(cycle_errors[0], BrushStopped)
                qbit.add_torrent_file.assert_not_called()
                qbit.delete.assert_not_called()
            finally:
                if previous_database_path is None:
                    os.environ.pop("WEB_BRUSH_DATABASE_PATH", None)
                else:
                    os.environ["WEB_BRUSH_DATABASE_PATH"] = previous_database_path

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
