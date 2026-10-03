"""Offline migration and online-safe snapshots of application data."""

from __future__ import annotations

import os
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from .files import atomic_write_json
from .settings_schema import DEFAULT_SETTINGS_PATH, resolve_database_path
from .version import get_version


def runtime_paths() -> tuple[Path, Path]:
    settings = Path(os.environ.get("WEB_SETTINGS_PATH") or DEFAULT_SETTINGS_PATH).expanduser()
    database = resolve_database_path(settings)
    return settings, database


def backup_data(destination: Path) -> Path:
    settings, database = runtime_paths()
    destination = destination.expanduser().resolve()
    destination.mkdir(parents=True, mode=0o700, exist_ok=False)
    saved = []
    try:
        for source, name in (
            (settings, "web_settings.json"),
            (settings.with_name("web_auth.json"), "web_auth.json"),
            (settings.with_name("http_domains.json"), "http_domains.json"),
        ):
            if source.is_file():
                descriptor = os.open(
                    destination / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600
                )
                with os.fdopen(descriptor, "wb") as handle:
                    handle.write(source.read_bytes())
                saved.append(name)
        databases = [(database, "brush_state.sqlite3")]
        databases.extend(
            (path, path.name) for path in sorted(settings.parent.glob("brush_site-*.sqlite3"))
        )
        for source_path, target_name in databases:
            if not source_path.is_file():
                continue
            target = destination / target_name
            descriptor = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(descriptor)
            # No Database constructor: a backup must never migrate its source.
            with closing(
                sqlite3.connect(source_path.resolve().as_uri() + "?mode=ro", uri=True)
            ) as source:
                with closing(sqlite3.connect(target)) as backup:
                    source.backup(backup)
                    if backup.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                        raise RuntimeError("SQLite 备份完整性检查失败")
            saved.append(target.name)
        atomic_write_json(
            destination / "manifest.json",
            {
                "version": get_version(),
                "created_at": datetime.now(timezone.utc).isoformat(),
                "files": saved,
            },
        )
    except BaseException:
        shutil.rmtree(destination)
        raise
    return destination
