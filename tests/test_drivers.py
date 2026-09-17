"""Tests for the normalized external service drivers."""

from __future__ import annotations

import unittest
from unittest.mock import Mock

from webapp.drivers import (
    ClientFactory,
    MagicDriver,
    MagicDriverFactory,
    MTeamsDriver,
    QBittorrentDriver,
    SiteFactory,
    TorrentCandidate,
)


class DriverTests(unittest.TestCase):
    def test_factories_create_current_default_drivers(self) -> None:
        qbit = ClientFactory.create({"qbit_url": "http://qbit.test"})
        mteam = SiteFactory.create({"mt_host": "https://mteam.test", "mt_api_key": "key"})
        magic = MagicDriverFactory.create({"mt_host": "https://mteam.test", "mt_api_key": "key"})
        self.assertIsInstance(qbit, QBittorrentDriver)
        self.assertIsInstance(mteam, MTeamsDriver)
        self.assertIsInstance(magic, MagicDriver)

    def test_mteam_magic_driver_uses_mteam_endpoints(self) -> None:
        driver = MTeamsDriver({"mt_host": "https://mteam.test", "mt_api_key": "key"})
        driver._request = Mock(side_effect=[
            {"message": "SUCCESS"},
            {"message": "SUCCESS", "data": {"id": "123"}},
            {"message": "SUCCESS"},
        ])

        driver.get_magic_bonus()
        driver.get_user_torrents(2, 50)

        self.assertEqual(
            driver._request.call_args_list[0].args,
            ("api/tracker/mybonus", {}),
        )
        self.assertEqual(
            driver._request.call_args_list[1].args,
            ("api/member/profile", {}),
        )
        self.assertEqual(
            driver._request.call_args_list[2].args,
            (
                "api/member/getUserTorrentList",
                {"pageNumber": 2, "pageSize": 50, "userid": 123, "type": "SEEDING"},
            ),
        )

    def test_mteam_supports_50_percent_discount_mapping(self) -> None:
        self.assertEqual(MTeamsDriver.discount_multipliers("PERCENT_50"), (0.5, 1.0))
        self.assertEqual(MTeamsDriver.discount_multipliers("_2X_PERCENT_50"), (0.5, 2.0))
        self.assertEqual(MTeamsDriver.discount_multipliers("FREE_2X_PERCENT_50"), (0.5, 2.0))

    def test_mteam_normalizes_torrent_candidate(self) -> None:
        driver = MTeamsDriver({"mt_host": "https://mteam.test", "mt_api_key": "key"})
        candidate = driver.torrent_candidate(
            "123",
            {
                "name": "Example",
                "size": "1073741824",
                "status": {
                    "discount": "PERCENT_50",
                    "seeders": "7",
                    "leechers": "3",
                    "discountEndTime": "2026-09-17 00:00:00",
                },
            },
        )
        self.assertIsInstance(candidate, TorrentCandidate)
        self.assertEqual(candidate.torrent_id, "123")
        self.assertEqual(candidate.size_bytes, 1073741824)
        self.assertEqual(candidate.download_multiplier, 0.5)
        self.assertEqual(candidate.seeders, 7)
        self.assertEqual(candidate.leechers, 3)

    def test_qbit_normalizes_task_without_project_metadata(self) -> None:
        task = QBittorrentDriver.normalize_task({
            "hash": "ABC",
            "name": "Example",
            "progress": "0.5",
            "completed": 100,
            "downloaded": 200,
            "uploaded": 300,
            "dlspeed": 4,
            "upspeed": 5,
        })
        self.assertEqual(task.info_hash, "ABC")
        self.assertEqual(task.progress, 0.5)
        self.assertEqual(task.downloaded_bytes, 200)
        self.assertEqual(task.uploaded_bytes, 300)

    def test_mteam_rss_is_exposed_by_the_site_driver(self) -> None:
        driver = MTeamsDriver({"mt_host": "https://mteam.test", "mt_api_key": "key"})
        driver.session.request = Mock(return_value=(200, "<rss />"))
        response = driver.get_rss("https://rss.test/feed")
        self.assertEqual(response, (200, "<rss />"))
        driver.session.request.assert_called_once()
