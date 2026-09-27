"""Background service that estimates and manages M-Team magic tasks."""

from __future__ import annotations

import time
from typing import Any

from ..magic_score import BYTES_PER_GIB, number
from .constants import (
    DEFAULT_MAGIC_MAX_DELETE_PER_CYCLE,
    DEFAULT_MAGIC_MAX_SPACE_GB,
    DEFAULT_MAGIC_MIN_FREE_SPACE_GB,
)
from .policy import MagicPolicy


class MagicRetention:
    def __init__(self, runtime):
        self.runtime = runtime
        self.settings = runtime.settings
        self.state = runtime.state

    def _enforce_magic_space(
        self, qbit: Any, tasks: list[dict[str, Any]], values: dict[str, Any]
    ) -> int:
        rows = self.state.rows()
        if not rows:
            return 0
        by_hash = {str(task.get("hash", "")).lower(): task for task in tasks if task.get("hash")}
        pending_hashes = self.state.pending_replacement_hashes()
        magic_total = sum(int(row.get("size_bytes", 0) or 0) for row in rows)
        max_space = (
            float(values.get("magic_max_space_gb", DEFAULT_MAGIC_MAX_SPACE_GB) or 0) * BYTES_PER_GIB
        )
        free_space = MagicPolicy._safe_free_space(qbit)
        min_free = (
            float(
                values.get(
                    "common_min_free_space_gb",
                    values.get("magic_min_free_space_gb", DEFAULT_MAGIC_MIN_FREE_SPACE_GB),
                )
                or 0
            )
            * BYTES_PER_GIB
        )
        over_space = max_space > 0 and magic_total > max_space
        low_physical = free_space is not None and free_space < min_free
        if not over_space and not low_physical:
            return 0
        completed: list[tuple[float, int, dict[str, Any], dict[str, Any]]] = []
        for row in rows:
            torrent_hash = str(row.get("qbit_hash", "")).lower()
            task = by_hash.get(torrent_hash)
            if (
                torrent_hash in pending_hashes
                or not task
                or float(task.get("progress", 0) or 0) < 1
            ):
                continue
            contribution = float(row.get("local_a") or row.get("candidate_a") or 0)
            completed.append((contribution, -int(row.get("size_bytes", 0) or 0), row, task))
        deleted = 0
        for _contribution, _negative_size, row, task in sorted(completed):
            delete_limit = int(
                values.get(
                    "magic_max_delete_per_cycle",
                    DEFAULT_MAGIC_MAX_DELETE_PER_CYCLE,
                )
                or 0
            )
            if delete_limit > 0 and deleted >= delete_limit:
                break
            torrent_hash = str(task.get("hash", ""))
            qbit.delete_torrent(torrent_hash, True)
            self.state.remove_hash(torrent_hash)
            action_id = self.state.record_action(
                action_type="delete",
                snapshot_seq=self.runtime._last_snapshot_seq or None,
                qbit_hashes=[torrent_hash],
                estimated_delta_a=-float(row.get("local_a") or row.get("candidate_a") or 0),
                wait_until_unix=None,
                status="success",
                reason="刷魔空间达到限制",
                message=str(row.get("name", "")),
            )
            deleted += 1
            self.runtime._set_status(
                last_message=f"已删除 1 个空间超限的刷魔任务，动作 {action_id}"
            )
            magic_total -= int(row.get("size_bytes", 0) or 0)
            if not (max_space > 0 and magic_total > max_space) and not (
                free_space is not None and free_space < min_free
            ):
                break
        return deleted

    def _check_magic_retention(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        values: dict[str, Any],
    ) -> int:
        """Delete only incomplete magic tasks that meet a common safety rule."""

        rows = self.state.record_map()
        now = time.time()
        history_window = max(
            3600 + 180,
            int(values.get("common_stall_dl_timeout_minutes", 0) or 0) * 60 + 180,
        )
        delete_limit = int(
            values.get(
                "magic_max_delete_per_cycle",
                DEFAULT_MAGIC_MAX_DELETE_PER_CYCLE,
            )
            or 0
        )
        deleted = 0
        for task in tasks:
            if delete_limit > 0 and deleted >= delete_limit:
                break
            torrent_hash = str(task.get("hash", "")).strip()
            record = rows.get(torrent_hash.lower())
            if not record or float(task.get("progress", 0) or 0) >= 1:
                continue
            history = self.state.metrics_for_hash(torrent_hash, now - history_window)
            reason = MagicPolicy._magic_retention_reason(task, record, history, values, now)
            if not reason:
                continue
            qbit.delete_torrent(torrent_hash, True)
            self.state.record_action(
                action_type="delete",
                snapshot_seq=self.runtime._last_snapshot_seq or None,
                qbit_hashes=[torrent_hash],
                estimated_delta_a=-float(record.get("local_a") or record.get("candidate_a") or 0),
                wait_until_unix=None,
                status="success",
                reason=reason,
                message=str(task.get("name", record.get("name", ""))),
            )
            if reason.startswith("stallDL "):
                self.state.set_cooldown(
                    str(record.get("mteam_id", "")),
                    int(values.get("common_stall_dl_cooldown_hours", 0) or 0),
                    "stallDL",
                    now,
                )
            self.state.remove_hash(torrent_hash)
            self.runtime.note_removed_hash(torrent_hash, values)
            deleted += 1
        return deleted

    def _handle_excess(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        snapshot: dict[str, Any],
        values: dict[str, Any],
    ) -> int:
        final = number(snapshot.get("site_final_bs"))
        target = float(values.get("magic_target_bonus", 42) or 0)
        margin = float(values.get("magic_excess_pause_margin_bonus", 1.0) or 1.0)
        seq = int(snapshot.get("snapshot_seq", 0) or 0)
        if target <= 0 or final is None or final <= target + margin:
            self.runtime._high_snapshot_seq = None
            self.runtime._excess_handled_seq = None
            self.state.finish_pending_actions(
                "pause",
                "网站最终值连续超过目标",
                "observed",
            )
            return 0
        if self.state.has_pending_action("pause", "网站最终值连续超过目标"):
            self.runtime._controller_state = "HOLD"
            return 0
        if self.runtime._high_snapshot_seq is None:
            self.runtime._high_snapshot_seq = seq
            self.runtime._controller_state = "EXCESS_PENDING"
            return 0
        if self.runtime._high_snapshot_seq == seq or self.runtime._excess_handled_seq == seq:
            return 0
        rows = {str(row.get("qbit_hash", "")).lower(): row for row in self.state.rows()}
        choices = []
        for task in tasks:
            torrent_hash = str(task.get("hash", "")).lower()
            row = rows.get(torrent_hash)
            if not row or str(task.get("state", "")).lower() in {"paused", "pausedup", "pauseddl"}:
                continue
            contribution = float(row.get("local_a") or row.get("candidate_a") or 0)
            choices.append((contribution, torrent_hash, row))
        if not choices:
            self.runtime._excess_handled_seq = seq
            self.runtime._controller_state = "HOLD"
            return 0
        choices.sort(key=lambda item: (item[0], -int(item[2].get("size_bytes", 0) or 0)))
        pause_limit = int(
            values.get(
                "magic_max_delete_per_cycle",
                DEFAULT_MAGIC_MAX_DELETE_PER_CYCLE,
            )
            or 0
        )
        selected = choices if pause_limit <= 0 else choices[:pause_limit]
        hashes = [item[1] for item in selected]
        qbit.pause_torrents(hashes)
        action_id = self.state.record_action(
            action_type="pause",
            snapshot_seq=seq,
            qbit_hashes=hashes,
            estimated_delta_a=-sum(item[0] for item in selected),
            wait_until_unix=time.time()
            + max(60, int(values.get("magic_snapshot_interval_seconds", 300) or 300)),
            status="pending_site",
            reason="网站最终值连续超过目标",
            message=", ".join(hashes),
        )
        self.state.set_pause_source(
            hashes, "target", action_id=action_id, reason="网站最终值超出目标"
        )
        self.runtime._excess_handled_seq = seq
        self.runtime._controller_state = "HOLD"
        self.runtime._set_status(last_message=f"已暂停 {len(hashes)} 个超量刷魔任务")
        return len(hashes)

    def _resume_target_paused(
        self, qbit: Any, snapshot: dict[str, Any], values: dict[str, Any]
    ) -> int:
        if self.runtime._controller_state != "FILLING":
            return 0
        hashes = self.state.resume_target_paused()
        if not hashes:
            return 0
        qbit.resume_torrents(hashes)
        self.state.clear_pause_source(hashes)
        self.state.record_action(
            action_type="resume",
            snapshot_seq=int(snapshot.get("snapshot_seq", 0) or 0) or None,
            qbit_hashes=hashes,
            estimated_delta_a=sum(
                float(row.get("local_a") or row.get("candidate_a") or 0)
                for row in self.state.rows()
                if str(row.get("qbit_hash", "")).lower() in {value.lower() for value in hashes}
            ),
            wait_until_unix=None,
            status="success",
            reason="网站最终值低于恢复阈值",
        )
        return len(hashes)
