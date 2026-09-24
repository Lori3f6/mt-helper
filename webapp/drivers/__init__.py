"""External service drivers used by the standalone web application."""

from .base import BTClient, ClientStatus, MagicDriver, SiteDriver, TorrentCandidate, TorrentTask
from .factory import ClientFactory, MagicDriverFactory, SiteFactory
from .http import (
    HttpDomainRegistry,
    UrlSession,
    current_request_scope,
    domain_from_url,
    get_http_log_domains,
    request_scope,
    update_http_log_domains,
)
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
    "HttpDomainRegistry",
    "SiteDriver",
    "SiteFactory",
    "TorrentCandidate",
    "TorrentTask",
    "UrlSession",
    "current_request_scope",
    "domain_from_url",
    "get_http_log_domains",
    "request_scope",
    "update_http_log_domains",
]
