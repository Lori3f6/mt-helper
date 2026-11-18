"""Cross-site add reservations, stale snapshots and ambiguous upstream results."""

import concurrent.futures
import copy
import stat
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from webapp.cancellation import OperationCancelled
from webapp.download_admission import DownloadAdmission, add_site_torrent
from webapp.drivers.torrent_metadata import torrent_info_hashes, torrent_size_bytes
from webapp.errors import ApiError, TorrentAlreadyExists, WebAppError
from webapp.settings import SettingsStore

GIB = 1024**3
HASH_A = "a" * 40
HASH_B = "b" * 40


def bencode(value):
    if isinstance(value, dict):
        return b"d" + b"".join(bencode(key) + bencode(item) for key, item in sorted(value.items())) + b"e"
    if isinstance(value, list):
        return b"l" + b"".join(bencode(item) for item in value) + b"e"
    if isinstance(value, int):
        return b"i" + str(value).encode() + b"e"
    return str(len(value)).encode() + b":" + value


class QBit:
    def __init__(self, tasks=(), free_bytes=100 * GIB):
        self.items = list(tasks)
        self.free_bytes = free_bytes

    def tasks(self):
        return copy.deepcopy(self.items)

    def free_space(self):
        return self.free_bytes


class DownloadAdmissionTests(unittest.TestCase):
    def values(self, **overrides):
        return {
            "qbit_url": "http://qbit.test:8080", "qbit_username": "private-user",
            "qbit_password": "private-password", "common_min_free_space_gb": 0,
            "common_max_total_tasks": 100, "brush_max_unfinished_downloads": 100,
            **overrides,
        }

    def submit(self, admission, qbit, **overrides):
        options = {
            "values": self.values(), "qbit": qbit, "site_id": "site-a", "purpose": "brush",
            "torrent_id": "1", "size_bytes": 6 * GIB, "info_hashes": {HASH_A},
            "name": "new torrent", "add": lambda: "Ok.",
            **overrides,
        }
        return admission.submit(**options)

    def test_concurrent_sites_reserve_all_limits_without_holding_lock_during_http(self):
        cases = [
            ({"common_brush_max_space_gb": 10}, "site-b", "brush"),
            ({"common_max_total_tasks": 1}, "site-b", "magic"),
            ({"brush_max_space_gb": 10}, "site-a", "brush"),
            ({"brush_max_unfinished_downloads": 1}, "site-a", "brush"),
        ]
        for limits, second_site, second_purpose in cases:
            with self.subTest(limits=limits):
                admission, qbit = DownloadAdmission(), QBit()
                entered, release = threading.Event(), threading.Event()

                def first_add():
                    entered.set()
                    if not release.wait(3):
                        raise AssertionError("reservation lock blocked another request")
                    return "Ok."

                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                    first = pool.submit(self.submit, admission, qbit, values=self.values(**limits), add=first_add)
                    try:
                        self.assertTrue(entered.wait(1))
                        second = pool.submit(self.submit, admission, qbit, values=self.values(**limits),
                                             site_id=second_site, purpose=second_purpose,
                                             torrent_id="2", info_hashes={HASH_B})
                        with self.assertRaises(WebAppError):
                            second.result(timeout=1)
                        self.assertFalse(first.done())
                    finally:
                        release.set()
                    self.assertEqual(first.result(timeout=1), "Ok.")

    def test_every_tasks_remaining_bytes_consume_real_disk_space(self):
        qbit = QBit([
            {"hash": "c" * 40, "name": "unmanaged", "size": 20 * GIB,
             "amount_left": 8 * GIB, "progress": 0.6},
        ], free_bytes=10 * GIB)
        add = Mock(return_value="Ok.")
        with self.assertRaisesRegex(WebAppError, "真实磁盘空间不足"):
            self.submit(DownloadAdmission(), qbit, size_bytes=3 * GIB, add=add)
        add.assert_not_called()

    def test_accepted_but_not_yet_visible_addition_keeps_capacity_and_hash_reserved(self):
        admission, qbit = DownloadAdmission(), QBit(free_bytes=10 * GIB)
        self.assertEqual(self.submit(admission, qbit), "Ok.")
        with self.assertRaisesRegex(WebAppError, "尚待确认"):
            self.submit(admission, qbit, site_id="site-b", torrent_id="2")
        with self.assertRaisesRegex(WebAppError, "真实磁盘空间不足"):
            self.submit(admission, qbit, site_id="site-b", torrent_id="2", info_hashes={HASH_B})
        self.assertEqual(len(admission.pending()), 1)

    def test_visible_shadow_is_not_counted_twice_before_ownership_is_recorded(self):
        admission, qbit = DownloadAdmission(), QBit()

        def add():
            qbit.items.append({"hash": HASH_A, "name": "new torrent", "size": 6 * GIB,
                               "amount_left": 6 * GIB, "progress": 0})
            return "Ok."

        values = self.values(common_brush_max_space_gb=12, common_max_total_tasks=2)
        self.submit(admission, qbit, values=values, add=add)
        self.assertEqual(self.submit(admission, qbit, values=values, site_id="site-b",
                                     torrent_id="2", info_hashes={HASH_B}), "Ok.")

    def test_stored_ownership_counts_against_global_and_site_limits(self):
        rows = [{"qbit_hash": HASH_A, "site_id": "site-a", "purpose": "brush", "size_bytes": 8 * GIB}]
        qbit = QBit([{"hash": HASH_A, "size": 8 * GIB, "amount_left": 0, "progress": 1}])
        admission = DownloadAdmission(lambda: rows)
        with self.assertRaisesRegex(WebAppError, "总刷流空间上限"):
            self.submit(admission, qbit, values=self.values(common_brush_max_space_gb=10),
                        site_id="site-b", torrent_id="2", info_hashes={HASH_B})
        with self.assertRaisesRegex(WebAppError, "本站任务空间"):
            self.submit(admission, qbit, values=self.values(brush_max_space_gb=10),
                        torrent_id="2", info_hashes={HASH_B})

    def test_stale_snapshot_cannot_erase_a_newer_observed_addition(self):
        admission, qbit = DownloadAdmission(), QBit()
        old_snapshot_started, finish_old_snapshot = threading.Event(), threading.Event()
        original_free_space = qbit.free_space
        reader_thread = None

        def free_space():
            if threading.current_thread() is reader_thread:
                old_snapshot_started.set()
                if not finish_old_snapshot.wait(3):
                    raise AssertionError("new snapshot did not finish")
            return original_free_space()

        def older_reader():
            nonlocal reader_thread
            reader_thread = threading.current_thread()
            return self.submit(admission, qbit, values=self.values(common_max_total_tasks=1),
                               torrent_id="2", info_hashes={HASH_B})

        def add():
            qbit.items.append({"hash": HASH_A, "name": "new torrent", "size": 6 * GIB, "amount_left": 0})
            return "Ok."

        qbit.free_space = free_space
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            older = pool.submit(older_reader)
            try:
                self.assertTrue(old_snapshot_started.wait(1))
                self.submit(admission, qbit, values=self.values(common_max_total_tasks=1), add=add)
            finally:
                finish_old_snapshot.set()
            with self.assertRaisesRegex(WebAppError, "总任务名额"):
                older.result(timeout=1)

    def test_timeout_that_added_the_expected_hash_is_reconciled_as_success(self):
        admission, qbit = DownloadAdmission(), QBit()

        def add():
            qbit.items.append({"hash": HASH_A, "name": "new torrent", "size": 6 * GIB,
                               "amount_left": 6 * GIB})
            raise TimeoutError("response was lost")

        self.assertEqual(self.submit(admission, qbit, add=add), "Ok.")
        with self.assertRaises(TorrentAlreadyExists):
            self.submit(admission, qbit)

    def test_unknown_outcome_survives_restart_without_persisting_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "admission.json"
            admission, qbit = DownloadAdmission(state_path=path), QBit()
            with self.assertRaisesRegex(WebAppError, "暂无法确认"):
                self.submit(admission, qbit, add=Mock(side_effect=TimeoutError("timeout")))
            serialized = path.read_text()
            self.assertNotIn("qbit.test", serialized)
            self.assertNotIn("private-user", serialized)
            self.assertNotIn("private-password", serialized)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            restored = DownloadAdmission(state_path=path)
            with self.assertRaisesRegex(WebAppError, "尚待确认"):
                self.submit(restored, qbit)
            token = restored.pending()[0]["token"]
            self.assertEqual(restored.resolve(values=self.values(), qbit=qbit, token=token)["status"], "absent")
            self.assertEqual(len(restored.pending()), 1)
            self.assertEqual(restored.resolve(values=self.values(), qbit=qbit, token=token,
                                              confirm_absent=True)["status"], "released")
            self.assertEqual(self.submit(restored, qbit), "Ok.")

    def test_resolve_does_not_release_an_in_flight_request(self):
        admission, qbit = DownloadAdmission(), QBit()

        def add():
            token = admission.pending()[0]["token"]
            with self.assertRaisesRegex(WebAppError, "尚在执行"):
                admission.resolve(values=self.values(), qbit=qbit, token=token, confirm_absent=True)
            return "Ok."

        self.assertEqual(self.submit(admission, qbit, add=add), "Ok.")

    def test_definite_rejection_and_pre_submission_cancellation_release_reservations(self):
        admission, qbit = DownloadAdmission(), QBit()
        with self.assertRaises(ApiError):
            self.submit(admission, qbit, add=Mock(side_effect=ApiError("bad torrent", upstream_status=400)))
        self.assertEqual(admission.pending(), [])
        with self.assertRaises(OperationCancelled):
            self.submit(admission, qbit, check_cancelled=Mock(side_effect=[None, OperationCancelled()]))
        self.assertEqual(admission.pending(), [])
        self.assertEqual(self.submit(admission, qbit), "Ok.")

    def test_zero_unfinished_limit_means_unlimited(self):
        self.assertEqual(self.submit(DownloadAdmission(), QBit(),
                                     values=self.values(brush_max_unfinished_downloads=0)), "Ok.")

    def test_task_waiting_for_metadata_still_uses_an_unfinished_slot(self):
        rows = [{"qbit_hash": HASH_A, "site_id": "site-a", "purpose": "brush", "size_bytes": 8 * GIB}]
        qbit = QBit([{"hash": HASH_A, "size": 0, "amount_left": 0, "progress": 0}])
        with self.assertRaisesRegex(WebAppError, "未完成任务"):
            self.submit(DownloadAdmission(lambda: rows), qbit,
                        values=self.values(brush_max_unfinished_downloads=1),
                        torrent_id="2", info_hashes={HASH_B})

    def test_task_waiting_for_metadata_keeps_verified_payload_space_reserved(self):
        admission, qbit = DownloadAdmission(), QBit(free_bytes=10 * GIB)

        def add():
            qbit.items.append({"hash": HASH_A, "name": "new torrent", "size": 0,
                               "amount_left": 0, "progress": 0})
            return "Ok."

        self.submit(admission, qbit, add=add)
        with self.assertRaisesRegex(WebAppError, "真实磁盘空间不足"):
            self.submit(admission, qbit, site_id="site-b", torrent_id="2", info_hashes={HASH_B})

    def test_failed_pre_send_state_write_does_not_send_or_leave_a_blocked_reservation(self):
        admission, qbit, add = DownloadAdmission(), QBit(), Mock(return_value="Ok.")
        with patch.object(admission, "_persist", side_effect=[None, OSError("disk full"), None]):
            with self.assertRaises(OSError):
                self.submit(admission, qbit, add=add)
        add.assert_not_called()
        self.assertEqual(admission.pending(), [])

    def test_torrent_file_lengths_support_v1_v2_and_hybrid_without_double_counting(self):
        tree = {b"folder": {b"one": {b"": {b"length": 123}}, b"two": {b"": {b"length": 456}}}}
        cases = [
            ({b"length": 123}, 123),
            ({b"files": [{b"length": 123}, {b"length": 456}]}, 579),
            ({b"meta version": 2, b"file tree": tree}, 579),
            ({b"meta version": 2, b"file tree": tree,
              b"files": [{b"length": 123}, {b"length": 456}, {b"length": 21}]}, 600),
        ]
        for info, expected in cases:
            with self.subTest(info=info):
                self.assertEqual(torrent_size_bytes(bencode({b"info": info})), expected)
        for info in ({}, {b"length": -1}, {b"files": [{b"length": b"123"}]},
                     {b"meta version": 2, b"file tree": {b"": {b"length": 123}}}):
            with self.subTest(invalid=info), self.assertRaises(ApiError):
                torrent_size_bytes(bencode({b"info": info}))

    def test_magic_bridge_downloads_hash_metadata_and_uses_temporary_directory_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = SettingsStore(Path(directory) / "settings.json")
            blocked = Path(directory) / "not-a-directory"
            blocked.write_text("existing file")
            content = b"d4:infod6:lengthi123e4:name4:test6:pieces20:aaaaaaaaaaaaaaaaaaaaee"
            hashes = torrent_info_hashes(content)
            owner = SimpleNamespace(settings=settings, site_id="site-magic", download_admission=DownloadAdmission())
            qbit, site = QBit(), Mock()
            site.download_torrent.return_value = content
            qbit.add_torrent_url = Mock()
            seen_paths = []

            def add_file(path, *_args):
                seen_paths.append(path)
                self.assertEqual(path.read_bytes(), content)
                return "Ok."

            qbit.add_torrent_file = add_file
            result = add_site_torrent(owner, qbit=qbit, site_driver=site,
                                      values=self.values(common_torrent_dir=str(blocked)),
                                      torrent_id="1", size_bytes=12, category="magic", tags="magic",
                                      name="test", purpose="magic", url="https://site.test/download")
            self.assertEqual(result, "Ok.")
            self.assertFalse(seen_paths[0].exists())
            self.assertNotEqual(seen_paths[0].parent, blocked)
            self.assertEqual(set(owner.download_admission.pending()[0]["info_hashes"]), hashes)
            self.assertEqual(owner.download_admission.pending()[0]["size_bytes"], 123)
            qbit.add_torrent_url.assert_not_called()


    def test_space_snapshot_shares_admission_budget_and_counts_visible_tasks_once(self):
        admission, qbit = DownloadAdmission(), QBit(free_bytes=100*GIB)
        self.submit(admission, qbit)
        snapshot = admission.space_snapshot(self.values(), qbit)
        self.assertEqual(snapshot['pending_bytes'], 0)
        self.assertEqual(snapshot['reserved_bytes'], 6*GIB)
        self.assertEqual(snapshot['available_bytes'], 94*GIB)
        qbit.items.append({'hash': HASH_A, 'name': 'new torrent', 'size': 6*GIB,
                           'progress': 0.5, 'amount_left': 3*GIB})
        snapshot = admission.space_snapshot(self.values(), qbit)
        self.assertEqual(snapshot['pending_bytes'], 3*GIB)
        self.assertEqual(snapshot['reserved_bytes'], 0)
        self.assertEqual(snapshot['available_bytes'], 97*GIB)


if __name__ == "__main__":
    unittest.main()
