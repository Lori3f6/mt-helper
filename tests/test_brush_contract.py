"""The brush engine consumes site facts, independently of API, RSS or HTML transport."""

import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from webapp.brush import BrushService
from webapp.brushing.rules import evaluate_candidate
from webapp.brushing.policy import BrushPolicy
from webapp.sites import MTEAM_SITE
from webapp.cancellation import BrushStopped
from webapp.drivers.base import SiteDriver, TorrentCandidate
from webapp.drivers.mteams import MTeamsDriver
from webapp.settings import SettingsStore
from webapp.sites.generic import GenericRSSClient, GenericSite, parse_generic_rss


class CandidateRulesTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 10, 2, tzinfo=timezone.utc)
        self.values = {"brush_min_torrent_size_gb": 0.1, "brush_max_torrent_size_gb": 10,
                       "common_free_remaining_hours": 8, "brush_downloaders_to_seeders_ratio": 1}
        self.candidate = TorrentCandidate("item-1", name="Candidate", size_bytes=1024**3,
            discount="FREE", download_multiplier=0, seeders=1, leechers=2,
            discount_end_status="expires_at", discount_end_at="2026-10-03T00:00:00+00:00",
            published_at="2026-10-02T00:00:00+00:00")

    def reasons(self, candidate, **values):
        return evaluate_candidate(candidate, {**self.values, **values}, self.now).reasons

    def test_missing_free_status_never_means_free(self):
        self.assertEqual(self.reasons(self.candidate), ())
        self.assertTrue(any("无法确认种子免费" in reason for reason in self.reasons(replace(self.candidate, download_multiplier=None))))
        self.assertIn("非免费", self.reasons(replace(self.candidate, download_multiplier=1)))
        # A label alone is not proof: decisions use the normalized numeric fact.
        self.assertTrue(self.reasons(replace(self.candidate, discount="FREE", download_multiplier=None)))

    def test_unknown_expiry_is_different_from_explicit_unlimited(self):
        unknown = replace(self.candidate, discount_end_at="", discount_end_status="unknown")
        self.assertTrue(any("免费结束时间未知" in reason for reason in self.reasons(unknown)))
        self.assertEqual(self.reasons(unknown, common_free_remaining_hours=0), ())
        self.assertEqual(self.reasons(replace(unknown, discount_end_status="unlimited")), ())
        malformed = replace(unknown, discount_end_status="expires_at", discount_end_at="unparseable")
        self.assertTrue(any("免费结束时间未知" in reason for reason in self.reasons(malformed)))
        ended = replace(self.candidate, discount_end_at="2026-10-01T00:00:00+00:00")
        self.assertIn("免费期已结束", self.reasons(ended, common_free_remaining_hours=0))

    def test_publish_age_zero_is_unlimited_and_missing_age_is_unknown(self):
        missing = replace(self.candidate, published_at="")
        decision = evaluate_candidate(missing, self.values, self.now)
        self.assertTrue(any("发布时间未知" in reason for reason in decision.reasons))
        self.assertEqual(decision.cacheable_reasons, ())
        self.assertEqual(self.reasons(missing, brush_seed_publish_before_hours=0), ())
        old = replace(self.candidate, published_at="2026-09-20T00:00:00+00:00")
        self.assertTrue(any("发布时间超出" in reason for reason in self.reasons(old)))
        self.assertEqual(self.reasons(old, brush_seed_publish_before_hours=0), ())

    def test_zero_downloaders_is_zero_demand_and_unknown_swarm_does_not_pass(self):
        for seeders in (0, 1, 10):
            with self.subTest(seeders=seeders):
                self.assertTrue(any("下载比例不足" in reason for reason in self.reasons(replace(self.candidate, seeders=seeders, leechers=0))))
        self.assertEqual(self.reasons(replace(self.candidate, seeders=0, leechers=1)), ())
        self.assertTrue(any("缺少做种或下载人数" in reason for reason in self.reasons(replace(self.candidate, seeders=None))))
        self.assertEqual(self.reasons(replace(self.candidate, seeders=None, leechers=None), brush_downloaders_to_seeders_ratio=0), ())

    def test_retention_does_not_treat_unknown_promotion_as_known_nonfree(self):
        for policy in (MTEAM_SITE, GenericSite("rss", "RSS")):
            for label in ("", "UNKNOWN", "未检查"):
                with self.subTest(policy=policy.adapter_type, label=label):
                    self.assertIsNone(policy.discount_is_free(label))
                    self.assertEqual(BrushPolicy._not_free_reason({"discount": label}, self.now.timestamp(), policy), "")
            self.assertIn("当前优惠", BrushPolicy._not_free_reason({"discount": "PERCENT_50"}, self.now.timestamp(), policy))
            self.assertIn("免费期已结束", BrushPolicy._not_free_reason({"discount": "FREE", "discount_end_unix": self.now.timestamp() - 1}, self.now.timestamp(), policy))

    def test_physical_budget_uses_remaining_size_for_every_task(self):
        self.assertEqual(BrushPolicy._task_pending_bytes({"amount_left": 0, "size": 100}), 0)
        self.assertEqual(BrushPolicy._task_pending_bytes({"size": 100, "progress": 0.25}), 75)
        self.assertEqual(BrushPolicy._task_pending_bytes({"amount_left": -1, "size": 100, "progress": 0.25}), 75)
        self.assertIn("磁盘可用空间不足", BrushPolicy._space_rejection_reason(0, 10, {}, 11))

    def test_missing_size_and_incomplete_mteam_metadata_stay_unknown(self):
        candidate = MTeamsDriver.normalize_torrent("1", {"name": "Only a name"})
        for field in ("size_bytes", "seeders", "leechers", "download_multiplier", "upload_multiplier"):
            self.assertIsNone(getattr(candidate, field), field)
        self.assertEqual(candidate.discount_end_status, "unknown")
        self.assertIn("缺少种子大小信息", self.reasons(candidate))
        candidate = MTeamsDriver.normalize_torrent("1", {"status": {"discount": "FREE"}})
        self.assertEqual(candidate.download_multiplier, 0)
        self.assertEqual(candidate.discount_end_status, "unknown")


