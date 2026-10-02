"""Synthetic NexusPHP parsing and opt-in real headless-browser integration."""

from __future__ import annotations

import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from webapp.cancellation import CancellationToken, OperationCancelled
from webapp.drivers.browser import BrowserResponse
from webapp.errors import WebAppError
from webapp.sites.nexusphp import (
    NexusPHPDriver,
    NexusPHPPolicy,
    SiteChallengeRequired,
    SiteLoginRequired,
    SiteRateLimited,
    SiteStructureChanged,
    parse_size,
)

FIXTURES = Path(__file__).parent / "fixtures" / "nexusphp"
TORRENT = (
    b"d4:infod6:lengthi7e4:name7:fixture12:piece lengthi16384e6:pieces20:"
    + b"0" * 20 + b"ee"
)


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class NexusPHPTests(unittest.TestCase):
    def driver(self, **values) -> NexusPHPDriver:
        driver = NexusPHPDriver({
            "nexusphp_url": "https://tracker.invalid",
            "nexusphp_cookie": "session=synthetic",
            "nexusphp_request_delay_seconds": 0,
            **values,
        })
        self.addCleanup(driver.close)
        return driver

    def mock_page(self, driver, html, *, status=200, url="https://tracker.invalid/details.php?id=701"):
        mocked = patch.object(driver.browser, "request", return_value=BrowserResponse(
            url, status, html.encode("utf-8"), "text/html",
        ))
        self.addCleanup(mocked.stop)
        return mocked.start()

    def test_list_has_stable_native_id_timezone_and_size(self):
        driver = self.driver()
        self.mock_page(driver, fixture("torrents.html"))
        items = driver.list_candidates()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], "701")
        self.assertEqual(items[0]["size"], int(1.25 * 1024 ** 3))
        self.assertEqual(items[0]["publish_time"].isoformat(), "2026-10-02T00:00:00+00:00")

    def test_opaque_download_token_matches_current_detail_identity(self):
        driver = self.driver()
        html = fixture("details.html").replace("download.php?id=701", "download.php?downhash=synthetic-token")
        self.mock_page(driver, html)
        candidate = driver.get_torrent("701")
        self.assertEqual(candidate.download_multiplier, 0)
        self.assertIn("downhash=synthetic-token", driver._downloads["701"])

    def test_token_download_rejects_wrong_page_or_ambiguous_links(self):
        for url, extra in (("https://tracker.invalid/details.php?id=999", ""),
                           ("https://tracker.invalid/details.php?id=701", '<a href="download.php?downhash=another-token">other</a>')):
            with self.subTest(url=url, extra=extra):
                driver = self.driver()
                html = fixture("details.html").replace("download.php?id=701", "download.php?downhash=synthetic-token") + extra
                self.mock_page(driver, html, url=url)
                with self.assertRaises(SiteStructureChanged):
                    driver.get_torrent("701")

    def test_detail_parses_only_explicit_promotion_and_utc_deadline(self):
        driver = self.driver()
        self.mock_page(driver, fixture("details.html"))
        candidate = driver.get_torrent("701")
        self.assertEqual(candidate.name, "Synthetic torrent")
        self.assertEqual(candidate.seeders, 12)
        self.assertEqual(candidate.leechers, 30)
        self.assertEqual(candidate.size_bytes, int(1.25 * 1024 ** 3))
        self.assertEqual(candidate.download_multiplier, 0)
        self.assertEqual(candidate.discount_end_status, "expires_at")
        self.assertEqual(candidate.discount_end_at, "2026-10-03T00:30:00+00:00")

    def test_missing_badge_is_unknown_even_with_free_words_elsewhere(self):
        driver = self.driver()
        html = fixture("details.html").replace('class="free"', 'class="unknown-decoration"')
        html = html.replace("Handwritten, unrelated description.", '<font class="free">Free forever</font>')
        self.mock_page(driver, html)
        candidate = driver.get_torrent("701")
        self.assertIsNone(candidate.download_multiplier)
        self.assertIsNone(candidate.upload_multiplier)
        self.assertEqual(candidate.discount_end_status, "unknown")
        diagnostic = candidate.raw['promotion_diagnostics']
        self.assertEqual(diagnostic['evidence']['cause'], 'no_recognized_promotion_marker')
        self.assertEqual(diagnostic['evidence']['http_status'], 200)
        self.assertIn('get_torrent', diagnostic['traceback'])
        self.assertEqual(diagnostic['error_type'], 'UnknownPromotion')

    def test_promotion_diagnostic_distinguishes_authenticated_missing_and_conflicting_badges(self):
        for badge, cause in [('unknown-decoration', 'no_recognized_promotion_marker'),
                             ('free halfdown', 'conflicting_promotion_markers')]:
            with self.subTest(cause=cause):
                driver = self.driver(nexusphp_cookie='session=private-session')
                html = fixture('details.html').replace('class="free"', f'class="{badge}"')
                html += '<div id="info_block"><a href="userdetails.php?id=42">fixture</a></div>'
                self.mock_page(driver, html, url='https://tracker.invalid/details.php?id=701&token=private-token')
                candidate = driver.get_torrent('701')
                diagnostic = candidate.raw['promotion_diagnostics']
                self.assertTrue(diagnostic['evidence']['session_verified'])
                self.assertEqual(diagnostic['evidence']['cause'], cause)
                self.assertEqual(diagnostic['evidence']['detail_path'], '/details.php')
                self.assertNotIn('private-token', str(diagnostic))
                self.assertNotIn('private-session', str(diagnostic))

    def test_verified_free_without_deadline_is_not_assumed_permanent(self):
        driver = self.driver()
        html = fixture("details.html").replace('title="2026-10-03 08:30:00"', "")
        self.mock_page(driver, html)
        candidate = driver.get_torrent("701")
        self.assertEqual(candidate.download_multiplier, 0)
        self.assertEqual(candidate.discount_end_status, "unknown")
        self.assertFalse(candidate.discount_end_at)

    def test_torrent_name_date_does_not_become_promotion_deadline(self):
        driver = self.driver()
        html = fixture("details.html").replace('title="2026-10-03 08:30:00"', "")
        html = html.replace("Synthetic torrent", "Synthetic 2026-10-04 14:30:00 event")
        self.mock_page(driver, html)
        candidate = driver.get_torrent("701")
        self.assertEqual(candidate.discount_end_status, "unknown")

    def test_explicit_permanent_free_and_double_upload_badges(self):
        driver = self.driver()
        html = fixture("details.html").replace('title="2026-10-03 08:30:00"', "")
        html = html.replace('<font class="free">Free</font>', '<font class="twoupfree">永久免费</font>')
        self.mock_page(driver, html)
        candidate = driver.get_torrent("701")
        self.assertEqual(candidate.download_multiplier, 0)
        self.assertEqual(candidate.upload_multiplier, 2)
        self.assertEqual(candidate.discount_end_status, "unlimited")

    def test_missing_counts_and_size_remain_unknown(self):
        driver = self.driver()
        html = fixture("details.html").replace('id="peercount"', 'id="unknown-peers"')
        html = html.replace("1.25 GB", "unavailable")
        self.mock_page(driver, html)
        candidate = driver.get_torrent("701")
        self.assertIsNone(candidate.seeders)
        self.assertIsNone(candidate.leechers)
        self.assertIsNone(candidate.size_bytes)

    def test_html_login_challenge_rate_limit_and_changed_structure_are_distinct(self):
        for html, status, expected in [
            ('<form action="takelogin.php"><input type="password"></form>', 200, SiteLoginRequired),
            ('<title>Just a moment</title><form id="challenge-form"></form>', 403, SiteChallengeRequired),
            ("Please slow down", 429, SiteRateLimited),
            ("<html><h1>Different tracker layout</h1></html>", 200, SiteStructureChanged),
        ]:
            with self.subTest(expected=expected):
                driver = self.driver()
                with patch.object(driver.browser, "request", return_value=BrowserResponse(
                    "https://tracker.invalid/torrents.php", status, html.encode(), "text/html",
                )), self.assertRaises(expected):
                    driver.list_candidates()

    def test_download_reuses_authenticated_browser_and_rejects_html(self):
        driver = self.driver()
        self.mock_page(driver, fixture("details.html"))
        candidate = driver.get_torrent("701")
        response = BrowserResponse("https://tracker.invalid/download.php?id=701", 200, TORRENT)
        with patch.object(driver.browser, "request", return_value=response) as request:
            self.assertEqual(driver.fetch_torrent(candidate), TORRENT)
            self.assertFalse(request.call_args.kwargs["rendered"])
        html = BrowserResponse(response.url, 200, b'<input type="password">', "text/html")
        with patch.object(driver.browser, "request", return_value=html), self.assertRaises(SiteLoginRequired):
            driver.fetch_torrent(candidate)

    def test_account_normalizes_profile_and_current_activity(self):
        driver = self.driver()
        responses = [
            BrowserResponse("https://tracker.invalid/torrents.php", 200, fixture("torrents.html").encode()),
            BrowserResponse("https://tracker.invalid/userdetails.php?id=42", 200, fixture("userdetails.html").encode()),
        ]
        with patch.object(driver.browser, "request", side_effect=responses):
            result = driver.get_account_status()
        self.assertEqual(result["username"], "fixture-user")
        self.assertEqual(result["uid"], "42")
        self.assertEqual(result["uploaded"], 20 * 1024 ** 3)
        self.assertEqual(result["downloaded"], 10 * 1024 ** 3)
        self.assertEqual(result["bonus"], 345.5)
        self.assertEqual(result["uploading"], 4)
        self.assertEqual(result["downloading"], 2)
        self.assertNotIn("profile_details", result)
        self.assertNotIn("site_details", result)
        self.assertNotIn("seeding_points", result)

    def test_external_links_cannot_receive_site_cookies(self):
        with self.assertRaises(WebAppError):
            driver = self.driver(nexusphp_torrents_path="https://elsewhere.invalid/torrents.php")
            driver.close()
        driver = self.driver()
        html = fixture("details.html").replace('href="download.php', 'href="https://elsewhere.invalid/download.php')
        self.mock_page(driver, html)
        with self.assertRaises(WebAppError):
            driver.get_torrent("701")

    def test_size_parser_uses_nexus_binary_units_without_defaulting_unknown_to_zero(self):
        self.assertEqual(parse_size("1.25 GB"), 1342177280)
        self.assertEqual(parse_size("1,024 MiB"), 1073741824)
        self.assertIsNone(parse_size("not available"))

    def test_known_empty_results_differ_from_an_unrecognized_list_page(self):
        driver = self.driver()
        html = '<table id="info_block"><tr><td>Logged in</td></tr></table><h2>Nothing found!</h2>No Torrents :('
        self.mock_page(driver, html)
        self.assertEqual(driver.list_candidates(), [])

    def test_retention_discount_knowledge_is_three_state(self):
        policy = NexusPHPPolicy("fixture", "Fixture")
        self.assertIs(policy.discount_is_free("FREE"), True)
        self.assertIs(policy.discount_is_free("PERCENT_50"), False)
        self.assertIsNone(policy.discount_is_free(""))
        self.assertIsNone(policy.discount_is_free("UNKNOWN"))

    def test_subdirectory_installations_resolve_list_detail_download_and_account_links(self):
        driver = self.driver(nexusphp_url="https://TRACKER.invalid/tracker/", nexusphp_torrents_path="/torrents.php")
        self.assertEqual(driver.list_url, "https://TRACKER.invalid/tracker/torrents.php")
        replies = [
            BrowserResponse("https://tracker.invalid/tracker/torrents.php", 200, fixture("torrents.html").encode()),
            BrowserResponse("https://tracker.invalid/tracker/details.php?id=701", 200, fixture("details.html").encode()),
            BrowserResponse("https://tracker.invalid/tracker/download.php?id=701", 200, TORRENT),
            BrowserResponse("https://tracker.invalid/tracker/torrents.php", 200, fixture("torrents.html").encode()),
            BrowserResponse("https://tracker.invalid/tracker/userdetails.php?id=42", 200, fixture("userdetails.html").encode()),
        ]
        with patch.object(driver.browser, "request", side_effect=replies) as request:
            driver.list_candidates()
            torrent = driver.get_torrent("701")
            self.assertEqual(driver.fetch_torrent(torrent), TORRENT)
            self.assertEqual(driver.get_account_status()["uid"], "42")
        paths = [urlsplit(call.args[0]).path for call in request.call_args_list]
        self.assertEqual(paths, ["/tracker/torrents.php", "/tracker/details.php", "/tracker/download.php",
                                 "/tracker/torrents.php", "/tracker/userdetails.php"])


