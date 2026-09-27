"""SQLite-backed M-Team brushing and its background scheduler."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

from ..errors import ApiError
from .constants import SHANGHAI_TIMEZONE


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_datetime(value: Any) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError, OverflowError):
        parsed = None
    if parsed is None:
        for pattern in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S"):
            try:
                parsed = datetime.strptime(text, pattern)
                break
            except ValueError:
                continue
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=SHANGHAI_TIMEZONE)
    return parsed.astimezone(timezone.utc)


def parse_rss_items(xml_text: str) -> list[dict[str, Any]]:
    xml_text = "".join(char for char in xml_text if ord(char) in (9, 10, 13) or ord(char) >= 32)
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ApiError("M-Team RSS 返回内容不是有效 XML") from exc

    items: list[dict[str, Any]] = []
    for element in root.findall(".//item"):
        link = (element.findtext("link") or "").strip()
        match = re.search(r"(?:id=|detail/)(\d+)", link)
        pub_date = (element.findtext("pubDate") or "").strip()
        if not match or not pub_date:
            continue
        size = -1
        enclosure = element.find("enclosure")
        if enclosure is not None:
            try:
                size = int(enclosure.get("length", "-1"))
            except ValueError:
                size = -1
        items.append(
            {
                "id": match.group(1),
                "title": (element.findtext("title") or "未知标题").strip(),
                "publish_time": parse_datetime(pub_date),
                "size": size,
            }
        )
    return items
