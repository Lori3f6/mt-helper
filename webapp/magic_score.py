"""Pure calculations for the M-Team magic value formula."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Mapping

SECONDS_PER_WEEK = 7 * 24 * 60 * 60
BYTES_PER_GIB = 1024**3
DEFAULT_T0 = 4.0
DEFAULT_N0 = 7.0
DEFAULT_B0 = 50.0
DEFAULT_L = 300.0
DEFAULT_PER_SEEDING_BONUS = 0.1
DEFAULT_SEEDING_COUNT_CAP = 50

_SIZE_RE = re.compile(r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*([kmgtpe]?i?b)?\s*$", re.I)


@dataclass(frozen=True)
class MagicFormulaParameters:
    """Constants used by the site formula and the local estimate."""

    t0: float = DEFAULT_T0
    n0: float = DEFAULT_N0
    b0: float = DEFAULT_B0
    l: float = DEFAULT_L  # noqa: E741 - name used by the site formula and saved parameters
    per_seeding_bonus: float = DEFAULT_PER_SEEDING_BONUS
    seeding_count_cap: int = DEFAULT_SEEDING_COUNT_CAP


def number(value: Any, default: float | None = None) -> float | None:
    """Convert a scalar returned by an API to a finite float."""

    if value is None or value == "":
        return default
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def integer(value: Any, default: int | None = None) -> int | None:
    parsed = number(value)
    if parsed is None:
        return default
    return int(parsed)


def parse_datetime(value: Any) -> datetime | None:
    """Parse common M-Team timestamps and return an aware UTC datetime."""

    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        timestamp = float(value)
        if timestamp > 10_000_000_000:
            timestamp /= 1000
        try:
            return datetime.fromtimestamp(timestamp, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    else:
        text = str(value or "").strip()
        if not text:
            return None
        # 部分接口把 Unix 时间戳序列化成字符串。先按时间戳解析，避免把
        # 毫秒时间戳误当成普通日期文本。
        try:
            numeric_timestamp = float(text)
        except ValueError:
            numeric_timestamp = None
        if numeric_timestamp is not None and math.isfinite(numeric_timestamp):
            if numeric_timestamp > 10_000_000_000:
                numeric_timestamp /= 1000
            try:
                return datetime.fromtimestamp(numeric_timestamp, tz=UTC)
            except (OverflowError, OSError, ValueError):
                return None
        normalized = text.replace("/", "-").replace("Z", "+00:00")
        parsed = None
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError:
            for fmt in (
                "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%d %H:%M",
                "%Y-%m-%d",
                "%Y-%m-%dT%H:%M:%S.%f",
            ):
                try:
                    parsed = datetime.strptime(text, fmt)
                    break
                except ValueError:
                    continue
        if parsed is None:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def parse_size_bytes(value: Any) -> int | None:
    """Parse bytes or a size string into an integer byte count."""

    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return max(0, int(float(value)))
    match = _SIZE_RE.match(str(value))
    if not match:
        return None
    amount = float(match.group(1))
    unit = (match.group(2) or "b").lower()
    multipliers = {
        "b": 1,
        "kb": 1000,
        "mb": 1000**2,
        "gb": 1000**3,
        "tb": 1000**4,
        "pb": 1000**5,
        "kib": 1024,
        "mib": 1024**2,
        "gib": 1024**3,
        "tib": 1024**4,
        "pib": 1024**5,
    }
    multiplier = multipliers.get(unit)
    if multiplier is None or not math.isfinite(amount):
        return None
    return max(0, int(amount * multiplier))


def parameters_from_mapping(mapping: Mapping[str, Any] | None) -> MagicFormulaParameters:
    """Read site names when present and retain audited defaults otherwise."""

    values = mapping if isinstance(mapping, Mapping) else {}

    def pick(*keys: str, default: float) -> float:
        for key in keys:
            value = number(values.get(key))
            if value is not None:
                return value
        return default

    cap = integer(values.get("seedingCountCap"), DEFAULT_SEEDING_COUNT_CAP)
    return MagicFormulaParameters(
        t0=max(0.000001, pick("tzeroBonus", "t0", "T0", default=DEFAULT_T0)),
        n0=max(1.000001, pick("nzeroBonus", "n0", "N0", default=DEFAULT_N0)),
        b0=max(0.000001, pick("bzeroBonus", "b0", "B0", default=DEFAULT_B0)),
        l=max(0.000001, pick("lbonus", "l", "L", default=DEFAULT_L)),
        per_seeding_bonus=max(
            0.0,
            pick("perseedingBonus", "perSeedingBonus", default=DEFAULT_PER_SEEDING_BONUS),
        ),
        seeding_count_cap=max(0, cap if cap is not None else DEFAULT_SEEDING_COUNT_CAP),
    )


def time_factor(age_weeks: float) -> float:
    age = max(0.0, float(age_weeks))
    return 1.0 - 10 ** (-age / DEFAULT_T0)


def time_factor_for(age_weeks: float, params: MagicFormulaParameters) -> float:
    age = max(0.0, float(age_weeks))
    return 1.0 - 10 ** (-age / params.t0)


def seed_factor(seeders: int | float, params: MagicFormulaParameters | None = None) -> float:
    active = params or MagicFormulaParameters()
    observed = max(0.0, float(seeders or 0))
    effective = max(1.0, observed)
    return 1.0 + math.sqrt(2.0) * 10 ** (-(effective - 1.0) / (active.n0 - 1.0))


def torrent_contribution(
    size_bytes: int,
    created_at: Any,
    seeders: int | float,
    *,
    now: datetime | None = None,
    params: MagicFormulaParameters | None = None,
) -> float | None:
    """Return one torrent's local A contribution, or None for invalid input."""

    active = params or MagicFormulaParameters()
    created = parse_datetime(created_at)
    if created is None or size_bytes is None or int(size_bytes) < 0:
        return None
    current = now or datetime.now(UTC)
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    age_weeks = max(0.0, (current.astimezone(UTC) - created).total_seconds()) / SECONDS_PER_WEEK
    size_gib = max(0.0, int(size_bytes)) / BYTES_PER_GIB
    return time_factor_for(age_weeks, active) * size_gib * seed_factor(seeders, active)


