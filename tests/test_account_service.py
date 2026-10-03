"""Account retry behavior without HTTP or running feature schedulers."""
import unittest
from unittest.mock import Mock, patch

from webapp.account import AccountService


class AccountServiceTests(unittest.TestCase):
    def make_service(self, results):
        settings = Mock()
        settings.load.return_value = {"mt_host": "https://example.invalid", "mt_api_key": "test"}
        site = Mock()
        site.get_account_status.side_effect = results
        sink, guard, notifier = Mock(), Mock(), Mock()
        service = AccountService(settings, Mock(return_value=site), sink, guard, notifier, lambda: {})
        return service, site, sink, guard, notifier

    def test_browser_cookie_refresh_respects_interval_and_off_switch(self):
        from webapp.sites.kamept import KamePTPolicy
        for enabled, expected_calls in ((True, 1), (False, 0)):
            with self.subTest(enabled=enabled):
                service, *_ = self.make_service([])
                service.site_policy = KamePTPolicy('kame-test', 'Kame')
                service.settings.load.return_value = {
                    'nexusphp_auto_refresh_cookie': enabled, 'nexusphp_cookie_refresh_minutes': 15,
                }
                service._account_cache_attempted_at = 100
                with patch.object(service, '_fetch_account_info') as fetch, \
                        patch('webapp.account.time.monotonic', side_effect=[101, 999, 1000]), \
                        patch.object(service._account_refresh_stop, 'wait', side_effect=[False, False, True]):
                    service._refresh_account_info_loop()
                self.assertEqual(fetch.call_count, expected_calls)

    def test_three_silent_retries_can_recover_without_failure_notification(self):
        result = {"username": "tester", "active_clients": []}
        service, site, sink, guard, notifier = self.make_service([OSError("offline")] * 3 + [result])
        with patch.object(service._account_refresh_stop, "wait", return_value=False) as wait:
            self.assertEqual(service.account_info()["username"], "tester")
        self.assertEqual(site.get_account_status.call_count, 4)
        self.assertEqual(wait.call_count, 3)
        sink.assert_not_called()
        notifier.account_failure.assert_not_called()
        guard.evaluate.assert_called_once()
        service.account_info()
        self.assertEqual(site.get_account_status.call_count, 4)

    def test_repeated_failure_is_reported_once_until_recovery(self):
        service, site, sink, guard, notifier = self.make_service([OSError("offline")] * 8)
        with patch.object(service._account_refresh_stop, "wait", return_value=False):
            for _ in range(2):
                with self.assertRaises(OSError):
                    service.account_info(force_refresh=True)
        self.assertEqual(site.get_account_status.call_count, 8)
        sink.assert_called_once()
        notifier.account_failure.assert_called_once()
        guard.evaluate.assert_not_called()
