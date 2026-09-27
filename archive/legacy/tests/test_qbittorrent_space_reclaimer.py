"""Unit tests for the qBittorrent space reclaimer.

These tests never connect to qBittorrent or delete real files.  Network calls,
disk-space readings and deletion operations are replaced with fakes.
"""

from __future__ import annotations

import io
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from archive.legacy.qbittorrent import qbittorrent_space_reclaimer as reclaimer


class SpaceReclaimerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.original_stop = reclaimer.STOP
        reclaimer.STOP = False

    def tearDown(self) -> None:
        reclaimer.STOP = self.original_stop

    def test_delete_request_uses_post_form_fields(self) -> None:
        client = reclaimer.QbittorrentClient("http://qbit.invalid", "", "")
        client._post = Mock()  # type: ignore[method-assign]

        client.delete_with_files("a" * 40)

        client._post.assert_called_once_with(  # type: ignore[attr-defined]
            "torrents/delete",
            data={"hashes": "a" * 40, "deleteFiles": "true"},
        )

    def test_http_error_includes_qbittorrent_response_detail(self) -> None:
        client = reclaimer.QbittorrentClient("http://qbit.invalid", "", "")
        client.opener.open = Mock(  # type: ignore[method-assign]
            side_effect=HTTPError(
                "http://qbit.invalid/api/v2/torrents/delete",
                400,
                "Bad Request",
                None,
                io.BytesIO(b"Missing required parameters: hashes, deleteFiles"),
            )
        )

        with self.assertRaisesRegex(
            RuntimeError, r"HTTP 400 Bad Request: Missing required parameters"
        ):
            client._post("torrents/delete", query={"hashes": "a" * 40})

    def test_container_path_maps_only_from_downloads_root(self) -> None:
        with (
            patch.object(reclaimer, "QBIT_CONTENT_ROOT", Path("/downloads")),
            patch.object(reclaimer, "HOST_CONTENT_ROOT", Path("/media/ST2000/PT")),
        ):
            self.assertEqual(
                reclaimer.map_qbit_path("/downloads/release/video.mkv"),
                "/media/ST2000/PT/release/video.mkv",
            )
            self.assertEqual(
                reclaimer.map_qbit_path("/outside/video.mkv"),
                "/outside/video.mkv",
            )
            self.assertEqual(
                reclaimer.map_qbit_path("/downloads/../outside/video.mkv"),
                "/downloads/../outside/video.mkv",
            )

    def test_resolved_files_are_limited_to_monitored_root(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory).resolve()
            tracked = root / "release" / "video.mkv"
            tracked.parent.mkdir()
            tracked.touch()
            client = Mock()
            client.torrent_files.return_value = [
                {"name": "release/video.mkv"},
                {"name": "../outside.mkv"},
                {"name": "/absolute.mkv"},
            ]
            torrent = {
                "hash": "a" * 40,
                "save_path": "/downloads",
                "content_path": "/downloads/release/video.mkv",
            }

            with (
                patch.object(reclaimer, "QBIT_CONTENT_ROOT", Path("/downloads")),
                patch.object(reclaimer, "HOST_CONTENT_ROOT", root),
            ):
                paths, boundaries = reclaimer.resolve_tracked_content_paths(client, torrent, root)

            self.assertEqual(paths, [tracked])
            self.assertEqual(boundaries, {root})
            self.assertTrue(all(reclaimer.is_inside(str(path), root) for path in paths))

    def test_brushing_match_and_lru_fallback(self) -> None:
        self.assertTrue(reclaimer.is_brushing_torrent({"category": "刷流"}, "刷流", ""))
        self.assertTrue(reclaimer.is_brushing_torrent({"tags": "影视, 刷流"}, "", "刷流,保种"))
        self.assertFalse(reclaimer.is_brushing_torrent({"category": "其他", "tags": "影视"}, "刷流", "刷流"))
        self.assertEqual(reclaimer.lru_timestamp({"last_activity": 0, "added_on": 123}), 123.0)

    def test_stop_request_interrupts_wait_immediately(self) -> None:
        with self.assertRaises(reclaimer.StopRequested):
            reclaimer.request_stop(2, None)

        with self.assertRaises(reclaimer.StopRequested):
            reclaimer.wait_for_space_update(Path("/unused"), 10.0)

    def test_main_exits_cleanly_when_reclaim_is_interrupted(self) -> None:
        args = Mock(min_free_percent=15.0, inactive_hours=4.0, interval_hours=0.1, once=False)

        with (
            patch.object(reclaimer, "parse_args", return_value=args),
            patch.object(reclaimer.signal, "signal"),
            patch.object(
                reclaimer,
                "reclaim",
                side_effect=lambda _args: reclaimer.request_stop(2, None),
            ),
        ):
            self.assertEqual(reclaimer.main(), 0)

    def test_reclaim_deletes_lru_candidate_once_then_stops_at_threshold(self) -> None:
        now = time.time()
        torrents = [
            {
                "hash": f"{index:040x}",
                "name": f"candidate-{index}",
                "category": "刷流",
                "tags": "刷流",
                "progress": 1.0,
                "state": "stalledUP",
                "last_activity": now - age_hours * 3600,
                "content_path": f"/downloads/candidate-{index}.mkv",
            }
            for index, age_hours in enumerate((5, 9, 13))
        ]
        torrents.extend(
            [
                {
                    "hash": "d" * 40,
                    "name": "unfinished",
                    "category": "刷流",
                    "progress": 0.9,
                    "state": "downloading",
                    "last_activity": now - 20 * 3600,
                    "content_path": "/downloads/unfinished.mkv",
                },
                {
                    "hash": "e" * 40,
                    "name": "not-brushing",
                    "category": "其他",
                    "progress": 1.0,
                    "state": "stalledUP",
                    "last_activity": now - 20 * 3600,
                    "content_path": "/downloads/not-brushing.mkv",
                },
            ]
        )
        fake_client = Mock()
        fake_client.torrents.return_value = torrents

        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory).resolve()
            args = Mock(
                path=str(root),
                min_free_percent=15.0,
                inactive_hours=4.0,
                url="http://qbit.invalid",
                username="",
                password="",
                category="刷流",
                tags="刷流",
                dry_run=False,
            )
            with (
                patch.object(reclaimer, "QBIT_CONTENT_ROOT", Path("/downloads")),
                patch.object(reclaimer, "HOST_CONTENT_ROOT", root),
                patch.object(reclaimer, "QbittorrentClient", return_value=fake_client),
                patch.object(reclaimer, "free_percent", return_value=10.0),
                patch.object(reclaimer, "wait_for_space_update", return_value=16.0),
                patch.object(reclaimer, "delete_torrent_and_data", return_value=False) as delete,
            ):
                reclaimer.reclaim(args)

        fake_client.login.assert_called_once_with()
        delete.assert_called_once()
        deleted_torrent = delete.call_args.args[1]
        self.assertEqual(deleted_torrent["name"], "candidate-2")


if __name__ == "__main__":
    unittest.main()