@unittest.skipUnless(os.environ.get("MT_HELPER_TEST_BROWSER") == "1", "opt-in headless Chromium test")
class NexusPHPHeadlessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.slow_requested = threading.Event()
        cls.release_slow = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                name = urlsplit(self.path).path
                cookie = self.headers.get("Cookie", "")
                account_name = "first-user" if "session=first" in cookie else "second-user"
                if "session=" not in cookie:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'<form action="takelogin.php"><input type="password"></form>')
                    return
                if name == "/slow.torrent":
                    cls.slow_requested.set()
                    cls.release_slow.wait(10)
                    body, content_type = TORRENT, "application/x-bittorrent"
                elif name == "/download.php":
                    if "details.php?id=701" not in self.headers.get("Referer", ""):
                        self.send_error(403)
                        return
                    body, content_type = TORRENT, "application/x-bittorrent"
                else:
                    filename = {"/torrents.php": "torrents.html", "/details.php": "details.html",
                                "/userdetails.php": "userdetails.html"}.get(name)
                    if filename is None:
                        self.send_error(404)
                        return
                    body = fixture(filename).replace("fixture-user", account_name).encode()
                    content_type = "text/html; charset=utf-8"
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                if name == "/userdetails.php":
                    self.send_header("Set-Cookie", "refresh_marker=rotated; Path=/; HttpOnly")
                    self.send_header("Set-Cookie", "scoped=subpath; Path=/tracker/; HttpOnly")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.release_slow.set()
        cls.server.shutdown()
        cls.server.server_close()
        cls.server_thread.join(timeout=3)

    def driver(self, session="first", cancellation=None):
        driver = NexusPHPDriver({
            "nexusphp_url": f"http://127.0.0.1:{self.server.server_port}",
            "nexusphp_cookie": f"session={session}",
            "nexusphp_request_delay_seconds": 0,
        }, cancellation=cancellation)
        self.addCleanup(driver.close)
        return driver

    def test_real_headless_javascript_parsing_cookie_isolation_and_download(self):
        first = self.driver("first")
        second = self.driver("second")
        items = first.list_candidates()
        self.assertEqual(items[0]["title"], "Rendered fixture torrent")
        torrent = first.get_torrent("701")
        self.assertEqual(first.fetch_torrent(torrent), TORRENT)
        self.assertEqual(first.get_account_status()["username"], "first-user")
        self.assertEqual(second.get_account_status()["username"], "second-user")
        self.assertEqual(first.get_account_status()["username"], "first-user")
        first.close()
        second.close()
        self.assertFalse(first.browser._thread.is_alive())
        self.assertFalse(second.browser._thread.is_alive())

    def test_rotated_response_cookie_exported_and_saved_from_owner_context(self):
        driver = self.driver()
        driver.cookie_saver = Mock(return_value=True)
        driver.get_account_status()
        header = driver.browser.cookie_header()
        self.assertIn("session=first", header)
        self.assertIn("refresh_marker=rotated", header)
        self.assertNotIn("scoped=", header)
        self.assertIn("scoped=subpath", driver.browser.cookie_header(path="/tracker/"))
        with self.assertRaises(WebAppError):
            driver.browser.cookie_header(path="//other.invalid")
        driver.close()
        driver.cookie_saver.assert_called_once_with(
            header, expected_cookie="session=first", expected_url=driver.base_url,
        )
        self.assertEqual(driver.persisted_cookie, header)
        self.assertEqual(driver.browser.cookie_header(), "")

    def test_cancellation_interrupts_browser_download_and_reclaims_worker(self):
        token = CancellationToken()
        driver = self.driver(cancellation=token)
        driver.list_candidates()
        torrent = driver.get_torrent("701")
        driver._downloads["701"] = driver._url("slow.torrent")
        errors = []

        def download():
            try:
                driver.fetch_torrent(torrent)
            except Exception as exc:
                errors.append(exc)

        worker = threading.Thread(target=download)
        worker.start()
        self.assertTrue(self.slow_requested.wait(5))
        token.cancel()
        worker.join(timeout=5)
        self.assertFalse(worker.is_alive(), "browser download did not stop on cancellation")
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], OperationCancelled)
        driver.close()
        self.assertFalse(driver.browser._thread.is_alive())
        self.release_slow.set()


if __name__ == "__main__":
    unittest.main()
