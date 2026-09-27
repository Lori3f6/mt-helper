"""Push policy and failure reporting for application events."""
from __future__ import annotations

from typing import Any


from .drivers.bark import send_bark_notification
from .settings_schema import ACCOUNT_INFO_RETRY_COUNT

class BarkNotifier:
    def __init__(self, record_message, send=send_bark_notification):
        self.record_message = record_message
        self._send_bark_notification = send

    def seedbox_detected(self, values: dict[str, Any]) -> None:
        if not (
            values.get("bark_enabled")
            and values.get("bark_seedbox_enabled")
            and str(values.get("bark_api_key", "")).strip()
        ):
            return
        try:
            self._send_bark_notification(
                values,
                "检测到 Seedbox",
                "活动客户端存在 Seedbox 标识，请检查流量统计。",
            )
        except Exception as exc:
            try:
                self.record_message(
                    source="Bark 推送",
                    event_type="bark_seedbox_failed",
                    severity="error",
                    title="Seedbox Bark 推送失败",
                    message=str(exc) or type(exc).__name__,
                    error_type=type(exc).__name__,
                )
            except Exception:
                pass


    def account_failure(self, values: dict[str, Any]) -> None:
        if not (
            values.get("bark_enabled")
            and values.get("bark_account_info_failure_enabled")
            and str(values.get("bark_api_key", "")).strip()
        ):
            return
        try:
            self._send_bark_notification(
                values,
                "M-Team 账号信息读取失败",
                f"连续 {ACCOUNT_INFO_RETRY_COUNT + 1} 次请求失败，详情请查看网页通知中心。",
            )
        except Exception as exc:
            try:
                self.record_message(
                    source="Bark 推送",
                    event_type="bark_account_info_failure_failed",
                    severity="error",
                    title="账号信息失败通知发送失败",
                    message=str(exc) or type(exc).__name__,
                    error_type=type(exc).__name__,
                )
            except Exception:
                pass


