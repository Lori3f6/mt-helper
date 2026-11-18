"""Read explicit upstream retry hints without treating unrelated numbers as delays."""
from __future__ import annotations

import math
import re
import time
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any

RETRY_HEADERS = ('retry-after', 'date', 'x-ratelimit-reset', 'x-rate-limit-reset',
                 'ratelimit-reset', 'x-ratelimit-reset-after', 'ratelimit-reset-after',
                 'x-rate-limit-reset-after', 'x-ratelimit-retry-after',
                 'x-ratelimit-retry-after-seconds', 'x-rate-limit-retry-after-seconds')


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) and number >= 0 else None
    except (ValueError, TypeError):
        return None


def _date(value):
    try:
        return parsedate_to_datetime(str(value)).timestamp()
    except (ValueError, TypeError, OverflowError):
        try:
            return datetime.fromisoformat(str(value).replace('Z', '+00:00')).timestamp()
        except (ValueError, TypeError, OverflowError):
            return None


def retry_after_seconds(headers=None, payload: Any = None, *, now=None):
    now = time.time() if now is None else now
    headers = {str(k).lower(): v for k, v in (headers or {}).items()}
    server_now = _date(headers.get('date')) or now
    delays = []
    for name in RETRY_HEADERS:
        if name == 'date' or name not in headers:
            continue
        value = headers[name]
        number = _number(value)
        if name == 'retry-after' or 'retry-after' in name:
            date = _date(value) if number is None else None
            delay = number if number is not None else max(0, date - server_now) if date is not None else None
        elif number is not None:
            if name.endswith('reset-after'):
                delay = number
            elif number >= 10**12:
                delay = max(0, number / 1000 - server_now)
            elif number >= 10**9:
                delay = max(0, number - server_now)
            else:
                delay = number
        else:
            date = _date(value)
            delay = max(0, date - server_now) if date is not None else None
        if delay is not None:
            delays.append(delay)

    relative = {'retryafter', 'retry_after', 'retryafterseconds', 'retry_after_seconds',
                'cooldown', 'cooldownseconds', 'cooldown_seconds', 'waitseconds', 'wait_seconds',
                'remainingseconds', 'remaining_seconds'}
    absolute = {'resetat', 'reset_at', 'cooldownuntil', 'cooldown_until', 'retryat', 'retry_at'}
    def read(item, depth=0):
        if not isinstance(item, dict) or depth > 4:
            return
        for key, value in item.items():
            name = str(key).lower()
            if name in relative:
                number = _number(value)
                if number is not None:
                    delays.append(number)
            elif name in absolute:
                stamp = _number(value)
                if stamp is not None and stamp >= 10**12:
                    stamp /= 1000
                if stamp is None:
                    stamp = _date(value)
                if stamp is not None:
                    delays.append(max(0, stamp - server_now))
            if name in {'data', 'error', 'ratelimit', 'rate_limit'}:
                read(value, depth + 1)
        message = str(item.get('message') or '')
        match = re.search(r'(?:retry\s+after|try\s+again\s+in|wait|remaining|冷卻|冷却|剩余|剩餘|等待)[^\d]{0,30}(\d+(?:\.\d+)?)\s*(seconds?|secs?|秒|minutes?|mins?|分钟|分鐘|hours?|小时|小時)', message, re.I)
        if match:
            scale = 3600 if match[2].lower().startswith('hour') or match[2] in {'小时', '小時'} else 60 if match[2].lower().startswith('min') or match[2] in {'分钟', '分鐘'} else 1
            delays.append(float(match[1]) * scale)
    read(payload)
    return max(delays) if delays else None
