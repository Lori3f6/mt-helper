"""Background service that estimates and manages M-Team magic tasks."""

from __future__ import annotations

import math
import time
from datetime import UTC, datetime
from typing import Any, Mapping

from ..drivers import find_added_task
from ..download_admission import add_site_torrent
from ..errors import ApiError, WebAppError
from ..formatting import make_torrent_name
from ..magic_score import (
    BYTES_PER_GIB,
    formula_base,
    integer,
    number,
    parameters_from_mapping,
    torrent_contribution,
)
from .constants import (
    DEFAULT_MAGIC_MIN_FREE_SPACE_GB,
    DEFAULT_MAGIC_REPLACEMENT_COOLDOWN_HOURS,
    DEFAULT_MAGIC_REPLACEMENT_MIN_DELTA_B,
    DEFAULT_MAGIC_REPLACEMENT_MIN_DENSITY_GAIN,
    DEFAULT_MAGIC_REPLACEMENT_VERIFY_SNAPSHOTS,
    DEFAULT_MAGIC_REPLACEMENT_VERIFY_TIMEOUT_SECONDS,
    DEFAULT_MAGIC_SITE_INTERVAL_SECONDS,
    DEFAULT_MAX_TOTAL_TASKS,
)
from .policy import MagicPolicy


class MagicReplacements:
    def __init__(self, runtime, budget, candidates):
        self.runtime = runtime
        self.settings = runtime.settings
        self.state = runtime.state
        self.budget = budget
        self.candidates = candidates

    def _replacement_pair(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        snapshot: Mapping[str, Any],
        candidates: list[dict[str, Any]],
        values: Mapping[str, Any],
    ) -> dict[str, Any] | None:
        """Select the best one-for-one replacement pair for one snapshot."""

        if (
            self.runtime._controller_state != "FILLING"
            or snapshot.get("source_status") != "success"
        ):
            return None
        snapshot_age = time.time() - float(snapshot.get("fetched_unix", 0) or 0)
        if snapshot_age > max(
            60, int(values.get("magic_max_site_snapshot_age_seconds", 600) or 600)
        ):
            return None
        site_a = number(snapshot.get("site_a"))
        snapshot_id = int(snapshot.get("id", 0) or 0)
        snapshot_seq = int(snapshot.get("snapshot_seq", 0) or 0)
        if site_a is None or snapshot_id <= 0 or snapshot_seq <= 0:
            return None
        free_space = MagicPolicy._safe_free_space(qbit)
        if free_space is None:
            return None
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
        total_limit = max(
            1,
            int(
                values.get("common_max_total_tasks", DEFAULT_MAX_TOTAL_TASKS)
                or DEFAULT_MAX_TOTAL_TASKS
            ),
        )
        if len(tasks) >= total_limit:
            return None
        budget = self.budget._replacement_budget(values)
        max_space = budget.get("max_space_bytes")
        used_bytes = int(budget.get("magic_used_bytes", 0) or 0)
        params = parameters_from_mapping(snapshot.get("formula_params"))
        existing_ids = {str(row.get("mteam_id", "")) for row in self.state.rows()}
        eligible = self.candidates._eligible_candidate_rows(candidates, values, existing_ids)
        if not eligible:
            return None

        by_hash = {
            str(task.get("hash", "")).lower(): task
            for task in tasks
            if str(task.get("hash", "")).strip()
        }
        magic_rows = self.state.rows()
        old_items: list[dict[str, Any]] = []
        for row in magic_rows:
            torrent_hash = str(row.get("qbit_hash", "")).strip().lower()
            task = by_hash.get(torrent_hash)
            if not task or float(task.get("progress", 0) or 0) < 1:
                continue
            if str(row.get("pause_source", "none")) in {"manual", "replacement"}:
                continue
            task_state = str(task.get("state", "")).lower().replace("_", "")
            if task_state in {"paused", "pauseddl", "pausedup"}:
                continue
            if self.state.is_in_cooldown(str(row.get("mteam_id", ""))):
                continue
            if int(row.get("last_site_snapshot_id", 0) or 0) != snapshot_id:
                continue
            old_local_a = number(row.get("local_a"))
            old_size = int(row.get("size_bytes", 0) or 0)
            if old_local_a is None or old_local_a <= 0 or old_size <= 0:
                continue
            old_density = old_local_a / (old_size / BYTES_PER_GIB)
            if not math.isfinite(old_density) or old_density <= 0:
                continue
            old_items.append(
                {
                    "row": row,
                    "task": task,
                    "old_hash": str(task.get("hash", "")),
                    "old_local_a": old_local_a,
                    "old_size_bytes": old_size,
                    "old_density": old_density,
                }
            )
        if not old_items:
            return None

        pairs: list[dict[str, Any]] = []
        for candidate in eligible:
            new_size = int(candidate.get("size_bytes", 0) or 0)
            created_at = candidate.get("created_at", "")
            predicted_seeders = integer(candidate.get("predicted_seeders"), None)
            if predicted_seeders is None:
                predicted_seeders = max(1, (integer(candidate.get("seeders"), 0) or 0) + 1)
            new_local_a = torrent_contribution(
                new_size,
                created_at,
                max(1, predicted_seeders),
                params=params,
            )
            if new_local_a is None or new_local_a <= 0 or new_size <= 0:
                continue
            new_density = new_local_a / (new_size / BYTES_PER_GIB)
            if not math.isfinite(new_density) or new_density <= 0:
                continue
            for old in old_items:
                delta_a = new_local_a - old["old_local_a"]
                if delta_a <= 0:
                    continue
                density_gain = new_density / old["old_density"] - 1.0
                if density_gain < float(
                    values.get(
                        "magic_replacement_min_density_gain",
                        DEFAULT_MAGIC_REPLACEMENT_MIN_DENSITY_GAIN,
                    )
                    or 0
                ):
                    continue
                delta_b = formula_base(site_a + delta_a, params) - formula_base(site_a, params)
                if delta_b < float(
                    values.get(
                        "magic_replacement_min_delta_b",
                        DEFAULT_MAGIC_REPLACEMENT_MIN_DELTA_B,
                    )
                    or 0
                ):
                    continue
                size_delta = new_size - old["old_size_bytes"]
                if size_delta > MagicPolicy._replacement_size_delta_limit(
                    old["old_size_bytes"], values, budget
                ):
                    continue
                if max_space is not None and used_bytes + new_size > int(max_space):
                    continue
                if free_space - new_size < min_free:
                    continue
                pairs.append(
                    {
                        "old": old,
                        "candidate": candidate,
                        "new_local_a": new_local_a,
                        "new_density": new_density,
                        "delta_a": delta_a,
                        "density_gain_ratio": density_gain,
                        "delta_b_formula": delta_b,
                        "size_delta_bytes": size_delta,
                        "site_a": site_a,
                        "site_final_b": number(snapshot.get("site_final_bs")),
                        "site_count": integer(snapshot.get("site_count")),
                        "snapshot_id": snapshot_id,
                        "snapshot_seq": snapshot_seq,
                    }
                )
        if not pairs:
            return None
        pairs.sort(
            key=lambda pair: (
                -float(pair["delta_b_formula"]),
                -float(pair["density_gain_ratio"]),
                int(pair["size_delta_bytes"]),
                -float(pair["new_local_a"]),
                int(pair["candidate"].get("size_bytes", 0) or 0),
                str(pair["candidate"].get("mteam_id", "")),
            )
        )
        return pairs[0]

    def _start_replacement_if_available(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        snapshot: dict[str, Any],
        candidates: list[dict[str, Any]],
        values: dict[str, Any],
    ) -> dict[str, Any]:
        if self.state.pending_replacements(1):
            return {"started": 0}
        pair = self._replacement_pair(qbit, tasks, snapshot, candidates, values)
        if not pair:
            return {"started": 0}
        old = pair["old"]
        candidate = pair["candidate"]
        torrent_id = str(candidate.get("mteam_id", ""))
        category = str(values.get("magic_category", "刷魔")).strip()
        tags = str(values.get("magic_tags", "刷魔")).strip()
        save_path = str(
            values.get("common_save_path", values.get("magic_save_path", "/downloads"))
        ).strip()
        details = (
            candidate.get("raw", {}).get("details")
            if isinstance(candidate.get("raw"), Mapping)
            else {}
        )
        details = details if isinstance(details, Mapping) else {"name": candidate.get("name", "")}
        name = make_torrent_name(torrent_id, dict(details), category)
        action_id = ""
        qbit_hash = ""
        try:
            current_tasks = qbit.tasks()
            if len(current_tasks) >= max(
                1,
                int(
                    values.get("common_max_total_tasks", DEFAULT_MAX_TOTAL_TASKS)
                    or DEFAULT_MAX_TOTAL_TASKS
                ),
            ):
                return {"started": 0}
            current_hashes = {str(task.get("hash", "")).lower() for task in current_tasks}
            if str(old["old_hash"]).lower() not in current_hashes:
                return {"started": 0}
            self._check_replacement_capacity(qbit, current_tasks, candidate, values)
            mt = self.runtime.site_factory(values)
            url = self.runtime._api_call(values, mt.get_download_url, torrent_id)
            response = add_site_torrent(
                self.runtime, qbit=qbit, site_driver=mt, values=values,
                torrent_id=torrent_id, size_bytes=int(candidate.get("size_bytes", 0) or 0),
                category=category, tags=tags, name=name, save_path=save_path,
                purpose="magic", url=url, check_cancelled=self.runtime._check_stopped,
                size_resolved=lambda actual_size: candidate.update(size_bytes=actual_size),
            )
            if response and response.lower() not in {"ok.", "ok"} and not response.startswith("{"):
                raise ApiError(f"qBittorrent 添加替换任务返回异常：{response}")
            matched = find_added_task(qbit, name, prefix=f"[{torrent_id}]")
            qbit_hash = str(matched.get("hash", "")) if matched else ""
            if not qbit_hash:
                raise ApiError("qBittorrent 添加替换任务后未找到任务 hash")
            now = time.time()
            interval = max(
                60,
                int(
                    values.get(
                        "magic_snapshot_interval_seconds", DEFAULT_MAGIC_SITE_INTERVAL_SECONDS
                    )
                    or DEFAULT_MAGIC_SITE_INTERVAL_SECONDS
                ),
            )
            timeout = max(
                60,
                int(
                    values.get(
                        "magic_replacement_verify_timeout_seconds",
                        DEFAULT_MAGIC_REPLACEMENT_VERIFY_TIMEOUT_SECONDS,
                    )
                    or DEFAULT_MAGIC_REPLACEMENT_VERIFY_TIMEOUT_SECONDS
                ),
            )
            deadline = now + max(timeout, interval)
            action_id, replacement_id = self.state.record_replacement_start(
                old_mteam_id=str(old["row"].get("mteam_id", "")),
                new_mteam_id=torrent_id,
                old_hash=str(old["old_hash"]),
                new_hash=qbit_hash,
                name=name,
                category=category,
                tags=tags,
                size_bytes=int(candidate.get("size_bytes", 0) or 0),
                discount=str(candidate.get("discount", "")),
                free_end_at=str(candidate.get("discount_end_at", "")),
                mteam_created_at=str(candidate.get("created_at", "")),
                seeders=integer(candidate.get("seeders")),
                leechers=integer(candidate.get("leechers")),
                candidate_a=float(pair["new_local_a"]),
                density=float(pair["new_density"]),
                snapshot_seq=pair["snapshot_seq"],
                old_size_bytes=int(old["old_size_bytes"]),
                old_local_a=float(old["old_local_a"]),
                new_local_a=float(pair["new_local_a"]),
                delta_a=float(pair["delta_a"]),
                old_density=float(old["old_density"]),
                new_density=float(pair["new_density"]),
                density_gain_ratio=float(pair["density_gain_ratio"]),
                site_a_before=pair["site_a"],
                site_final_b_before=pair["site_final_b"],
                site_count_before=pair["site_count"],
                delta_b_formula=float(pair["delta_b_formula"]),
                validate_after_unix=now + interval,
                validation_min_snapshot_seq=pair["snapshot_seq"] + 1,
                validation_deadline_unix=deadline,
                reason=f"替换 {old['row'].get('mteam_id', '')}",
                action_message=f"{old['row'].get('mteam_id', '')} -> {torrent_id}",
            )
            self.state.set_pause_source(
                [qbit_hash], "none", action_id=action_id, reason="替换任务等待验证"
            )
            self.runtime._controller_state = "WAIT_SITE"
            return {
                "started": 1,
                "replacement_id": replacement_id,
                "old_mteam_id": str(old["row"].get("mteam_id", "")),
                "new_mteam_id": torrent_id,
            }
        except Exception as exc:
            if qbit_hash:
                try:
                    qbit.delete_torrent(qbit_hash, True)
                except Exception:
                    pass
                self.state.remove_hash(qbit_hash, mark_replacements=False)
            if action_id:
                self.state.update_action(action_id, status="error", message=str(exc))
            self.candidates._record_candidate_failure(candidate, exc, values)
            return {"started": 0, "message": str(exc)}

    def _check_replacement_capacity(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        candidate: Mapping[str, Any],
        values: Mapping[str, Any],
    ) -> None:
        total_limit = max(
            1,
            int(
                values.get("common_max_total_tasks", DEFAULT_MAX_TOTAL_TASKS)
                or DEFAULT_MAX_TOTAL_TASKS
            ),
        )
        if len(tasks) >= total_limit:
            raise WebAppError(f"qBittorrent 任务数已达到 {total_limit}")
        candidate_size = int(candidate.get("size_bytes", 0) or 0)
        budget = self.budget._replacement_budget(values)
        max_space = budget.get("max_space_bytes")
        if max_space is not None and int(
            budget.get("magic_used_bytes", 0) or 0
        ) + candidate_size > int(max_space):
            raise WebAppError("刷魔任务同时保留新旧任务时会超过空间上限")
        free_space = MagicPolicy._safe_free_space(qbit)
        if free_space is None:
            raise WebAppError("无法读取 qBittorrent 剩余空间")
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
        if free_space - candidate_size < min_free:
            raise WebAppError("qBittorrent 剩余空间低于刷魔安全下限")

    def _process_pending_replacements(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        snapshot: dict[str, Any] | None,
        values: dict[str, Any],
    ) -> dict[str, int]:
        result = {"completed": 0, "failed": 0}
        pending = self.state.pending_replacements(20)
        if not pending:
            return result
        task_map = {
            str(task.get("hash", "")).lower(): task
            for task in tasks
            if str(task.get("hash", "")).strip()
        }
        snapshot_ok = bool(snapshot and snapshot.get("source_status") == "success")
        now = time.time()
        for replacement in pending:
            replacement_id = int(replacement.get("replacement_id", 0) or 0)
            old_hash = str(replacement.get("old_hash", "")).strip()
            new_hash = str(replacement.get("new_hash", "")).strip()
            old_task = task_map.get(old_hash.lower())
            new_task = task_map.get(new_hash.lower())
            if not old_task or not new_task:
                self._fail_replacement(
                    replacement,
                    qbit,
                    new_task,
                    "替换任务中的 qBittorrent 任务已不存在",
                    values,
                )
                result["failed"] += 1
                continue
            old_state = str(old_task.get("state", "")).lower().replace("_", "")
            old_records = self.state.record_map()
            old_record_for_state = old_records.get(old_hash.lower())
            old_pause_source = str(
                old_record_for_state.get("pause_source", "") if old_record_for_state else ""
            )
            if (
                old_state in {"paused", "pauseddl", "pausedup"} and old_pause_source != "target"
            ) or old_pause_source == "manual":
                self._fail_replacement(
                    replacement,
                    qbit,
                    new_task,
                    "旧任务已被用户暂停或改变状态，保留旧任务",
                    values,
                    status="old_task_changed",
                )
                result["failed"] += 1
                continue
            deadline = float(replacement.get("validation_deadline_unix", 0) or 0)
            if deadline and now > deadline:
                self._fail_replacement(
                    replacement,
                    qbit,
                    new_task,
                    "替换验证超时，保留旧任务",
                    values,
                )
                result["failed"] += 1
                continue
            if not snapshot_ok:
                continue
            snapshot_id = int(snapshot.get("id", 0) or 0)
            snapshot_seq = int(snapshot.get("snapshot_seq", 0) or 0)
            if snapshot_id <= 0 or snapshot_seq < int(
                replacement.get("validation_min_snapshot_seq", 0) or 0
            ):
                continue
            validate_after = float(replacement.get("validate_after_unix", 0) or 0)
            if validate_after and now < validate_after:
                continue
            records = self.state.record_map()
            old_record = records.get(old_hash.lower())
            new_record = records.get(new_hash.lower())
            new_pause_source = str(new_record.get("pause_source", "") if new_record else "")
            if str(new_task.get("state", "")).lower().replace("_", "") in {
                "paused",
                "pauseddl",
                "pausedup",
            } and new_pause_source not in {"target", "replacement"}:
                self._fail_replacement(
                    replacement,
                    qbit,
                    new_task,
                    "新替换任务已被暂停，保留旧任务",
                    values,
                )
                result["failed"] += 1
                continue
            if not old_record or not new_record:
                self._fail_replacement(
                    replacement,
                    qbit,
                    new_task,
                    "替换任务的 SQLite 记录不完整，保留旧任务",
                    values,
                )
                result["failed"] += 1
                continue
            if float(old_task.get("progress", 0) or 0) < 1:
                self._fail_replacement(
                    replacement,
                    qbit,
                    new_task,
                    "旧任务尚未完成，保留旧任务",
                    values,
                    status="old_task_changed",
                )
                result["failed"] += 1
                continue
            if (
                int(old_record.get("last_site_snapshot_id", 0) or 0) != snapshot_id
                or int(new_record.get("last_site_snapshot_id", 0) or 0) != snapshot_id
            ):
                continue
            old_local_a = number(old_record.get("local_a"))
            new_local_a = number(new_record.get("local_a"))
            site_a = number(snapshot.get("site_a"))
            site_final_b = number(snapshot.get("site_final_bs"))
            if old_local_a is None or new_local_a is None or site_a is None or site_final_b is None:
                self._fail_replacement(
                    replacement,
                    qbit,
                    new_task,
                    "验证快照缺少可计算的魔力数据，保留旧任务",
                    values,
                )
                result["failed"] += 1
                continue
            old_size = int(old_record.get("size_bytes", 0) or 0)
            new_size = int(new_record.get("size_bytes", 0) or 0)
            if old_size <= 0 or new_size <= 0:
                self._fail_replacement(
                    replacement,
                    qbit,
                    new_task,
                    "验证任务缺少有效大小，保留旧任务",
                    values,
                )
                result["failed"] += 1
                continue
            old_density = old_local_a / (old_size / BYTES_PER_GIB)
            new_density = new_local_a / (new_size / BYTES_PER_GIB)
            delta_a = new_local_a - old_local_a
            params = parameters_from_mapping(snapshot.get("formula_params"))
            delta_b = formula_base(site_a + delta_a, params) - formula_base(site_a, params)
            density_gain = new_density / old_density - 1 if old_density > 0 else -1
            if (
                delta_a <= 0
                or delta_b
                < float(
                    values.get(
                        "magic_replacement_min_delta_b", DEFAULT_MAGIC_REPLACEMENT_MIN_DELTA_B
                    )
                    or 0
                )
                or density_gain
                < float(
                    values.get(
                        "magic_replacement_min_density_gain",
                        DEFAULT_MAGIC_REPLACEMENT_MIN_DENSITY_GAIN,
                    )
                    or 0
                )
            ):
                self._fail_replacement(
                    replacement,
                    qbit,
                    new_task,
                    f"验证后的收益增量或空间效率未达到设置值，ΔA={delta_a:.3f}，ΔB={delta_b:.3f}，效率提升={density_gain:.1%}",
                    values,
                )
                result["failed"] += 1
                continue
            required = max(
                1,
                min(
                    3,
                    int(
                        values.get(
                            "magic_replacement_verify_snapshots",
                            DEFAULT_MAGIC_REPLACEMENT_VERIFY_SNAPSHOTS,
                        )
                        or 1
                    ),
                ),
            )
            last_snapshot_id = int(replacement.get("validation_snapshot_id", 0) or 0)
            success_count = int(replacement.get("validation_success_count", 0) or 0)
            if last_snapshot_id != snapshot_id:
                success_count += 1
                self.state.update_replacement(
                    replacement_id,
                    validation_success_count=success_count,
                    verified_old_local_a=old_local_a,
                    verified_new_local_a=new_local_a,
                    verified_delta_a=delta_a,
                    verified_delta_b_formula=delta_b,
                    site_final_b_after=site_final_b,
                    site_count_after=integer(snapshot.get("site_count")),
                    validation_snapshot_id=snapshot_id,
                    validated_at=datetime.now(UTC).isoformat(timespec="seconds"),
                    validated_unix=now,
                )
            if success_count < required:
                continue
            if str(old_record.get("pause_source", "none")) == "manual":
                self._fail_replacement(
                    replacement,
                    qbit,
                    new_task,
                    "旧任务已被用户暂停，保留旧任务",
                    values,
                )
                result["failed"] += 1
                continue
            try:
                qbit.delete_torrent(old_hash, True)
                self.state.remove_hash(old_hash, mark_replacements=False)
            except Exception as exc:
                reason = f"验证通过但删除旧任务失败：{exc}"
                self.state.update_replacement(
                    replacement_id,
                    status="pending_validation",
                    failure_reason=reason,
                )
                if replacement.get("action_id"):
                    self.state.update_action(
                        str(replacement["action_id"]), status="pending_validation", message=reason
                    )
                self.runtime._set_status(last_message=reason)
                result["failed"] += 1
                continue
            self.state.set_cooldown(
                str(replacement.get("old_mteam_id", "")),
                int(
                    values.get(
                        "magic_replacement_cooldown_hours", DEFAULT_MAGIC_REPLACEMENT_COOLDOWN_HOURS
                    )
                    or 0
                ),
                "质量替换完成",
                now,
            )
            self.state.update_replacement(
                replacement_id,
                status="completed",
                old_deleted_at=datetime.now(UTC).isoformat(timespec="seconds"),
                old_deleted_unix=now,
                failure_reason="",
            )
            if replacement.get("action_id"):
                self.state.update_action(
                    str(replacement["action_id"]),
                    status="success",
                    message=f"已验证并删除旧任务 {replacement.get('old_mteam_id', '')}",
                )
            result["completed"] += 1
        return result

    def _fail_replacement(
        self,
        replacement: Mapping[str, Any],
        qbit: Any,
        new_task: Mapping[str, Any] | None,
        reason: str,
        values: Mapping[str, Any],
        *,
        status: str = "validation_failed",
    ) -> None:
        new_hash = str(replacement.get("new_hash", "")).strip()
        if new_task and new_hash:
            state = str(new_task.get("state", "")).lower().replace("_", "")
            if state not in {"paused", "pauseddl", "pausedup"}:
                try:
                    qbit.pause_torrents([new_hash])
                    self.state.set_pause_source([new_hash], "replacement", reason=reason)
                except Exception as exc:
                    reason = f"{reason}；暂停新任务失败：{exc}"
        replacement_id = int(replacement.get("replacement_id", 0) or 0)
        self.state.update_replacement(
            replacement_id,
            status=status,
            validated_at=datetime.now(UTC).isoformat(timespec="seconds"),
            validated_unix=time.time(),
            failure_reason=reason,
        )
        action_id = str(replacement.get("action_id", "")).strip()
        if action_id:
            self.state.update_action(action_id, status="error", message=reason)
        self.runtime._set_status(last_message=reason)
