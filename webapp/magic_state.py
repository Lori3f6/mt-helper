"""Compatibility import for the magic state repository."""

from .storage.database import utc_now
from .storage.magic import MagicStateStore

__all__ = ["MagicStateStore", "utc_now"]
