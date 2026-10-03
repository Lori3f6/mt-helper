"""Deletion stops services while retaining historical task ownership."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from webapp.backend import WebBackend
from webapp.errors import WebAppError
from webapp.settings import SettingsStore


class SiteDeletionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings = SettingsStore(Path(self.temp.name) / 'settings.json')
        self.backend = WebBackend(self.settings)

    def test_delete_stops_site_clears_credentials_and_preserves_ownership_after_restart(self):
        site = self.backend.create_site({'name': 'Other', 'settings': {
            'nexusphp_url': 'https://example.invalid', 'nexusphp_cookie': 'uid=1; pass=secret',
        }})
        identifier = site['site_id']
        service = self.backend.site_brushes[identifier]
        service.state.record_added(mteam_id='1', qbit_hash='a' * 40, name='Example',
                                   category='brush', size_bytes=1024, discount='FREE')
        account = self.backend.site_accounts[identifier]
        with patch.object(service, 'stop') as stop, patch.object(account, 'stop') as stop_account:
            self.backend.delete_site(identifier)
        stop.assert_called_once()
        stop_account.assert_called_once()
        self.assertNotIn('secret', self.settings.path.read_text())
        self.assertNotIn(identifier, [item['site_id'] for item in self.backend.sites()['items']])
        self.assertEqual(self.backend._brush_state_map()[identifier].count(), 1)
        restarted = WebBackend(SettingsStore(self.settings.path))
        self.assertNotIn(identifier, restarted.site_brushes)
        self.assertEqual(restarted._brush_state_map()[identifier].count(), 1)
        with self.assertRaises(WebAppError):
            restarted.start_brush(identifier)
        self.assertEqual(restarted._download_ownership()[-1]['site_id'], identifier)

    def test_delete_default_is_persistent_and_global_start_does_not_resurrect_it(self):
        self.settings.update({'mt_api_key': 'private', 'brush_enabled': True, 'magic_enabled': True})
        self.backend.delete_site('mteam-default')
        self.assertEqual(self.backend.sites()['items'], [])
        self.assertFalse(self.settings.load()['magic_enabled'])
        self.settings.update({'common_max_total_tasks': 100, 'brush_enabled': True})
        restarted = WebBackend(SettingsStore(self.settings.path))
        self.assertEqual(restarted.brush_status()['sites'], [])
        self.assertEqual(restarted._active_brush_services(), {})
        self.assertFalse(self.settings.load()['brush_enabled'])
        self.assertNotIn('private', self.settings.path.read_text())
        with self.assertRaises(WebAppError):
            restarted.update_site('mteam-default', {'settings': {}})

    def test_delete_waits_for_worker_shutdown_before_removing_configuration(self):
        site = self.backend.create_site({'name': 'Other'})
        worker = self.backend.site_brushes[site['site_id']]
        worker._thread = Mock()
        worker._thread.is_alive.return_value = True
        with patch.object(worker, 'stop'), self.assertRaises(WebAppError):
            self.backend.delete_site(site['site_id'])
        self.assertIn(site['site_id'], [item['site_id'] for item in self.settings.site_configs()])
        self.assertFalse(worker.settings.load()['brush_enabled'])
