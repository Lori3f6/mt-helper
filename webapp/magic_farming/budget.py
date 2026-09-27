"""Background service that estimates and manages M-Team magic tasks."""

from __future__ import annotations

from typing import Any, Mapping

from ..formatting import format_bytes
from ..magic_score import BYTES_PER_GIB
from .constants import DEFAULT_MAGIC_MAX_SPACE_GB, DEFAULT_MAGIC_REPLACEMENT_RESERVE_GB


class MagicBudget:
    def __init__(self, runtime):
        self.runtime = runtime
        self.settings = runtime.settings
        self.state = runtime.state

    def _replacement_budget(self, values: Mapping[str, Any] | None = None) -> dict[str, Any]:
        active = values or self.settings.load()
        configured_max_gb = max(
            0.0,
            float(
                active.get(
                    "magic_max_space_gb",
                    DEFAULT_MAGIC_MAX_SPACE_GB,
                )
                or 0
            ),
        )
        configured_reserve_gb = max(
            0.0,
            float(
                active.get(
                    "magic_replacement_reserve_gb",
                    DEFAULT_MAGIC_REPLACEMENT_RESERVE_GB,
                )
                or 0
            ),
        )
        replacement_enabled = bool(active.get("magic_replacement_enabled", False))
        used_bytes = sum(max(0, int(row.get("size_bytes", 0) or 0)) for row in self.state.rows())
        if configured_max_gb <= 0:
            max_bytes: int | None = None
            reserve_bytes = 0
            ordinary_limit: int | None = None
            replacement_capacity: int | None = None
            ordinary_remaining: int | None = None
            absolute_remaining: int | None = None
        else:
            max_bytes = int(configured_max_gb * BYTES_PER_GIB)
            reserve_bytes = int(min(configured_reserve_gb, configured_max_gb) * BYTES_PER_GIB)
            applied_reserve = reserve_bytes if replacement_enabled else 0
            ordinary_limit = max(0, max_bytes - applied_reserve)
            replacement_capacity = reserve_bytes if replacement_enabled else 0
            ordinary_remaining = max(0, ordinary_limit - used_bytes)
            absolute_remaining = max(0, max_bytes - used_bytes)

        def display(value: int | None) -> str:
            return "不限" if value is None else format_bytes(value)

        return {
            "magic_used_bytes": used_bytes,
            "magic_used_display": format_bytes(used_bytes),
            "max_space_bytes": max_bytes,
            "max_space_display": display(max_bytes),
            "reserve_bytes": reserve_bytes,
            "reserve_display": format_bytes(reserve_bytes),
            "ordinary_limit_bytes": ordinary_limit,
            "ordinary_limit_display": display(ordinary_limit),
            "replacement_capacity_bytes": replacement_capacity,
            "replacement_capacity_display": display(replacement_capacity),
            "ordinary_remaining_bytes": ordinary_remaining,
            "ordinary_remaining_display": display(ordinary_remaining),
            "absolute_remaining_bytes": absolute_remaining,
            "absolute_remaining_display": display(absolute_remaining),
        }
