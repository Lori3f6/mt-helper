"""Browser failures retain actionable context without exposing credentials."""

import asyncio
from concurrent.futures import Future
import unittest
from unittest.mock import patch

from webapp.diagnostics import exception_diagnostics
from webapp.drivers.browser import HeadlessBrowser
from webapp.errors import ApiError


class BrowserDiagnosticsTests(unittest.TestCase):
    def failure(self, exc, *, stage="下载种子文件"):
        browser = HeadlessBrowser("https://tracker.invalid", "session=private-cookie",
                                  proxy_url="http://proxy.invalid:7890", timeout=12)
        browser._stage = stage
        future = Future()
        future.set_exception(exc)

        def submit(coroutine, _loop):
            coroutine.close()
            return future

        try:
            with patch.object(browser, "_start_thread"), \
                 patch.object(asyncio, "run_coroutine_threadsafe", side_effect=submit), \
                 self.assertLogs("webapp.drivers.browser", level="ERROR") as logs:
                with self.assertRaises(ApiError) as raised:
                    browser.request("https://tracker.invalid/download.php?downhash=private-hash",
                                    rendered=False)
            return raised.exception, "\n".join(logs.output)
        finally:
            browser.close()

    def test_reset_preserves_stage_endpoint_code_and_sanitized_upstream_log(self):
        exc, logs = self.failure(RuntimeError(
            "APIRequestContext.get: read ECONNRESET\nCall log:\n"
            "  - GET https://user:private-password@tracker.invalid/download.php?downhash=private-hash\n"
            "  - Referer: https://tracker.invalid/details.php?id=123&secret=private-query\n"
            "  - cookie: session=private-cookie\n"
            "  - authorization: Bearer private-bearer\n"
            "  - proxy-authorization: Basic private-proxy-auth\n"
        ))
        diagnostic = exception_diagnostics(exc)
        self.assertIn("下载种子文件失败：ECONNRESET", str(exc))
        evidence = diagnostic["evidence"]
        self.assertEqual(evidence["upstream_error_code"], "ECONNRESET")
        self.assertEqual(evidence["proxy"], "http://proxy.invalid:7890")
        self.assertEqual(evidence["timeout_seconds"], 12)
        self.assertIn("/download.php", evidence["endpoint"])
        self.assertIn("APIRequestContext.get", diagnostic["traceback"])
        for secret in ("private-password", "private-cookie", "private-hash", "private-query",
                       "private-bearer", "private-proxy-auth"):
            self.assertNotIn(secret, str(diagnostic) + logs)

    def test_launch_failure_identifies_missing_library(self):
        exc, _ = self.failure(RuntimeError(
            "BrowserType.launch: failed\nerror while loading shared libraries: libnspr4.so: not found"
        ), stage="启动浏览器")
        diagnostic = exception_diagnostics(exc)
        self.assertIn("启动浏览器失败", str(exc))
        self.assertIn("缺少系统库 libnspr4.so", str(exc))
        self.assertIn("libnspr4.so", diagnostic["traceback"])
        self.assertEqual(diagnostic["evidence"]["upstream_error_type"], "RuntimeError")

    def test_timeout_records_duration_and_configured_timeout(self):
        exc, _ = self.failure(TimeoutError())
        diagnostic = exception_diagnostics(exc)
        self.assertIn("请求超时（12 秒）", str(exc))
        self.assertGreaterEqual(diagnostic["evidence"]["elapsed_seconds"], 0)

