"""The release version has one source: VERSION (or installed metadata)."""

from importlib.metadata import PackageNotFoundError, version
from pathlib import Path


def get_version() -> str:
    source = Path(__file__).resolve().parents[1] / "VERSION"
    if source.is_file():
        return source.read_text(encoding="utf-8").strip()
    try:
        return version("mt-helper-web")
    except PackageNotFoundError:
        return "unknown"
