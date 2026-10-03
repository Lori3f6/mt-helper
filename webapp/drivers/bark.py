"""Bark notification transport."""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from typing import Any

from ..errors import WebAppError
from ..settings_schema import BARK_NOTIFICATION_LEVELS

BARK_ICON_URL = "https://day.app/assets/images/avatar.jpg"


def send_bark_notification(
    values: dict[str, Any],
    title: str,
    body_text: str,
    *,
    level: str = "active",
    group: str = "mt-helper-web",
    icon: str = BARK_ICON_URL,
) -> None:
    api_key = str(values.get("bark_api_key", "")).strip()
    if not api_key:
        raise WebAppError("请先设置 Bark API Key")
    if level not in BARK_NOTIFICATION_LEVELS:
        raise WebAppError("Bark 通知级别无效")
    endpoint = f"https://api.day.app/{urllib.parse.quote(api_key, safe='')}"
    body = urllib.parse.urlencode(
        {"title": title, "body": body_text, "level": level, "group": group, "icon": icon}
    ).encode("utf-8")
    request = urllib.request.Request(
        endpoint,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        response_body = response.read(4096)
    try:
        result = json.loads(response_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        result = None
    if isinstance(result, dict) and "code" in result and str(result["code"]) != "200":
        raise WebAppError("Bark 返回了失败状态")
