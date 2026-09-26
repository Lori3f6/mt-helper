"""External service drivers used by the standalone web application."""

from .base import BTClient, ClientStatus, MagicDriver, SiteDriver, TorrentCandidate, TorrentTask
from .factory import ClientFactory, MagicDriverFactory, SiteFactory
from .http import UrlSession
from .mteams import DEFAULT_MTEAM_WEB_ORIGIN, MTEAM_CATEGORY_DATA, MTeamClient, MTeamsDriver
from .qbittorrent import QBitClient, QBittorrentDriver, find_added_task

__all__ = [
    "BTClient",
    "ClientFactory",
    "ClientStatus",
    "DEFAULT_MTEAM_WEB_ORIGIN",
    "MTEAM_CATEGORY_DATA",
    "MTeamClient",
    "MTeamsDriver",
    "MagicDriver",
    "MagicDriverFactory",
    "QBitClient",
    "QBittorrentDriver",
    "find_added_task",
    "SiteDriver",
    "SiteFactory",
    "TorrentCandidate",
    "TorrentTask",
    "UrlSession",
]
