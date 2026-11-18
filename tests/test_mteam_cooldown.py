"""Upstream retry deadlines gate all attempts and remain visible across restarts."""
import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import Mock, patch

from webapp.cancellation import CancellationToken, OperationCancelled
from webapp.drivers.mteam_quota import MTeamQuota
from webapp.drivers.mteams import MTeamsDriver
from webapp.drivers.retry_after import retry_after_seconds
from webapp.errors import ApiError


class RetryAfterTests(unittest.TestCase):
    def test_seconds_dates_reset_headers_and_server_clock_skew(self):
        self.assertEqual(retry_after_seconds({'Retry-After': '17'}, now=1000), 17)
        headers = {'Date': 'Thu, 01 Jan 1970 00:16:40 GMT', 'Retry-After': 'Thu, 01 Jan 1970 00:17:10 GMT'}
        self.assertEqual(retry_after_seconds(headers, now=5000), 30)
        self.assertEqual(retry_after_seconds({'X-RateLimit-Reset': '1800000060'}, now=1800000000), 60)
        self.assertEqual(retry_after_seconds({'x-ratelimit-reset': '1800000060000'}, now=1800000000), 60)
        self.assertEqual(retry_after_seconds({'RateLimit-Reset': '23'}, now=1800000000), 23)
        self.assertEqual(retry_after_seconds({'X-Rate-Limit-Retry-After-Seconds': '29'}), 29)

    def test_nested_body_timestamps_messages_and_longest_hint(self):
        self.assertEqual(retry_after_seconds(payload={'data': {'retryAfter': 120}}), 120)
        self.assertEqual(retry_after_seconds(payload={'data': {'cooldownUntil': 1800000060000}}, now=1800000000), 60)
        self.assertEqual(retry_after_seconds(payload={'message': '请求过于频繁，请等待 2 分钟后重试'}), 120)
        self.assertEqual(retry_after_seconds({'Retry-After': '5'}, {'data': {'retry_after': 17}}), 17)

    def test_unrelated_or_invalid_numbers_are_not_mistaken_for_cooldowns(self):
        self.assertIsNone(retry_after_seconds({'Retry-After':'invalid'}, {'code':429, 'data':1234, 'timestamp':1800000000}))
        self.assertIsNone(retry_after_seconds(payload={'retryAfter':float('inf'), 'cooldown':True, 'retry_after':-1}))


class CooldownTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'mteam_request_quota.sqlite3'
        self.clock = [1800000000.0]
        self.clock_patch = patch('webapp.drivers.mteam_quota.time.time', side_effect=lambda: self.clock[0])
        self.clock_patch.start()
        self.addCleanup(self.clock_patch.stop)
        self.driver = MTeamsDriver({'mt_host':'https://tracker.invalid', 'mt_api_key':'private-key'})
        self.driver._quota = MTeamQuota(self.path, 'private-key')
        self.driver.throttle = Mock()
        self.token = CancellationToken()
        self.driver.session.cancellation = self.token
        self.waits = []
        def wait(seconds):
            self.token.raise_if_cancelled()
            self.waits.append(seconds)
            self.clock[0] += seconds
        self.token.wait = wait

    def test_json_limit_waits_exact_server_delay_then_retries_original_request(self):
        seen = []
        def read(request, timeout, *, decode):
            seen.append(self.clock[0])
            return 200, json.dumps({'message':'請求過於頻繁', 'data':{'retryAfter':7}} if len(seen)==1 else {'message':'SUCCESS','data':{'name':'ok'}})
        with patch.object(self.driver.session, '_read_response', side_effect=read):
            self.assertEqual(self.driver.detail('123')['name'], 'ok')
        self.assertEqual(seen, [1800000000, 1800000007])
        self.assertEqual(self.waits, [7])
        self.assertEqual(self.driver._quota.cooldown_status()['remaining_seconds'], 0)

    def test_http_429_preserves_full_retry_hint_and_retries_only_after_deadline(self):
        error = urllib.error.HTTPError('https://tracker.invalid/api/torrent/detail',429,'limited',
                                       {'Retry-After':'11'},io.BytesIO(b'{"message":"limited"}'))
        seen = []
        def read(*args, **kwargs):
            seen.append(self.clock[0])
            if len(seen)==1: raise error
            return 200, '{"message":"SUCCESS","data":{}}'
        with patch.object(self.driver.session, '_read_response', side_effect=read):
            self.driver.detail('123')
        self.assertEqual(seen, [1800000000,1800000011])
        self.assertEqual(self.waits, [11])

    def test_http_200_error_uses_header_reset_and_other_instances_are_gated(self):
        q=self.driver._quota
        q.set_cooldown(65,'upstream')
        reopened = MTeamQuota(self.path,'private-key')
        self.assertEqual(reopened.cooldown_status()['remaining_seconds'],65)
        self.assertEqual(MTeamQuota(self.path,'other-key').cooldown_status()['remaining_seconds'],0)
        calls=[]
        with patch.object(self.driver.session,'_read_response',side_effect=lambda *a,**kw: (calls.append(self.clock[0]) or (200,'{"message":"SUCCESS","data":{}}'))):
            self.driver.detail('123')
        self.assertEqual(calls,[1800000065])
        self.assertEqual(self.waits,[60,5])

    def test_business_error_uses_response_reset_header(self):
        calls=[]
        def read(*args, **kwargs):
            calls.append(self.clock[0])
            if len(calls)==1:
                self.driver.session.last_retry_headers = {'x-ratelimit-reset':str(self.clock[0]+13)}
                return 200, '{"message":"請求過於頻繁"}'
            return 200, '{"message":"SUCCESS","data":{}}'
        with patch.object(self.driver.session, '_read_response', side_effect=read):
            self.driver.detail('123')
        self.assertEqual(calls,[1800000000,1800000013])

    def test_status_reports_persisted_account_deadline_without_network(self):
        self.driver._quota.set_cooldown(45,'upstream')
        with patch('webapp.drivers.mteams.resolve_database_path', return_value=self.path.with_name('brush_state.sqlite3')):
            status=MTeamsDriver.cooldown_status({'mt_api_key':'private-key'})
        self.assertEqual(status['remaining_seconds'],45)
        self.assertEqual(status['until_unix'],1800000045)
        self.assertEqual(status['source'],'upstream')

    def test_download_retry_refreshes_short_lived_token_after_cooldown(self):
        generations=[];downloads=[]
        def read(request,timeout,*,decode):
            if decode:
                generations.append(self.clock[0])
                return 200,json.dumps({'message':'SUCCESS','data':f'https://tracker.invalid/download?token={len(generations)}'})
            downloads.append((self.clock[0],request.full_url))
            if len(downloads)==1:
                raise urllib.error.HTTPError(request.full_url,429,'limited',{'Retry-After':'3'},io.BytesIO(b''))
            return 200,b'torrent'
        with patch.object(self.driver.session,'_read_response',side_effect=read):
            url=self.driver.download_url('123')
            self.assertEqual(self.driver.download_torrent(url),b'torrent')
        self.assertEqual(generations,[1800000000,1800000003])
        self.assertIn('token=1',downloads[0][1]);self.assertIn('token=2',downloads[1][1])

    def test_cancellation_during_cooldown_sends_no_request_and_keeps_deadline(self):
        self.driver._quota.set_cooldown(100,'upstream')
        def cancel(seconds):
            self.token.cancel();self.token.raise_if_cancelled()
        self.token.wait=cancel
        with patch.object(self.driver.session,'_read_response') as network:
            with self.assertRaises(OperationCancelled):self.driver.detail('123')
        network.assert_not_called()
        self.assertEqual(MTeamQuota(self.path,'private-key').cooldown_status()['remaining_seconds'],100)

    def test_new_rate_response_extends_wait_and_retries_are_bounded(self):
        self.driver.session.request=Mock(return_value=(200,'{"message":"請求過於頻繁","data":{"retryAfter":4}}'))
        with self.assertRaises(ApiError):self.driver.detail('123')
        self.assertEqual(self.driver.session.request.call_count,3)
        self.assertEqual(self.waits,[4,4])
        self.assertEqual(self.driver._quota.cooldown_status()['remaining_seconds'],4)
