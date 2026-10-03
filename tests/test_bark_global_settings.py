"""Global Bark transport migration and independent per-site notification switches."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from webapp.backend import WebBackend
from webapp.errors import WebAppError
from webapp.notifications import BarkNotifier
from webapp.settings import SettingsStore
from webapp.settings_schema import GLOBAL_BARK_SETTING_KEYS
from webapp.sites.settings_view import SiteSettingsView


class GlobalBarkSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'settings.json'
        self.store = SettingsStore(self.path)

    def legacy_sites(self):
        self.store.update({'mt_api_key': 'fixture-api'})
        nexus = self.store.create_site({'adapter_type': 'nexusphp', 'name': 'Nexus'})
        kame = self.store.create_site({'adapter_type': 'kamept', 'name': 'Kame'})
        loaded = json.loads(self.path.read_text())
        loaded.pop('bark_enabled', None)
        loaded.pop('bark_api_key', None)
        loaded['site_configs']['mteam-default']['settings'].update(
            bark_enabled=True, bark_api_key='old-mteam-key', bark_seedbox_enabled=True)
        loaded['site_configs'][nexus['site_id']]['settings'].update(
            bark_enabled=False, bark_api_key='old-nexus-key', bark_cookie_expired_enabled=True)
        loaded['site_configs'][kame['site_id']]['settings'].update(
            bark_enabled=True, bark_api_key='old-kame-key', bark_cookie_expired_enabled=True,
            bark_examination_passed_enabled=True)
        return loaded, nexus['site_id'], kame['site_id']

    def write_legacy(self, loaded):
        self.path.write_text(json.dumps(loaded))
        return self.path.read_bytes()

    def test_site_transport_migrates_once_with_backup_and_preserves_effective_rules(self):
        loaded, nexus, kame = self.legacy_sites()
        original = self.write_legacy(loaded)
        with patch.dict('webapp.settings.DEFAULT_SETTINGS', {'bark_api_key': ''}):
            values = self.store.load()
        self.assertTrue(values['bark_enabled'])
        self.assertEqual(values['bark_api_key'], 'old-mteam-key')
        self.assertTrue(values['bark_seedbox_enabled'])
        self.assertFalse(SiteSettingsView(self.store, nexus).load()['bark_cookie_expired_enabled'])
        self.assertTrue(SiteSettingsView(self.store, kame).load()['bark_examination_passed_enabled'])
        for site in values['site_configs'].values():
            self.assertFalse(GLOBAL_BARK_SETTING_KEYS & site['settings'].keys())
        backups = list(self.path.parent.glob('settings.json.pre-sites-*.bak'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), original)
        self.assertEqual(backups[0].stat().st_mode & 0o777, 0o600)
        self.store.load()
        self.assertEqual(len(list(self.path.parent.glob('settings.json.pre-sites-*.bak'))), 1)
        self.assertNotIn('bark_api_key', self.store.public())
        self.assertTrue(self.store.public()['secret_status']['bark_api_key'])
        self.assertNotIn('old-mteam-key', json.dumps(self.store.site_configs()))
        persisted = json.loads(self.path.read_text())
        self.assertEqual(persisted['bark_api_key'], 'old-mteam-key')

    def test_existing_global_off_and_empty_key_remain_authoritative(self):
        loaded, *_ = self.legacy_sites()
        loaded.update(bark_enabled=False, bark_api_key='')
        self.write_legacy(loaded)
        values = self.store.load()
        self.assertFalse(values['bark_enabled'])
        self.assertEqual(values['bark_api_key'], '')
        self.assertFalse(self.store.public()['secret_status']['bark_api_key'])

    def test_missing_default_key_uses_enabled_site_and_ignores_deleted_sites(self):
        loaded, nexus, kame = self.legacy_sites()
        loaded['site_configs']['mteam-default']['settings']['bark_api_key'] = ''
        loaded['site_configs'][nexus]['settings']['bark_api_key'] = 'disabled-key'
        self.write_legacy(loaded)
        with patch.dict('webapp.settings.DEFAULT_SETTINGS', {'bark_api_key': ''}):
            self.assertEqual(self.store.load()['bark_api_key'], 'old-kame-key')
        loaded['site_configs'][kame]['deleted'] = True
        loaded['site_configs'][nexus]['settings']['bark_api_key'] = ''
        loaded['site_configs']['mteam-default']['settings']['bark_enabled'] = False
        self.write_legacy(loaded)
        with patch.dict('webapp.settings.DEFAULT_SETTINGS', {'bark_api_key': ''}):
            values = self.store.load()
        self.assertEqual(values['bark_api_key'], '')
        self.assertFalse(values['bark_enabled'])
        self.assertFalse(values['bark_seedbox_enabled'])

    def test_global_edits_apply_to_all_adapters_and_default_deletion_keeps_transport(self):
        sites = [self.store.create_site({'name': adapter, 'adapter_type': adapter})
                 for adapter in ('mteams', 'nexusphp', 'kamept')]
        self.store.update({'bark_enabled': True, 'bark_api_key': 'shared-key'})
        for site in sites:
            view = SiteSettingsView(self.store, site['site_id'])
            self.assertEqual(view.load()['bark_api_key'], 'shared-key')
            self.assertTrue(view.load()['bark_enabled'])
        self.store.update({'bark_enabled': False, 'bark_api_key': 'new-key'})
        for site in sites:
            view = SiteSettingsView(self.store, site['site_id'])
            self.assertFalse(view.load()['bark_enabled'])
            self.assertEqual(view.load()['bark_api_key'], 'new-key')
        self.store.delete_site('mteam-default')
        self.store.update({'bark_enabled': True})
        self.assertEqual(self.store.load()['bark_api_key'], 'new-key')
        self.assertTrue(self.store.load()['bark_enabled'])
        self.store.update({'clear_secrets': ['bark_api_key']})
        self.assertEqual(SiteSettingsView(self.store, sites[-1]['site_id']).load()['bark_api_key'], '')

    def test_site_requests_cannot_change_transport_and_global_tests_accept_draft(self):
        backend = WebBackend(self.store)
        site = backend.create_site({'name': 'Kame', 'adapter_type': 'kamept'})
        self.store.update({'bark_api_key': 'saved-key'})
        for site_id in ('mteam-default', site['site_id']):
            with self.assertRaises(WebAppError):
                backend.update_site(site_id, {'settings': {'bark_api_key': 'site-key'}})
        with patch('webapp.backend.send_bark_notification') as send:
            backend.test_service('bark', {'bark_api_key': 'draft-key'})
            self.assertEqual(send.call_args.args[0]['bark_api_key'], 'draft-key')
            backend.test_service('bark-seedbox', {'bark_api_key': 'wrong-key'})
            self.assertEqual(send.call_args.args[0]['bark_api_key'], 'saved-key')
            backend.test_service('bark-cookie_expired', {'bark_api_key': 'wrong-key'}, site_id=site['site_id'])
            self.assertEqual(send.call_args.args[0]['bark_api_key'], 'saved-key')
        self.assertEqual(self.store.load()['bark_api_key'], 'saved-key')

    def test_total_switch_and_rule_switch_both_gate_automatic_notifications(self):
        site = self.store.create_site({'name': 'Kame', 'adapter_type': 'kamept', 'settings': {
            'nexusphp_cookie': 'session=fixture', 'bark_cookie_expired_enabled': True}})
        view = SiteSettingsView(self.store, site['site_id'])
        send = Mock()
        notifier = BarkNotifier(Mock(), send, global_settings=self.store.load)
        self.store.update({'bark_api_key': 'shared'})
        notifier.cookie_expired(view.load())
        send.assert_not_called()
        self.store.update({'bark_enabled': True})
        self.store.update_site(site['site_id'], {'settings': {'bark_cookie_expired_enabled': False}})
        notifier.cookie_expired(view.load())
        send.assert_not_called()
        self.store.update_site(site['site_id'], {'settings': {'bark_cookie_expired_enabled': True}})
        cycle_snapshot = view.load()
        self.store.update({'bark_enabled': False})
        notifier.cookie_expired(cycle_snapshot)
        send.assert_not_called()
        self.store.update({'bark_enabled': True, 'bark_api_key': 'latest-key'})
        notifier.cookie_expired(cycle_snapshot)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[0]['bark_api_key'], 'latest-key')
