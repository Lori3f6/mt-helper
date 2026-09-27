"""Background service that estimates and manages M-Team magic tasks."""

from __future__ import annotations

import math
import time
from typing import Any, Mapping

from ..errors import ApiError
from ..formatting import format_discount
from ..magic_score import SECONDS_PER_WEEK, integer, number, parse_datetime, parse_size_bytes
from .constants import ELIGIBLE_DISCOUNTS, MAX_PUBLIC_MAGIC_CANDIDATES, MAX_USER_TORRENT_PAGES


class MagicData:
    @staticmethod
    def _parse_formula_response(
        response: Mapping[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any], float, int, float]:
        data = response.get("data") if isinstance(response.get("data"), dict) else response
        containers: list[Mapping[str, Any]] = []
        if isinstance(data, Mapping):
            containers.append(data)
            nested = data.get("formulaParams") or data.get("formula_params")
            if isinstance(nested, Mapping):
                containers.insert(0, nested)
        if isinstance(response, Mapping):
            containers.append(response)
        formula: dict[str, Any] = {}
        for container in containers:
            formula.update(container)
        params: dict[str, Any] = {}
        for container in containers:
            nested = container.get("formulaParams") or container.get("formula_params")
            if isinstance(nested, Mapping):
                params.update(nested)
        if not params:
            params = {
                key: formula[key]
                for key in (
                    "tzeroBonus",
                    "nzeroBonus",
                    "bzeroBonus",
                    "lbonus",
                    "perseedingBonus",
                    "seedingCountCap",
                )
                if key in formula
            }
        a = MagicData._first_number(formula, "a", "A")
        count = MagicData._first_number(formula, "count", "seedCount", "seedingCount")
        final = MagicData._first_number(formula, "finalBs", "finalBS", "final_b")
        if a is None or count is None or final is None:
            raise ApiError("M-Team 魔力接口缺少 a、count 或 finalBs")
        return formula, params, float(a), max(0, int(count)), float(final)

    @staticmethod
    def _first_number(mapping: Mapping[str, Any], *keys: str) -> float | None:
        for key in keys:
            value = number(mapping.get(key))
            if value is not None:
                return value
        return None

    @staticmethod
    def _normalize_user_torrents(response: Any) -> list[dict[str, Any]]:
        raw_items = MagicData._find_list(response)
        result: list[dict[str, Any]] = []
        for item in raw_items:
            if not isinstance(item, Mapping):
                continue
            torrent = item.get("torrent") if isinstance(item.get("torrent"), Mapping) else item
            status = torrent.get("status") if isinstance(torrent.get("status"), Mapping) else {}
            mteam_id = str(
                torrent.get("torrentId")
                or torrent.get("torrent_id")
                or torrent.get("id")
                or torrent.get("tid")
                or item.get("torrentId")
                or item.get("torrent_id")
                or item.get("id")
                or item.get("tid")
                or ""
            ).strip()
            size = parse_size_bytes(
                torrent.get("sizeBytes")
                or torrent.get("size")
                or torrent.get("torrentSize")
                or torrent.get("length")
                or item.get("sizeBytes")
                or item.get("size")
                or item.get("torrentSize")
                or item.get("length")
            )
            created = (
                torrent.get("createdDate")
                or torrent.get("publishDate")
                or torrent.get("created_at")
                or torrent.get("createdAt")
                or item.get("createdDate")
                or item.get("publishDate")
                or item.get("created_at")
                or item.get("createdAt")
                or ""
            )
            seeders = integer(
                torrent.get(
                    "seeders",
                    status.get(
                        "seeders",
                        status.get("seeder", torrent.get("seeder", item.get("seeder", 0))),
                    ),
                )
            )
            leechers = integer(
                torrent.get(
                    "leechers",
                    status.get(
                        "leechers",
                        status.get("leecher", torrent.get("leecher", item.get("leecher", 0))),
                    ),
                )
            )
            result.append(
                {
                    "mteam_id": mteam_id,
                    "size_bytes": size,
                    "created_at": str(created),
                    "seeders": seeders or 0,
                    "leechers": leechers or 0,
                    "raw": dict(item),
                }
            )
        return result

    @staticmethod
    def _find_list(value: Any, depth: int = 0) -> list[Any]:
        if depth > 4:
            return []
        if isinstance(value, list):
            return value
        if not isinstance(value, Mapping):
            return []
        for key in ("data", "rows", "records", "list", "torrentList", "torrents"):
            nested = value.get(key)
            if isinstance(nested, list):
                return nested
            found = MagicData._find_list(nested, depth + 1)
            if found:
                return found
        return []

    @staticmethod
    def _response_total_pages(response: Any, item_count: int) -> int:
        if not isinstance(response, Mapping):
            return 1
        data = response.get("data") if isinstance(response.get("data"), Mapping) else response
        if not isinstance(data, Mapping):
            return 1
        for key in ("totalPages", "pages", "pageCount", "total_pages"):
            parsed = integer(data.get(key))
            if parsed is not None and parsed > 0:
                return min(MAX_USER_TORRENT_PAGES, parsed)
        total = integer(data.get("total", data.get("totalCount")))
        page_size = integer(data.get("pageSize"), 200) or 200
        if total is not None and total > 0 and page_size > 0:
            return min(MAX_USER_TORRENT_PAGES, max(1, math.ceil(total / page_size)))
        return 1 if item_count else 1

    @staticmethod
    def _public_snapshot(snapshot: dict[str, Any] | None) -> dict[str, Any] | None:
        if not snapshot:
            return None
        return {
            key: value
            for key, value in snapshot.items()
            if key not in {"raw", "formula_params", "raw_json", "formula_params_json"}
        }

    @staticmethod
    def _public_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for candidate in candidates:
            item = {
                key: value for key, value in candidate.items() if key not in {"raw", "raw_json"}
            }
            discount = str(candidate.get("discount", "") or "").upper()
            end_at = parse_datetime(candidate.get("discount_end_at", ""))
            item["discount_display"] = format_discount(discount) if discount else ""
            item["discount_expired"] = bool(end_at and end_at.timestamp() <= time.time())
            created_at = parse_datetime(candidate.get("created_at", ""))
            item["age_weeks"] = (
                max(0.0, time.time() - created_at.timestamp()) / SECONDS_PER_WEEK
                if created_at
                else None
            )
            if (
                discount not in ELIGIBLE_DISCOUNTS
                or item.get("failure_reason")
                or item.get("cooldown_active")
                or item.get("discount_expired")
                or float(item.get("candidate_a_estimate", 0) or 0) <= 0
            ):
                continue
            result.append(item)
            if len(result) >= MAX_PUBLIC_MAGIC_CANDIDATES:
                break
        return result
