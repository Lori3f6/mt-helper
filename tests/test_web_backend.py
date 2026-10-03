"""Tests for the standalone web service backend without network access."""

from __future__ import annotations

import os
import stat
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from pathlib import Path
from datetime import datetime, timezone

from webapp.backend import (
    ApiError,
    DEFAULT_DATA_PATH,
    MTeamClient,
    SettingsStore,
    WebBackend,
    WebAppError,
    default_brush_torrent_dir,
    format_bytes,
    format_discount,
    is_qbit_configured,
    make_torrent_name,
)
from webapp.drivers.mteams import MTeamsDriver
from webapp.brush import BrushService, BrushStateStore, parse_rss_items
from webapp.brush_score import (
    EFFICIENCY_SCALE,
    efficiency_reference,
    efficiency_score,
    rate,
    size_factor,
    swarm_counts,
    torrent_efficiency,
)
from webapp.server import redact_diagnostics


class BrushScoreTests(unittest.TestCase):
    def test_no_leechers_scores_zero(self) -> None:
        self.assertEqual(rate(seeders=1, leechers=0, discount="FREE", size_bytes=1024 ** 3), 0.0)

    def test_seeder_tiers(self) -> None:
        ten_gib = 10 * 1024 ** 3
        self.assertEqual(rate(1, 10, "FREE", ten_gib), 120.0)
        self.assertEqual(rate(3, 10, "FREE", ten_gib), 80.0)
        self.assertEqual(rate(4, 10, "FREE", ten_gib), 40.0)

    def test_two_x_free_doubles_the_score(self) -> None:
        twenty_gib = 20 * 1024 ** 3
        self.assertEqual(rate(1, 10, "FREE", twenty_gib), 60.0)
        self.assertEqual(rate(1, 10, "FREE_2X", twenty_gib), 120.0)
        self.assertEqual(rate(1, 10, "_2X_FREE", twenty_gib), 120.0)

    def test_size_factor_favours_smaller_torrents(self) -> None:
        self.assertEqual(size_factor(500 * 1024 ** 2, 5), 3.0)
        self.assertEqual(size_factor(5 * 1024 ** 3, 5), 2.0)
        self.assertEqual(size_factor(15 * 1024 ** 3, 5), 1.0)
        self.assertEqual(size_factor(30 * 1024 ** 3, 5), 0.5)
        self.assertEqual(size_factor(80 * 1024 ** 3, 5), 0.1)

    def test_huge_torrents_need_leechers_to_qualify(self) -> None:
        huge = 200 * 1024 ** 3
        self.assertEqual(size_factor(huge, 99), 0.0)
        self.assertEqual(size_factor(huge, 100), 10.0)
        self.assertEqual(size_factor(huge, 500), 50.0)
        self.assertEqual(size_factor(huge, 1000), 100.0)

    def test_small_torrent_does_not_outrank_large_high_demand_one(self) -> None:
        # ≤1 GiB 档从 ptool 的 ×10 降到 ×3，就是为了保住这个顺序。
        small = rate(1, 20, "FREE", 500 * 1024 ** 2)
        large = rate(5, 400, "FREE", 20 * 1024 ** 3)
        self.assertLess(small, large)

    def test_unknown_discount_is_not_scored_as_zero(self) -> None:
        twenty_gib = 20 * 1024 ** 3
        self.assertEqual(rate(5, 10, "", twenty_gib), 20.0)
        self.assertEqual(rate(5, 10, None, twenty_gib), 20.0)

    def test_missing_size_does_not_zero_the_score(self) -> None:
        self.assertEqual(rate(5, 10, "FREE", None), 20.0)
        self.assertEqual(rate(5, 10, "FREE", 0), 20.0)

    def test_swarm_counts_use_swarm_totals(self) -> None:
        # num_seeds/num_leechs 只是已连接的对端数，做种中的任务常常是 0，不能用来评分。
        self.assertEqual(
            swarm_counts({"num_complete": 414, "num_incomplete": 19, "num_seeds": 0, "num_leechs": 0}),
            (414, 19),
        )

    def test_swarm_counts_returns_none_when_incomplete(self) -> None:
        self.assertIsNone(swarm_counts({"num_complete": 414}))
        self.assertIsNone(swarm_counts({"num_incomplete": 19}))
        self.assertIsNone(swarm_counts({}))
        self.assertIsNone(swarm_counts({"num_complete": "x", "num_incomplete": 1}))

    def test_torrent_efficiency_is_upload_per_byte_of_disk(self) -> None:
        gib = 1024 ** 3
        # 每小时上传 512 MB，占用 2 GB 磁盘 -> 每小时每字节产出 0.25 字节
        self.assertAlmostEqual(torrent_efficiency(512 * 1024 ** 2, 2 * gib), 512 * 1024 ** 2 / (2 * gib))
        # 拿不到实测速率就没有效率可言
        self.assertIsNone(torrent_efficiency(None, gib))
        # 体积为 0 时按 1 字节兜底，避免除零
        self.assertEqual(torrent_efficiency(1024, 0), 1024.0)

    def test_efficiency_reference_uses_the_median_not_the_max(self) -> None:
        # 实测里最高值能到第二名的十几倍，用最大值当基准会让其余任务全体被压得很低
        values = [1000.0, 0.4, 0.3, 0.2, 0.1]
        self.assertEqual(efficiency_reference(values, 3), 0.3)
        self.assertNotEqual(efficiency_reference(values, 3), max(values))

    def test_efficiency_reference_ignores_tasks_producing_nothing(self) -> None:
        # 没有产出的任务不参与定标，否则空闲任务多时中位数会被拖到 0
        self.assertEqual(efficiency_reference([0.0, None, 4.0, 6.0], 2), 5.0)

    def test_efficiency_reference_needs_enough_samples(self) -> None:
        self.assertIsNone(efficiency_reference([1.0, 2.0], 3))
        self.assertIsNone(efficiency_reference([0.0, None], 1))
        self.assertIsNone(efficiency_reference([], 1))

    def test_efficiency_score_anchors_at_the_reference(self) -> None:
        reference = 0.25
        # 效率等于参照值 -> EFFICIENCY_SCALE 分，两倍 -> 两倍分
        self.assertEqual(efficiency_score(512 * 1024 ** 2, 2 * 1024 ** 3, reference), EFFICIENCY_SCALE)
        self.assertEqual(efficiency_score(1024 * 1024 ** 2, 2 * 1024 ** 3, reference), EFFICIENCY_SCALE * 2)
        self.assertEqual(efficiency_score(256 * 1024 ** 2, 2 * 1024 ** 3, reference), EFFICIENCY_SCALE / 2)

    def test_efficiency_score_returns_none_without_data(self) -> None:
        gib = 1024 ** 3
        # 没有实测数据、没有参照值、参照值为 0 都按「无从判断」处理
        self.assertIsNone(efficiency_score(None, gib, 0.5))
        self.assertIsNone(efficiency_score(1024, gib, None))
        self.assertIsNone(efficiency_score(1024, gib, 0))

    def test_swarm_counts_treats_all_zero_as_missing_data(self) -> None:
        # 刚加入、tracker 还没回报的任务会两个都是 0，不能当成「没有下载者」。
        self.assertIsNone(swarm_counts({"num_complete": 0, "num_incomplete": 0}))
        self.assertEqual(swarm_counts({"num_complete": 320, "num_incomplete": 0}), (320, 0))


