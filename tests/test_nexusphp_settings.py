"""NexusPHP configuration isolation and composition without live tracker access."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from webapp.backend import WebBackend
from webapp.errors import WebAppError
from webapp.settings import SettingsStore
from webapp.sites.settings_view import SiteSettingsView


class NexusPHPSettingsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = SettingsStore(Path(self.directory.name) / 'settings.json')

    def test_new_site_defaults_to_nexusphp_and_unknown_is_not_free(self):
        site = self.store.create_site({'name': 'Example PT'})
        self.assertEqual(site['adapter_type'], 'nexusphp')
        self.assertEqual(site['settings']['qbit_tag'], 'Example PT')
        self.assertEqual(site['settings']['qbit_category'], '刷流')
        view = SiteSettingsView(self.store, site['site_id']).load()
        self.assertTrue(view['brush_free_only'])
        self.assertEqual(view['common_free_remaining_hours'], 0)
        self.assertFalse(view['brush_enabled'])

    def test_credentials_and_rules_do_not_leak_from_default_site(self):
        self.store.update({'mt_api_key': 'private-default-api', 'bark_api_key': 'private-bark',
                           'brush_downloaders_to_seeders_ratio': 9, 'common_free_remaining_hours': 72})
        site = self.store.create_site({'name': 'Nexus', 'settings': {
            'nexusphp_url': 'https://example.invalid', 'nexusphp_cookie': 'uid=1; pass=private-cookie',
        }})
        self.assertNotIn('private-cookie', json.dumps(site))
        self.assertTrue(site['secret_status']['nexusphp_cookie'])
        view = SiteSettingsView(self.store, site['site_id']).load()
        self.assertEqual(view['mt_api_key'], '')
        self.assertEqual(view['bark_api_key'], 'private-bark')
        self.assertEqual(view['brush_downloaders_to_seeders_ratio'], 0)
        self.assertEqual(view['common_free_remaining_hours'], 0)
        changed = self.store.update_site(site['site_id'], {'name': 'Renamed', 'settings': {'max_space_gb': 200}})
        self.assertEqual(changed['settings']['qbit_tag'], 'Nexus')
        self.assertTrue(changed['secret_status']['nexusphp_cookie'])

    def test_invalid_connections_are_rejected_before_saving(self):
        for settings in ({'nexusphp_url': 'file:///tmp/a'}, {'nexusphp_url': 'https://user:pass@example.com'},
                         {'nexusphp_torrents_path': '//other.example/torrents.php'},
                         {'nexusphp_timezone': 'Invalid/Zone'}, {'nexusphp_cookie': 'uid=1\r\nInjected: yes'},
                         {'nexusphp_timeout_seconds': 0}, {'nexusphp_request_delay_seconds': float('nan')}):
            with self.subTest(settings=settings), self.assertRaises(WebAppError):
                self.store.create_site({'name': 'Bad', 'settings': settings})
        with self.assertRaises(WebAppError):
            self.store.create_site({'name': 'No Cookie', 'settings': {'enabled': True, 'nexusphp_url': 'https://example.invalid'}})

    def test_backend_shares_admission_and_accounts_follow_site_capabilities(self):
        backend = WebBackend(self.store)
        site = backend.create_site({'name': 'Nexus', 'settings': {
            'nexusphp_url': 'https://example.invalid', 'nexusphp_cookie': 'uid=1; pass=test',
        }})
        identifier = site['site_id']
        worker = backend.site_brushes[identifier]
        self.assertIs(worker.runtime.download_admission, backend.brush.runtime.download_admission)
        self.assertIs(worker.runtime.download_admission, backend.magic.runtime.download_admission)
        self.assertIs(worker.runtime.download_admission, backend.tasks.download_admission)
        listed = next(item for item in backend.sites()['items'] if item['site_id'] == identifier)
        self.assertTrue(listed['configured'])
        self.assertTrue(listed['capabilities']['account'])
        self.assertFalse(listed['capabilities']['examinations'])
        driver = Mock()
        driver.get_account_status.return_value = {'uid': '1', 'bonus': None}
        with patch.object(backend.site_accounts[identifier], '_site_driver', return_value=driver):
            self.assertIsNone(backend.site_account_info(identifier)['bonus'])
        driver.close.assert_called_once()
        self.assertEqual(backend.site_examinations(identifier), {'items': []})
        previous = self.store.set_brush_enabled(True, site_ids=('mteam-default', identifier))
        self.assertFalse(previous[identifier])
        self.assertTrue(worker.settings.load()['brush_enabled'])
        self.store.set_brush_enabled(False, site_ids=('mteam-default', identifier))
        self.assertFalse(worker.settings.load()['brush_enabled'])

    def test_rss_defaults_also_reject_unverified_free_status(self):
        site = self.store.create_site({'name': 'RSS', 'adapter_type': 'generic'})
        self.assertTrue(SiteSettingsView(self.store, site['site_id']).load()['brush_free_only'])

    def test_operator_recovery_logs_in_and_requires_explicit_confirmation(self):
        backend = WebBackend(self.store)
        qbit = Mock()
        qbit.tasks.return_value = []
        qbit.free_space.return_value = 100 * 1024**3
        backend.download_admission.submit(
            values=self.store.load(), qbit=qbit, site_id='mteam-default', purpose='brush',
            torrent_id='1', size_bytes=1024, info_hashes={'a' * 40}, name='Example',
            add=lambda: 'Ok.',
        )
        pending = backend.pending_downloads()['items']
        self.assertEqual(len(pending), 1)
        self.assertNotIn('client_id', pending[0])
        token = pending[0]['token']
        with patch.object(backend, '_bt_client', return_value=qbit):
            self.assertEqual(backend.resolve_download({'token': token})['status'], 'absent')
            self.assertEqual(len(backend.pending_downloads()['items']), 1)
            self.assertEqual(backend.resolve_download({'token': token, 'confirm_absent': True})['status'], 'released')
        self.assertEqual(qbit.test_connection.call_count, 2)
        self.assertEqual(backend.pending_downloads()['items'], [])

    def test_cookie_diagnostics_are_redacted(self):
        from webapp.diagnostics import redact_diagnostics
        output = redact_diagnostics('Cookie: uid=1; pass=secret-cookie; session=secret-session\nhttps://example.invalid/download.php?passkey=secret-link&id=1')
        for secret in ('secret-cookie', 'secret-session', 'secret-link'):
            self.assertNotIn(secret, output)
