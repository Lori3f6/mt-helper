"""Push policy and failure reporting for application events."""

from __future__ import annotations

import hashlib
import threading
import time
from typing import Any

from .drivers.bark import send_bark_notification
from .settings_schema import ACCOUNT_INFO_RETRY_COUNT, GLOBAL_BARK_SETTING_KEYS

BARK_NOTIFICATION_RULES = {
    "cookie_expired": {
        "label": "Cookie 过期", "level_setting": "bark_cookie_expired_level",
        "default_level": "active", "group": "mt-helper-cookie",
        "test_body": "这是一条 Cookie 过期规则测试推送。",
    },
    "examination_passed": {
        "label": "新手考核通过", "level_setting": "bark_examination_passed_level",
        "default_level": "active", "group": "mt-helper-examination",
        "test_body": "这是一条新手考核通过规则测试推送。",
    },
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
    def __init__(self, record_message, send=send_bark_notification, *, database=None,
                 site_id="mteam-default", site_name="M-Team", global_settings=None):
        self.record_message = record_message
        self._send_bark_notification = send
        self.database = database
        self.site_id = site_id
        self.site_name = site_name
        self._global_settings = global_settings
        self._notification_lock = threading.Lock()
        self._sent = set()
        self._failed_at = {}

    def _current_transport(self, values):
        if self._global_settings is None:
            return values
        current = self._global_settings()
        return {**values, **{key: current[key] for key in GLOBAL_BARK_SETTING_KEYS}}

    def _notify_once(self, values, rule_name, identity, title, body):
        values = self._current_transport(values)
        if not (values.get('bark_enabled') and values.get(f'bark_{rule_name}_enabled')
                and str(values.get('bark_api_key', '')).strip()):
            return
        # Persist hashes only: never store Cookie, Bark key or account data in metadata.
        digest = hashlib.sha256(identity.encode()).hexdigest()
        key = f'notification:{self.site_id}:{rule_name}:{digest}'
        with self._notification_lock:
            if key in self._sent:
                return
            if key in self._failed_at and time.monotonic() - self._failed_at[key] < 60:
                return
            if self.database:
                with self.database.connection() as connection:
                    if connection.execute('SELECT 1 FROM brush_meta WHERE key = ?', (key,)).fetchone():
                        self._sent.add(key)
                        return
            try:
                send_bark_rule_notification(self._send_bark_notification, values, rule_name, title, body)
                if self.database:
                    with self.database.connection() as connection:
                        connection.execute('INSERT OR REPLACE INTO brush_meta (key, value) VALUES (?, ?)', (key, 'sent'))
                self._sent.add(key)
            except Exception as exc:
                self._failed_at[key] = time.monotonic()
                try:
                    self.record_message(source='Bark 推送', event_type=f'bark_{rule_name}_failed',
                                        severity='error', title=f'{BARK_NOTIFICATION_RULES[rule_name]["label"]}通知发送失败',
                                        message=str(exc) or type(exc).__name__, error_type=type(exc).__name__,
                                        site_id=self.site_id)
                except Exception:
                    pass

    def cookie_expired(self, values):
        self._notify_once(values, 'cookie_expired',
                          str(values.get('nexusphp_url', '')) + '\0' + str(values.get('nexusphp_cookie', '')),
                          f'{self.site_name} Cookie 已过期', '登录已失效，请在站点设置中更新 Cookie。')

    def examination_passed(self, values, uid, examination):
        if examination.get('status') != 'PASSED':
            return
        self._notify_once(values, 'examination_passed', str(uid) + '\0' + str(examination['id']),
                          f'{self.site_name} 新手考核通过', f'{examination["title"]}的全部考核指标已通过。')

    def seedbox_detected(self, values: dict[str, Any]) -> None:
        values = self._current_transport(values)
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
        values = self._current_transport(values)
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
