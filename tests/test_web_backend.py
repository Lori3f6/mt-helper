"""Tests for the standalone web service backend without network access."""

from __future__ import annotations

import os
import stat
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from pathlib import Path

from webapp.backend import MTeamClient, SettingsStore, format_bytes, format_discount, make_torrent_name
from webapp.brush import BrushService, BrushStateStore, parse_rss_items
from webapp.server import redact_diagnostics


class WebBackendTests(unittest.TestCase):
    def test_settings_mask_secrets_and_preserve_blank_updates(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "settings.json"
            store = SettingsStore(path)
            public = store.update({
                "qbit_url": "http://qbit.test:8080",
                "qbit_username": "test-user",
                "qbit_password": "test-password",
                "mt_api_key": "test-api-key",
            })

            self.assertNotIn("qbit_password", public)
            self.assertNotIn("mt_api_key", public)
            self.assertTrue(public["secret_status"]["qbit_password"])
            self.assertTrue(public["secret_status"]["mt_api_key"])
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

            values = store.resolve_request({"qbit_password": ""})
            self.assertEqual(values["qbit_password"], "test-password")

            store.update({"clear_secrets": ["qbit_password"]})
            self.assertFalse(store.public()["secret_status"]["qbit_password"])

    def test_display_helpers(self) -> None:
        self.assertEqual(format_bytes(1024 * 1024), "1.00 MB")
        self.assertEqual(format_discount("FREE_2X"), "2X 免费")
        self.assertIn("[123]", make_torrent_name("123", {"name": "Example Title"}, "刷流"))

    def test_brush_state_tracks_qbit_hash_and_removes_deleted_task(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = BrushStateStore(Path(directory) / "brush.sqlite3")
            store.record_added(
                mteam_id="123",
                qbit_hash="ABC123",
                name="[123][刷流][Example]",
                category="刷流",
                size_bytes=1024,
                discount="FREE",
            )

            hashes = store.reconcile([{
                "hash": "abc123",
                "name": "[123][刷流][Example]",
                "category": "archive",
                "state": "uploading",
                "progress": 1,
            }])
            self.assertEqual(hashes, {"abc123"})
            self.assertEqual(store.rows()[0]["category"], "archive")

            store.reconcile([])
            self.assertEqual(store.count(), 0)

    def test_brush_state_removes_metrics_when_task_is_deleted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = BrushStateStore(Path(directory) / "brush.sqlite3")
            store.record_added(
                mteam_id="123",
                qbit_hash="ABC123",
                name="[123][刷流][Example]",
                category="刷流",
                size_bytes=1024,
                discount="FREE",
            )
            store.record_metric({
                "hash": "ABC123",
                "progress": 0.5,
                "completed": 100,
                "uploaded": 200,
                "dlspeed": 0,
                "upspeed": 0,
                "state": "stalledDL",
            })

            self.assertEqual(len(store.metrics("abc123")), 1)
            store.reconcile([])
            self.assertEqual(store.metrics("abc123"), [])

    def test_stall_dl_cooldown_is_saved_by_mteam_id(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = BrushStateStore(Path(directory) / "brush.sqlite3")

            store.record_stall_dl_deletion("123", 6, now_unix=1000)

            self.assertTrue(store.is_in_cooldown("123", now_unix=1000 + 5 * 3600))
            self.assertFalse(store.is_in_cooldown("123", now_unix=1000 + 6 * 3600))
            self.assertEqual(store.purge_expired_cooldowns(now_unix=1000 + 6 * 3600), 1)

    def test_stall_dl_deletion_records_cooldown_before_removing_active_task(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            old_database_path = os.environ.get("WEB_BRUSH_DATABASE_PATH")
            os.environ["WEB_BRUSH_DATABASE_PATH"] = str(Path(directory) / "brush.sqlite3")
            try:
                settings = SettingsStore(Path(directory) / "settings.json")
                settings.update({
                    "qbit_username": "user",
                    "qbit_password": "password",
                    "brush_retention_stall_dl_minutes": 2,
                    "brush_retention_stall_dl_cooldown_hours": 6,
                    "brush_incomplete_timeout_same_as_free_time": False,
                    "brush_incomplete_timeout_hours": 0,
                })
                service = BrushService(settings)
                service.state.record_added(
                    mteam_id="123",
                    qbit_hash="BRUSH123",
                    name="[123][刷流][Example]",
                    category="刷流",
                    size_bytes=1024,
                    discount="FREE",
                )
                now = time.time()
                brush_task = {
                    "hash": "BRUSH123",
                    "name": "[123][刷流][Example]",
                    "progress": 0.5,
                    "state": "stalledDL",
                    "dlspeed": 0,
                    "completed": 100,
                    "uploaded": 200,
                }
                history = [
                    {"observed_unix": now, "progress": 0.5, "download_speed": 0, "downloaded_bytes": 100, "state": "stalledDL"},
                    {"observed_unix": now - 120, "progress": 0.5, "download_speed": 0, "downloaded_bytes": 100, "state": "stalledDL"},
                    {"observed_unix": now - 240, "progress": 0.5, "download_speed": 0, "downloaded_bytes": 100, "state": "stalledDL"},
                ]
                qbit = Mock()
                qbit.tasks.return_value = [brush_task]

                with patch("webapp.brush.QBitClient", return_value=qbit), \
                    patch.object(service.state, "record_metric"), \
                    patch.object(service.state, "metrics", return_value=history):
                    result = service._check_retention(settings.load())

                self.assertEqual(result["deleted"], 1)
                self.assertEqual(service.state.count(), 0)
                self.assertTrue(service.state.is_in_cooldown("123"))
                qbit.delete.assert_called_once_with("BRUSH123", delete_files=True)
            finally:
                if old_database_path is None:
                    os.environ.pop("WEB_BRUSH_DATABASE_PATH", None)
                else:
                    os.environ["WEB_BRUSH_DATABASE_PATH"] = old_database_path

    def test_brush_logs_record_cycles_events_and_support_pagination(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = BrushStateStore(Path(directory) / "brush.sqlite3")
            run_id = store.start_brush_run(now_unix=1000)
            store.record_log_event(
                "added",
                run_id=run_id,
                mteam_id="123",
                name="[123][刷流][Example]",
                size_bytes=1024,
                discount="FREE_2X",
                occurred_unix=1001,
            )
            store.finish_brush_run(
                run_id,
                status="success",
                message="本轮添加 1 个刷流任务",
                added_count=1,
                now_unix=1002,
            )
            store.record_log_event(
                "deleted",
                source="保种检查",
                mteam_id="456",
                name="[456][刷流][Stalled]",
                reason="stallDL 已持续 2.0 分钟",
                occurred_unix=1003,
            )

            first_page = store.logs(0, page=1, page_size=2)
            second_page = store.logs(0, page=2, page_size=2)

            self.assertEqual(first_page["total"], 3)
            self.assertEqual(first_page["total_pages"], 2)
            self.assertEqual(first_page["items"][0]["event_type"], "deleted")
            self.assertEqual(first_page["items"][1]["event_type"], "added")
            self.assertEqual(second_page["items"][0]["event_type"], "cycle")
            self.assertEqual(store.purge_logs(1, now_unix=86400 + 1004), 3)

    def test_brush_cycle_logs_without_changes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            old_database_path = os.environ.get("WEB_BRUSH_DATABASE_PATH")
            os.environ["WEB_BRUSH_DATABASE_PATH"] = str(Path(directory) / "brush.sqlite3")
            try:
                settings = SettingsStore(Path(directory) / "settings.json")
                settings.update({
                    "qbit_username": "user",
                    "qbit_password": "password",
                    "mt_api_key": "api-key",
                    "mt_rss_url_brush": "https://mteam.test/rss",
                    "brush_torrent_dir": directory,
                    "brush_api_request_delay_min": 0,
                    "brush_api_request_delay_max": 0,
                })
                service = BrushService(settings)
                qbit = Mock()
                qbit.tasks.return_value = []
                qbit.free_space.return_value = 10**12
                mt = Mock()
                mt.session.request.return_value = (200, "<rss><channel /></rss>")

                with patch("webapp.brush.QBitClient", return_value=qbit), \
                    patch("webapp.brush.MTeamClient", return_value=mt):
                    result = service._execute_cycle()

                self.assertEqual(result["added"], 0)
                logs = service.state.logs(0)["items"]
                self.assertEqual(len(logs), 1)
                self.assertEqual(logs[0]["event_type"], "cycle")
                self.assertEqual(logs[0]["status"], "success")
                self.assertEqual(logs[0]["added_count"], 0)
            finally:
                if old_database_path is None:
                    os.environ.pop("WEB_BRUSH_DATABASE_PATH", None)
                else:
                    os.environ["WEB_BRUSH_DATABASE_PATH"] = old_database_path

    def test_brush_creation_prioritizes_two_x_free(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            old_database_path = os.environ.get("WEB_BRUSH_DATABASE_PATH")
            os.environ["WEB_BRUSH_DATABASE_PATH"] = str(Path(directory) / "brush.sqlite3")
            try:
                settings = SettingsStore(Path(directory) / "settings.json")
                settings.update({
                    "qbit_username": "user",
                    "qbit_password": "password",
                    "mt_api_key": "api-key",
                    "mt_rss_url_brush": "https://mteam.test/rss",
                    "brush_torrent_dir": directory,
                    "brush_api_request_delay_min": 0,
                    "brush_api_request_delay_max": 0,
                    "brush_disk_space_limit_gb": 0,
                })
                service = BrushService(settings)
                qbit = Mock()
                qbit.free_space.return_value = 10**12
                qbit.tasks.side_effect = [
                    [],
                    [{"hash": "HASH2", "name": "[2][刷流][Two-X]"}],
                    [
                        {"hash": "HASH2", "name": "[2][刷流][Two-X]"},
                        {"hash": "HASH1", "name": "[1][刷流][Free]"},
                    ],
                ]
                qbit.add_torrent_file.return_value = "OK."
                mt = Mock()
                mt.session.request.return_value = (200, "rss")
                mt.detail.side_effect = [
                    {
                        "name": "Free",
                        "size": 1024**3,
                        "status": {"discount": "FREE", "seeders": 1, "leechers": 1},
                    },
                    {
                        "name": "Two-X",
                        "size": 1024**3,
                        "status": {"discount": "FREE_2X", "seeders": 1, "leechers": 1},
                    },
                ]
                mt.download_url.side_effect = ["url-2", "url-1"]
                rss_items = [
                    {"id": "1", "publish_time": None, "size": -1},
                    {"id": "2", "publish_time": None, "size": -1},
                ]

                with patch("webapp.brush.QBitClient", return_value=qbit), \
                    patch("webapp.brush.MTeamClient", return_value=mt), \
                    patch("webapp.brush.parse_rss_items", return_value=rss_items), \
                    patch.object(service, "_download_torrent", return_value=Path(directory) / "test.torrent"):
                    result = service._execute_cycle()

                self.assertEqual(result["added"], 2)
                added_names = [call.args[3] for call in qbit.add_torrent_file.call_args_list]
                self.assertEqual(added_names, ["[2][刷流][Two-X]", "[1][刷流][Free]"])
                self.assertEqual(mt.detail.call_args_list[0].args[0], "1")
                self.assertEqual(mt.detail.call_args_list[1].args[0], "2")
            finally:
                if old_database_path is None:
                    os.environ.pop("WEB_BRUSH_DATABASE_PATH", None)
                else:
                    os.environ["WEB_BRUSH_DATABASE_PATH"] = old_database_path

    def test_retention_only_deletes_tasks_registered_as_brush_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            old_database_path = os.environ.get("WEB_BRUSH_DATABASE_PATH")
            os.environ["WEB_BRUSH_DATABASE_PATH"] = str(Path(directory) / "brush.sqlite3")
            try:
                settings = SettingsStore(Path(directory) / "settings.json")
                settings.update({"qbit_username": "user", "qbit_password": "password"})
                service = BrushService(settings)
                service.state.record_added(
                    mteam_id="123",
                    qbit_hash="BRUSH123",
                    name="[123][刷流][Example]",
                    category="刷流",
                    size_bytes=1024,
                    discount="FREE",
                )
                now = time.time()
                brush_task = {
                    "hash": "BRUSH123",
                    "name": "[123][刷流][Example]",
                    "progress": 0.5,
                    "added_on": now - 9 * 3600,
                    "state": "downloading",
                    "dlspeed": 1024,
                    "completed": 100,
                    "uploaded": 200,
                }
                other_task = {
                    "hash": "OTHER123",
                    "name": "[123][手动添加][Example]",
                    "progress": 0.5,
                    "added_on": now - 9 * 3600,
                    "state": "downloading",
                    "dlspeed": 1024,
                    "completed": 100,
                    "uploaded": 200,
                }
                qbit = Mock()
                qbit.tasks.return_value = [brush_task, other_task]

                with patch("webapp.brush.QBitClient", return_value=qbit):
                    result = service._check_retention(settings.load())

                self.assertEqual(result["deleted"], 1)
                qbit.delete.assert_called_once_with("BRUSH123", delete_files=True)
            finally:
                if old_database_path is None:
                    os.environ.pop("WEB_BRUSH_DATABASE_PATH", None)
                else:
                    os.environ["WEB_BRUSH_DATABASE_PATH"] = old_database_path

    def test_incomplete_timeout_deletes_even_with_download_speed(self) -> None:
        now = time.time()
        reason = BrushService._retention_reason(
            {
                "progress": 0.5,
                "added_on": now - 9 * 3600,
                "state": "downloading",
            },
            {"added_at": ""},
            [{
                "observed_unix": now,
                "progress": 0.5,
                "download_speed": 1024,
                "downloaded_bytes": 100,
                "state": "downloading",
            }],
            {
                "brush_seed_free_time_hours": 8,
                "brush_incomplete_timeout_same_as_free_time": True,
                "brush_incomplete_timeout_hours": 2,
                "brush_retention_stall_dl_minutes": 0,
                "brush_retention_min_seeding_hours": 0,
                "brush_retention_downloaders_to_seeders_ratio": 0,
                "brush_retention_upload_gb_per_hour": 0,
            },
            now,
        )

        self.assertIn("未完成时间", reason)

    def test_stalled_download_uses_continuous_metric_history(self) -> None:
        now = 1000.0
        history = [
            {"observed_unix": 1000, "progress": 0.5, "download_speed": 0, "downloaded_bytes": 100, "state": "stalledDL"},
            {"observed_unix": 940, "progress": 0.5, "download_speed": 0, "downloaded_bytes": 100, "state": "stalledDL"},
            {"observed_unix": 880, "progress": 0.5, "download_speed": 0, "downloaded_bytes": 100, "state": "stalledDL"},
        ]
        reason = BrushService._retention_reason(
            {"progress": 0.5, "added_on": 900, "state": "stalledDL"},
            {"added_at": ""},
            history,
            {
                "brush_seed_free_time_hours": 0,
                "brush_incomplete_timeout_same_as_free_time": True,
                "brush_incomplete_timeout_hours": 0,
                "brush_retention_stall_dl_minutes": 2,
                "brush_retention_min_seeding_hours": 0,
                "brush_retention_downloaders_to_seeders_ratio": 0,
                "brush_retention_upload_gb_per_hour": 0,
            },
            now,
        )

        self.assertIn("stallDL", reason)

    def test_brush_rss_parser_extracts_id_date_and_size(self) -> None:
        items = parse_rss_items("""
          <rss><channel><item>
            <title>[电影] Example</title>
            <link>https://example.test/detail/456</link>
            <pubDate>Wed, 16 Sep 2026 00:00:00 +0800</pubDate>
            <enclosure length="2048" />
          </item></channel></rss>
        """)
        self.assertEqual(items[0]["id"], "456")
        self.assertEqual(items[0]["size"], 2048)

    def test_mteam_detail_uses_form_parameters(self) -> None:
        client = MTeamClient({"mt_host": "https://mteam.test", "mt_api_key": "test-key"})
        client.session.request = Mock(return_value=(200, '{"message":"SUCCESS","data":{"name":"Example","size":1}}'))

        details = client.detail("789")

        self.assertEqual(details["name"], "Example")
        request_kwargs = client.session.request.call_args.kwargs
        self.assertEqual(request_kwargs["form"], {"id": "789"})
        self.assertIsNone(request_kwargs["json_body"])

    def test_mteam_active_examinations_normalize_response(self) -> None:
        client = MTeamClient({"mt_host": "https://mteam.test", "mt_api_key": "test-key"})
        client.session.request = Mock(return_value=(200, """{
            "message": "SUCCESS",
            "data": [{
                "id": "52832",
                "title": "新人考核",
                "descr": "请完成考核目标",
                "status": "ONGOING",
                "startDate": "2026-09-15 22:36:20",
                "endDate": "2026-10-13 22:36:20",
                "uploadTarget": "32212254720",
                "downloadTarget": "16106127360",
                "bonusTarget": "6000",
                "uploaed": "32812084202",
                "downloaed": "0",
                "bonuses": "54.9"
            }]
        }"""))

        examinations = client.active_examinations()

        self.assertEqual(examinations[0]["title"], "新人考核")
        self.assertEqual(examinations[0]["upload_target"], 32212254720)
        self.assertEqual(examinations[0]["uploaded"], 32812084202)
        self.assertEqual(examinations[0]["bonuses"], 54.9)
        request_kwargs = client.session.request.call_args.kwargs
        self.assertEqual(request_kwargs["json_body"], {})
        self.assertEqual(request_kwargs["headers"]["Origin"], "https://kp.m-team.cc")
        self.assertEqual(
            client.session.request.call_args.args[1],
            "https://mteam.test/api/examine/getMyActiveList",
        )

    def test_mteam_account_info_combines_profile_and_activity(self) -> None:
        client = MTeamClient({"mt_host": "https://mteam.test", "mt_api_key": "test-key"})
        client.session.request = Mock(side_effect=[
            (200, """{
                "message": "SUCCESS",
                "data": {"memberCount": {
                    "bonus": "54.9",
                    "uploaded": "32812084202",
                    "downloaded": "0",
                    "shareRate": "0.0"
                }, "username": "test-user"}
            }"""),
            (200, '{"message":"SUCCESS","data":{"seeder":"12","leecher":"8"}}'),
        ])

        account = client.account_info()

        self.assertEqual(account["username"], "test-user")
        self.assertEqual(account["bonus"], 54.9)
        self.assertEqual(account["share_rate"], "inf")
        self.assertEqual(account["uploaded"], 32812084202)
        self.assertEqual(account["downloading"], 8)
        self.assertEqual(client.session.request.call_count, 2)

    def test_diagnostics_redact_credentials_and_signed_rss_values(self) -> None:
        diagnostics = redact_diagnostics(
            "password=secret api-key=private sign=signed-value&tkeys=private&uid=123"
        )

        self.assertNotIn("secret", diagnostics)
        self.assertNotIn("private", diagnostics)
        self.assertNotIn("signed-value", diagnostics)
        self.assertIn("password=[REDACTED]", diagnostics)

    def test_exception_diagnostics_includes_trigger_time(self) -> None:
        from webapp.diagnostics import exception_diagnostics

        diagnostics = exception_diagnostics(ValueError("bad input"))

        self.assertRegex(diagnostics["error_at"], r"^\d{4}-\d{2}-\d{2}T")


if __name__ == "__main__":
    unittest.main()
