"""Writable torrent cache selection using the host's native temporary directory."""

from __future__ import annotations

import os
import tempfile
import threading
import time
from pathlib import Path

from .errors import WebAppError


class TorrentDirectory:
    def __init__(self):
        self._lock = threading.RLock()
        self._temporary: Path | None = None
        self._status = None
        self._checked_at = 0.0

    @staticmethod
    def _probe(path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        # A real write also checks Windows ACLs and read-only mounts.
        with tempfile.NamedTemporaryFile(prefix=".mt-helper-write-check-", dir=path) as handle:
            handle.write(b"0")
            handle.flush()

    def _fallback(self, configured: str, error: Exception) -> dict:
        try:
            if self._temporary is None:
                self._temporary = Path(tempfile.mkdtemp(prefix="mt-helper-torrents-"))
            self._probe(self._temporary)
            effective = str(self._temporary)
            warning = (
                f"种子文件目录不可写：{configured}。已自动回落到系统临时目录：{effective}。"
                "临时文件可能被系统清理，请配置可写的种子目录。"
            )
        except (OSError, ValueError) as temporary_error:
            effective = ""
            warning = f"种子文件目录和系统临时目录均不可写：{temporary_error}"
        self._status = {
            "configured_path": configured, "effective_path": effective,
            "fallback": True, "available": bool(effective),
            "warning": warning, "error": str(error),
        }
        self._checked_at = time.monotonic()
        return dict(self._status)

    def status(self, configured: str, *, force: bool = False) -> dict:
        configured = str(configured or "")
        with self._lock:
            if (not force and self._status is not None
                    and self._status["configured_path"] == configured
                    and time.monotonic() - self._checked_at < 5):
                return dict(self._status)
            try:
                if not configured.strip():
                    raise ValueError("种子文件目录为空")
                path = Path(configured).expanduser()
                self._probe(path)
                effective = str(path.resolve())
            except (OSError, ValueError, RuntimeError) as exc:
                return self._fallback(configured, exc)
            self._status = {
                "configured_path": configured, "effective_path": effective,
                "fallback": False, "available": True, "warning": "", "error": "",
            }
            self._checked_at = time.monotonic()
            return dict(self._status)

    def write(self, configured: str | Path, filename: str, content: bytes) -> Path:
        with self._lock:
            status = self.status(str(configured))
            if not status["available"]:
                raise WebAppError(status["warning"], 500)
            try:
                return self._write(Path(status["effective_path"]), filename, content)
            except OSError as exc:
                if status["fallback"]:
                    # The OS may have removed or changed permissions on the temporary cache.
                    self._temporary = None
                status = self._fallback(str(configured), exc)
                if not status["available"]:
                    raise WebAppError(status["warning"], 500) from exc
                try:
                    return self._write(Path(status["effective_path"]), filename, content)
                except OSError as temporary_error:
                    raise WebAppError(f"系统临时目录无法保存种子文件：{temporary_error}", 500) from temporary_error

    @staticmethod
    def _write(directory: Path, filename: str, content: bytes) -> Path:
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(prefix=".torrent-", suffix=".part", dir=directory, delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(content)
                handle.flush()
            target = directory / filename
            os.replace(temporary, target)
            return target
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
