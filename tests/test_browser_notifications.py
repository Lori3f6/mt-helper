"""Site-specific Bark rules, restart deduplication and authenticated read failures."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from webapp.account import AccountService
from webapp.backend import WebBackend
from webapp.drivers.browser import BrowserResponse
from webapp.errors import WebAppError
from webapp.notifications import BarkNotifier
from webapp.settings import SettingsStore
from webapp.sites.kamept import KamePTPolicy
from webapp.sites.nexusphp import NexusPHPDriver, SiteLoginRequired, SiteStructureChanged
from webapp.sites.settings_view import SiteSettingsView
from webapp.storage.database import Database

VALUES = {'nexusphp_url': 'https://tracker.invalid', 'nexusphp_cookie': 'session=fixture',
          'bark_enabled': True, 'bark_api_key': 'fixture-bark', 'bark_cookie_expired_enabled': True,
          'bark_examination_passed_enabled': True, 'bark_cookie_expired_level': 'passive'}
EXAM = {'id': 'exam:2026-10-01:2026-10-31', 'title': '新手考核', 'status': 'PASSED'}


class BrowserNotificationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.database = Database(Path(self.directory.name) / 'state.sqlite3')
        self.send = Mock()
        self.sink = Mock()

    def notifier(self, site_id='one'):
        return BarkNotifier(self.sink, self.send, database=self.database, site_id=site_id, site_name='测试站点')

    def test_cookie_dedup_survives_restart_and_does_not_store_secrets(self):
        self.notifier().cookie_expired(VALUES)
        self.notifier().cookie_expired(VALUES)
        self.send.assert_called_once()
        self.assertEqual(self.send.call_args.kwargs['level'], 'passive')
        self.assertIn('测试站点', self.send.call_args.args[1])
        with self.database.connection() as connection:
            metadata = str([tuple(row) for row in connection.execute('SELECT key, value FROM brush_meta')])
        self.assertNotIn('session=fixture', metadata)
        self.assertNotIn('fixture-bark', metadata)
        self.notifier().cookie_expired({**VALUES, 'nexusphp_cookie': 'session=changed'})
        self.notifier('two').cookie_expired(VALUES)
        self.assertEqual(self.send.call_count, 3)

    def test_pass_notifications_require_explicit_status_and_are_per_uid_and_exam(self):
        notifier = self.notifier()
        for status in ('ONGOING', 'EXPIRED', '', None):
            notifier.examination_passed(VALUES, '42', {**EXAM, 'status': status})
        self.send.assert_not_called()
        notifier.examination_passed(VALUES, '42', EXAM)
        self.notifier().examination_passed(VALUES, '42', EXAM)
        self.send.assert_called_once()
        notifier.examination_passed(VALUES, '43', EXAM)
        notifier.examination_passed(VALUES, '42', {**EXAM, 'id': 'new-exam'})
        self.assertEqual(self.send.call_count, 3)

    def test_disabled_rules_do_not_claim_notifications_and_failed_push_can_retry(self):
        notifier = self.notifier()
        for patch_values in ({'bark_enabled': False}, {'bark_api_key': ''}, {'bark_cookie_expired_enabled': False}):
            notifier.cookie_expired({**VALUES, **patch_values})
        self.send.assert_not_called()
        self.send.side_effect = [OSError('offline'), None]
        with patch('webapp.notifications.time.monotonic', return_value=100):
            notifier.cookie_expired(VALUES)
            notifier.cookie_expired(VALUES)
            self.send.assert_called_once()
        with patch('webapp.notifications.time.monotonic', return_value=161):
            notifier.cookie_expired(VALUES)
            notifier.cookie_expired(VALUES)
        self.assertEqual(self.send.call_count, 2)
        self.sink.assert_called_once()

    def test_login_callback_handles_401_redirect_and_html_but_not_other_failures(self):
        cases = [(401, 'details.php', '', True), (200, 'login.php', '', True),
                 (200, 'details.php', '<input type="password">', True),
                 (429, 'details.php', '', False), (503, 'details.php', '', False),
                 (200, 'details.php', '<form id="challenge-form"></form>', False),
                 (200, 'details.php', '<h1>Unexpected layout</h1>', False)]
        for status, path, html, notified in cases:
            with self.subTest(status=status, path=path, html=html):
                driver = NexusPHPDriver({**VALUES, 'nexusphp_request_delay_seconds': 0})
                self.addCleanup(driver.close)
                callback = driver.login_failure_callback = Mock()
                response = BrowserResponse(f'https://tracker.invalid/{path}', status, html.encode(), 'text/html')
                with patch.object(driver.browser, 'request', return_value=response), self.assertRaises(WebAppError):
                    driver.get_torrent('10')
                self.assertEqual(callback.call_count, int(notified))

    def test_account_exam_read_reuses_cache_and_background_refresh_checks_pass(self):
        settings = Mock()
        settings.load.return_value = VALUES
        site = Mock()
        site.saved_cookie = False
        result = {'uid': '42', 'site_details': {'kamept': {'examinations': [EXAM]}}}
        site.get_account_status.return_value = result
        notifier = self.notifier()
        service = AccountService(settings, Mock(return_value=site), self.sink, Mock(), notifier, lambda: {},
                                 site_policy=KamePTPolicy('one', '测试站点'))
        service._fetch_account_info()
        self.assertEqual(service.active_examinations()['items'], [EXAM])
        site.get_account_status.assert_called_once()
        self.send.assert_called_once()
        service._fetch_account_info()
        self.send.assert_called_once()
        site.get_account_status.return_value = {'uid': '42', 'site_details': {'kamept': {'examinations': []}}}
        service._fetch_account_info()
        self.send.assert_called_once()

    def test_browser_account_error_does_not_use_mteam_failure_rule(self):
        settings = Mock()
        settings.load.return_value = VALUES
        notifier = Mock()
        service = AccountService(settings, Mock(), self.sink, Mock(), notifier, lambda: {},
                                 site_policy=KamePTPolicy('one', '测试站点'))
        service._record_account_refresh_error(SiteStructureChanged('账号'))
        notifier.cookie_expired.assert_not_called()
        notifier.account_failure.assert_not_called()
        service._record_account_refresh_error(SiteLoginRequired())
        notifier.cookie_expired.assert_called_once_with(VALUES)
        notifier.account_failure.assert_not_called()

    def test_bark_transport_is_global_and_site_rules_use_saved_global_key(self):
        store = SettingsStore(Path(self.directory.name) / 'settings.json')
        store.update({'bark_api_key': 'mteam-secret', 'bark_enabled': True})
        backend = WebBackend(store)
        nexus = backend.create_site({'name': 'Nexus', 'adapter_type': 'nexusphp', 'settings': {key: value for key, value in VALUES.items() if key not in {'bark_examination_passed_enabled', 'bark_api_key', 'bark_enabled'}}})
        kame = backend.create_site({'name': 'Kame', 'adapter_type': 'kamept', 'settings': {
            **{key: value for key, value in VALUES.items() if key not in {'bark_api_key', 'bark_enabled'}}, 'kamept_user_id': '42'}})
        for site in (nexus, kame):
            self.assertNotIn('bark_api_key', site['settings'])
            self.assertNotIn('bark_api_key', site['secret_status'])
            values = SiteSettingsView(store, site['site_id']).load()
            self.assertEqual(values['bark_api_key'], 'mteam-secret')
            self.assertTrue(values['bark_enabled'])
        with patch('webapp.backend.send_bark_notification') as send:
            backend.test_service('bark-cookie_expired', {'bark_api_key': 'draft', 'bark_cookie_expired_level': 'passive'}, site_id=nexus['site_id'])
            self.assertEqual(send.call_args.args[0]['bark_api_key'], 'mteam-secret')
            self.assertEqual(send.call_args.kwargs['level'], 'passive')
            backend.test_service('bark-examination_passed', site_id=kame['site_id'])
            with self.assertRaises(WebAppError):
                backend.test_service('bark-examination_passed', site_id=nexus['site_id'])
        self.assertEqual(SiteSettingsView(store, nexus['site_id']).load()['bark_api_key'], 'mteam-secret')
        self.assertIsNotNone(backend.site_brushes[nexus['site_id']].runtime.cookie_expired_notifier)
        for bad in ({'bark_cookie_expired_level': 'bad'}, {'bark_examination_passed_level': 'bad'}):
            with self.assertRaises(WebAppError):
                store.update_site(kame['site_id'], {'settings': bad})
