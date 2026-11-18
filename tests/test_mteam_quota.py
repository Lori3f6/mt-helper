"""Persistent rolling quotas, cancellation and per-attempt HTTP integration."""
import concurrent.futures
import json
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import Mock, patch

from webapp.cancellation import CancellationToken, OperationCancelled
from webapp.drivers.mteam_quota import MTeamQuota
from webapp.drivers.mteams import MTeamsDriver
from webapp.errors import WebAppError


class MTeamQuotaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'quota.sqlite3'
        self.quota = MTeamQuota(self.path, 'private-api-key')

    def test_detail_hourly_boundary_and_restart_preserve_budget(self):
        for _ in range(80):
            self.assertEqual(self.quota.reserve('detail', now=100000), 0)
        reopened = MTeamQuota(self.path, 'private-api-key')
        self.assertEqual(reopened.reserve('detail', now=100100), 3500)
        self.assertEqual(reopened.reserve('detail', now=103600), 0)
        self.assertNotIn(b'private-api-key', self.path.read_bytes())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_download_hour_limit_and_independent_api_budgets(self):
        for _ in range(60):
            self.assertEqual(self.quota.reserve('download', now=100000), 0)
        self.assertEqual(self.quota.reserve('download', now=100001), 3599)
        self.assertEqual(self.quota.reserve('detail', now=100001), 0)
        self.assertEqual(self.quota.reserve('search', now=100001), 0)
        self.assertEqual(MTeamQuota(self.path, 'different-account').reserve('download', now=100001), 0)

    def test_download_daily_limit_is_rolling_not_midnight(self):
        for i in range(800):
            self.assertEqual(self.quota.reserve('download', now=100000 + i*100), 0)
        self.assertEqual(self.quota.reserve('download', now=180000), 6400)
        self.assertEqual(self.quota.reserve('download', now=186400), 0)

    def test_search_day_boundary(self):
        for _ in range(800):
            self.assertEqual(self.quota.reserve('search', now=100000), 0)
        self.assertEqual(self.quota.reserve('search', now=100001), 86399)
        self.assertEqual(self.quota.reserve('search', now=186400), 0)

    def test_concurrent_instances_cannot_overspend(self):
        with patch('webapp.drivers.mteam_quota.LIMITS', {'detail': ((3600, 3),)}):
            with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
                waits = list(pool.map(lambda _: MTeamQuota(self.path, 'private-api-key').reserve('detail', now=100000), range(12)))
        self.assertEqual(waits.count(0), 3)
        self.assertEqual(sum(wait > 0 for wait in waits), 9)

    def test_wait_is_interruptible_without_consuming_a_slot(self):
        token = CancellationToken()
        waiting = threading.Event()
        original_wait = token.wait
        def wait(seconds):
            waiting.set()
            return original_wait(seconds)
        token.wait = wait
        errors = []
        def run():
            try:
                self.quota.acquire('detail', token)
            except Exception as exc:
                errors.append(exc)
        with patch.object(self.quota, 'reserve', return_value=3600) as reserve:
            worker = threading.Thread(target=run)
            worker.start()
            self.assertTrue(waiting.wait(2))
            token.cancel()
            worker.join(2)
            self.assertFalse(worker.is_alive())
            self.assertEqual(reserve.call_count, 1)
        self.assertIsInstance(errors[0], OperationCancelled)

    def test_unwritable_state_fails_closed(self):
        self.path.write_bytes(b'not a database')
        with self.assertRaisesRegex(WebAppError, '已暂停请求'):
            self.quota.reserve('detail', now=100000)


class MTeamQuotaHTTPTests(unittest.TestCase):
    def driver(self):
        driver = MTeamsDriver({'mt_host': 'https://api.tracker.invalid', 'mt_api_key': 'fixture'})
        driver._quota = Mock()
        return driver

    @patch.object(MTeamsDriver, 'throttle')
    def test_detail_search_and_account_calls_are_classified_at_network_boundary(self, throttle):
        d = self.driver()
        with patch.object(d.session, '_read_response', return_value=(200, '{"message":"SUCCESS","data":{}}')):
            d._request('api/torrent/detail', {})
            d._request('api/torrent/search', {})
            d._request('api/member/profile', {})
        self.assertEqual([c.args[0] for c in d._quota.acquire.call_args_list], ['detail', 'search'])

    @patch.object(MTeamsDriver, 'throttle')
    def test_token_is_reserved_before_generation_and_first_download_is_not_double_counted(self, throttle):
        d = self.driver()
        def read(request, timeout, *, decode):
            if decode:
                self.assertEqual(d._quota.acquire.call_count, 1)
                return 200, json.dumps({'message':'SUCCESS', 'data':'https://tracker.invalid/download?token=private'})
            return 200, b'torrent'
        with patch.object(d.session, '_read_response', side_effect=read):
            url = d.download_url('123')
            d.download_torrent(url)
            self.assertEqual(d._quota.acquire.call_count, 1)
            d.download_torrent(url)
            self.assertEqual(d._quota.acquire.call_count, 2)

    @patch.object(MTeamsDriver, 'throttle')
    def test_each_transport_retry_consumes_another_download_slot(self, throttle):
        d = self.driver()
        with patch.object(d.session, '_read_response', side_effect=[urllib.error.URLError('reset'), (200, b'torrent')]), \
             patch('webapp.drivers.http.time.sleep'):
            self.assertEqual(d.download_torrent('https://tracker.invalid/download'), b'torrent')
        self.assertEqual(d._quota.acquire.call_count, 2)

    @patch.object(MTeamsDriver, 'throttle')
    def test_failed_quota_state_does_not_send_http_request(self, throttle):
        d = self.driver()
        d._quota.acquire.side_effect = WebAppError('quota unavailable')
        with patch.object(d.session, '_read_response') as network:
            with self.assertRaises(WebAppError):
                d._request('api/torrent/detail', {})
        network.assert_not_called()
