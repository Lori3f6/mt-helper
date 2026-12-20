"""SQLite-backed M-Team brushing and its background scheduler."""

from __future__ import annotations

import time
import logging
import math
from typing import Any

from ..brush_score import efficiency_reference, torrent_efficiency
from ..errors import TorrentAlreadyExists, WebAppError
from ..formatting import format_bytes
from ..diagnostics import redact_diagnostics
from ..settings_schema import is_qbit_configured
from .constants import (
    EFFICIENCY_MIN_SAMPLE_TASKS,
    EVICT_REASON_PREFIX,
    TRACKER_CHECK_INTERVAL_SECONDS,
    TRACKER_UNREGISTERED_MARKER,
)
from .deletion_report import deletion_snapshot
from .policy import BrushPolicy
from .runtime import BrushRuntime
from .rss import parse_datetime


LOGGER = logging.getLogger(__name__)


class BrushRetention:
    def __init__(self, runtime: BrushRuntime):
        self.runtime = runtime
        self.state = runtime.state
        self.settings = runtime.settings
        self.last_recovery_message = ""
        self._content_removal_proofs = {}
        self._last_tracker_check_at = 0.0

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

        free_deleted = self._cleanup_expired_free_incomplete(qbit, by_hash, tracked_rows, now=now)
        tracker_deleted = 0
        mono = time.monotonic()
        if self._last_tracker_check_at == 0.0 or mono - self._last_tracker_check_at >= TRACKER_CHECK_INTERVAL_SECONDS:
            tracker_deleted = self._cleanup_unregistered_trackers(qbit, tasks, tracked_rows, now=now)
            self._last_tracker_check_at = mono
        extra_deleted = free_deleted + tracker_deleted

        space_deleted, _ = self.reclaim_space(qbit, values)
        deleted = space_deleted + extra_deleted
        message = f"保种检查完成，删除 {deleted} 个刷流任务"
        if free_deleted:
            message += f"（免费到期未完成 {free_deleted} 个）"
        if tracker_deleted:
            message += f"（Tracker 未注册 {tracker_deleted} 个）"
        if self.last_recovery_message:
            message += f"；{self.last_recovery_message}"
        return {"deleted": deleted, "message": message}

    def _delete_with_reason(
        self,
        qbit,
        task: dict[str, Any],
        record: dict[str, Any] | None,
        *,
        source: str,
        reason: str,
        message: str,
        now: float,
    ) -> bool:
        torrent_hash = str(task.get("hash") or "").strip()
        if not torrent_hash:
            return False
        stored = record or {}
        try:
            qbit.delete(torrent_hash, delete_files=True)
        except Exception as exc:
            LOGGER.warning("%s 删除任务 %s 失败: %s", source, torrent_hash, redact_diagnostics(str(exc)))
            return False
        self.state.record_log_event(
            "deleted",
            source=source,
            mteam_id=str(stored.get("mteam_id", "")),
            qbit_hash=torrent_hash,
            name=str(task.get("name", "")),
            category=str(task.get("category", "")),
            size_bytes=BrushPolicy._task_size_bytes(task),
            discount=str(stored.get("discount", "")),
            reason=reason,
            message=message,
        )
        try:
            self.state.record_message(
                source=source,
                event_type="deleted",
                severity="warning",
                title=f"{source}：已删除任务",
                message=f"{task.get('name', torrent_hash)}：{message}",
            )
        except Exception:
            pass
        if stored.get("mteam_id"):
            try:
                self.state.record_deletion_cooldown(str(stored["mteam_id"]), 24, "cleanup", now)
            except Exception:
                pass
        self.state.remove_hash(torrent_hash)
        return True

    def _cleanup_expired_free_incomplete(
        self,
        qbit,
        by_hash: dict[str, dict[str, Any]],
        tracked_rows: dict[str, dict[str, Any]],
        *,
        now: float,
    ) -> int:
        deleted = 0
        for torrent_hash, record in list(tracked_rows.items()):
            self.runtime._check_stopped()
            if record.get("protected"):
                continue
            task = by_hash.get(torrent_hash)
            if not task:
                continue
            if float(task.get("progress", 0) or 0) >= 1.0:
                continue
            end_unix = record.get("discount_end_unix")
            if end_unix is None:
                continue
            try:
                deadline = float(end_unix)
            except (TypeError, ValueError):
                continue
            if deadline > 0 and now >= deadline:
                if self._delete_with_reason(
                    qbit,
                    task,
                    record,
                    source="免费到期",
                    reason="免费期已结束且任务未下载完成",
                    message="到达免费截止时间仍未下载完成，已删除任务",
                    now=now,
                ):
                    deleted += 1
                    by_hash.pop(torrent_hash, None)
                    tracked_rows.pop(torrent_hash, None)
        return deleted

    def _cleanup_unregistered_trackers(
        self,
        qbit,
        tasks: list[dict[str, Any]],
        tracked_rows: dict[str, dict[str, Any]],
        *,
        now: float,
    ) -> int:
        tracker_fn = getattr(qbit, "torrent_trackers", None)
        if not callable(tracker_fn):
            return 0
        deleted = 0
        for task in list(tasks):
            self.runtime._check_stopped()
            torrent_hash = str(task.get("hash") or "").strip().lower()
            if not torrent_hash:
                continue
            record = tracked_rows.get(torrent_hash)
            if record and record.get("protected"):
                continue
            try:
                trackers = tracker_fn(torrent_hash)
            except Exception as exc:
                LOGGER.debug("读取任务 %s tracker 状态失败: %s", torrent_hash, exc)
                continue
            if not isinstance(trackers, list):
                continue
            unregistered = any(
                not str(tr.get("url") or "").startswith("**")
                and TRACKER_UNREGISTERED_MARKER in str(tr.get("msg") or "").lower()
                for tr in trackers
                if isinstance(tr, dict)
            )
            if unregistered:
                if self._delete_with_reason(
                    qbit,
                    task,
                    record,
                    source="Tracker失效",
                    reason=TRACKER_UNREGISTERED_MARKER,
                    message="Tracker 返回 torrent not registered with this tracker，已从 qBittorrent 删除任务",
                    now=now,
                ):
                    deleted += 1
                    tracked_rows.pop(torrent_hash, None)
        return deleted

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

    def _release_confirmed(self, operation, budget, qbit=None):
        """Progress or a partial/cached free-space update must not unlock deletion."""
        task = operation["task"]
        if any(str(t.get("hash", "")).lower() == str(task["hash"]).lower()
               for t in budget["tasks"]):
            operation["phase"] = "task_present"
            return False
        operation["phase"] = "completion_unverified"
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
        if (available >= operation["available"] + expected
                and (free_before is None or budget["free_bytes"] != free_before)):
            operation["phase"] = "confirmed"
            return True
        # Logical size is not guaranteed reclaimed allocation: hard links, sparse
        # files and unrelated disk writers invalidate a net-growth comparison.
        # An explicit content-deleted alert supplies independent completion proof.
        check = getattr(qbit, "content_removed_at", None)
        stamp = operation.get("requested_at")
        if stamp is None:
            observed = parse_datetime(operation.get("snapshot", {}).get("observed_at"))
            stamp = observed.timestamp() if observed else None
        name = str(task.get("name") or "")
        if not name or not isinstance(stamp, (int, float)):
            return False
        key = (str(task["hash"]).lower(), stamp)
        if key not in self._content_removal_proofs:
            completed = operation.get("content_removed_at")
            if completed is None:
                if not callable(check):
                    return False
                try:
                    completed = check(name, stamp)
                except WebAppError as exc:
                    operation["last_probe_error"] = redact_diagnostics(str(exc))
                    return False  # Missing/disabled logs never authorize another deletion.
            if (not isinstance(completed, (int, float)) or isinstance(completed, bool)
                    or not math.isfinite(completed) or completed < int(stamp)):
                return False
            operation["content_removed_at"] = completed
            operation.pop("last_probe_error", None)
            self._content_removal_proofs = {
                k: v for k, v in self._content_removal_proofs.items()
                if time.monotonic() - v[0] < 600
            }
            self._content_removal_proofs[key] = (time.monotonic(), completed)
            LOGGER.info("space_deletion_content_confirmed hash=%s requested_at=%s "
                        "content_removed_at=%s free_bytes=%s available_bytes=%s",
                        key[0], stamp, completed, budget["free_bytes"], budget["available_bytes"])
        # Start a local grace period after observing the alert. A new disk sample
        # must follow it, so a cached qBit free-space value cannot cascade deletes.
        seen_at, completed_at = self._content_removal_proofs[key]
        if time.monotonic() - seen_at < 5:
            operation["phase"] = "disk_refresh_settling"
            return False
        # qBit may retain its disk statistic for much longer than five seconds.
        # A content alert alone must not authorize a second deletion while the
        # disk value still equals the pre-delete cached sample.
        if free_before is not None and budget["free_bytes"] == free_before:
            operation["phase"] = "disk_sample_stale"
            return False
        operation["phase"] = "confirmed"
        operation.setdefault("snapshot", {})["release_confirmation"] = {
            "source": "qbit_content_removed_log", "completed_at": completed_at,
            "free_bytes": budget["free_bytes"], "available_bytes": budget["available_bytes"],
        }
        return True

    def _waiting_message(self, operation, budget):
        identifier = str(operation.get("record", {}).get("mteam_id") or operation["task"]["hash"])
        content_confirmed = any(key[0] == str(operation["task"]["hash"]).lower()
                                for key in self._content_removal_proofs)
        if operation.get("phase") == "task_present":
            detail = f"任务仍存在，将按退避间隔自动重试同一任务（已请求 {operation.get('delete_attempts', 1)} 次）；"
        elif content_confirmed or operation.get("content_removed_at") is not None:
            detail = "文件删除已确认，等待 qBittorrent 更新磁盘读数；"
        else:
            detail = "任务已移除，但尚未取得文件删除完成证据，自动复查中；"
        observed = parse_datetime(operation.get("snapshot", {}).get("observed_at"))
        started = operation.get("requested_at") or (observed.timestamp() if observed else time.time())
        age = max(0, int(time.time() - started))
        if age >= 120:
            detail = f"确认异常（已持续 {age // 60} 分钟，自动重查，不会按超时跳过验证）；" + detail
        error = operation.get("last_probe_error") or operation.get("last_delete_error")
        if error:
            detail += f"最近错误：{error}；"
        return (f"等待删除任务及磁盘空间释放确认（任务 {identifier}）；{detail}"
                f"当前可用预算 {format_bytes(budget['available_bytes'])}，"
                f"删除前 {format_bytes(operation['available'])}，"
                f"种子逻辑大小 {format_bytes(BrushPolicy._task_size_bytes(operation['task']))}；"
                "未确认前不会继续删种")

    def _request_delete(self, store, operation, qbit):
        """Persist intent before each idempotent request; recover lost responses."""
        operation["last_request_at"] = time.time()
        operation["delete_attempts"] = int(operation.get("delete_attempts", 0)) + 1
        operation["phase"] = "task_present"
        store.set_pending_space_deletion(operation)
        try:
            qbit.delete(str(operation["task"]["hash"]), delete_files=True)
        except WebAppError as exc:
            operation["last_delete_error"] = redact_diagnostics(str(exc))
            store.set_pending_space_deletion(operation)
            raise
        operation.pop("last_delete_error", None)
        store.set_pending_space_deletion(operation)

    def _retry_pending_delete(self, store, operation, budget, qbit):
        """Only retry the same still-owned, completed, unprotected task."""
        task = next((t for t in budget["tasks"] if str(t.get("hash", "")).lower()
                     == str(operation["task"]["hash"]).lower()), None)
        if task is None:
            return
        if operation.get("content_removed_at") is not None:
            operation["last_probe_error"] = "任务列表与文件删除完成证据不一致，自动重读，暂不重发删除"
            return
        store.refresh_protection(budget["tasks"])
        row = next((r for r in store.rows() if str(r.get("qbit_hash", "")).lower()
                    == str(task["hash"]).lower()), None)
        if row is None or row.get("protected") or float(task.get("progress") or 0) < 1:
            operation["last_probe_error"] = "任务已保留、归属变化或未完成，停止重发删除"
            return
        requested = operation.get("requested_at")
        if requested is not None and float(task.get("added_on") or 0) > requested + 1:
            operation["last_probe_error"] = "任务在删除请求后重新添加，停止重发删除以保护用户操作"
            return
        operation.pop("last_probe_error", None)
        attempts = int(operation.setdefault("delete_attempts", 1))
        last = operation.get("last_request_at", operation.get("requested_at"))
        if last is None:
            observed = parse_datetime(operation.get("snapshot", {}).get("observed_at"))
            last = observed.timestamp() if observed else time.time()
        interval = min(300, 60 * 2 ** min(max(attempts - 1, 0), 3))
        if time.time() - last < interval:
            return
        # Rebase only before retrying this same request, never to unlock a
        # different torrent's deletion from an arbitrary disk fluctuation.
        operation.update(available=budget["available_bytes"], free_bytes=budget["free_bytes"],
                         task_hashes=[str(t.get("hash", "")).lower() for t in budget["tasks"]],
                         reserved_bytes=budget["reserved_bytes"], task=task)
        operation.pop("content_removed_at", None)
        try:
            self._request_delete(store, operation, qbit)
        except WebAppError:
            pass  # Persist the failed attempt and continue automatic backoff.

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
            physical_shortage = BrushPolicy._needs_space_recovery(
                available - required_bytes, values, for_download=required_bytes > 0,
            )
            quota_shortage = self.quota_reason(budget, values, required_bytes) if required_bytes else ""
            needs_recovery = physical_shortage or bool(quota_shortage)
            # Another site's asynchronous deletion may still release enough disk.
            # Wait for it without deleting or rewriting that site's task records.
            foreign_waiting = any(
                not self._release_confirmed(operation, budget, qbit)
                for store in all_stores if store is not self.state
                if (operation := store.pending_space_deletion())
            )
            if foreign_waiting and needs_recovery:
                self.last_recovery_message = "等待其他站点已发出的删除释放空间；本站不会删除其他站点任务"
                break
            pending = next(((store, operation) for store in stores
                            if (operation := store.pending_space_deletion())), None)
            if pending:
                store, operation = pending
                task, record = operation["task"], operation["record"]
                torrent_hash = str(task["hash"])
                if not self._release_confirmed(operation, budget, qbit):
                    if needs_recovery:
                        self._retry_pending_delete(store, operation, budget, qbit)
                        self.last_recovery_message = self._waiting_message(operation, budget)
                    else:
                        self.last_recovery_message = "当前空间充足，历史删除继续后台核验，不阻塞刷流或下载"
                    store.set_pending_space_deletion(operation)
                    break
                self._record_space_deletion(store, task, record, operation["snapshot"], operation.get("required_bytes", 0))
                store.set_pending_space_deletion(None)
                self._content_removal_proofs.pop((str(task["hash"]).lower(), operation.get("requested_at")), None)
                deleted += 1
                freed += BrushPolicy._task_size_bytes(task)
                continue
            if not needs_recovery:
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
                         "required_bytes": required_bytes, "requested_at": time.time()}
            self._request_delete(store, operation, qbit)
            removed = False
            recovered = False
            for _ in range(20):
                self.runtime._check_stopped()
                budget = self.space_snapshot(qbit, values, reserved_bytes=reserved_bytes)
                remaining = budget["tasks"]
                removed = not any(str(item.get("hash", "")).lower() == torrent_hash.lower()
                                  for item in remaining)
                recovered = self._release_confirmed(operation, budget, qbit)
                if removed and recovered:
                    break
                time.sleep(0.5)
            if not removed or not recovered:
                store.set_pending_space_deletion(operation)
                self.last_recovery_message = self._waiting_message(operation, budget)
                break
            self._record_space_deletion(store, task, record, snapshot, required_bytes)
            store.set_pending_space_deletion(None)
            self._content_removal_proofs.pop((str(task["hash"]).lower(), operation.get("requested_at")), None)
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
