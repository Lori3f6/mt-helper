"""Saved qBittorrent connections recover all site banners without hiding other errors."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from webapp.backend import WebBackend
from webapp.settings import SettingsStore


class QbitRecoveryTests(unittest.TestCase):
    def backend(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        backend = WebBackend(SettingsStore(Path(directory.name) / 'settings.json'))
        backend.settings.update({'qbit_url': 'http://old.invalid'})
        other = backend.create_site({'adapter_type': 'nexusphp', 'name': 'Disabled',
                                     'settings': {'enabled': False}})
        services = [backend.brush, backend.site_brushes[other['site_id']]]
        for service in services:
            service._set_status(qbit_connection_error='old connection failure',
                                qbit_connection_error_at='old time',
                                last_error='old connection failure', last_error_at='old time',
                                last_error_type='WebAppError', last_trace_id='old trace',
                                last_traceback='old stack')
        return backend, services

    def client(self):
        client = Mock()
        client.test_connection.return_value = SimpleNamespace(version='5.0')
        client.list_tasks.return_value = []
        client.transfer_info.return_value = {}
        client.free_space.return_value = 1024**3
        return client

    def test_saved_connection_recovery_clears_all_sites_even_when_disabled(self):
        backend, services = self.backend()
        backend.save_settings({'qbit_url': 'http://new.invalid'})
        self.assertTrue(all(service.status()['qbit_connection_error'] for service in services))
        with patch.object(backend.tasks.snapshot, 'client_factory', return_value=self.client()):
            self.assertTrue(backend.list_tasks()['qbit_status']['connected'])
        for service in services:
            status = service.status()
            for key in ('qbit_connection_error', 'qbit_connection_error_at', 'last_error',
                        'last_error_at', 'last_error_type', 'last_trace_id', 'last_traceback'):
                self.assertEqual(status[key], '', key)
        self.assertFalse(any(site['qbit_connection_error'] for site in backend.brush_status()['sites']))

    def test_failed_connection_keeps_banners_and_unrelated_errors_survive_recovery(self):
        backend, services = self.backend()
        services[1]._set_status(last_error='tracker failed', last_error_type='SiteStructureChanged',
                                last_trace_id='tracker trace', last_traceback='tracker stack')
        client = self.client()
        client.test_connection.side_effect = RuntimeError('still offline')
        with patch.object(backend.tasks.snapshot, 'client_factory', return_value=client):
            with self.assertRaises(RuntimeError):
                backend.list_tasks()
            self.assertTrue(all(service.status()['qbit_connection_error'] for service in services))
            client.test_connection.side_effect = None
            backend.list_tasks()
        self.assertEqual(services[1].status()['last_error'], 'tracker failed')
        self.assertEqual(services[1].status()['last_traceback'], 'tracker stack')
        self.assertFalse(services[1].status()['qbit_connection_error'])

    def test_draft_test_and_old_request_cannot_clear_saved_connection_errors(self):
        backend, services = self.backend()
        old = backend.settings.load()
        with patch.object(backend, '_bt_client', return_value=self.client()):
            backend.test_service('qbit', {'qbit_url': 'http://draft.invalid'})
            self.assertTrue(all(service.status()['qbit_connection_error'] for service in services))
            backend.save_settings({'qbit_url': 'http://new.invalid'})
            backend._qbit_connection_recovered(old)
            self.assertTrue(all(service.status()['qbit_connection_error'] for service in services))
            backend.test_service('qbit')
        self.assertFalse(any(service.status()['qbit_connection_error'] for service in services))

    def test_free_space_check_clears_connection_error_even_if_optional_stats_fail(self):
        backend, services = self.backend()
        client = self.client()
        client.free_space.side_effect = RuntimeError('unsupported statistics')
        with patch.object(backend.tasks, '_bt_client', return_value=client):
            self.assertFalse(backend.qbit_free_space()['available'])
        self.assertFalse(any(service.status()['qbit_connection_error'] for service in services))
