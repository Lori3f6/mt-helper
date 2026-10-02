"""Unknown facts remain rejected and produce persisted diagnostics and console traces."""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from webapp.brush import BrushService
from webapp.diagnostics import fact_diagnostics
from webapp.drivers.base import SiteDriver, TorrentCandidate
from webapp.settings import SettingsStore
from webapp.sites.kamept import KamePTPolicy
from webapp.sites.nexusphp import SiteLoginRequired
from webapp.sites.settings_view import SiteSettingsView


class PromotionDiagnosticsTests(unittest.TestCase):
    def service(self, *, free_only=True):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        settings = SettingsStore(Path(temp.name) / 'settings.json')
        settings.update({'qbit_url': 'http://qbit.invalid', 'common_min_free_space_gb': 0,
                         'common_api_delay_min_seconds': 0, 'common_api_delay_max_seconds': 0})
        site = settings.create_site({'adapter_type': 'kamept', 'name': 'Kame fixture', 'settings': {
            'nexusphp_cookie': 'session=fixture', 'publish_before_hours': 0, 'free_only': free_only,
            'min_torrent_size_gb': 0, 'max_torrent_size_gb': 10, 'free_remaining_hours': 0}})
        adapter = Mock(spec=SiteDriver)
        adapter.list_candidates.return_value = [{'id': '701'}]
        service = BrushService(SiteSettingsView(settings, site['site_id']),
                               site_policy=KamePTPolicy(site['site_id'], site['name']),
                               site_client_factory=lambda *_args: adapter)
        qbit = Mock()
        qbit.tasks.return_value = []
        qbit.free_space.return_value = 10**12
        return service, adapter, qbit

    def candidate(self, diagnostic=True):
        raw = {'promotion_diagnostics': fact_diagnostics('缺少免费信息，无法确认种子免费', 'UnknownPromotion', {
            'session_verified': True, 'http_status': 200, 'cause': 'no_recognized_promotion_marker',
            'torrent_id': '701', 'detail_path': '/details.php', 'recognized_marker_classes': []})} if diagnostic else {}
        return TorrentCandidate('701', name='Fixture', size_bytes=1024**3, seeders=1, leechers=2,
                                published_at=datetime.now(timezone.utc).isoformat(), raw=raw)

    def test_unknown_is_skipped_and_diagnostic_is_visible_in_console_message_and_report(self):
        service, adapter, qbit = self.service()
        adapter.get_torrent.return_value = self.candidate()
        with patch('webapp.brush.QBitClient', return_value=qbit), \
                self.assertLogs('webapp.brushing.cycle', level='WARNING') as console:
            result = service._execute_cycle()
        self.assertEqual(result['added'], 0)
        self.assertEqual(result['failed_count'], 0)
        qbit.add_torrent_file.assert_not_called()
        adapter.fetch_torrent.assert_not_called()
        item = service.status()['cycle_report']['items'][0]
        self.assertEqual(item['result'], 'not_qualified')
        self.assertIn('诊断编号', item['reason'])
        trace_id = item['diagnostic']['trace_id']
        output = '\n'.join(console.output)
        self.assertIn(trace_id, output)
        self.assertIn('session_verified', output)
        self.assertIn('诊断调用栈', output)
        message = next(row for row in service.state.messages()['items'] if row['event_type'] == 'candidate_promotion_unknown')
        detail = service.state.message(message['id'])
        self.assertEqual(detail['trace_id'], trace_id)
        self.assertEqual(detail['error_type'], 'UnknownPromotion')
        self.assertIn('test_unknown_is_skipped', detail['traceback'])
        self.assertTrue(json.loads(detail['details'])['session_verified'])
        self.assertEqual(message['severity'], 'warning')

    def test_other_adapters_missing_facts_get_real_rule_detection_stack(self):
        service, adapter, qbit = self.service()
        adapter.get_torrent.return_value = self.candidate(diagnostic=False)
        with patch('webapp.brush.QBitClient', return_value=qbit), self.assertLogs('webapp.brushing.cycle'):
            service._execute_cycle()
        diagnostic = service.status()['cycle_report']['items'][0]['diagnostic']
        self.assertEqual(diagnostic['evidence']['cause'], 'adapter_did_not_supply_promotion')
        self.assertIn('_record_unknown_promotion', diagnostic['traceback'])

    def test_cookie_expiry_is_logged_as_login_failure_without_promotion_warning(self):
        service, adapter, qbit = self.service()
        adapter.get_torrent.side_effect = SiteLoginRequired()
        with patch('webapp.brush.QBitClient', return_value=qbit), self.assertLogs('webapp.brushing.cycle') as console:
            result = service._execute_cycle()
        self.assertEqual(result['failed_count'], 1)
        self.assertIn('SiteLoginRequired', '\n'.join(console.output))
        self.assertEqual(console.records[0].levelname, 'ERROR')
        self.assertNotIn('UnknownPromotion', '\n'.join(console.output))
        self.assertNotIn('candidate_promotion_unknown', [row['event_type'] for row in service.state.messages()['items']])

    def test_known_nonfree_rejection_does_not_emit_unknown_diagnostics(self):
        service, adapter, qbit = self.service()
        adapter.get_torrent.return_value = TorrentCandidate('701', 'Normal', 1024**3, download_multiplier=1)
        with patch('webapp.brush.QBitClient', return_value=qbit), patch('webapp.brushing.cycle.LOGGER') as logger:
            service._execute_cycle()
        logger.warning.assert_not_called()
        self.assertNotIn('diagnostic', service.status()['cycle_report']['items'][0])
