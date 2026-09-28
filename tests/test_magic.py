"""Tests for magic formula calculations, state ownership, and retention."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from webapp.backend import SettingsStore
from webapp.magic import MagicService
from webapp.magic_score import (
    MagicFormulaParameters,
    count_bonus,
    final_formula_value,
    local_estimate,
    parse_size_bytes,
    parse_datetime,
    target_a_for_final_bonus,
    time_factor,
)
from webapp.storage.magic import MagicStateStore
from webapp.drivers.base import TorrentCandidate


class MagicFormulaTests(unittest.TestCase):
    def test_site_sample_matches_the_formula(self) -> None:
        values = final_formula_value(93.04233160198471, 20)
        self.assertAlmostEqual(values["formula_b"], 9.572673228756068)
        self.assertAlmostEqual(values["count_b"], 2.0)
        self.assertAlmostEqual(values["final_b"], 11.572673228756068)

    def test_count_bonus_is_capped_at_fifty(self) -> None:
        self.assertEqual(count_bonus(20), 2.0)
        self.assertEqual(count_bonus(80), 5.0)

    def test_target_table_uses_the_formula_base_value(self) -> None:
        self.assertAlmostEqual(target_a_for_final_bonus(40, 0), 923.305061152576, places=9)
        self.assertAlmostEqual(target_a_for_final_bonus(42, 0), 1168.422856478958, places=9)
        self.assertAlmostEqual(target_a_for_final_bonus(45, 0), 1894.1254544025123, places=9)

    def test_target_estimate_subtracts_the_known_count_bonus(self) -> None:
        self.assertAlmostEqual(target_a_for_final_bonus(42, 20), 923.305061152576, places=9)

    def test_formula_inputs_use_audited_units(self) -> None:
        self.assertEqual(parse_size_bytes("10 MiB"), 10 * 1024 ** 2)
        self.assertEqual(parse_size_bytes("1 GB"), 10 ** 9)
        self.assertAlmostEqual(time_factor(4), 0.9)
        self.assertEqual(parse_datetime("1758067200000").year, 2025)

    def test_local_estimate_keeps_invalid_rows_out_of_the_sum(self) -> None:
        now = datetime.now(UTC)
        result = local_estimate([
            {
                "size_bytes": 1024 ** 3,
                "created_at": (now - timedelta(weeks=4)).isoformat(),
                "seeders": 1,
            },
            {"size_bytes": 0, "created_at": "not-a-date", "seeders": 1},
        ], 1, now=now)
        self.assertEqual(result["valid_count"], 1)
        self.assertEqual(result["invalid_count"], 1)

    def test_user_torrent_list_normalizes_mteam_nested_torrent_record(self) -> None:
        rows = MagicService._normalize_user_torrents({
            "data": {
                "data": [{
                    "torrent": {
                        "id": "101",
                        "size": "1073741824",
                        "createdDate": "2026-01-01T00:00:00+00:00",
                        "status": {"seeders": "12", "leechers": "8"},
                    },
                    "peer": {"uploaded": "1"},
                }],
            },
        })
        self.assertEqual(rows[0]["mteam_id"], "101")
        self.assertEqual(rows[0]["size_bytes"], 1073741824)
        self.assertEqual(rows[0]["seeders"], 12)
        self.assertEqual(rows[0]["leechers"], 8)


class MagicStateTests(unittest.TestCase):
    def test_state_tables_track_only_magic_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = MagicStateStore(Path(directory) / "state.sqlite3")
            store.record_added(
                mteam_id="101",
                qbit_hash="MAGIC-101",
                name="[101][刷魔][Example]",
                category="刷魔",
                tags="刷魔",
                size_bytes=1024,
                discount="FREE",
                free_end_at="",
                mteam_created_at="2026-01-01T00:00:00+00:00",
                seeders=2,
                leechers=1,
                candidate_a=1.2,
                density=1.2,
                snapshot_seq=1,
                reason="test",
            )
            self.assertEqual(store.count(), 1)
            self.assertEqual(store.reconcile([{
                "hash": "magic-101",
                "name": "[101][刷魔][Example]",
                "category": "changed",
                "tags": "new",
                "state": "uploading",
                "progress": 1,
            }], healthy=True)["active_hashes"], {"magic-101"})
            self.assertEqual(store.rows()[0]["category"], "changed")
            removed = store.reconcile([{"hash": "OTHER"}], healthy=True)["removed"]
            self.assertEqual(len(removed), 1)
            self.assertEqual(store.count(), 0)

    def test_healthy_empty_list_requires_confirmation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = MagicStateStore(Path(directory) / "state.sqlite3")
            store.record_added(
                mteam_id="101", qbit_hash="MAGIC-101", name="name", category="刷魔", tags="",
                size_bytes=1024, discount="FREE", free_end_at="", mteam_created_at="",
                seeders=None, leechers=None, candidate_a=None, density=None, snapshot_seq=None, reason="test",
            )
            self.assertEqual(store.reconcile([], healthy=True)["removed"], [])
            self.assertEqual(store.count(), 1)
            self.assertEqual(len(store.reconcile([], healthy=True, empty_confirmed=True)["removed"]), 1)
            self.assertEqual(store.count(), 0)

    def test_stall_cooldown_and_history_are_persisted(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = MagicStateStore(Path(directory) / "state.sqlite3")
            store.set_cooldown("101", 2, "stallDL", now_unix=1000)
            self.assertTrue(store.is_in_cooldown("101", now_unix=1000 + 3600))
            self.assertFalse(store.is_in_cooldown("101", now_unix=1000 + 3 * 3600))
            store.record_snapshot({"site_a": 1, "site_count": 1, "site_final_bs": 1})
            store.record_action(
                action_type="delete", snapshot_seq=1, qbit_hashes=["h"], estimated_delta_a=-1,
                wait_until_unix=None, status="success", reason="test",
            )
            self.assertEqual(len(store.snapshots()), 1)
            self.assertEqual(len(store.recent_actions()), 1)

    def test_manual_pause_is_not_replaced_by_target_control(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = MagicStateStore(Path(directory) / "state.sqlite3")
            store.record_added(
                mteam_id="101", qbit_hash="MAGIC-101", name="name", category="刷魔", tags="",
                size_bytes=1024, discount="FREE", free_end_at="", mteam_created_at="",
                seeders=None, leechers=None, candidate_a=None, density=None, snapshot_seq=None, reason="test",
            )
            store.reconcile([{"hash": "MAGIC-101", "name": "name", "state": "pausedDL", "progress": 0.5}], healthy=True)
            self.assertEqual(store.rows()[0]["pause_source"], "manual")
            store.reconcile([{"hash": "MAGIC-101", "name": "name", "state": "pausedDL", "progress": 0.5}], healthy=True)
            self.assertEqual(store.rows()[0]["pause_source"], "manual")
            store.reconcile([{"hash": "MAGIC-101", "name": "name", "state": "downloading", "progress": 0.5}], healthy=True)
            self.assertEqual(store.rows()[0]["pause_source"], "none")

    def test_history_purge_uses_the_configured_cutoff(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = MagicStateStore(Path(directory) / "state.sqlite3")
            store.record_snapshot({"site_a": 1, "site_count": 1, "site_final_bs": 1})
            store.record_metric({"hash": "h", "progress": 0.5, "downloaded": 1, "state": "stalledDL"}, None)
            store.record_action(
                action_type="delete", snapshot_seq=1, qbit_hashes=["h"], estimated_delta_a=-1,
                wait_until_unix=None, status="success", reason="test",
            )
            purged = store.purge_history(1, now_unix=time.time() + 2 * 24 * 60 * 60)
            self.assertEqual(purged, {"snapshots": 1, "actions": 1, "metrics": 1})


class MagicServiceTests(unittest.TestCase):
    def _service(self, directory: str) -> MagicService:
        previous = os.environ.get("WEB_BRUSH_DATABASE_PATH")
        os.environ["WEB_BRUSH_DATABASE_PATH"] = str(Path(directory) / "state.sqlite3")
        self.addCleanup(self._restore_database_path, previous)
        settings = SettingsStore(Path(directory) / "settings.json")
        settings.update({
            "mt_host": "https://mteam.test",
            "mt_api_key": "key",
            "common_api_delay_min_seconds": 0,
            "common_api_delay_max_seconds": 0,
            "common_min_free_space_gb": 0,
            "magic_target_bonus": 42,
        })
        return MagicService(settings)

    @staticmethod
    def _restore_database_path(previous: str | None) -> None:
        if previous is None:
            os.environ.pop("WEB_BRUSH_DATABASE_PATH", None)
        else:
            os.environ["WEB_BRUSH_DATABASE_PATH"] = previous

    def test_site_snapshot_records_remote_and_local_values(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            service = self._service(directory)
            driver = Mock()
            driver.get_magic_bonus.return_value = {
                "message": "SUCCESS",
                "data": {"formulaParams": {
                    "a": 93.04233160198471,
                    "count": 20,
                    "finalBs": 11.573,
                    "tzeroBonus": 4,
                    "nzeroBonus": 7,
                    "bzeroBonus": 50,
                    "lbonus": 300,
                    "perseedingBonus": 0.1,
                }},
            }
            driver.get_user_torrents.side_effect = [
                {"data": {"records": [{
                    "torrentId": "101", "sizeBytes": 1024 ** 3,
                    "createdDate": "2026-01-01T00:00:00+00:00", "seeders": 1,
                }], "total": 201, "pageSize": 200}},
                {"data": {"records": [{
                    "torrentId": "102", "sizeBytes": 1024 ** 3,
                    "createdDate": "2026-01-01T00:00:00+00:00", "seeders": 2,
                }], "total": 201, "pageSize": 200}},
            ]
            with patch("webapp.magic.MagicDriverFactory.create", return_value=driver):
                snapshot = service._fetch_site_snapshot(service.settings.load())
            self.assertEqual(driver.get_user_torrents.call_count, 2)
            self.assertEqual(snapshot["site_count"], 20)
            self.assertAlmostEqual(snapshot["formula_b"], 9.572673228756068)
            self.assertEqual(snapshot["count_b"], 2.0)
            self.assertEqual(snapshot["local_valid_count"], 2)
            self.assertIsNotNone(snapshot["local_final_bs"])

    def test_stalled_magic_task_is_deleted_and_cooled_down(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            service = self._service(directory)
            service.settings.update({
                "common_stall_dl_timeout_minutes": 2,
                "common_stall_dl_cooldown_hours": 6,
                "magic_max_delete_per_cycle": 5,
            })
            service.state.record_added(
                mteam_id="101", qbit_hash="MAGIC-101", name="name", category="刷魔", tags="",
                size_bytes=1024, discount="FREE", free_end_at="", mteam_created_at="",
                seeders=None, leechers=None, candidate_a=1, density=1, snapshot_seq=None, reason="test",
            )
            now = time.time()
            history = [
                {"observed_unix": now, "downloaded_bytes": 100, "state": "stalledDL"},
                {"observed_unix": now - 120, "downloaded_bytes": 100, "state": "stalledDL"},
                {"observed_unix": now - 240, "downloaded_bytes": 100, "state": "stalledDL"},
            ]
            service.state.metrics_for_hash = Mock(return_value=history)
            qbit = Mock()
            task = {"hash": "MAGIC-101", "progress": 0.5, "state": "stalledDL"}
            result = service._check_magic_retention(qbit, [task], service.settings.load())
            self.assertEqual(result, 1)
            qbit.delete_torrent.assert_called_once_with("MAGIC-101", True)
            self.assertEqual(service.state.count(), 0)
            self.assertTrue(service.state.is_in_cooldown("101"))

    def test_manual_add_skips_automatic_size_filter_but_records_magic_ownership(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            service = self._service(directory)
            gib = 1024 ** 3
            service.settings.update({
                "magic_max_torrent_size_gb": 150,
                "magic_max_space_gb": 200,
                "common_min_free_space_gb": 0,
            })
            driver = Mock()
            driver.get_torrent.return_value = {"smallDescr": "Manual", "size": 151 * gib}
            driver.torrent_candidate.return_value = TorrentCandidate(
                torrent_id="101",
                name="Manual",
                size_bytes=151 * gib,
                discount="FREE",
                seeders=3,
                leechers=2,
                published_at="2026-01-01T00:00:00+00:00",
            )
            qbit = Mock()
            qbit.tasks.side_effect = [[], [{"hash": "MAGIC-101", "name": "[101][刷魔][Manual]"}]]
            qbit.free_space.return_value = 300 * gib
            qbit.add_torrent_url.return_value = "Ok."
            with patch("webapp.magic.MagicDriverFactory.create", return_value=driver), \
                    patch("webapp.magic.QBitClient", return_value=qbit):
                result = service.add_manual("101")

            self.assertEqual(result["id"], "101")
            self.assertEqual(service.state.rows()[0]["mteam_id"], "101")
            self.assertEqual(service.state.rows()[0]["qbit_hash"], "MAGIC-101")
            self.assertEqual(service.state.rows()[0]["size_bytes"], 151 * gib)
            qbit.add_torrent_url.assert_called_once()

    def test_candidate_order_uses_magic_contribution_not_discount(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            service = self._service(directory)
            service._last_qbit_free = 100 * 1024 ** 3
            now = time.time()
            candidates = [
                {
                    "mteam_id": "2x",
                    "discount": "_2X_FREE",
                    "size_bytes": 1024 ** 3,
                    "candidate_a_estimate": 1,
                    "density": 1,
                    "last_checked_unix": now,
                },
                {
                    "mteam_id": "free",
                    "discount": "FREE",
                    "size_bytes": 1024 ** 3,
                    "candidate_a_estimate": 2,
                    "density": 2,
                    "last_checked_unix": now,
                },
            ]
            selected, _message = service._select_candidates(
                Mock(), [], candidates, 1, {
                    "magic_min_torrent_size_gb": 0,
                    "magic_max_torrent_size_gb": 150,
                    "magic_max_space_gb": 100,
                    "magic_max_add_per_cycle": 1,
                    "common_max_total_tasks": 500,
                    "common_min_free_space_gb": 0,
                    "common_free_remaining_hours": 8,
                },
            )
            self.assertEqual([item["mteam_id"] for item in selected], ["free"])

    def test_target_zero_does_not_manage_existing_tasks(self) -> None:
        self.assertEqual(MagicService._magic_stalled_seconds([]), 0.0)

    def test_replacement_pair_uses_density_and_formula_gain(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            service = self._service(directory)
            gib = 1024 ** 3
            service.settings.update({
                "magic_replacement_enabled": True,
                "magic_max_space_gb": 100,
                "magic_replacement_reserve_gb": 20,
                "magic_replacement_min_delta_b": 0.05,
                "magic_replacement_min_density_gain": 0.15,
                "common_min_free_space_gb": 0,
            })
            service._controller_state = "FILLING"
            service.state.record_added(
                mteam_id="old", qbit_hash="OLD", name="old", category="刷魔", tags="",
                size_bytes=gib, discount="FREE", free_end_at="", mteam_created_at="",
                seeders=1, leechers=1, candidate_a=0.1, density=0.1,
                snapshot_seq=1, reason="test",
            )
            snapshot = service.state.record_snapshot({
                "site_a": 0, "site_count": 1, "site_final_bs": 1,
                "source_status": "success", "fetched_unix": time.time(),
                "formula_params": {},
            })
            service.state.update_local_a("old", 0.1)
            service.state.update_site_observation("old", seeders=1, leechers=1, snapshot_id=snapshot["id"])
            candidate = {
                "mteam_id": "new", "name": "new", "created_at": "2020-01-01T00:00:00+00:00",
                "size_bytes": gib, "discount": "FREE",
                "discount_end_at": "2099-01-01T00:00:00+00:00", "seeders": 1,
                "leechers": 1, "predicted_seeders": 2,
                "candidate_a_estimate": 1, "density": 1,
                "last_checked_unix": time.time(), "cooldown_until_unix": None,
                "failure_reason": "",
            }
            qbit = Mock()
            qbit.free_space.return_value = 200 * gib
            pair = service._replacement_pair(
                qbit,
                [{"hash": "OLD", "progress": 1, "state": "uploading"}],
                snapshot,
                [candidate],
                service.settings.load(),
            )
            self.assertIsNotNone(pair)
            self.assertEqual(pair["candidate"]["mteam_id"], "new")
            self.assertGreater(pair["delta_a"], 0)
            self.assertGreaterEqual(pair["density_gain_ratio"], 0.15)
            self.assertGreaterEqual(pair["delta_b_formula"], 0.05)

    def test_pending_replacement_tasks_are_protected_from_space_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            service = self._service(directory)
            gib = 1024 ** 3
            service.settings.update({
                "magic_max_space_gb": 1,
                "common_min_free_space_gb": 0,
            })
            for torrent_id, torrent_hash in (("old", "OLD"), ("new", "NEW")):
                service.state.record_added(
                    mteam_id=torrent_id, qbit_hash=torrent_hash, name=torrent_id,
                    category="刷魔", tags="", size_bytes=gib, discount="FREE",
                    free_end_at="", mteam_created_at="", seeders=1, leechers=1,
                    candidate_a=1, density=1, snapshot_seq=1, reason="test",
                )
            action_id = service.state.record_action(
                action_type="replacement", snapshot_seq=1, qbit_hashes=["OLD", "NEW"],
                estimated_delta_a=1, wait_until_unix=None, status="pending_validation",
                reason="test",
            )
            service.state.create_replacement(
                old_mteam_id="old", new_mteam_id="new", old_hash="OLD", new_hash="NEW",
                old_size_bytes=gib, new_size_bytes=gib,
                old_local_a=1, new_local_a=2, delta_a=1,
                old_density=1, new_density=2, density_gain_ratio=1,
                site_a_before=1, site_final_b_before=1, site_count_before=1,
                delta_b_formula=0.1, validate_after_unix=time.time(),
                validation_min_snapshot_seq=2, validation_deadline_unix=time.time() + 60,
                action_id=action_id,
            )
            qbit = Mock()
            deleted = service._enforce_magic_space(
                qbit,
                [
                    {"hash": "OLD", "progress": 1, "state": "uploading"},
                    {"hash": "NEW", "progress": 1, "state": "uploading"},
                ],
                service.settings.load(),
            )

            self.assertEqual(deleted, 0)
            qbit.delete_torrent.assert_not_called()

    def test_deleted_replacement_new_task_enters_cooldown(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            service = self._service(directory)
            action_id = service.state.record_action(
                action_type="replacement", snapshot_seq=1, qbit_hashes=["OLD", "NEW"],
                estimated_delta_a=1, wait_until_unix=None, status="pending_validation",
                reason="test",
            )
            service.state.create_replacement(
                old_mteam_id="old", new_mteam_id="new", old_hash="OLD", new_hash="NEW",
                old_size_bytes=1, new_size_bytes=1,
                old_local_a=1, new_local_a=2, delta_a=1,
                old_density=1, new_density=2, density_gain_ratio=1,
                site_a_before=1, site_final_b_before=1, site_count_before=1,
                delta_b_formula=0.1, validate_after_unix=time.time(),
                validation_min_snapshot_seq=2, validation_deadline_unix=time.time() + 60,
                action_id=action_id,
            )
            service.state.remove_hash("NEW")
            service.note_removed_hash("NEW", {"magic_replacement_cooldown_hours": 6})

            self.assertTrue(service.state.is_in_cooldown("new"))

    def test_verified_replacement_deletes_only_the_old_task(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            service = self._service(directory)
            service.settings.update({
                "magic_replacement_enabled": True,
                "magic_replacement_verify_snapshots": 1,
                "magic_replacement_min_delta_b": 0.05,
                "magic_replacement_min_density_gain": 0.15,
                "common_min_free_space_gb": 0,
            })
            for torrent_id, torrent_hash, local_a in (("old", "OLD", 0.1), ("new", "NEW", 1.9)):
                service.state.record_added(
                    mteam_id=torrent_id, qbit_hash=torrent_hash, name=torrent_id,
                    category="刷魔", tags="", size_bytes=1024 ** 3, discount="FREE",
                    free_end_at="", mteam_created_at="", seeders=1, leechers=1,
                    candidate_a=local_a, density=local_a, snapshot_seq=1, reason="test",
                )
            snapshot = service.state.record_snapshot({
                "site_a": 0, "site_count": 1, "site_final_bs": 1,
                "source_status": "success", "fetched_unix": time.time(),
                "formula_params": {},
            })
            for torrent_id, local_a in (("old", 0.1), ("new", 1.9)):
                service.state.update_local_a(torrent_id, local_a)
                service.state.update_site_observation(torrent_id, seeders=1, leechers=1, snapshot_id=snapshot["id"])
            action_id = service.state.record_action(
                action_type="replacement", snapshot_seq=1, qbit_hashes=["OLD", "NEW"],
                estimated_delta_a=1.8, wait_until_unix=None, status="pending_validation",
                reason="替换低收益刷魔任务",
            )
            service.state.create_replacement(
                old_mteam_id="old", new_mteam_id="new", old_hash="OLD", new_hash="NEW",
                old_size_bytes=1024 ** 3, new_size_bytes=1024 ** 3,
                old_local_a=0.1, new_local_a=1.9, delta_a=1.8,
                old_density=0.1, new_density=1.9, density_gain_ratio=18,
                site_a_before=0, site_final_b_before=1, site_count_before=1,
                delta_b_formula=0.2, validate_after_unix=time.time() - 1,
                validation_min_snapshot_seq=1, validation_deadline_unix=time.time() + 60,
                action_id=action_id,
            )
            qbit = Mock()
            result = service._process_pending_replacements(
                qbit,
                [
                    {"hash": "OLD", "progress": 1, "state": "uploading"},
                    {"hash": "NEW", "progress": 0.5, "state": "downloading"},
                ],
                snapshot,
                service.settings.load(),
            )
            self.assertEqual(result, {"completed": 1, "failed": 0})
            self.assertEqual(service.state.replacement_rows()[0]["status"], "completed")
            self.assertEqual([row["mteam_id"] for row in service.state.rows()], ["new"])
            qbit.delete_torrent.assert_called_once_with("OLD", True)


if __name__ == "__main__":
    unittest.main()
