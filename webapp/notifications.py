"""Push policy and failure reporting for application events."""

from __future__ import annotations

from typing import Any

from .drivers.bark import send_bark_notification
from .settings_schema import ACCOUNT_INFO_RETRY_COUNT

BARK_NOTIFICATION_RULES = {
    "seedbox": {
        "label": "Seedbox 检测",
        "level_setting": "bark_seedbox_level",
        "default_level": "timeSensitive",
        "group": "mt-helper-seedbox",
        "test_body": "这是一条 Seedbox 检测规则测试推送。",
    },
    "account_info_failure": {
        "label": "账号信息读取失败",
        "level_setting": "bark_account_info_failure_level",
        "default_level": "active",
        "group": "mt-helper-account",
        "test_body": "这是一条账号信息读取失败规则测试推送。",
    },
    "brush_failure": {
        "label": "刷流失败检测",
        "level_setting": "bark_brush_failure_level",
        "default_level": "active",
        "group": "mt-helper-brush",
        "test_body": "这是一条刷流失败规则测试推送。",
    },
    "download_complete": {
        "label": "种子下载完成检测",
        "level_setting": "bark_download_complete_level",
        "default_level": "passive",
        "group": "mt-helper-download",
        "test_body": "这是一条种子下载完成规则测试推送。",
    },
}


def send_bark_rule_notification(send, values, rule_name, title, body_text):
    rule = BARK_NOTIFICATION_RULES[rule_name]
    send(
        values,
        title,
        body_text,
        level=str(values.get(rule["level_setting"], rule["default_level"])),
        group=rule["group"],
    )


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
            send_bark_rule_notification(
                self._send_bark_notification,
                values,
                "seedbox",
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
            send_bark_rule_notification(
                self._send_bark_notification,
                values,
                "account_info_failure",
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
