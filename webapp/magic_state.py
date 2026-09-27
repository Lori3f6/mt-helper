"""Compatibility import for the magic state repository."""
from .storage.magic import MagicStateStore
from .storage.database import utc_now

__all__ = ["MagicStateStore", "utc_now"]