def formula_base(a_value: float, params: MagicFormulaParameters | None = None) -> float:
    active = params or MagicFormulaParameters()
    a = max(0.0, float(a_value or 0.0))
    return active.b0 * (2.0 / math.pi) * math.atan(a / active.l)


def count_bonus(count: int | float, params: MagicFormulaParameters | None = None) -> float:
    active = params or MagicFormulaParameters()
    bounded = min(max(0.0, float(count or 0.0)), float(active.seeding_count_cap))
    return active.per_seeding_bonus * bounded


def final_formula_value(
    a_value: float,
    count: int | float,
    params: MagicFormulaParameters | None = None,
) -> dict[str, float]:
    base = formula_base(a_value, params)
    bonus = count_bonus(count, params)
    return {"formula_b": base, "count_b": bonus, "final_b": base + bonus}


def target_a_for_final_bonus(
    target_final_b: float,
    count: int | float,
    params: MagicFormulaParameters | None = None,
) -> float | None:
    """Estimate A needed for a final value after the known count bonus."""

    active = params or MagicFormulaParameters()
    target_formula = max(0.0, float(target_final_b or 0.0) - count_bonus(count, active))
    if target_formula >= active.b0:
        return None
    return active.l * math.tan(math.pi * target_formula / (2.0 * active.b0))


def local_estimate(
    torrents: list[Mapping[str, Any]],
    count: int | float,
    *,
    now: datetime | None = None,
    params: MagicFormulaParameters | None = None,
) -> dict[str, Any]:
    active = params or MagicFormulaParameters()
    contributions: list[float] = []
    invalid = 0
    for torrent in torrents:
        value = torrent_contribution(
            int(torrent.get("size_bytes", 0) or 0),
            torrent.get("created_at", ""),
            number(torrent.get("seeders"), 0.0) or 0.0,
            now=now,
            params=active,
        )
        if value is None:
            invalid += 1
        else:
            contributions.append(value)
    a_value = sum(contributions)
    values = final_formula_value(a_value, count, active)
    return {
        "a": a_value,
        "formula_b": values["formula_b"],
        "count_b": values["count_b"],
        "final_b": values["final_b"],
        "valid_count": len(contributions),
        "invalid_count": invalid,
    }