class WebBackendTests(unittest.TestCase):
    def test_qbit_authentication_settings_are_optional(self) -> None:
        self.assertFalse(is_qbit_configured({"qbit_url": ""}))
        self.assertTrue(is_qbit_configured({"qbit_url": "http://qbit.test"}))
        self.assertTrue(is_qbit_configured({"qbit_url": "http://qbit.test", "qbit_api_key": "key"}))
        self.assertTrue(is_qbit_configured({"qbit_url": "http://qbit.test", "qbit_username": "user"}))
        self.assertTrue(is_qbit_configured({"qbit_url": "http://qbit.test", "qbit_password": "password"}))

    def test_default_torrent_file_directory_is_under_app_data(self) -> None:
        with patch.dict(os.environ, {"BRUSH_TORRENT_DIR": ""}):
            self.assertEqual(
                Path(default_brush_torrent_dir()),
                DEFAULT_DATA_PATH / "torrent-files",
            )

    def test_web_host_is_saved_and_newlines_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = SettingsStore(Path(directory) / "settings.json")
            store.update({"web_host": "127.0.0.1"})
            self.assertEqual(store.load()["web_host"], "127.0.0.1")
            with self.assertRaises(WebAppError):
                store.update({"web_host": "127.0.0.1\n--bad"})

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

    def test_task_view_returns_raw_traffic_values(self) -> None:
        view = WebBackend._task_view({
            "hash": "ABC",
            "name": "example",
            "state": "downloading",
            "progress": 0.5,
            "size": 2048,
            "dlspeed": 1024,
            "upspeed": 512,
            "uploaded": 4096,
            "downloaded": 8192,
        })

        self.assertEqual(view["dlspeed"], 1024)
        self.assertEqual(view["upspeed"], 512)
        self.assertEqual(view["uploaded"], 4096)
        self.assertEqual(view["downloaded"], 8192)
        for key in ("dlspeed", "upspeed", "uploaded", "downloaded"):
            self.assertIsInstance(view[key], int)
        self.assertNotIn("download_speed", view)
        self.assertNotIn("upload_speed", view)

    def test_task_view_defaults_missing_traffic_values_to_zero(self) -> None:
        view = WebBackend._task_view({"hash": "ABC", "dlspeed": None, "uploaded": "not-a-number"})

        self.assertEqual(view["dlspeed"], 0)
        self.assertEqual(view["upspeed"], 0)
        self.assertEqual(view["uploaded"], 0)
        self.assertEqual(view["downloaded"], 0)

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

            store.record_deletion_cooldown("123", 6, now_unix=1000)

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
                mt.list_candidates.return_value = []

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

    def test_brush_reserves_space_for_unfinished_torrents(self) -> None:
        """可用空间要先扣掉未完成刷流任务还需占用的字节。

        只比较当前剩余的话每轮都能通过，会一批批加到把保留空间吃穿。
        """
        gib = 1024 ** 3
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
                    "brush_api_request_delay_min": 0,
                    "brush_api_request_delay_max": 0,
                    "brush_disk_space_limit_gb": 32,
                })
                service = BrushService(settings)
                service.state.record_added(
                    mteam_id="1",
                    qbit_hash="H1",
                    name="[1][刷流][Example]",
                    category="刷流",
                    size_bytes=60 * gib,
                    discount="FREE",
                )
                qbit = Mock()
                # 剩余 40 GB 高于 32 GB 的保留线，但有个 60 GB 的刷流任务还差 30 GB 没下完
                qbit.free_space.return_value = 40 * gib
                qbit.tasks.return_value = [{
                    "hash": "H1",
                    "name": "[1][刷流][Example]",
                    "progress": 0.5,
                    "size": 60 * gib,
                    "amount_left": 30 * gib,
                }]

                with patch("webapp.brush.QBitClient", return_value=qbit):
                    result = service._execute_cycle()

                self.assertEqual(result["added"], 0)
                self.assertIn("已达到设定的空间上限", result["message"])
                # 40 GB 剩余 - 30 GB 在途 = 10 GB，已经低于保留线
                self.assertIn("10.00 GB", result["message"])

                # 同一个任务下载完之后，在途占用归零，闸门放行
                qbit.tasks.return_value = [{
                    "hash": "H1",
                    "name": "[1][刷流][Example]",
                    "progress": 1.0,
                    "size": 60 * gib,
                    "amount_left": 0,
                }]
                mt = Mock()
                mt.list_candidates.return_value = []
                with patch("webapp.brush.QBitClient", return_value=qbit), \
                    patch("webapp.brush.MTeamClient", return_value=mt), \
                    patch("webapp.sites.mteam_rss.parse_rss_items", return_value=[]):
                    passed = service._execute_cycle()

                self.assertEqual(passed["message"], "站点中没有可处理的种子")
            finally:
                if old_database_path is None:
                    os.environ.pop("WEB_BRUSH_DATABASE_PATH", None)
                else:
                    os.environ["WEB_BRUSH_DATABASE_PATH"] = old_database_path

    def test_brush_creation_follows_rss_order(self) -> None:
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
                mt.list_candidates.return_value = []
                mt.get_torrent.side_effect = [
                    MTeamsDriver.normalize_torrent("1", {
                        "name": "Free",
                        "createdDate": datetime.now(timezone.utc).isoformat(),
                        "size": 1024**3,
                        "status": {"discount": "FREE", "seeders": 1, "leechers": 1, "discountPermanent": True},
                    }),
                    MTeamsDriver.normalize_torrent("2", {
                        "name": "Two-X",
                        "createdDate": datetime.now(timezone.utc).isoformat(),
                        "size": 1024**3,
                        "status": {"discount": "FREE_2X", "seeders": 1, "leechers": 1, "discountPermanent": True},
                    }),
                ]
                mt.download_url.side_effect = ["url-2", "url-1"]
                rss_items = [
                    {"id": "1", "publish_time": None, "size": -1},
                    {"id": "2", "publish_time": None, "size": -1},
                ]

                mt.list_candidates.return_value = rss_items
                (Path(directory) / "test.torrent").write_bytes(b"d4:infod6:lengthi1073741824eee")
                with patch("webapp.brush.QBitClient", return_value=qbit), \
                    patch("webapp.brush.MTeamClient", return_value=mt), \
                    patch.object(service.cycle, "_download_torrent", return_value=Path(directory) / "test.torrent"):
                    result = service._execute_cycle()

                self.assertEqual(result["added"], 2)
                added_names = [call.args[3] for call in qbit.add_torrent_file.call_args_list]
                self.assertEqual(added_names, ["[1][刷流][Free]", "[2][刷流][Two-X]"])
                self.assertEqual(mt.get_torrent.call_args_list[0].args[0], "1")
                self.assertEqual(mt.get_torrent.call_args_list[1].args[0], "2")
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
                "brush_retention_upload_mb_per_hour": 0,
            },
            now,
        )

        self.assertIn("未完成时间", reason)

    def test_retention_ratio_uses_swarm_totals_not_connected_peers(self) -> None:
        now = 10000.0
        values = {
            "brush_seed_free_time_hours": 0,
            "brush_incomplete_timeout_same_as_free_time": True,
            "brush_incomplete_timeout_hours": 0,
            "brush_retention_stall_dl_minutes": 0,
            "brush_retention_min_seeding_hours": 0,
            "brush_retention_downloaders_to_seeders_ratio": 0.5,
            "brush_retention_upload_mb_per_hour": 0,
            "brush_score_min": 0,
        }
        # 本地一个对端都没连上，但 swarm 里下载者远多于做种者：不该删。
        # 按已连接数算会是 0/1 = 0，低于阈值而被误删。
        healthy = {
            "progress": 1.0, "state": "uploading",
            "num_seeds": 0, "num_leechs": 0,
            "num_complete": 10, "num_incomplete": 100,
        }
        self.assertEqual(BrushService._retention_reason(healthy, {"added_at": ""}, [], values, now), "")

        # 本地连着一堆对端（99/99），但 swarm 里几乎没人下载：该删。
        crowded = {
            "progress": 1.0, "state": "uploading",
            "num_seeds": 99, "num_leechs": 99,
            "num_complete": 100, "num_incomplete": 1,
        }
        reason = BrushService._retention_reason(crowded, {"added_at": ""}, [], values, now)
        self.assertIn("Tracker 下载 1 人 / 做种 100 人", reason)

        # swarm 数据还没回报：不删。
        unknown = {"progress": 1.0, "state": "uploading", "num_seeds": 1, "num_leechs": 5}
        self.assertEqual(BrushService._retention_reason(unknown, {"added_at": ""}, [], values, now), "")

    def test_task_score_is_driven_by_measured_efficiency(self) -> None:
        """存量分由实测效率决定，不再挂在 swarm 预测分上。

        这是这次重新设计的核心：两个任务的 swarm 表现一样，但实测产出差很多时，
        分数必须跟着实测走。旧设计里实测只是一个乘数，基础分的差距乘不回来。
        """
        small = {"hash": "A", "size": 2 * 1024 ** 3, "num_complete": 100, "num_incomplete": 50}
        large = {"hash": "B", "size": 20 * 1024 ** 3, "num_complete": 100, "num_incomplete": 50}
        reference = 0.25

        # 同样每小时上传 512 MB，小的占用磁盘少，效率高，分数就该高
        small_score = BrushService._task_score(small, None, 512 * 1024 ** 2, reference)
        large_score = BrushService._task_score(large, None, 512 * 1024 ** 2, reference)
        self.assertGreater(small_score, large_score)

        # 完全不产出的任务是 0 分，不产出就等于没有价值
        self.assertEqual(BrushService._task_score(small, None, 0, reference), 0.0)

    def test_task_score_returns_none_when_it_cannot_judge(self) -> None:
        task = {"hash": "A", "size": 2 * 1024 ** 3}
        # 历史不足一小时（拿不到速率）或参照值不足时不给分数，
        # 调用方据此既不淘汰也不显示数字
        self.assertIsNone(BrushService._task_score(task, None, None, 0.25))
        self.assertIsNone(BrushService._task_score(task, None, 1024, None))

    def test_task_score_prefers_the_recorded_size(self) -> None:
        # 体积取加种时记录的，qBittorrent 任务里的 size 可能因为选择性下载而偏小
        task = {"hash": "A", "size": 1024}
        record = {"size_bytes": 2 * 1024 ** 3}
        self.assertEqual(
            BrushService._task_score(task, record, 512 * 1024 ** 2, 0.25),
            efficiency_score(512 * 1024 ** 2, 2 * 1024 ** 3, 0.25),
        )

    def test_low_score_seconds_requires_an_unbroken_run(self) -> None:
        now = 10000.0
        history = [
            {"observed_unix": now, "score": 5.0},
            {"observed_unix": now - 60, "score": 4.0},
            {"observed_unix": now - 120, "score": 6.0},
            {"observed_unix": now - 180, "score": 90.0},
        ]
        self.assertEqual(BrushService._low_score_seconds(history, 10.0), 120.0)

    def test_low_score_seconds_stops_at_latest_high_score(self) -> None:
        history = [{"observed_unix": 1000.0, "score": 50.0}, {"observed_unix": 900.0, "score": 1.0}]
        self.assertEqual(BrushService._low_score_seconds(history, 10.0), 0.0)

    def test_low_score_seconds_breaks_on_sampling_gap(self) -> None:
        history = [{"observed_unix": 1000.0, "score": 1.0}, {"observed_unix": 600.0, "score": 1.0}]
        self.assertEqual(BrushService._low_score_seconds(history, 10.0), 0.0)

    def test_low_score_seconds_treats_missing_score_as_a_break(self) -> None:
        history = [{"observed_unix": 1000.0, "score": 1.0}, {"observed_unix": 940.0, "score": None}]
        self.assertEqual(BrushService._low_score_seconds(history, 10.0), 0.0)

    def test_low_score_seconds_is_zero_without_history(self) -> None:
        self.assertEqual(BrushService._low_score_seconds([], 10.0), 0.0)

    def test_low_score_becomes_a_retention_reason_after_the_window(self) -> None:
        now = 10000.0
        history = [
            {"observed_unix": now - offset, "score": 1.0, "progress": 1.0, "state": "uploading"}
            for offset in range(0, 1861, 60)
        ]
        reason = BrushService._retention_reason(
            {"progress": 1.0, "state": "uploading"},
            {"added_at": ""},
            history,
            {
                "brush_seed_free_time_hours": 0,
                "brush_incomplete_timeout_same_as_free_time": True,
                "brush_incomplete_timeout_hours": 0,
                "brush_retention_stall_dl_minutes": 0,
                "brush_retention_min_seeding_hours": 0,
                "brush_retention_downloaders_to_seeders_ratio": 0,
                "brush_retention_upload_mb_per_hour": 0,
                "brush_score_min": 10,
                "brush_score_min_minutes": 30,
            },
            now,
        )
        self.assertTrue(reason.startswith("预计收益分 "))

    def test_low_score_is_ignored_before_the_window_elapses(self) -> None:
        now = 10000.0
        history = [
            {"observed_unix": now - offset, "score": 1.0, "progress": 1.0, "state": "uploading"}
            for offset in (0, 60, 120)
        ]
        reason = BrushService._retention_reason(
            {"progress": 1.0, "state": "uploading"},
            {"added_at": ""},
            history,
            {
                "brush_seed_free_time_hours": 0,
                "brush_incomplete_timeout_same_as_free_time": True,
                "brush_incomplete_timeout_hours": 0,
                "brush_retention_stall_dl_minutes": 0,
                "brush_retention_min_seeding_hours": 0,
                "brush_retention_downloaders_to_seeders_ratio": 0,
                "brush_retention_upload_mb_per_hour": 0,
                "brush_score_min": 10,
                "brush_score_min_minutes": 30,
            },
            now,
        )
        self.assertEqual(reason, "")

    def test_score_deletions_are_capped_per_retention_cycle(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            old_database_path = os.environ.get("WEB_BRUSH_DATABASE_PATH")
            os.environ["WEB_BRUSH_DATABASE_PATH"] = str(Path(directory) / "brush.sqlite3")
            try:
                settings = SettingsStore(Path(directory) / "settings.json")
                settings.update({
                    "qbit_username": "user",
                    "qbit_password": "password",
                    "brush_score_min": 10,
                    "brush_score_min_minutes": 30,
                    "brush_max_score_deletes_per_cycle": 2,
                    "common_stall_dl_timeout_minutes": 0,
                    "brush_retention_stall_dl_minutes": 0,
                    "brush_retention_downloaders_to_seeders_ratio": 0.0,
                    "brush_retention_upload_mb_per_hour": 0.0,
                })
                service = BrushService(settings)
                tasks = []
                for index in range(3):
                    mteam_id = str(1000 + index)
                    qbit_hash = f"HASH{index}"
                    service.state.record_added(
                        mteam_id=mteam_id,
                        qbit_hash=qbit_hash,
                        name=f"[{mteam_id}][刷流][Example]",
                        category="刷流",
                        size_bytes=1024 ** 3,
                        discount="FREE",
                    )
                    tasks.append({
                        "hash": qbit_hash,
                        "name": f"[{mteam_id}][刷流][Example]",
                        "category": "刷流",
                        "progress": 1.0,
                        "state": "uploading",
                        "size": 1024 ** 3,
                        "seeding_time": 10 * 3600,
                        "uploaded": 1024,
                        "completed": 1024 ** 3,
                        # swarm 里没有下载者 -> 收益分 0，低于阈值
                        "num_complete": 50,
                        "num_incomplete": 0,
                    })
                base = time.time()
                records = {str(row["qbit_hash"]): row for row in service.state.rows()}
                # 铺一段连续的低分采样历史，跨度要超过 brush_score_min_minutes
                for offset in range(60, 1861, 60):
                    with patch("webapp.brush.time.time", return_value=base - offset):
                        for task in tasks:
                            service.state.record_metric(
                                task, records[str(task["hash"])], score=1.0
                            )

                qbit = Mock()
                qbit.tasks.return_value = tasks
                # 这个用例只验证每轮删除上限，分数固定成低分，不牵扯效率分的算法
                with patch("webapp.brush.QBitClient", return_value=qbit), \
                    patch("webapp.brush.time.time", return_value=base), \
                    patch.object(BrushService, "_task_score", staticmethod(lambda *a, **k: 1.0)):
                    result = service._check_retention(settings.load())

                self.assertEqual(result["deleted"], 2)
                self.assertEqual(qbit.delete.call_count, 2)
            finally:
                if old_database_path is None:
                    os.environ.pop("WEB_BRUSH_DATABASE_PATH", None)
                else:
                    os.environ["WEB_BRUSH_DATABASE_PATH"] = old_database_path

    def test_not_free_reason_covers_expiry_missing_and_permanent_free(self) -> None:
        now = 10000.0
        self.assertEqual(
            BrushService._not_free_reason({"discount": "FREE", "discount_end_unix": 9000}, now),
            "未完成且非免费：免费期已结束",
        )
        # 还没到期
        self.assertEqual(
            BrushService._not_free_reason({"discount": "FREE", "discount_end_unix": 11000}, now), ""
        )
        # NULL 表示还没回填，不能当依据
        self.assertEqual(BrushService._not_free_reason({"discount": "FREE"}, now), "")
        # 0 表示免费且不会到期
        self.assertEqual(
            BrushService._not_free_reason({"discount": "FREE", "discount_end_unix": 0}, now), ""
        )
        # 优惠档位已经不是免费
        self.assertIn(
            "当前优惠为",
            BrushService._not_free_reason({"discount": "PERCENT_50", "discount_end_unix": 0}, now),
        )

    def test_incomplete_torrent_losing_free_discount_is_deleted(self) -> None:
        now = 10000.0
        values = {
            "brush_seed_free_time_hours": 0,
            "brush_incomplete_timeout_same_as_free_time": True,
            "brush_incomplete_timeout_hours": 0,
            "brush_retention_stall_dl_minutes": 0,
            "brush_retention_min_seeding_hours": 0,
            "brush_retention_downloaders_to_seeders_ratio": 0,
            "brush_retention_upload_mb_per_hour": 0,
            "brush_score_min": 0,
            "brush_delete_unfinished_not_free": True,
        }
        record = {"added_at": "", "discount": "FREE", "discount_end_unix": 9000}

        reason = BrushService._retention_reason(
            {"progress": 0.4, "state": "downloading"}, record, [], values, now
        )
        self.assertTrue(reason.startswith("未完成且非免费"))

        # 关掉开关后这条规则不生效
        off = dict(values, brush_delete_unfinished_not_free=False)
        self.assertEqual(
            BrushService._retention_reason({"progress": 0.4, "state": "downloading"}, record, [], off, now),
            "",
        )

        # 已经下载完的任务不走这条规则
        self.assertEqual(
            BrushService._retention_reason(
                {"progress": 1.0, "state": "uploading", "num_complete": 10, "num_incomplete": 5},
                {"added_at": "", "discount": "PERMANENT", "discount_end_unix": 0},
                [],
                values,
                now,
            ),
            "",
        )

    def test_upload_increment_is_configured_in_mb_and_compared_in_bytes(self) -> None:
        now = 10000.0
        # 最近一小时上传了 512 MiB
        history = [
            {"observed_unix": now, "uploaded_bytes": 512 * 1024 ** 2, "progress": 1.0, "state": "uploading"},
            {"observed_unix": now - 3600, "uploaded_bytes": 0, "progress": 1.0, "state": "uploading"},
        ]
        base = {
            "brush_seed_free_time_hours": 0,
            "brush_incomplete_timeout_same_as_free_time": True,
            "brush_incomplete_timeout_hours": 0,
            "brush_retention_stall_dl_minutes": 0,
            "brush_retention_min_seeding_hours": 0,
            "brush_retention_downloaders_to_seeders_ratio": 0,
            "brush_score_min": 0,
        }
        task = {"progress": 1.0, "state": "uploading"}

        # 阈值 600 MB 高于实际的 512 MB 增量 -> 删
        reason = BrushService._retention_reason(
            task, {"added_at": ""}, history,
            dict(base, brush_retention_upload_mb_per_hour=600), now,
        )
        self.assertIn("最近一小时上传增量", reason)
        # 原因里用与页面一致的单位展示，而不是 GB
        self.assertIn("512.00 MB", reason)
        self.assertIn("600.00 MB", reason)

        # 阈值 400 MB 低于实际增量 -> 保留
        self.assertEqual(
            BrushService._retention_reason(
                task, {"added_at": ""}, history,
                dict(base, brush_retention_upload_mb_per_hour=400), now,
            ),
            "",
        )

    def test_task_view_reports_discount_state(self) -> None:
        now = time.time()
        active = WebBackend._task_view(
            {"hash": "H", "name": "n"},
            True,
            {"discount": "FREE_2X", "discount_end_unix": now + 3600},
        )
        self.assertEqual(active["discount_display"], "2X 免费")
        self.assertFalse(active["discount_expired"])

        expired = WebBackend._task_view(
            {"hash": "H", "name": "n"},
            True,
            {"discount": "FREE", "discount_end_unix": now - 1},
        )
        self.assertEqual(expired["discount_display"], "免费")
        self.assertTrue(expired["discount_expired"])

        plain = WebBackend._task_view({"hash": "H", "name": "n"})
        self.assertEqual(plain["discount_display"], "")
        self.assertFalse(plain["discount_expired"])

    def test_task_view_reports_magic_discount_state_from_iso_time(self) -> None:
        expired = WebBackend._task_view(
            {"hash": "H", "name": "n"},
            record={"discount": "FREE", "free_end_at": "2020-01-01T00:00:00+00:00"},
            is_magic=True,
        )
        self.assertTrue(expired["discount_expired"])

    def test_task_view_shows_the_stored_efficiency_score(self) -> None:
        task = {"hash": "H", "name": "n", "size": 20 * 1024 ** 3}
        # 保种周期写下的实测效率分就是列表展示的值
        self.assertEqual(WebBackend._task_view(task, True, {"score": 42.5})["score"], 42.5)
        # 还没算过、或不是刷流任务时留空：候选用的 swarm 预测分是另一个刻度
        self.assertIsNone(WebBackend._task_view(task, True, {})["score"])
        self.assertIsNone(WebBackend._task_view(task)["score"])

    def test_task_view_includes_replacement_relation_for_magic_task(self) -> None:
        view = WebBackend._task_view(
            {"hash": "NEW", "name": "new"},
            record={"local_a": 2.0},
            is_magic=True,
            replacement={
                "replacement_id": 4,
                "old_hash": "OLD",
                "new_hash": "NEW",
                "old_mteam_id": "101",
                "new_mteam_id": "202",
                "status": "pending_validation",
                "failure_reason": "",
                "old_local_a": 0.5,
                "new_local_a": 1.5,
                "verified_old_local_a": None,
                "verified_new_local_a": None,
                "delta_b_formula": 0.2,
                "density_gain_ratio": 0.3,
                "old_size_bytes": 10,
                "new_size_bytes": 12,
                "validation_success_count": 0,
            },
        )

        self.assertEqual(view["replacement_role"], "new")
        self.assertEqual(view["replacement_peer_mteam_id"], "101")
        self.assertEqual(view["replacement_size_delta_bytes"], 2)
        self.assertEqual(view["replacement_status"], "pending_validation")
        self.assertEqual(view["replacement_old_local_a"], 0.5)
        self.assertEqual(view["replacement_new_local_a"], 1.5)

    def test_space_budget_requires_both_limits(self) -> None:
        gib = 1024 ** 3
        only_max = {"brush_max_space_gb": 100}
        self.assertFalse(BrushService._over_space_budget(50 * gib, 10 * gib, only_max))
        self.assertTrue(BrushService._over_space_budget(101 * gib, 10 * gib, only_max))

        only_free = {"brush_disk_space_limit_gb": 20}
        self.assertFalse(BrushService._over_space_budget(999 * gib, 20 * gib, only_free))
        self.assertTrue(BrushService._over_space_budget(0, 19 * gib, only_free))

        # 两个都设时是合取关系，任何一条越线都算越线
        both = {"brush_max_space_gb": 100, "brush_disk_space_limit_gb": 20}
        self.assertFalse(BrushService._over_space_budget(50 * gib, 30 * gib, both))
        self.assertTrue(BrushService._over_space_budget(101 * gib, 30 * gib, both))
        self.assertTrue(BrushService._over_space_budget(50 * gib, 19 * gib, both))

        # 两个都为 0 表示不限制
        self.assertFalse(BrushService._over_space_budget(10 ** 15, 0, {}))

    def test_space_budget_counts_the_torrent_about_to_be_added(self) -> None:
        gib = 1024 ** 3
        values = {"brush_max_space_gb": 100, "brush_disk_space_limit_gb": 20}
        # 已有 90，再加 20 就越过 100 的占用上限
        self.assertTrue(BrushService._over_space_budget(90 * gib, 50 * gib, values, extra=20 * gib))
        # 剩余 25 减掉要加的 10 只剩 15，低于最低剩余 20
        self.assertTrue(BrushService._over_space_budget(0, 25 * gib, values, extra=10 * gib))
        self.assertFalse(BrushService._over_space_budget(0, 50 * gib, values, extra=10 * gib))

    def test_brush_max_space_caps_total_footprint_not_downloaded_bytes(self) -> None:
        """占用上限按种子总大小算。

        只下了 10% 的任务也要按完整大小计入，否则可以先批量加进来、慢慢下载来绕过上限。
        """
        gib = 1024 ** 3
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
                    "brush_max_space_gb": 50,
                    "brush_disk_space_limit_gb": 0,
                })
                service = BrushService(settings)
                service.state.record_added(
                    mteam_id="1", qbit_hash="H1", name="[1][刷流][Example]",
                    category="刷流", size_bytes=60 * gib, discount="FREE",
                )
                qbit = Mock()
                qbit.free_space.return_value = 900 * gib
                qbit.tasks.return_value = [{
                    "hash": "H1",
                    "name": "[1][刷流][Example]",
                    "progress": 0.1,
                    "size": 60 * gib,
                    "amount_left": 54 * gib,
                }]

                with patch("webapp.brush.QBitClient", return_value=qbit):
                    result = service._execute_cycle()

                self.assertEqual(result["added"], 0)
                self.assertIn("已达到设定的空间上限", result["message"])
            finally:
                if old_database_path is None:
                    os.environ.pop("WEB_BRUSH_DATABASE_PATH", None)
                else:
                    os.environ["WEB_BRUSH_DATABASE_PATH"] = old_database_path

    def test_space_eviction_deletes_lowest_scoring_completed_tasks_first(self) -> None:
        gib = 1024 ** 3
        with tempfile.TemporaryDirectory() as directory:
            old_database_path = os.environ.get("WEB_BRUSH_DATABASE_PATH")
            os.environ["WEB_BRUSH_DATABASE_PATH"] = str(Path(directory) / "brush.sqlite3")
            try:
                service = BrushService(SettingsStore(Path(directory) / "settings.json"))
                tasks = []
                for index, score in enumerate((500.0, 5.0, 50.0)):
                    mteam_id = str(index)
                    service.state.record_added(
                        mteam_id=mteam_id,
                        qbit_hash=f"H{index}",
                        name=f"[{mteam_id}][刷流][Example]",
                        category="刷流",
                        size_bytes=10 * gib,
                        discount="FREE",
                    )
                    record = next(r for r in service.state.rows() if r["mteam_id"] == mteam_id)
                    task = {
                        "hash": f"H{index}", "name": f"[{mteam_id}][刷流][Example]",
                        "category": "刷流", "progress": 1.0, "size": 10 * gib,
                        "seeding_time": 10 * 3600, "num_complete": 5, "num_incomplete": 10,
                    }
                    # record_metric 会把分数写回 brush_torrents，淘汰排序读的就是它
                    service.state.record_metric(task, record, score)
                    tasks.append(task)

                brush_hashes = {task["hash"].lower() for task in tasks}
                tracked_rows = {
                    row["qbit_hash"].lower(): row
                    for row in service.state.rows() if row["qbit_hash"]
                }
                qbit = Mock()
                deleted, freed = service._evict_for_space(
                    qbit, tasks, brush_hashes, tracked_rows,
                    available=0, brush_size=0,
                    values={"brush_disk_space_limit_gb": 25, "brush_max_score_deletes_per_cycle": 5},
                )

                # 每个 10 GB，要腾出 25 GB，所以三个都得删
                self.assertEqual(deleted, 3)
                self.assertEqual(freed, 30 * gib)
                # 从分数最低的开始删
                self.assertEqual([call.args[0] for call in qbit.delete.call_args_list], ["H1", "H2", "H0"])

                # 每轮上限同样生效
                for index in range(3):
                    service.state.record_added(
                        mteam_id=str(index), qbit_hash=f"H{index}",
                        name=f"[{index}][刷流][Example]", category="刷流",
                        size_bytes=10 * gib, discount="FREE",
                    )
                qbit.reset_mock()
                tracked_rows = {
                    row["qbit_hash"].lower(): row
                    for row in service.state.rows() if row["qbit_hash"]
                }
                for index in range(3):
                    tracked_rows[f"h{index}"]["score"] = float(index)
                capped, _ = service._evict_for_space(
                    qbit, tasks, brush_hashes, tracked_rows,
                    available=0, brush_size=0,
                    values={"brush_disk_space_limit_gb": 100, "brush_max_score_deletes_per_cycle": 2},
                )
                self.assertEqual(capped, 2)
            finally:
                if old_database_path is None:
                    os.environ.pop("WEB_BRUSH_DATABASE_PATH", None)
                else:
                    os.environ["WEB_BRUSH_DATABASE_PATH"] = old_database_path

    def test_space_eviction_skips_unfinished_and_too_young_tasks(self) -> None:
        gib = 1024 ** 3
        with tempfile.TemporaryDirectory() as directory:
            old_database_path = os.environ.get("WEB_BRUSH_DATABASE_PATH")
            os.environ["WEB_BRUSH_DATABASE_PATH"] = str(Path(directory) / "brush.sqlite3")
            try:
                service = BrushService(SettingsStore(Path(directory) / "settings.json"))
                base = {"category": "刷流", "size": 10 * gib, "num_complete": 5, "num_incomplete": 10}
                tasks = [
                    # 未完成，正在下载：不该被淘汰
                    dict(base, hash="DOWN", name="[1][刷流][Downloading]", progress=0.4, seeding_time=0),
                    # 已完成但还没到最小保种时间
                    dict(base, hash="YOUNG", name="[2][刷流][Young]", progress=1.0, seeding_time=600),
                    # 合格候选
                    dict(base, hash="OK", name="[3][刷流][Ok]", progress=1.0, seeding_time=10 * 3600),
                ]
                tracked_rows = {task["hash"].lower(): {"score": 1.0} for task in tasks}
                qbit = Mock()
                deleted, _ = service._evict_for_space(
                    qbit, tasks, {"down", "young", "ok"}, tracked_rows,
                    available=0, brush_size=0,
                    values={
                        "brush_disk_space_limit_gb": 5,
                        "brush_retention_min_seeding_hours": 2,
                        "brush_max_score_deletes_per_cycle": 5,
                    },
                )

                self.assertEqual(deleted, 1)
                qbit.delete.assert_called_once_with("OK", delete_files=True)
            finally:
                if old_database_path is None:
                    os.environ.pop("WEB_BRUSH_DATABASE_PATH", None)
                else:
                    os.environ["WEB_BRUSH_DATABASE_PATH"] = old_database_path

    def test_space_eviction_skips_tasks_without_a_score(self) -> None:
        # 还判断不了的任务（实测历史不足、或有产出的样本太少）不能按分数淘汰
        gib = 1024 ** 3
        with tempfile.TemporaryDirectory() as directory:
            old_database_path = os.environ.get("WEB_BRUSH_DATABASE_PATH")
            os.environ["WEB_BRUSH_DATABASE_PATH"] = str(Path(directory) / "brush.sqlite3")
            try:
                service = BrushService(SettingsStore(Path(directory) / "settings.json"))
                base = {
                    "category": "刷流", "size": 10 * gib, "progress": 1.0,
                    "seeding_time": 10 * 3600, "num_complete": 5, "num_incomplete": 10,
                }
                tasks = [
                    dict(base, hash="NORANK", name="[1][刷流][NoRank]"),
                    dict(base, hash="RANKED", name="[2][刷流][Ranked]"),
                ]
                tracked_rows = {"norank": {}, "ranked": {"score": 5.0}}
                qbit = Mock()
                deleted, _ = service._evict_for_space(
                    qbit, tasks, {"norank", "ranked"}, tracked_rows,
                    available=0, brush_size=0,
                    values={"brush_disk_space_limit_gb": 5, "brush_max_score_deletes_per_cycle": 5},
                )

                self.assertEqual(deleted, 1)
                qbit.delete.assert_called_once_with("RANKED", delete_files=True)
            finally:
                if old_database_path is None:
                    os.environ.pop("WEB_BRUSH_DATABASE_PATH", None)
                else:
                    os.environ["WEB_BRUSH_DATABASE_PATH"] = old_database_path

    def test_discount_refresh_batch_orders_by_incomplete_then_staleness(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = BrushStateStore(Path(directory) / "brush.sqlite3")
            for index in range(3):
                store.record_added(
                    mteam_id=str(index),
                    qbit_hash=f"H{index}",
                    name=f"[{index}][刷流][Example]",
                    category="刷流",
                    size_bytes=1,
                    discount="FREE",
                )
            # 0 号已经查过、1 号已完成、2 号未完成且没查过
            store.update_discount("0", "FREE", 0.0, checked_at=1000)
            store.reconcile([
                {"hash": "H0", "name": "[0][刷流][Example]", "progress": 1.0, "state": "uploading"},
                {"hash": "H1", "name": "[1][刷流][Example]", "progress": 1.0, "state": "uploading"},
                {"hash": "H2", "name": "[2][刷流][Example]", "progress": 0.2, "state": "downloading"},
            ])

            order = [row["mteam_id"] for row in store.discount_refresh_batch(10)]
            self.assertEqual(order, ["2", "1", "0"])
            self.assertEqual([row["mteam_id"] for row in store.discount_refresh_batch(2)], ["2", "1"])
            self.assertEqual(store.discount_refresh_batch(0), [])

    def test_discount_refresh_backfills_end_time_and_marks_checked(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            old_database_path = os.environ.get("WEB_BRUSH_DATABASE_PATH")
            os.environ["WEB_BRUSH_DATABASE_PATH"] = str(Path(directory) / "brush.sqlite3")
            try:
                settings = SettingsStore(Path(directory) / "settings.json")
                settings.update({"brush_api_request_delay_min": 0, "brush_api_request_delay_max": 0})
                service = BrushService(settings)
                service.state.record_added(
                    mteam_id="1",
                    qbit_hash="H1",
                    name="[1][刷流][Example]",
                    category="刷流",
                    size_bytes=1024,
                    discount="FREE",
                )
                self.assertIsNone(service.state.rows()[0]["discount_end_unix"])

                mt = Mock()
                mt.get_torrent.return_value = MTeamsDriver.normalize_torrent("1", {
                    "status": {"discount": "FREE", "discountEndTime": "2026-09-17 01:23:38"}
                })
                with patch("webapp.brush.MTeamClient", return_value=mt):
                    service._run_discount_refresh()

                row = service.state.rows()[0]
                self.assertIsNotNone(row["discount_end_unix"])
                self.assertIsNotNone(row["discount_checked_at"])

                # Missing an end time remains unknown, even after a successful refresh.
                mt.get_torrent.return_value = MTeamsDriver.normalize_torrent("1", {"status": {"discount": "FREE"}})
                with patch("webapp.brush.MTeamClient", return_value=mt):
                    service._run_discount_refresh()
                self.assertIsNone(service.state.rows()[0]["discount_end_unix"])
                mt.get_torrent.return_value = MTeamsDriver.normalize_torrent("1", {"status": {"discount": "FREE", "discountPermanent": True}})
                with patch("webapp.brush.MTeamClient", return_value=mt):
                    service._run_discount_refresh()
                self.assertEqual(service.state.rows()[0]["discount_end_unix"], 0.0)
            finally:
                if old_database_path is None:
                    os.environ.pop("WEB_BRUSH_DATABASE_PATH", None)
                else:
                    os.environ["WEB_BRUSH_DATABASE_PATH"] = old_database_path

    def test_discount_refresh_survives_a_failing_lookup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            old_database_path = os.environ.get("WEB_BRUSH_DATABASE_PATH")
            os.environ["WEB_BRUSH_DATABASE_PATH"] = str(Path(directory) / "brush.sqlite3")
            try:
                settings = SettingsStore(Path(directory) / "settings.json")
                settings.update({"brush_api_request_delay_min": 0, "brush_api_request_delay_max": 0})
                service = BrushService(settings)
                for index in range(2):
                    service.state.record_added(
                        mteam_id=str(index),
                        qbit_hash=f"H{index}",
                        name=f"[{index}][刷流][Example]",
                        category="刷流",
                        size_bytes=1024,
                        discount="FREE",
                    )

                mt = Mock()
                mt.get_torrent.side_effect = [
                    ApiError("上游服务请求超时", 504),
                    MTeamsDriver.normalize_torrent("1", {"status": {"discount": "FREE", "discountEndTime": "2026-09-17 01:23:38"}}),
                ]
                with patch("webapp.brush.MTeamClient", return_value=mt):
                    service._run_discount_refresh()

                rows = {row["mteam_id"]: row for row in service.state.rows()}
                # 失败的那个也标记成已查询，否则它一直排在被查询队列的最前面，
                # 后面所有任务都轮不到
                self.assertIsNotNone(rows["0"]["discount_checked_at"])
                self.assertIsNone(rows["0"]["discount_end_unix"])
                # 同一批里后面的任务照常处理
                self.assertIsNotNone(rows["1"]["discount_end_unix"])
            finally:
                if old_database_path is None:
                    os.environ.pop("WEB_BRUSH_DATABASE_PATH", None)
                else:
                    os.environ["WEB_BRUSH_DATABASE_PATH"] = old_database_path

    def test_score_deletion_cooldown_blocks_the_torrent_from_being_readded(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = BrushStateStore(Path(directory) / "brush.sqlite3")

            store.record_deletion_cooldown("456", 8, "score", now_unix=1000)

            self.assertTrue(store.is_in_cooldown("456", now_unix=1000 + 7 * 3600))
            self.assertFalse(store.is_in_cooldown("456", now_unix=1000 + 9 * 3600))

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
                "brush_retention_upload_mb_per_hour": 0,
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
        self.assertNotIn("profile_details", account)
        self.assertNotIn("seeding_points", account)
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
        self.assertIn("ValueError: bad input", diagnostics["traceback"])


    def test_unconfigured_backend_endpoints_return_safe_defaults_without_network_calls(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            store = SettingsStore(settings_path)
            store.update({
                "qbit_url": "",
                "clear_secrets": ["mt_api_key", "qbit_username", "qbit_password", "qbit_api_key"],
            })
            backend = WebBackend(store)

            examinations = backend.active_examinations()
            self.assertEqual(examinations, {"items": []})

            account = backend.account_info()
            self.assertEqual(account["username"], "")
            self.assertFalse(account["configured"])

            tasks = backend.list_tasks()
            self.assertEqual(tasks["items"], [])
            self.assertEqual(tasks["total"], 0)

            categories = backend.list_categories()
            self.assertEqual(categories, [])


if __name__ == "__main__":
    unittest.main()
