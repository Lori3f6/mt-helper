"""Background service that estimates and manages M-Team magic tasks."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

from ..drivers.http_audit import request_scope
from ..errors import ApiError
from ..magic_score import (
    MagicFormulaParameters,
    count_bonus,
    final_formula_value,
    integer,
    local_estimate,
    parameters_from_mapping,
    target_a_for_final_bonus,
    torrent_contribution,
)
from .data import MagicData


class MagicSite:
    def __init__(self, runtime):
        self.runtime = runtime
        self.settings = runtime.settings
        self.state = runtime.state

    @request_scope("magic.site_snapshot")
    def _fetch_site_snapshot(self, values: dict[str, Any]) -> dict[str, Any]:
        mt = self.runtime.site_factory(values)
        bonus_response = self.runtime._api_call(values, mt.get_magic_bonus)
        formula, formula_params, site_a, site_count, site_final = MagicData._parse_formula_response(
            bonus_response
        )
        params = parameters_from_mapping(formula_params)
        user_responses: list[Any] = []
        local_error: Exception | None = None
        site_torrents: list[dict[str, Any]] = []
        try:
            first_response = self.runtime._api_call(values, mt.get_user_torrents, 1, 200)
            user_responses.append(first_response)
            site_torrents = MagicData._normalize_user_torrents(first_response)
            total_pages = MagicData._response_total_pages(first_response, len(site_torrents))
            for page in range(2, total_pages + 1):
                self.runtime._check_stopped()
                page_response = self.runtime._api_call(values, mt.get_user_torrents, page, 200)
                user_responses.append(page_response)
                site_torrents.extend(MagicData._normalize_user_torrents(page_response))
        except Exception as exc:  # A remote final value is still useful for display.
            local_error = exc

        local_values: dict[str, Any] | None = None
        if site_torrents or site_count == 0:
            local_values = local_estimate(site_torrents, site_count, params=params)
        elif local_error is None:
            local_error = ApiError("M-Team 做种列表没有可计算的任务")
        current = final_formula_value(site_a, site_count, params)
        target = float(values.get("magic_target_bonus", 42) or 0)
        target_a = target_a_for_final_bonus(target, site_count, params)
        formula_target = max(0.0, target - count_bonus(site_count, params))
        snapshot = {
            "fetched_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "fetched_unix": time.time(),
            "site_a": site_a,
            "site_count": site_count,
            "site_final_bs": site_final,
            "formula_b": current["formula_b"],
            "count_b": current["count_b"],
            "target_final_b": target,
            "formula_target_b_estimate": formula_target,
            "target_a_estimate": target_a,
            "a_gap_estimate": max(0.0, (target_a or 0.0) - site_a)
            if target_a is not None
            else None,
            "pending_a": self.runtime._pending_a,
            "local_a": local_values.get("a") if local_values else None,
            "local_final_bs": local_values.get("final_b") if local_values else None,
            "a_delta": local_values.get("a") - site_a if local_values else None,
            "final_delta": local_values.get("final_b") - site_final if local_values else None,
            "local_valid_count": local_values.get("valid_count", 0) if local_values else 0,
            "local_invalid_count": local_values.get("invalid_count", 0) if local_values else 0,
            "source_status": "success" if local_error is None else "partial",
            "formula_params": formula_params,
            "raw": {"bonus": bonus_response, "user_torrents": user_responses},
        }
        stored = self.state.record_snapshot(snapshot)
        self.runtime._last_snapshot_seq = int(stored["snapshot_seq"])
        self.runtime._last_site_fetch_monotonic = time.monotonic()
        self.runtime._set_status(last_site_fetch_at=stored["fetched_at"])
        self._update_site_rows(site_torrents, stored["id"], params)
        previous = self.state.snapshots(2)
        previous_before_current = previous[1] if len(previous) > 1 else None
        self.runtime._update_controller_state(stored, previous_before_current, values)
        self.runtime._pending_a = 0.0
        if local_error is not None:
            self.runtime._record_error(local_error, message_prefix="本地魔力估算数据不可用")
        else:
            self.runtime._set_status(
                last_error="",
                last_error_at="",
                last_trace_id="",
                last_error_type="",
                last_traceback="",
            )
        return stored

    def _update_site_rows(
        self,
        torrents: list[dict[str, Any]],
        snapshot_id: int,
        params: MagicFormulaParameters,
    ) -> None:
        now = datetime.now(UTC)
        for torrent in torrents:
            mteam_id = str(torrent.get("mteam_id", "")).strip()
            if not mteam_id:
                continue
            contribution = torrent_contribution(
                int(torrent.get("size_bytes", 0) or 0),
                torrent.get("created_at", ""),
                int(torrent.get("seeders", 0) or 0),
                now=now,
                params=params,
            )
            if contribution is not None:
                self.state.update_local_a(mteam_id, contribution)
            self.state.update_site_observation(
                mteam_id,
                seeders=integer(torrent.get("seeders")),
                leechers=integer(torrent.get("leechers")),
                snapshot_id=snapshot_id,
            )
