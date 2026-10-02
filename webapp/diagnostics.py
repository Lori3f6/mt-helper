"""Error diagnostics shared by the HTTP layer and background workers."""

from __future__ import annotations

import re
import traceback
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4


def redact_diagnostics(value: str) -> str:
    """Remove credentials and signed RSS query values from diagnostics."""
    patterns = (
        (r"(?i)((?:set-)?cookie|nexusphp_cookie)\s*[:=]\s*[^\r\n]+", r"\1=[REDACTED]"),
        (
            r"(?i)(password|passwd|passkey|pass|api[-_]?key|token|authorization)\s*[:=]\s*([^\s,;&]+)",
            r"\1=[REDACTED]",
        ),
        (r"(?i)(sign|tkeys|uid)=[^&\s]+", r"\1=[REDACTED]"),
    )
    result = value
    for pattern, replacement in patterns:
        result = re.sub(pattern, replacement, result)
    return result


def exception_diagnostics(exc: Exception) -> dict[str, Any]:
    traceback_text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    return {
        "trace_id": uuid4().hex[:12],
        "error_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "error_type": type(exc).__name__,
        "message": redact_diagnostics(str(exc)),
        "traceback": redact_diagnostics(traceback_text)[-16000:],
    }


def fact_diagnostics(message: str, error_type: str, evidence: dict[str, Any]) -> dict[str, Any]:
    """Capture the real detection call stack when missing facts are not an exception."""
    return {
        "trace_id": uuid4().hex[:12],
        "error_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "error_type": error_type,
        "message": redact_diagnostics(message),
        "traceback": redact_diagnostics(
            "诊断调用栈（缺失信息判定，未抛出异常）：\n" + "".join(traceback.format_stack()[:-1])
        )[-16000:],
        "evidence": evidence,
    }
