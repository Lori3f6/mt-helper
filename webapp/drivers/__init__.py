"""External service drivers used by the standalone web application."""

from .base import BTClient, ClientStatus, SiteDriver, TorrentCandidate, TorrentTask
from .factory import ClientFactory, SiteFactory
from .http import UrlSession
from .mteams import DEFAULT_MTEAM_WEB_ORIGIN, MTEAM_CATEGORY_DATA, MTeamClient, MTeamsDriver
from .qbittorrent import QBitClient, QBittorrentDriver

__all__ = [
    "BTClient",
    "ClientFactory",
    "ClientStatus",
    "DEFAULT_MTEAM_WEB_ORIGIN",
    "MTEAM_CATEGORY_DATA",
    "MTeamClient",
    "MTeamsDriver",
    "QBitClient",
    "QBittorrentDriver",
    "SiteDriver",
    "SiteFactory",
    "TorrentCandidate",
    "TorrentTask",
    "UrlSession",
]
