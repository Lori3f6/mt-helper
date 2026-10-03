"""Background service that estimates and manages M-Team magic tasks."""

from __future__ import annotations

import math
import time
from datetime import UTC, datetime
from typing import Any, Mapping

from ..drivers import find_added_task
from ..download_admission import add_site_torrent
from ..drivers.http_audit import request_scope
from ..errors import ApiError, WebAppError
from ..formatting import format_bytes, make_torrent_name
from ..magic_score import (
    BYTES_PER_GIB,
    integer,
    number,
    parse_datetime,
    parse_size_bytes,
    torrent_contribution,
)
from .constants import (
    DEFAULT_MAGIC_CANDIDATE_CACHE_SECONDS,
    DEFAULT_MAGIC_MIN_FREE_SPACE_GB,
    DEFAULT_MAX_TOTAL_TASKS,
    ELIGIBLE_DISCOUNTS,
    TWO_X_DISCOUNTS,
)
from .exceptions import MagicStopped
from .policy import MagicPolicy


class MagicCandidates:
    def __init__(self, runtime, budget):
        self.runtime = runtime
        self.settings = runtime.settings
        self.state = runtime.state
        self.budget = budget

    @request_scope("magic.candidates")
    def _discover_candidates(self, values: dict[str, Any]) -> list[dict[str, Any]]:
        mt = self.runtime.site_factory(values)
        discounts = ["FREE"]
        if bool(values.get("magic_allow_2x_free", True)):
            discounts.append("_2X_FREE")
        raw_candidates: list[tuple[str, dict[str, Any], int]] = []
        history_due = self.runtime._candidate_history_due(values)
        for discount in discounts:
            self.runtime._check_stopped()
            requested_discount = discount
            try:
                result = self.runtime._api_call(
                    values,
                    mt.search_magic_candidates,
                    discount,
                    1,
                    200,
                )
            except ApiError:
                if discount != "_2X_FREE":
                    raise
                requested_discount = "FREE_2X"
                result = self.runtime._api_call(
                    values,
                    mt.search_magic_candidates,
                    requested_discount,
                    1,
                    200,
                )
            for item in result.get("items", []):
                if isinstance(item, dict):
                    raw_candidates.append(
                        (requested_discount, item, int(result.get("page", 1) or 1))
                    )
            if history_due:
                history_page = self.runtime._next_history_page(
                    int(result.get("total_pages", 0) or 0)
                )
                if history_page > 1:
                    try:
                        history_result = self.runtime._api_call(
                            values,
                            mt.search_magic_candidates,
                            requested_discount,
                            history_page,
                            200,
                        )
                    except ApiError as exc:
                        self.runtime._record_error(exc, message_prefix="历史候选页读取失败")
                    else:
                        for item in history_result.get("items", []):
                            if isinstance(item, dict):
                                raw_candidates.append(
                                    (
                                        discount,
                                        item,
                                        int(
                                            history_result.get("page", history_page) or history_page
                                        ),
                                    )
                                )

        existing_ids = {str(row.get("mteam_id", "")) for row in self.state.rows()}
        preliminary: list[tuple[float, str, dict[str, Any], int]] = []
        for search_kind, item, page in raw_candidates:
            torrent_id = str(item.get("id", "")).strip()
            if (
                not torrent_id
                or torrent_id in existing_ids
                or self.state.is_in_cooldown(torrent_id)
            ):
                continue
            discount = str(item.get("discount") or search_kind).upper()
            if discount not in ELIGIBLE_DISCOUNTS:
                continue
            created = item.get("created_at") or item.get("createdDate") or ""
            size = parse_size_bytes(item.get("size"))
            seeders = integer(item.get("seeders"), 0) or 0
            estimate = (
                torrent_contribution(size or 0, created, max(1, seeders + 1))
                if size is not None and parse_datetime(created)
                else None
            )
            preliminary.append((float(estimate or 0), search_kind, item, page))
        preliminary.sort(
            key=lambda value: (
                -value[0],
                parse_size_bytes(value[2].get("size")) or 0,
            )
        )
        limit = max(0, int(values.get("magic_max_details_per_cycle", 5) or 0))
        detailed: list[dict[str, Any]] = []
        for _estimate, search_kind, item, page in preliminary[:limit]:
            self.runtime._check_stopped()
            torrent_id = str(item.get("id", ""))
            try:
                details = self.runtime._api_call(values, mt.get_torrent, torrent_id)
                candidate = mt.torrent_candidate(torrent_id, details)
                discount = str(candidate.discount or search_kind).upper()
                size = candidate.size_bytes or parse_size_bytes(item.get("size")) or 0
                created = candidate.published_at or str(item.get("created_at", ""))
                seeders = candidate.seeders or integer(item.get("seeders"), 0) or 0
                leechers = candidate.leechers or integer(item.get("leechers"), 0) or 0
                predicted = max(1, seeders + 1)
                estimate = torrent_contribution(size, created, predicted)
                if discount not in ELIGIBLE_DISCOUNTS or estimate is None or size <= 0:
                    continue
                size_gib = size / BYTES_PER_GIB
                detailed.append(
                    {
                        "mteam_id": torrent_id,
                        "name": candidate.name or str(item.get("name", "")),
                        "created_at": created,
                        "size_bytes": size,
                        "discount": discount,
                        "discount_end_at": candidate.discount_end_at
                        or str(item.get("discount_end_at", "")),
                        "seeders": seeders,
                        "leechers": leechers,
                        "candidate_a_estimate": estimate,
                        "density": estimate / size_gib if size_gib > 0 else 0,
                        "last_checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
                        "last_checked_unix": time.time(),
                        "search_kind": search_kind,
                        "cooldown_until": "",
                        "cooldown_until_unix": None,
                        "failure_reason": "",
                        "source_page": page,
                        "predicted_seeders": predicted,
                        "raw": {"search": item, "details": details},
                    }
                )
            except Exception as exc:
                base = {
                    "mteam_id": torrent_id,
                    "name": str(item.get("name", "")),
                    "created_at": str(item.get("created_at", "")),
                    "size_bytes": parse_size_bytes(item.get("size")) or 0,
                    "discount": str(item.get("discount") or search_kind).upper(),
                    "seeders": integer(item.get("seeders")),
                    "leechers": integer(item.get("leechers")),
                    "search_kind": search_kind,
                    "source_page": page,
                    "last_checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
                    "last_checked_unix": time.time(),
                    "failure_reason": str(exc),
                    "raw": {"search": item},
                }
                self.state.upsert_candidate(base)
                cooldown = time.time() + max(
                    0, int(values.get("magic_candidate_failure_cooldown_seconds", 86400) or 0)
                )
                self.state.update_candidate_failure(torrent_id, str(exc), cooldown)
        for candidate in detailed:
            self.state.upsert_candidate(candidate)
        self.runtime._last_candidate_fetch_monotonic = time.monotonic()
        if history_due:
            self.runtime._last_candidate_history_monotonic = time.monotonic()
        self.runtime._set_status(
            last_candidate_fetch_at=datetime.now(UTC).isoformat(timespec="seconds")
        )
        return detailed

    def _add_candidates(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        snapshot: dict[str, Any],
        candidates: list[dict[str, Any]],
        values: dict[str, Any],
    ) -> int:
        if self.runtime._controller_state != "FILLING":
            return 0
        if snapshot.get("source_status") != "success":
            return 0
        snapshot_age = time.time() - float(snapshot.get("fetched_unix", 0) or 0)
        if snapshot_age > max(
            60, int(values.get("magic_max_site_snapshot_age_seconds", 600) or 600)
        ):
            self.runtime._set_status(last_message="魔力快照已过期，暂停新增")
            return 0
        target_a = snapshot.get("target_a_estimate")
        site_a = number(snapshot.get("site_a"))
        if target_a is None or site_a is None:
            return 0
        gap = max(0.0, float(target_a) - float(site_a))
        if gap <= 0:
            return 0
        selected, selection_message = self._select_candidates(qbit, tasks, candidates, gap, values)
        if not selected:
            self.runtime._set_status(last_message=selection_message)
            return 0
        mt = self.runtime.site_factory(values)
        category = str(values.get("magic_category", "刷魔")).strip()
        tags = str(values.get("magic_tags", "刷魔")).strip()
        save_path = str(
            values.get(
                "common_save_path",
                values.get("magic_save_path", "/downloads"),
            )
        ).strip()
        added_ids: list[str] = []
        added_hashes: list[str] = []
        estimated_delta = 0.0
        for candidate in selected:
            self.runtime._check_stopped()
            current_tasks = qbit.tasks()
            total_limit = max(
                1,
                int(
                    values.get("common_max_total_tasks", DEFAULT_MAX_TOTAL_TASKS)
                    or DEFAULT_MAX_TOTAL_TASKS
                ),
            )
            if len(current_tasks) >= total_limit:
                break
            torrent_id = str(candidate.get("mteam_id", ""))
            if any(
                str(task.get("name", "")).startswith(f"[{torrent_id}]") for task in current_tasks
            ):
                continue
            try:
                self._check_candidate_capacity(qbit, current_tasks, candidate, values)
                url = self.runtime._api_call(values, mt.get_download_url, torrent_id)
                details = (
                    candidate.get("raw", {}).get("details")
                    if isinstance(candidate.get("raw"), Mapping)
                    else {}
                )
                details = (
                    details if isinstance(details, Mapping) else {"name": candidate.get("name", "")}
                )
                name = make_torrent_name(torrent_id, dict(details), category)
                response = add_site_torrent(
                    self.runtime, qbit=qbit, site_driver=mt, values=values,
                    torrent_id=torrent_id, size_bytes=int(candidate.get("size_bytes", 0) or 0),
                    category=category, tags=tags, name=name, save_path=save_path,
                    purpose="magic", url=url, check_cancelled=self.runtime._check_stopped,
                    size_resolved=lambda actual_size: candidate.update(size_bytes=actual_size),
                )
                if (
                    response
                    and response.lower() not in {"ok.", "ok"}
                    and not response.startswith("{")
                ):
                    raise ApiError(f"qBittorrent 添加刷魔任务返回异常：{response}")
                matched = find_added_task(qbit, name, prefix=f"[{torrent_id}]")
                qbit_hash = str(matched.get("hash", "")) if matched else ""
            except MagicStopped:
                raise
            except ApiError as exc:
                self._record_candidate_failure(candidate, exc, values)
                continue
            except WebAppError as exc:
                self.runtime._set_status(last_message=exc.message)
                break
            except Exception as exc:
                self._record_candidate_failure(candidate, exc, values)
                continue
            self.state.record_added(
                mteam_id=torrent_id,
                qbit_hash=qbit_hash,
                name=name,
                category=category,
                tags=tags,
                size_bytes=int(candidate.get("size_bytes", 0) or 0),
                discount=str(candidate.get("discount", "")),
                free_end_at=str(candidate.get("discount_end_at", "")),
                mteam_created_at=str(candidate.get("created_at", "")),
                seeders=integer(candidate.get("seeders")),
                leechers=integer(candidate.get("leechers")),
                candidate_a=number(candidate.get("candidate_a_estimate")),
                density=number(candidate.get("density")),
                snapshot_seq=int(snapshot.get("snapshot_seq", 0) or 0) or None,
                reason=f"网站 A 缺口 {gap:.3f}",
            )
            added_ids.append(torrent_id)
            if qbit_hash:
                added_hashes.append(qbit_hash)
            estimated_delta += float(candidate.get("candidate_a_estimate", 0) or 0)
            self.runtime._pending_a += float(candidate.get("candidate_a_estimate", 0) or 0)
        if added_ids:
            action_id = self.state.record_action(
                action_type="add",
                snapshot_seq=int(snapshot.get("snapshot_seq", 0) or 0) or None,
                qbit_hashes=added_hashes,
                estimated_delta_a=estimated_delta,
                wait_until_unix=time.time()
                + max(60, int(values.get("magic_snapshot_interval_seconds", 300) or 300)),
                status="pending_site",
                reason="补足网站 A 缺口",
                message=", ".join(added_ids),
            )
            self.state.set_pause_source(
                added_hashes, "none", action_id=action_id, reason="自动新增"
            )
            self.runtime._controller_state = "WAIT_SITE"
            return len(added_ids)
        return 0

    def _record_candidate_failure(
        self,
        candidate: Mapping[str, Any],
        exc: Exception,
        values: Mapping[str, Any],
    ) -> None:
        torrent_id = str(candidate.get("mteam_id", "")).strip()
        if not torrent_id:
            return
        now = time.time()
        self.state.upsert_candidate(
            {
                **dict(candidate),
                "last_checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "last_checked_unix": now,
                "failure_reason": str(exc),
            }
        )
        cooldown = now + max(
            0,
            int(values.get("magic_candidate_failure_cooldown_seconds", 86400) or 0),
        )
        self.state.update_candidate_failure(torrent_id, str(exc), cooldown)

    def _eligible_candidate_rows(
        self,
        candidates: list[dict[str, Any]],
        values: Mapping[str, Any],
        existing_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Apply the shared cached-candidate filters used by add and replace."""

        now = time.time()
        known_ids = (
            existing_ids
            if existing_ids is not None
            else {str(row.get("mteam_id", "")) for row in self.state.rows()}
        )
        min_size = float(values.get("magic_min_torrent_size_gb", 0.01) or 0)
        max_size = float(values.get("magic_max_torrent_size_gb", 150) or 0)
        free_remaining_hours = max(0, int(values.get("common_free_remaining_hours", 8) or 0))
        candidate_cache_seconds = max(
            60,
            int(
                values.get("magic_candidate_refresh_seconds", DEFAULT_MAGIC_CANDIDATE_CACHE_SECONDS)
                or 0
            ),
            DEFAULT_MAGIC_CANDIDATE_CACHE_SECONDS,
        )
        eligible: list[dict[str, Any]] = []
        for candidate in candidates:
            torrent_id = str(candidate.get("mteam_id", "")).strip()
            discount = str(candidate.get("discount", "")).upper()
            size_gib = float(candidate.get("size_bytes", 0) or 0) / BYTES_PER_GIB
            cooldown = float(candidate.get("cooldown_until_unix", 0) or 0)
            end_at = parse_datetime(candidate.get("discount_end_at", ""))
            checked_at = float(candidate.get("last_checked_unix", 0) or 0)
            if not torrent_id or torrent_id in known_ids or discount not in ELIGIBLE_DISCOUNTS:
                continue
            if bool(candidate.get("cooldown_active")) or cooldown > now:
                continue
            if discount in TWO_X_DISCOUNTS and not bool(values.get("magic_allow_2x_free", True)):
                continue
            if size_gib < min_size or (max_size > 0 and size_gib > max_size):
                continue
            if end_at is not None and end_at.timestamp() <= now:
                continue
            if end_at is not None and end_at.timestamp() - now < free_remaining_hours * 3600:
                continue
            if checked_at <= 0 or now - checked_at > candidate_cache_seconds:
                continue
            if float(candidate.get("candidate_a_estimate", 0) or 0) <= 0:
                continue
            eligible.append(candidate)
        return eligible

    def _select_candidates(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        candidates: list[dict[str, Any]],
        gap: float,
        values: dict[str, Any],
    ) -> tuple[list[dict[str, Any]], str]:
        existing_ids = {str(row.get("mteam_id", "")) for row in self.state.rows()}
        eligible = self._eligible_candidate_rows(candidates, values, existing_ids)
        if not eligible:
            return [], "没有符合条件的免费候选"
        budget = self.budget._replacement_budget(values)
        remaining_magic_space = budget["ordinary_remaining_bytes"]
        if remaining_magic_space is None:
            remaining_magic_space = math.inf
        total_limit = max(
            1,
            int(
                values.get("common_max_total_tasks", DEFAULT_MAX_TOTAL_TASKS)
                or DEFAULT_MAX_TOTAL_TASKS
            ),
        )
        remaining_slots = max(0, total_limit - len(tasks))
        if remaining_slots <= 0:
            return [], f"qBittorrent 任务数已达到 {total_limit}"
        free_space = self.runtime._last_qbit_free
        if free_space is None:
            free_space = MagicPolicy._safe_free_space(qbit)
        if free_space is None:
            return [], "无法读取 qBittorrent 剩余空间"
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
        # qBittorrent 返回的是当前真实剩余空间。刷魔不能把用户任务占用的
        # 空间加回预算，否则新增后可能低于通用安全下限。
        remaining_physical = free_space - min_free
        if remaining_physical <= 0:
            return (
                [],
                f"可用于刷魔的空间不足，剩余安全空间为 {format_bytes(max(0, remaining_physical))}",
            )

        def order(candidate: dict[str, Any]) -> tuple[Any, ...]:
            return (
                -float(candidate.get("candidate_a_estimate", 0) or 0),
                -float(candidate.get("density", 0) or 0),
                int(candidate.get("size_bytes", 0) or 0),
                str(candidate.get("mteam_id", "")),
            )

        selected: list[dict[str, Any]] = []
        used_space = 0
        estimated = 0.0
        for candidate in sorted(eligible, key=order):
            if len(selected) >= min(
                remaining_slots, max(0, int(values.get("magic_max_add_per_cycle", 10) or 0))
            ):
                break
            size = int(candidate.get("size_bytes", 0) or 0)
            if size > remaining_magic_space - used_space or size > remaining_physical - used_space:
                continue
            selected.append(candidate)
            used_space += size
            estimated += float(candidate.get("candidate_a_estimate", 0) or 0)
            if estimated >= gap:
                break
        if not selected:
            return [], "候选种子无法满足当前任务数和空间限制"
        if estimated < gap:
            return selected, f"候选不足，先添加 {len(selected)} 个任务"
        return selected, f"预计新增 A {estimated:.3f}，目标缺口 {gap:.3f}"

    def _check_candidate_capacity(
        self,
        qbit: Any,
        tasks: list[dict[str, Any]],
        candidate: dict[str, Any],
        values: dict[str, Any],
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
        budget = self.budget._replacement_budget(values)
        candidate_size = int(candidate.get("size_bytes", 0) or 0)
        ordinary_remaining = budget["ordinary_remaining_bytes"]
        if ordinary_remaining is not None and candidate_size > ordinary_remaining:
            raise WebAppError("刷魔任务已达到自动新增空间上限")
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
