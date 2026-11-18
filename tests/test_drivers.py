"""Tests for the normalized external service drivers."""

from __future__ import annotations

import urllib.error
import hashlib
import io
import json
import tempfile
import ssl
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from webapp.drivers import (
    ClientFactory,
    MagicDriver,
    MagicDriverFactory,
    MTeamsDriver,
    QBittorrentDriver,
    SiteFactory,
    TorrentCandidate,
    UrlSession,
)
from webapp.cancellation import BrushStopped, CancellationToken
from webapp.errors import ApiError, TorrentAlreadyExists
from webapp.drivers.torrent_metadata import torrent_info_hashes


class DriverTests(unittest.TestCase):
    def test_torrent_hashes_use_original_info_bytes_and_support_v2_and_hybrid(self):
        info = b"d6:lengthi1e4:name4:test12:piece lengthi1e6:pieces20:abcdefghijklmnopqrste"
        content = b"d4:info" + info + b"e"
        self.assertEqual(torrent_info_hashes(content), {hashlib.sha1(info).hexdigest()})
        v2 = b"d9:file treede12:meta versioni2e4:name4:test12:piece lengthi16384ee"
        v2_hash = hashlib.sha256(v2).hexdigest()
        self.assertEqual(torrent_info_hashes(b"d4:info" + v2 + b"e"), {v2_hash, v2_hash[:40]})
        hybrid = v2[:-1] + b"6:pieces20:abcdefghijklmnopqrste"
        hybrid_hash = hashlib.sha256(hybrid).hexdigest()
        self.assertEqual(torrent_info_hashes(b"d4:info" + hybrid + b"e"), {
            hashlib.sha1(hybrid).hexdigest(), hybrid_hash, hybrid_hash[:40],
        })
        for invalid in (b"<html>login</html>", b"d4:info3:bade", b"d4:infod4:name999:teste"):
            with self.subTest(invalid=invalid), self.assertRaises(ApiError):
                torrent_info_hashes(invalid)

    def test_qbit_duplicate_hash_is_skipped_even_when_name_and_category_differ(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.torrent"
            path.write_bytes(b"d4:infod6:lengthi1e4:name4:testee")
            torrent_hash = next(iter(torrent_info_hashes(path.read_bytes())))
            task = {"hash": torrent_hash, "name": "Original name", "category": "personal"}
            driver = QBittorrentDriver({"qbit_url": "http://qbit.test"})
            driver._request = Mock(return_value=json.dumps([task]))
            driver.session.request_bytes = Mock()
            with self.assertRaises(TorrentAlreadyExists) as raised:
                driver.add_torrent_file(path, "brush", "site-tag", "Different name")
            self.assertEqual(raised.exception.task, task)
            driver.session.request_bytes.assert_not_called()

    def test_qbit_add_conflict_only_counts_as_existing_after_hash_confirmation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.torrent"
            path.write_bytes(b"d4:infod6:lengthi1e4:name4:testee")
            torrent_hash = next(iter(torrent_info_hashes(path.read_bytes())))
            task = {"hash": torrent_hash}
            for confirmed in (True, False):
                with self.subTest(confirmed=confirmed):
                    driver = QBittorrentDriver({"qbit_url": "http://qbit.test"})
                    driver._request = Mock(side_effect=["[]", json.dumps([task] if confirmed else [])])
                    driver.session.request_bytes = Mock(side_effect=ApiError("HTTP 409 Conflict", upstream_status=409))
                    with self.assertRaises(TorrentAlreadyExists if confirmed else ApiError) as raised:
                        driver.add_torrent_file(path, "brush", "", "New name")
                    if not confirmed:
                        self.assertEqual(raised.exception.upstream_status, 409)
                    driver.session.request_bytes.assert_called_once()

    def test_qbit_new_torrent_is_uploaded_with_its_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.torrent"
            path.write_bytes(b"d4:infod6:lengthi1e4:name4:testee")
            driver = QBittorrentDriver({"qbit_url": "http://qbit.test"})
            driver._request = Mock(return_value="[]")
            driver.session.request_bytes = Mock(return_value=(200, b"Ok."))
            self.assertEqual(driver.add_torrent_file(path, "brush", "site-tag", "New name", "/downloads"), "Ok.")
            body = driver.session.request_bytes.call_args.kwargs["body"]
            self.assertIn(b'name="savepath"\r\n\r\n/downloads', body)
            self.assertIn(path.read_bytes(), body)

    def test_http_preserves_upstream_conflict_status(self):
        session = UrlSession()
        session.opener.open = Mock(side_effect=urllib.error.HTTPError(
            "http://qbit.test/api", 409, "Conflict", {}, io.BytesIO(b"Conflict"),
        ))
        with self.assertRaises(ApiError) as raised:
            session.request("POST", "http://qbit.test/api", form={})
        self.assertEqual(raised.exception.status, 502)
        self.assertEqual(raised.exception.upstream_status, 409)

    def test_cancellation_interrupts_a_blocked_response_read(self) -> None:
        response_started = threading.Event()
        socket_shutdown = threading.Event()
        request_error: list[Exception] = []

        class FakeSocket:
            @staticmethod
            def shutdown(_how: int) -> None:
                socket_shutdown.set()

        class FakeRawStream:
            _sock = FakeSocket()

        class FakeStream:
            raw = FakeRawStream()

        class HangingResponse:
            status = 200
            fp = FakeStream()

            def __enter__(self) -> "HangingResponse":
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            def read(self) -> bytes:
                response_started.set()
                if not socket_shutdown.wait(5):
                    raise AssertionError("fake response was not interrupted")
                raise OSError("socket shut down")

        class FakeOpener:
            @staticmethod
            def open(_request: object, timeout: int) -> HangingResponse:
                return HangingResponse()

        token = CancellationToken()
        session = UrlSession(cancellation=token)
        session.opener = FakeOpener()

        def request() -> None:
            try:
                session.request("GET", "http://example.test/", timeout=10)
            except Exception as exc:
                request_error.append(exc)

        request_thread = threading.Thread(target=request, daemon=True)
        request_thread.start()
        self.assertTrue(response_started.wait(2), f"response read did not start: {request_error!r}")
        cancelled_at = time.monotonic()
        token.cancel()
        request_thread.join(1)
        elapsed = time.monotonic() - cancelled_at

        self.assertFalse(request_thread.is_alive(), "response read remained blocked after cancellation")
        self.assertTrue(request_error)
        self.assertIsInstance(request_error[0], BrushStopped)
        self.assertLess(elapsed, 1)

    def test_qbit_api_key_uses_bearer_authentication(self) -> None:
        driver = QBittorrentDriver({
            "qbit_url": "http://qbit.test",
            "qbit_api_key": "qbit-key",
        })
        self.assertEqual(driver._headers()["Authorization"], "Bearer qbit-key")
        self.assertNotIn("X-API-Key", driver._headers())

    def test_qbit_api_key_connection_skips_auth_login(self) -> None:
        driver = QBittorrentDriver({
            "qbit_url": "http://qbit.test",
            "qbit_api_key": "qbit-key",
        })
        driver._request = Mock(return_value="5.2.0")

        self.assertEqual(driver.login(), "5.2.0")
        driver._request.assert_called_once_with("GET", "app/version")

    def test_qbit_api_key_failure_does_not_fall_back_to_auth_login(self) -> None:
        driver = QBittorrentDriver({
            "qbit_url": "http://qbit.test",
            "qbit_api_key": "qbit-key",
            "qbit_username": "user",
            "qbit_password": "password",
        })
        driver._request = Mock(side_effect=ApiError("upstream HTTP 401", 502))

        with self.assertRaises(ApiError):
            driver.login()
        driver._request.assert_called_once_with("GET", "app/version")

    def test_qbit_allows_anonymous_connection_without_login_request(self) -> None:
        driver = QBittorrentDriver({"qbit_url": "http://qbit.test"})
        driver._request = Mock(return_value="5.0.0")

        self.assertEqual(driver.login(), "5.0.0")
        driver._request.assert_called_once_with("GET", "app/version")

    def test_qbit_requires_a_complete_pair_before_password_login(self) -> None:
        driver = QBittorrentDriver({
            "qbit_url": "http://qbit.test",
            "qbit_username": "user",
        })
        unauthorized = ApiError("upstream HTTP 401", 502)
        driver._request = Mock(side_effect=unauthorized)

        with self.assertRaises(ApiError):
            driver.login()
        driver._request.assert_called_once_with("GET", "app/version")

    def test_qbit_username_password_login_remains_available(self) -> None:
        driver = QBittorrentDriver({
            "qbit_url": "http://qbit.test",
            "qbit_username": "user",
            "qbit_password": "password",
        })
        driver._request = Mock(side_effect=[ApiError("upstream HTTP 401", 502), "Ok.", "5.0.0"])

        self.assertEqual(driver.login(), "5.0.0")
        self.assertEqual(driver._request.call_args_list[1].kwargs["form"], {
            "username": "user",
            "password": "password",
        })

    def test_qbit_waits_for_a_delayed_task_and_accepts_id_prefix(self) -> None:
        driver = QBittorrentDriver({"qbit_url": "http://qbit.test"})
        driver.tasks = Mock(side_effect=[[], [{"hash": "HASH", "name": "[123][刷流][Title]"}]])
        with patch("webapp.drivers.qbittorrent.time.sleep"):
            task = driver.find_task("[123][刷流][Title]", prefix="[123]", attempts=2)
        self.assertEqual(task["hash"], "HASH")
        self.assertEqual(driver.tasks.call_count, 2)

    def test_http_does_not_retry_non_idempotent_requests(self) -> None:
        class OfflineOpener:
            def __init__(self) -> None:
                self.calls = 0

            def open(self, _request: object, timeout: int) -> object:
                self.calls += 1
                raise urllib.error.URLError("offline")

        session = UrlSession()
        opener = OfflineOpener()
        session.opener = opener
        from webapp.drivers.http import HttpDomainRegistry

        with tempfile.TemporaryDirectory() as directory:
            registry = HttpDomainRegistry(Path(directory) / "domains.json")
            with patch("webapp.drivers.http._HTTP_DOMAIN_REGISTRY", registry):
                with patch("webapp.drivers.http.time.sleep"):
                    with self.assertRaises(ApiError):
                        session.request("POST", "http://mteam.test/api", form={"id": "1"})
                    with self.assertRaises(ApiError):
                        session.request_bytes("POST", "http://qbit.test/api", body=b"torrent")
        self.assertEqual(opener.calls, 2)

    def test_http_retries_opted_in_transient_tls_failure_for_post(self) -> None:
        class Response:
            status = 200

            def __enter__(self) -> "Response":
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            @staticmethod
            def read() -> bytes:
                return b"ok"

        class FlakyOpener:
            def __init__(self) -> None:
                self.calls = 0

            def open(self, _request: object, timeout: int) -> object:
                self.calls += 1
                if self.calls == 1:
                    raise urllib.error.URLError(ssl.SSLEOFError("unexpected eof"))
                return Response()

        from webapp.drivers.http import HttpDomainRegistry

        with tempfile.TemporaryDirectory() as directory:
            registry = HttpDomainRegistry(Path(directory) / "domains.json")
            session = UrlSession()
            opener = FlakyOpener()
            session.opener = opener
            with patch("webapp.drivers.http._HTTP_DOMAIN_REGISTRY", registry):
                with patch("webapp.drivers.http.time.sleep") as sleep:
                    status, body = session.request(
                        "POST",
                        "https://mteam.test/api/examine/getMyActiveList",
                        json_body={},
                        operation="mteam:api/examine/getMyActiveList",
                        retry_transient=True,
                        retry_delay=5,
                    )
        self.assertEqual((status, body), (200, "ok"))
        self.assertEqual(opener.calls, 2)
        sleep.assert_called_once_with(5)

    def test_tls_failure_message_contains_operation(self) -> None:
        class FailingOpener:
            @staticmethod
            def open(_request: object, timeout: int) -> object:
                raise urllib.error.URLError(ssl.SSLEOFError("unexpected eof"))

        from webapp.drivers.http import HttpDomainRegistry

        with tempfile.TemporaryDirectory() as directory:
            registry = HttpDomainRegistry(Path(directory) / "domains.json")
            session = UrlSession()
            session.opener = FailingOpener()
            with patch("webapp.drivers.http._HTTP_DOMAIN_REGISTRY", registry):
                with patch("webapp.drivers.http.time.sleep"):
                    with self.assertRaisesRegex(
                        ApiError,
                        r"上游 TLS 连接失败（mteam:api/examine/getMyActiveList）",
                    ):
                        session.request(
                            "POST",
                            "https://mteam.test/api/examine/getMyActiveList",
                            json_body={},
                            operation="mteam:api/examine/getMyActiveList",
                            retry_transient=True,
                            retry_delay=5,
                        )

    def test_mteam_marks_only_its_own_transport_errors_as_cooldown(self) -> None:
        with patch.object(MTeamsDriver, "set_cooldown") as set_cooldown:
            MTeamsDriver._mark_transport_cooldown(ApiError("上游请求失败：HTTP 429 Too Many", 502))
        set_cooldown.assert_called_once_with(900.0)

    def test_mteam_marks_chinese_rate_limit_messages_as_cooldown(self) -> None:
        driver = MTeamsDriver({"mt_host": "https://mteam.test", "mt_api_key": "key"})
        driver.session.request = Mock(
            return_value=(200, '{"message":"請求過於頻繁"}')
        )
        driver._quota = Mock()
        driver._quota.account = "fixture"
        with patch.object(MTeamsDriver, "throttle"):
            with self.assertRaises(ApiError):
                driver.detail("123")
        self.assertEqual(driver._quota.set_cooldown.call_count, 3)
        driver._quota.set_cooldown.assert_called_with(900.0, "fallback")

    def test_http_logs_safe_request_and_scope_summary(self) -> None:
        class Response:
            status = 200

            def __enter__(self) -> "Response":
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            @staticmethod
            def read() -> bytes:
                return b"ok"

        session = UrlSession()
        session.opener = Mock()
        session.opener.open.return_value = Response()
        from webapp.drivers.http import HttpDomainRegistry, request_scope

        with tempfile.TemporaryDirectory() as directory:
            registry = HttpDomainRegistry(Path(directory) / "domains.json")
            with patch("webapp.drivers.http._HTTP_DOMAIN_REGISTRY", registry):
                with self.assertLogs("webapp.http", level="INFO") as captured:
                    with request_scope("test.scope"):
                        session.request(
                            "GET",
                            "https://mteam.test/download?token=secret",
                            operation="mteam:torrent_file",
                        )
        output = "\n".join(captured.output)
        self.assertIn("http_request", output)
        self.assertIn("scope=test.scope", output)
        self.assertIn("http_scope_summary", output)
        self.assertNotIn("token=secret", output)

    def test_http_log_domain_switch_keeps_audit_count(self) -> None:
        class Response:
            status = 200

            def __enter__(self) -> "Response":
                return self

            def __exit__(self, *_args: object) -> None:
                return None

            @staticmethod
            def read() -> bytes:
                return b"ok"

        from webapp.drivers.http import HttpDomainRegistry, request_scope

        with tempfile.TemporaryDirectory() as directory:
            registry = HttpDomainRegistry(Path(directory) / "domains.json")
            session = UrlSession()
            session.opener = Mock()
            session.opener.open.return_value = Response()
            with patch("webapp.drivers.http._HTTP_DOMAIN_REGISTRY", registry):
                with self.assertLogs("webapp.http", level="INFO") as captured:
                    with request_scope("test.domain"):
                        session.request("GET", "https://Example.Test:443/api/status")
                self.assertIn("http_request", "\n".join(captured.output))
                self.assertEqual(registry.snapshot(), {"example.test": True})

                registry.update({"example.test": False})
                with self.assertLogs("webapp.http", level="INFO") as captured:
                    with request_scope("test.domain"):
                        session.request("GET", "https://example.test/api/status")
                output = "\n".join(captured.output)
                self.assertNotIn("http_request", output)
                self.assertIn("http_scope_summary scope=test.domain total=1", output)

    def test_factories_create_current_default_drivers(self) -> None:
        qbit = ClientFactory.create({"qbit_url": "http://qbit.test"})
        mteam = SiteFactory.create({"mt_host": "https://mteam.test", "mt_api_key": "key"})
        magic = MagicDriverFactory.create({"mt_host": "https://mteam.test", "mt_api_key": "key"})
        self.assertIsInstance(qbit, QBittorrentDriver)
        self.assertIsInstance(mteam, MTeamsDriver)
        self.assertIsInstance(magic, MagicDriver)

    def test_mteam_magic_driver_uses_mteam_endpoints(self) -> None:
        driver = MTeamsDriver({"mt_host": "https://mteam.test", "mt_api_key": "key"})
        driver._request = Mock(side_effect=[
            {"message": "SUCCESS"},
            {"message": "SUCCESS", "data": {"id": "123"}},
            {"message": "SUCCESS"},
        ])

        driver.get_magic_bonus()
        driver.get_user_torrents(2, 50)

        self.assertEqual(
            driver._request.call_args_list[0].args,
            ("api/tracker/mybonus", {}),
        )
        self.assertEqual(
            driver._request.call_args_list[1].args,
            ("api/member/profile", {}),
        )
        self.assertEqual(
            driver._request.call_args_list[2].args,
            (
                "api/member/getUserTorrentList",
                {"pageNumber": 2, "pageSize": 50, "userid": 123, "type": "SEEDING"},
            ),
        )

    def test_mteam_supports_50_percent_discount_mapping(self) -> None:
        self.assertEqual(MTeamsDriver.discount_multipliers("PERCENT_50"), (0.5, 1.0))
        self.assertEqual(MTeamsDriver.discount_multipliers("_2X_PERCENT_50"), (0.5, 2.0))
        self.assertEqual(MTeamsDriver.discount_multipliers("FREE_2X_PERCENT_50"), (0.5, 2.0))

    def test_mteam_normalizes_torrent_candidate(self) -> None:
        driver = MTeamsDriver({"mt_host": "https://mteam.test", "mt_api_key": "key"})
        candidate = driver.torrent_candidate(
            "123",
            {
                "name": "Example",
                "size": "1073741824",
                "status": {
                    "discount": "PERCENT_50",
                    "seeders": "7",
                    "leechers": "3",
                    "discountEndTime": "2026-09-17 00:00:00",
                },
            },
        )
        self.assertIsInstance(candidate, TorrentCandidate)
        self.assertEqual(candidate.torrent_id, "123")
        self.assertEqual(candidate.size_bytes, 1073741824)
        self.assertEqual(candidate.download_multiplier, 0.5)
        self.assertEqual(candidate.seeders, 7)
        self.assertEqual(candidate.leechers, 3)

    def test_qbit_normalizes_task_without_project_metadata(self) -> None:
        task = QBittorrentDriver.normalize_task({
            "hash": "ABC",
            "name": "Example",
            "progress": "0.5",
            "completed": 100,
            "downloaded": 200,
            "uploaded": 300,
            "dlspeed": 4,
            "upspeed": 5,
        })
        self.assertEqual(task.info_hash, "ABC")
        self.assertEqual(task.progress, 0.5)
        self.assertEqual(task.downloaded_bytes, 200)
        self.assertEqual(task.uploaded_bytes, 300)

    def test_mteam_rss_is_exposed_by_the_site_driver(self) -> None:
        driver = MTeamsDriver({"mt_host": "https://mteam.test", "mt_api_key": "key"})
        driver.session.request = Mock(return_value=(200, "<rss />"))
        response = driver.get_rss("https://rss.test/feed")
        self.assertEqual(response, (200, "<rss />"))
        driver.session.request.assert_called_once()
