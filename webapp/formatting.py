"""Pure display formatting shared by application services."""

from __future__ import annotations

from typing import Any


def to_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def format_bytes(value: Any) -> str:
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return str(value)
    if amount == 0:
        return "0 B"
    units = ("B", "KB", "MB", "GB", "TB", "PB")
    index = 0
    while abs(amount) >= 1024 and index < len(units) - 1:
        amount /= 1024
        index += 1
    return f"{amount:.2f} {units[index]}"


def format_discount(value: Any) -> str:
    discount = str(value or "").upper()
    return {
        "NORMAL": "正常计费",
        "FREE": "免费",
        "_2X_FREE": "2X 免费",
        "FREE_2X": "2X 免费",
        "PERCENT_25": "25% OFF",
        "PERCENT_50": "50% OFF",
        "_2X_PERCENT_50": "2X 50% OFF",
        "FREE_2X_PERCENT_50": "2X 50% OFF",
        "PERCENT_75": "75% OFF",
    }.get(discount, discount or "普通")


def make_torrent_name(torrent_id: str, details: dict[str, Any], category: str) -> str:
    title = str(details.get("smallDescr") or details.get("name") or "M-Team Torrent")
    safe_category = "".join(char if char not in '\\/*?:"<>|' else "_" for char in category).strip(
        " ._"
    )
    safe_title = "".join(char if char not in '\\/*?:"<>|' else "_" for char in title)
    safe_title = safe_title.replace(" ", ".")[:72].strip(" ._")
    parts = [f"[{torrent_id}]"]
    if safe_category:
        parts.append(f"[{safe_category[:30]}]")
    if safe_title:
        parts.append(f"[{safe_title}]")
    return "".join(parts)[:250]
