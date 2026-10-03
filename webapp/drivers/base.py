"""Small normalized interfaces for torrent clients and tracker sites.

The web application keeps project ownership and policy in SQLite.  These
interfaces only describe communication with external services; they do not
use torrent names, tags, or metadata as application state.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Mapping


@dataclass(frozen=True)
class TorrentTask:
    """Normalized task fields shared by supported BT clients."""

    info_hash: str
    name: str = ""
    category: str = ""
    tags: str = ""
    state: str = ""
    progress: float = 0.0
    size_bytes: int = 0
    downloaded_bytes: int = 0
    uploaded_bytes: int = 0
    download_speed: int = 0
    upload_speed: int = 0
    added_at_unix: float = 0.0
    completion_at_unix: float = 0.0
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class TorrentCandidate:
    """Site facts. Missing data remains unknown rather than zero or free."""

    torrent_id: str
    name: str = ""
    size_bytes: int | None = None
    discount: str = ""
    download_multiplier: float | None = None
    upload_multiplier: float | None = None
    seeders: int | None = None
    leechers: int | None = None
    published_at: str = ""
    discount_end_at: str = ""
    discount_end_status: Literal["unknown", "unlimited", "expires_at"] = "unknown"
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class ClientStatus:
    """Connection-level information returned by a BT client."""

    version: str = ""
    free_space_bytes: int | None = None


class BTClient:
    """Interface implemented by qBittorrent and future BT clients."""

    def test_connection(self) -> ClientStatus:
        raise NotImplementedError

    def list_tasks(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    def torrent_trackers(self, torrent_hash: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    def torrent_properties(self, torrent_hash: str) -> dict[str, Any]:
        raise NotImplementedError

    def list_categories(self) -> dict[str, Any]:
        raise NotImplementedError

    def get_free_disk_space(self) -> int:
        raise NotImplementedError

    def add_torrent_url(
        self,
        url: str,
        category: str,
        tags: str,
        rename: str,
        save_path: str = "",
    ) -> str:
        raise NotImplementedError

    def add_torrent_file(
        self,
        path: Any,
        category: str,
        tags: str,
        rename: str,
        save_path: str = "",
    ) -> str:
        raise NotImplementedError

    def set_category(self, torrent_hash: str, category: str) -> None:
        raise NotImplementedError

    def delete_torrent(self, torrent_hash: str, delete_files: bool) -> None:
        raise NotImplementedError

    def pause_torrents(self, torrent_hashes: list[str]) -> None:
        raise NotImplementedError

    def resume_torrents(self, torrent_hashes: list[str]) -> None:
        raise NotImplementedError

    def reannounce_torrent(self, torrent_hash: str) -> None:
        raise NotImplementedError

    def reannounce_torrents(self, torrent_hashes: list[str]) -> None:
        for torrent_hash in torrent_hashes:
            self.reannounce_torrent(torrent_hash)

    @staticmethod
    def normalize_task(task: dict[str, Any]) -> TorrentTask:
        raise NotImplementedError


class SiteDriver:
    """Transport-independent tracker interface; adapters own authentication and parsing."""

    def list_candidates(self) -> list[dict[str, Any]]:
        """Return discovery references with id, title, optional publish_time and size."""
        raise NotImplementedError

    def fetch_torrent(self, candidate: TorrentCandidate) -> bytes:
        raise NotImplementedError

    def close(self) -> None:
        """Release adapter resources. HTTP-only implementations need no persistent handle."""

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    def test_connection(self) -> dict[str, Any]:
        raise NotImplementedError

    def search(
        self,
        keyword: str,
        page: int = 1,
        page_size: int = 10,
        **kwargs: Any,
    ) -> dict[str, Any]:
        raise NotImplementedError

    def get_torrent(self, torrent_id: str) -> TorrentCandidate:
        raise NotImplementedError

    def get_download_url(self, torrent_id: str) -> str:
        raise NotImplementedError

    def get_rss(self, url: str) -> tuple[int, str]:
        raise NotImplementedError

    def get_account_status(self) -> dict[str, Any]:
        raise NotImplementedError

    def get_active_examinations(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    def normalize_torrent(self, torrent_id: str, details: dict[str, Any]) -> TorrentCandidate:
        raise NotImplementedError


class MagicDriver:
    """Site-specific interface for magic value farming."""

    def get_magic_bonus(self) -> dict[str, Any]:
        raise NotImplementedError

    def get_user_torrents(self, page: int = 1, page_size: int = 200) -> dict[str, Any]:
        raise NotImplementedError

    def search_magic_candidates(
        self,
        discount: str,
        page: int = 1,
        page_size: int = 200,
    ) -> dict[str, Any]:
        raise NotImplementedError

    def get_torrent(self, torrent_id: str) -> TorrentCandidate:
        raise NotImplementedError

    def get_download_url(self, torrent_id: str) -> str:
        raise NotImplementedError

    def torrent_candidate(self, torrent_id: str, details: dict[str, Any]) -> TorrentCandidate:
        raise NotImplementedError
