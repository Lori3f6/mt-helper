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
    def test_start_during_disabled_scheduler_snapshot_does_not_cancel_the_new_cycle(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = SettingsStore(Path(directory) / "settings.json")
            settings.update({"brush_enabled": False})
            service = BrushService(settings)
            disabled_snapshot = threading.Event()
            release_snapshot = threading.Event()
            cycle_started = threading.Event()
            original_load = settings.load

            def load():
                values = original_load()
                if threading.current_thread() is service._thread and not disabled_snapshot.is_set():
                    disabled_snapshot.set()
                    if not release_snapshot.wait(2):
                        raise AssertionError("start did not release the old settings snapshot")
                return values

            def cycle():
                service.runtime._check_stopped()
                cycle_started.set()
                return {"added": 0, "message": "test cycle"}

            with patch.object(settings, "load", side_effect=load), \
                    patch.object(service, "_configuration_complete", return_value=True), \
                    patch.object(service, "_execute_cycle", side_effect=cycle):
                service._thread = threading.Thread(target=service._run_loop, daemon=True)
                service._thread.start()
                try:
                    self.assertTrue(disabled_snapshot.wait(2))
                    service.set_enabled(True)
                    release_snapshot.set()
                    self.assertTrue(cycle_started.wait(2), "the old disabled snapshot cancelled Start")
                finally:
                    release_snapshot.set()
                    service.stop()

    def test_retention_and_discount_status_do_not_replace_last_brush_cycle_times(self):
        with tempfile.TemporaryDirectory() as directory:
            service = BrushService(SettingsStore(Path(directory) / "settings.json"))
            with patch("webapp.brushing.runtime.utc_now", side_effect=["cycle-start", "cycle-finish"]), \
                    patch.object(service, "_execute_cycle", return_value={"added": 0, "message": "cycle done"}):
                service.trigger()
            with patch.object(service, "_retention_configured", return_value=True), \
                    patch.object(service, "_check_retention", return_value={"message": "retention done"}):
                service._run_background_retention(service.settings.load())
            service._record_background_error(RuntimeError("discount failed"), activity="discount", record_message=False)
            status = service.status()
            self.assertEqual(status["last_cycle_started"], "cycle-start")
            self.assertEqual(status["last_cycle_finished"], "cycle-finish")
            self.assertNotEqual(status["last_finished"], "cycle-finish")
            self.assertFalse(status["cycle_running"])
            self.assertFalse(status["retention_running"])

    def test_start_while_enabled_runs_immediately_instead_of_waiting_for_interval(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = SettingsStore(Path(directory) / "settings.json")
            settings.update({"brush_enabled": True, "brush_interval_seconds": 3600})
            service = BrushService(settings)
            first_cycle = threading.Event()
            next_cycle = threading.Event()
            calls = []

            def cycle():
                calls.append(True)
                (first_cycle if len(calls) == 1 else next_cycle).set()
                return {"added": 0, "message": "test cycle"}

            with patch.object(service, "_configuration_complete", return_value=True), \
                    patch.object(service, "missing_required_configuration", return_value=[]), \
                    patch.object(service, "_qbit_client", return_value=Mock()), \
                    patch.object(service, "_execute_cycle", side_effect=cycle):
                service._thread = threading.Thread(target=service._run_loop, daemon=True)
                service._thread.start()
                try:
                    self.assertTrue(first_cycle.wait(2))
                    service.start_brush()
                    self.assertTrue(next_cycle.wait(2), "start waited for the one-hour interval")
                finally:
                    service.stop()
                self.assertFalse(service._thread.is_alive())

    def test_restart_does_not_revive_the_cancelled_cycle(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = SettingsStore(Path(directory) / "settings.json")
            service = BrushService(settings)
            with service._http_cancellation_scope():
                service.set_enabled(False)
                service.set_enabled(True)
                with self.assertRaises(BrushStopped):
                    service.runtime._delay(0, 0)

    def test_disabled_retention_does_not_launch_more_brush_requests(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = SettingsStore(Path(directory) / "settings.json")
            settings.update({"brush_enabled": False, "mt_api_key": "test-key"})
            service = BrushService(settings)
            with patch.object(service, "_sync_only") as sync, \
                    patch.object(service, "_run_background_retention") as retention, \
                    patch.object(service._retention_wake, "wait", side_effect=lambda _: service._stop.set()):
                service._retention_loop()
            sync.assert_not_called()
            retention.assert_not_called()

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
