"""M-Team site isolation and shared brush space limits."""

from __future__ import annotations

import sqlite3
import tempfile
import threading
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
from webapp.storage.brush import BrushStateStore
from webapp.storage.database import Database
from webapp.storage.messages import MessageStore


class SiteFoundationTests(unittest.TestCase):
    def test_last_cycle_times_restore_per_site_after_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = SettingsStore(Path(directory) / "settings.json")
            backend = WebBackend(settings)
            other = backend.create_site({"adapter_type": "generic", "name": "Other PT"})
            for state, started, finished in (
                (backend.brush.state, 1000, 1030),
                (backend.site_brushes[other["site_id"]].state, 2000, 2040),
            ):
                run_id = state.start_brush_run(now_unix=started)
                state.finish_brush_run(run_id, status="success", message="done", now_unix=finished)
                state.record_log_event("retention", occurred_unix=finished + 100)
                state.record_log_event("sync", occurred_unix=finished + 200)
            # A foreign site's later cycle must not be attributed to M-Team.
            foreign = BrushStateStore(database=backend.database, site_id="foreign-site")
            foreign_run = foreign.start_brush_run(now_unix=3000)
            foreign.finish_brush_run(foreign_run, status="success", message="foreign", now_unix=3050)
            restarted = WebBackend(SettingsStore(settings.path))
            sites = restarted.brush_status()["sites"]
            self.assertEqual([site["last_cycle_started"] for site in sites], [
                datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="seconds")
                for value in (1000, 2000)
            ])
            self.assertEqual([site["last_cycle_finished"] for site in sites], [
                datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="seconds")
                for value in (1030, 2040)
            ])
            self.assertTrue(all(not site["running"] for site in sites))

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

    def test_global_start_requests_an_immediate_cycle_and_stop_cancels_every_site(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = WebBackend(SettingsStore(Path(directory) / "settings.json"))
            backend.settings.update({
                "mt_api_key": "test-key", "mt_rss_url_brush": "https://example.test/rss",
            })
            other = backend.create_site({
                "adapter_type": "generic", "name": "Other PT",
                "settings": {"rss_url": "https://example.test/other-rss"},
            })
            service = backend.site_brushes[other["site_id"]]
            with patch.object(backend.brush, "_qbit_client", return_value=Mock()), \
                    patch.object(service, "_qbit_client", return_value=Mock()):
                self.assertTrue(backend.start_brush()["enabled"])
            self.assertTrue(backend.brush._run_requested.is_set())
            self.assertTrue(service._run_requested.is_set())
            self.assertTrue(backend.brush_status()["global_enabled"])
            with backend.brush._http_cancellation_scope() as default_token, \
                    service._http_cancellation_scope() as other_token:
                self.assertFalse(backend.stop_brush()["enabled"])
                self.assertTrue(default_token.cancelled)
                self.assertTrue(other_token.cancelled)
            status = backend.brush_status()
            self.assertFalse(status["global_enabled"])
            self.assertTrue(all(not site["enabled"] for site in status["sites"]))
            self.assertFalse(backend.brush._run_requested.is_set())
            self.assertFalse(service._run_requested.is_set())

    def test_global_start_still_starts_configured_sites_when_one_is_not_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = WebBackend(SettingsStore(Path(directory) / "settings.json"))
            other = backend.create_site({
                "adapter_type": "generic", "name": "Other PT",
                "settings": {"rss_url": "https://example.test/rss"},
            })
            service = backend.site_brushes[other["site_id"]]
            with patch.object(service, "_qbit_client", return_value=Mock()):
                result = backend.start_brush()
            self.assertTrue(service.status()["enabled"])
            self.assertFalse(backend.brush.status()["enabled"])
            self.assertEqual(result["sites"], ["Other PT"])
            self.assertEqual(len(result["errors"]), 1)

    def test_global_start_continues_after_an_unexpected_site_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = WebBackend(SettingsStore(Path(directory) / "settings.json"))
            other = backend.create_site({
                "adapter_type": "generic", "name": "Other PT",
                "settings": {"rss_url": "https://example.test/rss"},
            })
            service = backend.site_brushes[other["site_id"]]
            backend.brush.set_enabled(False)
            with patch.object(backend.brush, "start_brush", side_effect=OSError("site storage unavailable")), \
                    patch.object(service, "_qbit_client", return_value=Mock()):
                result = backend.start_brush()
            self.assertTrue(service.status()["enabled"])
            self.assertTrue(service._run_requested.is_set())
            self.assertEqual(result["sites"], ["Other PT"])
            self.assertEqual(result["errors"], ["M-Team：site storage unavailable"])
            self.assertIn("未启动：M-Team", result["message"])

    def test_global_stop_persists_every_switch_once_despite_invalid_site_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = SettingsStore(Path(directory) / "settings.json")
            backend = WebBackend(settings)
            other = backend.create_site({
                "adapter_type": "generic", "name": "Other PT",
                "settings": {"rss_url": "https://example.test/rss", "enabled": True},
            })
            extra = backend.create_site({"adapter_type": "mteams", "name": "Second M-Team"})
            backend.site_brushes[extra["site_id"]].set_enabled(True)
            # Imported or manually edited configurations can predate validation.
            values = settings.load()
            values["site_configs"]["mteam-default"]["settings"]["brush_min_torrent_size_gb"] = 999999
            values["site_configs"][other["site_id"]]["settings"]["rss_url"] = "invalid://rss"
            settings._save(values)
            with patch.object(settings, "_save", wraps=settings._save) as save:
                result = backend.stop_brush()
            self.assertFalse(result["enabled"])
            self.assertEqual(save.call_count, 1)
            reloaded = SettingsStore(settings.path).load()
            self.assertFalse(reloaded["brush_enabled"])
            self.assertFalse(reloaded["site_configs"][other["site_id"]]["settings"]["enabled"])
            self.assertFalse(reloaded["site_configs"][extra["site_id"]]["settings"]["brush_enabled"])
            self.assertTrue(all(service._cycle_stop.is_set() for service in [backend.brush, *backend.site_brushes.values()]))

    def test_global_stop_cancels_every_request_when_settings_cannot_be_saved(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = WebBackend(SettingsStore(Path(directory) / "settings.json"))
            other = backend.create_site({
                "adapter_type": "generic", "name": "Other PT",
                "settings": {"rss_url": "https://example.test/rss", "enabled": True},
            })
            service = backend.site_brushes[other["site_id"]]
            with backend.brush._http_cancellation_scope() as first, service._http_cancellation_scope() as second, \
                    patch.object(backend.settings, "_save", side_effect=OSError("read-only settings file")):
                with self.assertRaises(WebAppError) as raised:
                    backend.stop_brush()
                self.assertEqual(raised.exception.status, 500)
                self.assertIn("停止状态保存失败", raised.exception.message)
                self.assertTrue(first.cancelled)
                self.assertTrue(second.cancelled)
            self.assertTrue(backend.brush._cycle_stop.is_set())
            self.assertTrue(service._cycle_stop.is_set())

    def test_global_stop_ends_running_cycles_for_all_sites(self):
        with tempfile.TemporaryDirectory() as directory:
            backend = WebBackend(SettingsStore(Path(directory) / "settings.json"))
            other = backend.create_site({
                "adapter_type": "generic", "name": "Other PT",
                "settings": {"rss_url": "https://example.test/rss"},
            })
            services = [backend.brush, backend.site_brushes[other["site_id"]]]
            ready = [threading.Event() for _ in services]
            threads = []

            def work(service, event):
                with service._http_cancellation_scope():
                    event.set()
                    service.runtime._delay(30, 30)
                return {"added": 0, "message": "finished"}

            with patch.object(services[0], "_execute_cycle", side_effect=lambda: work(services[0], ready[0])), \
                    patch.object(services[1], "_execute_cycle", side_effect=lambda: work(services[1], ready[1])):
                try:
                    for service in services:
                        service.set_enabled(True)
                        thread = threading.Thread(target=service._run_background_cycle, daemon=True)
                        threads.append(thread)
                        thread.start()
                    self.assertTrue(all(event.wait(2) for event in ready))
                    self.assertTrue(all(service.status()["running"] for service in services))
                    backend.stop_brush()
                    for thread in threads:
                        thread.join(1)
                    self.assertTrue(all(not thread.is_alive() for thread in threads))
                    self.assertTrue(all(not service.status()["running"] for service in services))
                finally:
                    backend.stop_brush()
                    for thread in threads:
                        thread.join(1)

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
        self.assertTrue(any("免费结束时间未知" in reason for reason in decision.reasons))
        self.assertTrue(any("下载比例不足" in reason for reason in decision.reasons))
        self.assertIn("下载/做种 0.000", decision.summary)

        details["status"]["discount"] = "NORMAL"
        decision = MTEAM_SITE.evaluate_candidate(
            MTEAM_SITE.normalize_candidate("123", details), values, datetime.now(timezone.utc)
        )
        self.assertIn("非免费", decision.reasons)
        self.assertIn(("free_status", "非免费"), decision.cacheable_reasons)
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
