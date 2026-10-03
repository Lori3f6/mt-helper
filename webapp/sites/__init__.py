"""Configured tracker identities and their site-specific behavior."""

from .mteam import MTEAM_SITE, MTeamSite
from .registry import SiteRegistry

SiteRegistry.register(MTEAM_SITE)

__all__ = ["MTEAM_SITE", "MTeamSite", "SiteRegistry"]
