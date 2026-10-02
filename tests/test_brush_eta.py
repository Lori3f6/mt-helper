"""ETA counts pending requests rather than cached candidates."""
import unittest
from webapp.brushing.eta import CandidateETA


class CandidateETATests(unittest.TestCase):
    def test_cached_and_local_skips_have_no_network_cost(self):
        eta = CandidateETA({**dict.fromkeys(range(99)), 99: 'detail'}, 5)
        self.assertEqual(eta.remaining(), 5)
        for index in range(99):
            eta.complete(index)
        self.assertEqual(eta.remaining(), 5)
        eta.complete(99)
        self.assertEqual(eta.remaining(), 0)

    def test_real_request_duration_updates_remaining_uncached_cost(self):
        now = [0.0]
        eta = CandidateETA({0: 'detail', 1: 'detail', 2: None}, 10, clock=lambda: now[0])
        eta.begin(0, 'detail')
        now[0] = 2
        self.assertEqual(eta.remaining(), 18)
        eta.finish_request()
        eta.complete(0)
        self.assertEqual(eta.remaining(), 7.2)
        eta.begin(1, 'download')
        self.assertEqual(eta.remaining(), 11)
        now[0] = 12
        eta.complete(1)
        self.assertEqual(eta.remaining(), 0)
        self.assertEqual(eta.averages['download'], 10.65)

    def test_cycle_precomputes_cached_cost_before_processing_any_candidate(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import Mock, patch
        from webapp.brush import BrushService
        from webapp.drivers.base import SiteDriver, TorrentCandidate
        from webapp.settings import SettingsStore

        with tempfile.TemporaryDirectory() as directory:
            settings = SettingsStore(Path(directory) / 'settings.json')
            settings.update({'mt_api_key': 'fixture', 'mt_rss_url_brush': 'https://example.invalid/rss',
                             'brush_rss_cache_reset_daily': False, 'brush_rss_cache_reset_on_start': False,
                             'common_api_delay_min_seconds': 0, 'common_api_delay_max_seconds': 0,
                             'brush_max_unfinished_downloads': 0})
            adapter = Mock(spec=SiteDriver)
            adapter.list_candidates.return_value = [{'id': str(index)} for index in range(100)]
            adapter.get_torrent.return_value = TorrentCandidate('99', 'Not free', 1024**3, download_multiplier=1)
            service = BrushService(settings, site_client_factory=lambda *_args: adapter)
            service.state.prepare_rss_cache(reset_daily=False)
            for index in range(99):
                service.state.cache_rejection(str(index), '非免费', 480)
            qbit = Mock()
            qbit.tasks.return_value = []
            qbit.free_space.return_value = 10**12
            with patch('webapp.brush.QBitClient', return_value=qbit), \
                    patch.object(service.runtime, '_set_status', wraps=service.runtime._set_status) as status:
                service._execute_cycle()
            initial_eta = next(call.kwargs['cycle_eta_seconds'] for call in status.call_args_list
                               if call.kwargs.get('cycle_eta_seconds') is not None)
            self.assertEqual(initial_eta, 2.0)
            adapter.get_torrent.assert_called_once_with('99')
            self.assertEqual(sum(item['cached'] for item in service.status()['cycle_report']['items']), 99)
            qbit.add_torrent_file.assert_not_called()