class AdapterContractTests(unittest.TestCase):
    def test_generic_rss_uses_native_id_or_guid_despite_rotating_passkey(self):
        def feed(guid, url, link=""):
            return f'<rss><channel><item><guid>{guid}</guid><link>{link}</link><title>Name</title><enclosure url="{url}"/></item></channel></rss>'
        first = parse_generic_rss(feed("stable-guid", "https://site.test/download.php?passkey=old"))[0]
        second = parse_generic_rss(feed("stable-guid", "https://site.test/download.php?passkey=new"))[0]
        self.assertEqual(first["id"], second["id"])
        native = parse_generic_rss(feed("opaque", "https://site.test/download.php?passkey=key", "https://site.test/details.php?id=123"))[0]
        self.assertEqual(native["id"], "123")
        self.assertNotEqual(first["id"], parse_generic_rss(feed("different-guid", "https://site.test/download.php?passkey=old"))[0]["id"])

    def test_generic_can_discover_size_without_claiming_free(self):
        client = GenericRSSClient({"generic_rss_url": "https://site.test/rss"})
        client.session.request = Mock(return_value=(200, '<rss><channel><item><guid>g</guid><title>Name</title><enclosure url="https://site.test/file.torrent"/></item></channel></rss>'))
        client.session.request_bytes = Mock(return_value=(200, b'd4:infod6:lengthi1048576eee'))
        reference = client.list_candidates()[0]
        candidate = client.get_torrent(reference["id"])
        self.assertEqual(candidate.size_bytes, 1048576)
        self.assertIsNone(candidate.download_multiplier)
        self.assertIsNone(candidate.seeders)
        self.assertTrue(any("免费信息" in reason for reason in evaluate_candidate(candidate, {"common_free_remaining_hours": 0}, datetime.now(timezone.utc)).reasons))
        self.assertEqual(client.fetch_torrent(candidate), b'd4:infod6:lengthi1048576eee')
        client.session.request_bytes.assert_called_once()
        client.close()
        self.assertEqual(client._torrent_bytes, {})

    def test_core_uses_only_the_standard_interface_and_closes_on_success_or_cancel(self):
        class Adapter(SiteDriver):
            def __init__(self, cancelled=False):
                self.closed = False
                self.cancelled = cancelled
            def list_candidates(self):
                if self.cancelled:
                    raise BrushStopped()
                return [{"id": "opaque-id", "title": "HTML candidate"}]
            def get_torrent(self, torrent_id):
                return TorrentCandidate(torrent_id, "HTML candidate", 1024**3,
                    download_multiplier=0, discount="FREE", seeders=1, leechers=2,
                    published_at=datetime.now(timezone.utc).isoformat())
            def fetch_torrent(self, candidate):
                return b'd4:infod6:lengthi1073741824eee'
            def close(self):
                self.closed = True
        with tempfile.TemporaryDirectory() as directory:
            settings = SettingsStore(Path(directory) / "settings.json")
            settings.update({"mt_api_key": "fixture", "mt_rss_url_brush": "https://example.test/rss",
                             "common_api_delay_min_seconds": 0, "common_api_delay_max_seconds": 0,
                             "common_free_remaining_hours": 0, "common_torrent_dir": directory})
            qbit = Mock()
            qbit.tasks.return_value = []
            qbit.free_space.return_value = 10**12
            qbit.add_torrent_file.return_value = "Ok."
            for cancelled in (False, True):
                with self.subTest(cancelled=cancelled):
                    adapter = Adapter(cancelled)
                    service = BrushService(settings, site_client_factory=lambda *_args: adapter)
                    with patch("webapp.brush.QBitClient", return_value=qbit), patch("webapp.brushing.cycle.find_added_task", return_value={"hash": "a" * 40}):
                        if cancelled:
                            with self.assertRaises(BrushStopped):
                                service._execute_cycle()
                        else:
                            self.assertEqual(service._execute_cycle()["added"], 1)
                            self.assertEqual(qbit.add_torrent_file.call_args.args[3], "[opaque-id][刷流][HTML.candidate]")
                    self.assertTrue(adapter.closed)


    def test_actual_torrent_size_cannot_bypass_site_size_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = SettingsStore(Path(directory) / "settings.json")
            settings.update({"mt_api_key": "fixture", "mt_rss_url_brush": "https://example.test/rss",
                             "common_api_delay_min_seconds": 0, "common_api_delay_max_seconds": 0,
                             "common_free_remaining_hours": 0, "common_torrent_dir": directory,
                             "brush_max_torrent_size_gb": 0.5})
            adapter = Mock(spec=SiteDriver)
            adapter.list_candidates.return_value = [{"id": "low-reported-size"}]
            adapter.get_torrent.return_value = TorrentCandidate("low-reported-size", "Candidate", int(0.2 * 1024**3),
                download_multiplier=0, discount="FREE", seeders=1, leechers=2,
                published_at=datetime.now(timezone.utc).isoformat())
            adapter.fetch_torrent.return_value = b'd4:infod6:lengthi1073741824eee'
            qbit = Mock()
            qbit.tasks.return_value = []
            qbit.free_space.return_value = 10**12
            service = BrushService(settings, site_client_factory=lambda *_args: adapter)
            with patch("webapp.brush.QBitClient", return_value=qbit):
                result = service._execute_cycle()
            self.assertEqual(result["added"], 0)
            self.assertEqual(result["failed_count"], 0)
            self.assertIn("种子大小超过最大限制", service.status()["cycle_report"]["items"][0]["reason"])
            qbit.add_torrent_file.assert_not_called()
            adapter.close.assert_called_once()

    def test_nexus_uses_shared_discount_refresh_and_preserves_unknown_end(self):
        from webapp.brushing.discounts import DiscountRefresh
        from webapp.sites.nexusphp import NexusPHPPolicy
        from webapp.storage.brush import BrushStateStore

        with tempfile.TemporaryDirectory() as directory:
            settings = SettingsStore(Path(directory) / "settings.json")
            settings.update({"common_api_delay_min_seconds": 0, "common_api_delay_max_seconds": 0})
            state = BrushStateStore(Path(directory) / "nexus.sqlite3", site_id="nexus")
            state.record_added(mteam_id="12", qbit_hash="a" * 40, name="Nexus", category="刷流", size_bytes=1024, discount="FREE")
            adapter = Mock(spec=SiteDriver)
            service = BrushService(settings, state=state, site_policy=NexusPHPPolicy("nexus", "Nexus"),
                                   site_client_factory=lambda *_args: adapter)
            self.assertIsInstance(service.discounts, DiscountRefresh)
            for expiry, end, expected in (("expires_at", "2026-10-03T00:00:00+00:00", 1790985600.0),
                                          ("unknown", "", None), ("unlimited", "", 0.0)):
                adapter.get_torrent.return_value = TorrentCandidate("12", discount="FREE", download_multiplier=0,
                    discount_end_status=expiry, discount_end_at=end)
                service._run_discount_refresh()
                row = state.rows()[0]
                self.assertEqual(row["discount_end_unix"], expected)
                self.assertIsNotNone(row["discount_checked_at"])
            self.assertEqual(adapter.close.call_count, 3)
