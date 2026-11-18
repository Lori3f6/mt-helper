"""Read-only M-Team POSTs recover from transport failures without replaying writes."""
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import Mock, patch

from webapp.cancellation import CancellationToken, OperationCancelled
from webapp.drivers.mteams import MTeamsDriver
from webapp.drivers.mteam_quota import MTeamQuota
from webapp.errors import ApiError


class MTeamTransportRetryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.driver = MTeamsDriver({'mt_host': 'https://api.invalid', 'mt_api_key': 'secret-test-key',
                                    'common_api_delay_min_seconds': 90})
        self.driver._quota = MTeamQuota(Path(self.temp.name) / 'quota.sqlite3', 'secret-test-key')
        self.driver.throttle = Mock()
        self.sleep = patch('webapp.drivers.http.time.sleep').start()
        self.addCleanup(patch.stopall)

    @staticmethod
    def handshake_error():
        return urllib.error.URLError(TimeoutError('_ssl.c:1012: The handshake operation timed out'))

    def test_detail_retries_once_and_counts_both_attempts_in_quota(self):
        result = (200, json.dumps({'message': 'SUCCESS', 'data': {'id': '123'}}))
        with patch.object(self.driver.session, '_read_response', side_effect=[self.handshake_error(), result]) as read:
            self.assertEqual(self.driver.detail('123')['id'], '123')
        self.assertEqual(read.call_count, 2)
        self.sleep.assert_called_once_with(90)
        import sqlite3
        with sqlite3.connect(self.driver._quota.path) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM quota_events WHERE kind='detail'").fetchone()[0], 2)

    def test_search_is_also_safe_to_retry(self):
        result = (200, '{"message":"SUCCESS","data":{"data":[]}}')
        with patch.object(self.driver.session, '_read_response', side_effect=[self.handshake_error(), result]) as read:
            self.driver.search('example')
        self.assertEqual(read.call_count, 2)

    def test_token_generation_is_not_replayed(self):
        with patch.object(self.driver.session, '_read_response', side_effect=self.handshake_error()) as read:
            with self.assertRaises(ApiError): self.driver.download_url('123')
        self.assertEqual(read.call_count, 1)
        self.sleep.assert_not_called()

    def test_persistent_timeout_is_bounded_and_diagnostic(self):
        with patch.object(self.driver.session, '_read_response', side_effect=self.handshake_error()) as read:
            with self.assertRaises(ApiError) as caught: self.driver.detail('123')
        self.assertEqual(read.call_count, 2)
        self.assertIn('TLS 握手超时', str(caught.exception))
        self.assertIn('第 2/2 次', str(caught.exception))
        self.assertEqual(caught.exception.diagnostic_evidence['timeout_seconds'], 25)
        self.assertNotIn('secret-test-key', str(caught.exception.diagnostic_evidence))

    def test_cancellation_interrupts_retry_wait(self):
        token = CancellationToken()
        self.driver.session.cancellation = token
        def cancel_wait(seconds):
            token.cancel()
            token.raise_if_cancelled()
        token.wait = cancel_wait
        with patch.object(self.driver.session, '_read_response', side_effect=self.handshake_error()) as read:
            with self.assertRaises(OperationCancelled): self.driver.detail('123')
        self.assertEqual(read.call_count, 1)
