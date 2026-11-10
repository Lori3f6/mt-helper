"""SQLite-backed M-Team brushing and its background scheduler."""

from __future__ import annotations

import time
from typing import Any

from ..brush_score import efficiency_reference, torrent_efficiency
from ..errors import TorrentAlreadyExists, WebAppError
from ..formatting import format_bytes
from ..settings_schema import is_qbit_configured
from .constants import EFFICIENCY_MIN_SAMPLE_TASKS, EVICT_REASON_PREFIX
from .deletion_report import deletion_snapshot
from .policy import BrushPolicy
from .runtime import BrushRuntime
from .rss import parse_datetime


class BrushRetention:
    def __init__(self, runtime: BrushRuntime):
        self.runtime = runtime
        self.state = runtime.state
        self.settings = runtime.settings
        self.last_recovery_message = ""

    def _check_retention(self, values: dict[str, Any]) -> dict[str, Any]:
        with self.runtime._http_cancellation_scope():
            return self._check_retention_inner(values)

    def _check_retention_inner(self, values: dict[str, Any]) -> dict[str, Any]:
        self.runtime._check_stopped()
        if not is_qbit_configured(values):
            raise WebAppError("请先设置 qBittorrent WebUI 地址")

        qbit = self.runtime._qbit_client(values)
        qbit.login()
        tasks = qbit.tasks()
        self.state.refresh_protection(tasks)
        self.runtime._check_stopped()
        # 这里不调 reconcile。它只由刷流周期（和停用时的 _sync_only）调用：保种线程手上
        # 是一份可能更旧的任务列表，用它去对账会把刷流周期刚加进来的任务当成「已消失」
        # 删掉。追踪记录直接读数据库，对不上的记录留给下一轮刷流周期清理。
        by_hash = {str(task.get("hash", "")).lower(): task for task in tasks if task.get("hash")}
        tracked_rows = {
            str(row.get("qbit_hash", "")).lower(): row
            for row in self.state.rows()
            if row.get("qbit_hash")
        }
        tracked_hashes = set(tracked_rows)
        history_window = 65 * 60
        now = time.time()
        self.state.purge_logs(BrushPolicy._log_retention_days(values), now)
        self.state.purge_expired_cooldowns(
            now,
            24,
        )
        self.runtime._set_progress(10, f"读取已追踪任务（{len(tracked_hashes)} 个）", "retention")
        # 先量一遍每个任务的实测上传效率，参照值是这些效率的中位数，得先收集齐。
        upload_rates: dict[str, float | None] = {}
        efficiencies: list[float | None] = []
        tracked_total = len(tracked_hashes)
        histories = self.state.metrics_batch(tracked_hashes, now - history_window)
        for index, torrent_hash in enumerate(tracked_hashes):
            self.runtime._check_stopped()
            self.runtime._set_progress(
                10 + 32 * index / max(1, tracked_total),
                f"统计上传效率（{index + 1}/{tracked_total}）",
                "retention",
            )
            task = by_hash.get(torrent_hash)
            if not task:
                continue
            history = histories.get(torrent_hash, [])
            upload_rate = BrushPolicy._upload_rate_bytes_per_hour(history, now)
            upload_rates[torrent_hash] = upload_rate
            record = tracked_rows.get(torrent_hash) or {}
            efficiencies.append(
                torrent_efficiency(upload_rate, record.get("size_bytes") or task.get("size"))
            )

        reference = efficiency_reference(efficiencies, EFFICIENCY_MIN_SAMPLE_TASKS)

        metric_entries = []
        for index, torrent_hash in enumerate(tracked_hashes):
            self.runtime._check_stopped()
            self.runtime._set_progress(
                42 + 16 * index / max(1, tracked_total),
                f"记录任务指标（{index + 1}/{tracked_total}）",
                "retention",
            )
            task = by_hash.get(torrent_hash)
            if not task:
                continue
            record = tracked_rows.get(torrent_hash)
            score = BrushPolicy._task_score(task, record, upload_rates.get(torrent_hash), reference)
            metric_entries.append((task, record, score))
        self.runtime._check_stopped()
        self.state.record_metrics(metric_entries, now=now)

        deleted, _ = self.reclaim_space(qbit, values)
        message = f"保种检查完成，删除 {deleted} 个刷流任务"
        if self.last_recovery_message:
            message += f"；{self.last_recovery_message}"
        return {"deleted": deleted, "message": message}

    def space_snapshot(self, qbit, values, *, reserved_bytes=0):
        admission = self.runtime.download_admission
        if admission is not None:
            return admission.space_snapshot(values, qbit)
        tasks = qbit.tasks()
        free = qbit.free_space()
        pending = sum(BrushPolicy._task_pending_bytes(task) for task in tasks)
        reserved_bytes = max(0, reserved_bytes(tasks) if callable(reserved_bytes) else reserved_bytes)
        return {"tasks": tasks, "free_bytes": free, "pending_bytes": pending,
                "reserved_bytes": reserved_bytes, "available_bytes": free - pending - reserved_bytes}

    def quota_reason(self, budget, values, required_bytes):
        """Count live unprotected ownership plus additions not visible yet."""
        tasks = budget["tasks"]
        provider = self.runtime.brush_state_provider
        stores = list(provider().values()) if provider else [self.state]
        own, managed = set(), set()
        for store in stores:
            store.refresh_protection(tasks)
            hashes = {str(row["qbit_hash"]).lower() for row in store.rows()
                      if row.get("qbit_hash") and not row.get("protected")}
            managed.update(hashes)
            if store is self.state:
                own.update(hashes)
        global_provider = self.runtime.global_hash_provider
        if global_provider:
            managed.update(str(h).lower() for h in global_provider(tasks))
        local_size = sum(BrushPolicy._task_size_bytes(t) for t in tasks
                         if str(t.get("hash", "")).lower() in own)
        total_size = sum(BrushPolicy._task_size_bytes(t) for t in tasks
                         if str(t.get("hash", "")).lower() in managed)
        admission = self.runtime.download_admission
        if admission is not None:
            visible = {str(t.get(k) or "").lower() for t in tasks
                       for k in ("hash", "infohash_v1", "infohash_v2")}
            for entry in admission.pending():
                if (entry["client_id"] != admission.client_id(values)
                        or entry["purpose"] != "brush"
                        or visible.intersection(entry["info_hashes"])):
                    continue
                total_size += entry["size_bytes"]
                if entry["site_id"] == self.runtime.site_policy.site_id:
                    local_size += entry["size_bytes"]
        else:
            local_size += budget["reserved_bytes"]
            total_size += budget["reserved_bytes"]
        return BrushPolicy._space_rejection_reason(
            local_size, budget["available_bytes"], values, required_bytes,
            global_size=total_size, check_physical=False,
        )

    @staticmethod
    def _release_confirmed(operation, budget):
        """Progress or a partial/cached free-space update must not unlock deletion."""
        task = operation["task"]
        if any(str(t.get("hash", "")).lower() == str(task["hash"]).lower()
               for t in budget["tasks"]):
            return False
        expected = BrushPolicy._task_size_bytes(task)
        # Older persisted operations have no physical baseline. Still require the
        # entire expected budget gain, never merely a positive fluctuation.
        free_before = operation.get("free_bytes")
        available = budget["available_bytes"]
        if "task_hashes" in operation:
            # Downloads accepted while waiting must not make the original
            # release impossible to confirm forever.
            original = set(operation["task_hashes"])
            available += sum(BrushPolicy._task_size_bytes(t) for t in budget["tasks"]
                             if str(t.get("hash", "")).lower() not in original)
            available += budget["reserved_bytes"] - operation.get("reserved_bytes", 0)
        return (available >= operation["available"] + expected
                and (free_before is None or budget["free_bytes"] != free_before))

    def reclaim_space(
        self, qbit, values: dict[str, Any], *, required_bytes=0, reserved_bytes=0,
        candidate_hashes=None,
    ) -> tuple[int, int]:
        """Reclaim this site only until the reserve covers a verified new candidate."""
        with self.runtime._reconcile_lock:
            self.last_recovery_message = ""
            return self._reclaim_space_inner(
                qbit, values, max(0, required_bytes), reserved_bytes, candidate_hashes or set(),
            )

    def _reclaim_space_inner(
        self, qbit, values: dict[str, Any], required_bytes: int, reserved_bytes,
        candidate_hashes: set[str],
    ) -> tuple[int, int]:
        provider = self.runtime.brush_state_provider
        all_stores = list(provider().values()) if provider else [self.state]
        stores = [self.state]  # Ownership, rather than the shared physical disk, limits deletion.
        deleted = freed = 0
        while True:
            self.runtime._check_stopped()
            budget = self.space_snapshot(qbit, values, reserved_bytes=reserved_bytes)
            tasks = budget["tasks"]
            available = budget["available_bytes"]
            for task in tasks:
                if candidate_hashes.intersection(str(task.get(key) or "").lower()
                                                for key in ("hash", "infohash_v1", "infohash_v2")):
                    raise TorrentAlreadyExists(task)
            # Another site's asynchronous deletion may still release enough disk.
            # Wait for it without deleting or rewriting that site's task records.
            foreign_waiting = any(
                not self._release_confirmed(operation, budget)
                for store in all_stores if store is not self.state
                if (operation := store.pending_space_deletion())
            )
            if foreign_waiting:
                self.last_recovery_message = "等待其他站点已发出的删除释放空间；本站不会删除其他站点任务"
                break
            pending = next(((store, operation) for store in stores
                            if (operation := store.pending_space_deletion())), None)
            if pending:
                store, operation = pending
                task, record = operation["task"], operation["record"]
                torrent_hash = str(task["hash"])
                if not self._release_confirmed(operation, budget):
                    self.last_recovery_message = "等待上次删除任务及磁盘空间释放，暂缓继续清理"
                    break
                self._record_space_deletion(store, task, record, operation["snapshot"], operation.get("required_bytes", 0))
                store.set_pending_space_deletion(None)
                deleted += 1
                freed += BrushPolicy._task_size_bytes(task)
                continue
            physical_shortage = BrushPolicy._needs_space_recovery(
                available - required_bytes, values, for_download=required_bytes > 0,
            )
            quota_shortage = self.quota_reason(budget, values, required_bytes) if required_bytes else ""
            if not physical_shortage and not quota_shortage:
                break
            # A candidate larger than the entire quota can never fit.
            if required_bytes and BrushPolicy._space_rejection_reason(
                0, available, values, required_bytes, global_size=0, check_physical=False,
            ):
                self.last_recovery_message = "新种本身超过容量上限，不删除已有任务"
                break
            # Refresh this site's category protection before every individual deletion.
            records = {}
            for store in stores:
                store.refresh_protection(tasks)
                for row in store.rows():
                    if row.get("qbit_hash") and not row.get("protected"):
                        records[str(row["qbit_hash"]).lower()] = (store, row)
            candidates = [task for task in tasks
                          if str(task.get("hash", "")).lower() in records
                          and float(task.get("progress", 0) or 0) >= 1]
            if not candidates:
                self.last_recovery_message = "剩余空间仍达到下限，本站没有可清理的已完成任务（保留任务不参与清理，不删除其他站点任务）"
                break

            if quota_shortage:
                reclaimable = sum(BrushPolicy._task_size_bytes(t) for t in candidates)
                if self.quota_reason(budget, values, required_bytes - reclaimable):
                    self.last_recovery_message = "本站可清理任务不足以容纳新种，保留已有任务，不删除其他站点任务"
                    break

            def added_at(task):
                record = records[str(task["hash"]).lower()][1]
                try:
                    timestamp = float(task.get("added_on") or 0)
                except (TypeError, ValueError, OverflowError):
                    timestamp = 0
                recorded = parse_datetime(record.get("added_at"))
                return (timestamp if timestamp > 0 else recorded.timestamp() if recorded else float("inf"),
                        str(task["hash"]).lower())

            task = min(candidates, key=added_at)
            torrent_hash = str(task["hash"])
            store, record = records[torrent_hash.lower()]
            # The shared lock prevents a web protection operation racing this request.
            self.runtime._check_stopped()
            snapshot = deletion_snapshot(task, record, observed_unix=time.time(), delete_files=True)
            snapshot["space_budget"] = {
                key: value for key, value in budget.items() if key != "tasks"
            } | {"candidate_bytes": required_bytes, "quota_reason": quota_shortage}
            operation = {"task": task, "record": record, "available": available,
                         "free_bytes": budget["free_bytes"], "snapshot": snapshot,
                         "task_hashes": [str(t.get("hash", "")).lower() for t in tasks],
                         "reserved_bytes": budget["reserved_bytes"],
                         "required_bytes": required_bytes}
            store.set_pending_space_deletion(operation)
            qbit.delete(torrent_hash, delete_files=True)
            removed = False
            recovered = False
            for _ in range(20):
                self.runtime._check_stopped()
                budget = self.space_snapshot(qbit, values, reserved_bytes=reserved_bytes)
                remaining = budget["tasks"]
                removed = not any(str(item.get("hash", "")).lower() == torrent_hash.lower()
                                  for item in remaining)
                recovered = self._release_confirmed(operation, budget)
                if removed and recovered:
                    break
                time.sleep(0.5)
            if not removed or not recovered:
                self.last_recovery_message = "等待删除任务及磁盘空间释放，暂缓继续清理"
                break
            self._record_space_deletion(store, task, record, snapshot, required_bytes)
            store.set_pending_space_deletion(None)
            deleted += 1
            freed += BrushPolicy._task_size_bytes(task)
        return deleted, freed

    @staticmethod
    def _record_space_deletion(store, task, record, snapshot, required_bytes=0):
        torrent_hash = str(task["hash"])
        quota_reason = snapshot.get("space_budget", {}).get("quota_reason")
        trigger = (f"为新种预留 {format_bytes(required_bytes)}：{quota_reason or '物理空间不足'}"
                   if required_bytes else "剩余空间达到下限")
        store.record_log_event(
            "deleted", source="磁盘超限", mteam_id=str(record.get("mteam_id", "")),
            qbit_hash=torrent_hash, name=str(task.get("name", "")),
            category=str(task.get("category", "")), size_bytes=BrushPolicy._task_size_bytes(task),
            discount=str(record.get("discount", "")),
            reason=f"{EVICT_REASON_PREFIX}({trigger}，优先清理最早加入的任务)",
            message="空间不足，已删除最早加入的已完成刷流任务", task_snapshot=snapshot,
        )
        store.record_deletion_cooldown(str(record.get("mteam_id", "")), 24, "evict", time.time())
        store.remove_hash(torrent_hash)

    def _sync_only(self) -> None:
        with self.runtime._http_cancellation_scope():
            self._sync_only_inner()

    def _sync_only_inner(self) -> None:
        values = self.settings.load()
        if not self.state.count() or not is_qbit_configured(values):
            return
        try:
            qbit = self.runtime._qbit_client(values)
            qbit.login()
            cancellation = self.runtime._current_http_cancellation()
            if cancellation:
                cancellation.raise_if_cancelled()
            with self.runtime._reconcile_lock:
                self.state.reconcile(qbit.tasks())
        except Exception:
            # The next task refresh or brush cycle will retry.  A transient
            # qBittorrent failure must not stop the web service.
            return
