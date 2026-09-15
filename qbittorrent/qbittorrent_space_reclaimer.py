#!/usr/bin/env python3
"""Reclaim qBittorrent data from a disk when its free space is too low.

The script checks once at start-up and then at the configured interval unless
``--once`` is used. If free space on the configured volume is below the
threshold, it removes qBittorrent torrents whose last data transfer happened
more than the configured inactivity period ago. Only torrents whose content
path is within the configured volume are removed.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import signal
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


STOP = False
SPACE_UPDATE_TIMEOUT_SECONDS = 30
SPACE_UPDATE_POLL_SECONDS = 1
TORRENT_REMOVE_TIMEOUT_SECONDS = 10
CONTENT_REMOVE_TIMEOUT_SECONDS = 5
REMOVE_POLL_SECONDS = 0.5
INCOMPLETE_FILE_SUFFIX = ".!qB"
QBIT_CONTENT_ROOT = Path(os.environ.get("QBIT_CONTENT_ROOT", "/downloads"))
HOST_CONTENT_ROOT = Path(os.environ.get("HOST_CONTENT_ROOT", "/media/ST2000/PT"))
SEEDING_STATES = frozenset({"uploading", "stalledUP", "queuedUP", "forcedUP", "pausedUP"})


class StopRequested(Exception):
    """Raised internally to stop a reclamation pass without reporting an error."""


def raise_if_stop_requested() -> None:
    if STOP:
        raise StopRequested("stop requested")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", default="/media/ST2000/", help="host volume containing qBittorrent data")
    parser.add_argument("--min-free-percent", type=float, default=15.0, help="reclaim when free space is below this value")
    parser.add_argument("--inactive-hours", type=float, default=4.0, help="minimum elapsed time since last transfer")
    parser.add_argument("--interval-hours", type=float, default=0.1, help="check interval")
    parser.add_argument("--url", default="http://localhost:18080", help="qBittorrent Web UI URL")
    parser.add_argument("--username", default=os.getenv("QBIT_USERNAME", ""), help="Web UI username")
    parser.add_argument("--password", default=os.getenv("QBIT_PASSWORD", ""), help="Web UI password; defaults to empty")
    parser.add_argument("--category", default=os.getenv("QBIT_CATEGORY", "刷流"), help="only reclaim this qBittorrent category")
    parser.add_argument("--tags", default=os.getenv("QBIT_TAGS", "刷流"), help="comma-separated qBittorrent tags eligible for reclaim")
    parser.add_argument("--dry-run", action="store_true", help="log matching torrents without deleting them")
    parser.add_argument("--once", action="store_true", help="run one check and then exit")
    return parser.parse_args()


class QbittorrentClient:
    def __init__(self, base_url: str, username: str, password: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())

    def _url(self, endpoint: str, query: dict[str, str] | None = None) -> str:
        url = f"{self.base_url}/api/v2/{endpoint}"
        if query:
            url = f"{url}?{urllib.parse.urlencode(query)}"
        return url

    def _post(
        self,
        endpoint: str,
        data: dict[str, str] | None = None,
        query: dict[str, str] | None = None,
    ) -> str:
        raise_if_stop_requested()
        payload = urllib.parse.urlencode(data).encode() if data is not None else None
        request = urllib.request.Request(
            self._url(endpoint, query),
            data=payload,
            method="POST",
            headers={
                "Referer": f"{self.base_url}/",
                "Content-Type": "application/x-www-form-urlencoded",
            },
        )
        try:
            with self.opener.open(request, timeout=30) as response:
                return response.read().decode()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace").strip()
            message = f"qBittorrent request failed: HTTP {exc.code} {exc.reason}"
            if detail:
                message = f"{message}: {detail}"
            raise RuntimeError(message) from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"qBittorrent request failed: {exc}") from exc

    def _get_json(
        self, endpoint: str, query: dict[str, str] | None = None
    ) -> Any:
        raise_if_stop_requested()
        request = urllib.request.Request(
            self._url(endpoint, query),
            headers={"Referer": f"{self.base_url}/"},
        )
        try:
            with self.opener.open(request, timeout=30) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace").strip()
            message = f"could not read qBittorrent response: HTTP {exc.code} {exc.reason}"
            if detail:
                message = f"{message}: {detail}"
            raise RuntimeError(message) from exc
        except (urllib.error.URLError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"could not read qBittorrent response: {exc}") from exc

    def login(self) -> None:
        # qBittorrent can be configured to bypass authentication for localhost.
        # A successful protected request also establishes the session cookie.
        request = urllib.request.Request(
            f"{self.base_url}/api/v2/app/version",
            headers={"Referer": f"{self.base_url}/"},
        )
        try:
            with self.opener.open(request, timeout=30) as response:
                version = response.read().decode().strip()
            logging.info("using qBittorrent local authentication bypass (version %s)", version)
            return
        except urllib.error.HTTPError as exc:
            if exc.code not in (401, 403):
                raise RuntimeError(f"could not check qBittorrent authentication: HTTP {exc.code}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"qBittorrent request failed: {exc}") from exc

        result = self._post("auth/login", {"username": self.username, "password": self.password})
        if result.strip() != "Ok.":
            raise RuntimeError("qBittorrent login was rejected (check --username/--password)")

    def torrents(self) -> list[dict[str, Any]]:
        data = self._get_json("torrents/info")
        if not isinstance(data, list):
            raise RuntimeError("unexpected qBittorrent torrent-list response")
        return data

    def torrent_files(self, torrent_hash: str) -> list[dict[str, Any]]:
        data = self._get_json("torrents/files", {"hash": torrent_hash})
        if not isinstance(data, list):
            raise RuntimeError("unexpected qBittorrent torrent-files response")
        return data

    def torrent_exists(self, torrent_hash: str) -> bool:
        data = self._get_json("torrents/info", {"hashes": torrent_hash})
        if not isinstance(data, list):
            raise RuntimeError("unexpected qBittorrent torrent-list response")
        return any(torrent.get("hash") == torrent_hash for torrent in data)

    def delete_with_files(self, torrent_hash: str) -> None:
        # qBittorrent 5.2.x requires these POST form fields. Sending them as
        # query parameters returns HTTP 400 and prevents all reclamation.
        self._post(
            "torrents/delete",
            data={"hashes": torrent_hash, "deleteFiles": "true"},
        )


def is_inside(path: str, root: Path) -> bool:
    """Return whether a qBittorrent content path is safely under the target volume."""
    if not path:
        return False
    try:
        Path(path).resolve().relative_to(root)
        return True
    except ValueError:
        return False


def path_exists(path: Path) -> bool:
    """Return True for regular paths and dangling symbolic links."""
    return path.exists() or path.is_symlink()


def map_qbit_path(path: str) -> str:
    """Map qBittorrent container paths to their host paths."""
    remote_path = Path(path)
    try:
        relative_path = remote_path.relative_to(QBIT_CONTENT_ROOT)
    except ValueError:
        return path
    if ".." in relative_path.parts:
        return path
    return str(HOST_CONTENT_ROOT / relative_path)


def is_brushing_torrent(torrent: dict[str, Any], category: str, tags: str) -> bool:
    """Return whether a torrent belongs to the configured brushing workload."""
    if category and torrent.get("category") == category:
        return True
    configured_tags = {tag.strip() for tag in tags.split(",") if tag.strip()}
    torrent_tags = {
        tag.strip() for tag in str(torrent.get("tags", "")).split(",") if tag.strip()
    }
    return bool(configured_tags & torrent_tags)


def lru_timestamp(torrent: dict[str, Any]) -> float | None:
    """Use last activity, falling back to added time when no activity is recorded."""
    for key in ("last_activity", "added_on"):
        value = torrent.get(key)
        if isinstance(value, (int, float)) and value > 0:
            return float(value)
    return None


def resolve_tracked_content_paths(
    client: QbittorrentClient, torrent: dict[str, Any], root: Path
) -> tuple[list[Path], set[Path]]:
    """Resolve qBittorrent's file list to existing paths under the target disk.

    The file list is captured before removing the task so a local fallback can
    remove only files belonging to that torrent if qBittorrent leaves them
    behind. Broad save directories are never recursively deleted.
    """
    raise_if_stop_requested()
    torrent_hash = str(torrent.get("hash", ""))
    base_paths: list[Path] = []
    for key in ("save_path", "download_path"):
        value = torrent.get(key)
        if not isinstance(value, str) or not value:
            continue
        base = Path(map_qbit_path(value)).resolve()
        if base == root or is_inside(str(base), root):
            if base not in base_paths:
                base_paths.append(base)
        else:
            logging.warning("ignoring %s outside monitored volume: %s", key, base)

    tracked_paths: set[Path] = set()
    for file_info in client.torrent_files(torrent_hash):
        raise_if_stop_requested()
        name = file_info.get("name")
        if not isinstance(name, str) or not name:
            continue
        relative_path = Path(name)
        if relative_path.is_absolute() or ".." in relative_path.parts:
            logging.warning("ignoring unsafe torrent file path: %s", name)
            continue

        for base in base_paths:
            candidate = (base / relative_path).resolve()
            if not is_inside(str(candidate), root):
                continue
            incomplete_candidate = Path(f"{candidate}{INCOMPLETE_FILE_SUFFIX}")
            if path_exists(candidate):
                tracked_paths.add(candidate)
            if path_exists(incomplete_candidate):
                tracked_paths.add(incomplete_candidate)

    # The content path is authoritative for single-file torrents and for files
    # whose name was changed after the torrent was added.
    content_path_value = torrent.get("content_path")
    if isinstance(content_path_value, str) and content_path_value:
        content_path = Path(map_qbit_path(content_path_value)).resolve()
        if (
            content_path != root
            and is_inside(str(content_path), root)
            and (content_path.is_file() or content_path.is_symlink())
        ):
            tracked_paths.add(content_path)
            incomplete_content_path = Path(f"{content_path}{INCOMPLETE_FILE_SUFFIX}")
            if path_exists(incomplete_content_path):
                tracked_paths.add(incomplete_content_path)

    return sorted(tracked_paths, key=lambda path: len(path.parts), reverse=True), set(base_paths)


def wait_for_torrent_removal(
    client: QbittorrentClient, torrent_hash: str
) -> bool:
    deadline = time.monotonic() + TORRENT_REMOVE_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        raise_if_stop_requested()
        if not client.torrent_exists(torrent_hash):
            return True
        time.sleep(REMOVE_POLL_SECONDS)
    raise_if_stop_requested()
    return not client.torrent_exists(torrent_hash)


def remaining_paths(paths: list[Path]) -> list[Path]:
    return [path for path in paths if path_exists(path)]


def wait_for_content_removal(paths: list[Path]) -> list[Path]:
    deadline = time.monotonic() + CONTENT_REMOVE_TIMEOUT_SECONDS
    remaining = remaining_paths(paths)
    while remaining and time.monotonic() < deadline:
        raise_if_stop_requested()
        time.sleep(REMOVE_POLL_SECONDS)
        remaining = remaining_paths(paths)
    raise_if_stop_requested()
    return remaining


def prune_empty_parents(start: Path, root: Path, boundaries: set[Path]) -> None:
    current = start.resolve()
    while current != root and current not in boundaries and is_inside(str(current), root):
        raise_if_stop_requested()
        try:
            current.rmdir()
        except OSError:
            break
        current = current.parent


def remove_leftover_files(
    paths: list[Path], root: Path, boundaries: set[Path]
) -> None:
    """Permanently remove verified torrent files left behind by qBittorrent."""
    for path in paths:
        raise_if_stop_requested()
        resolved = path.resolve()
        if resolved == root or not is_inside(str(resolved), root):
            raise RuntimeError(f"refusing to remove unsafe path: {resolved}")
        if resolved.is_dir() and not resolved.is_symlink():
            raise RuntimeError(f"refusing to recursively remove directory: {resolved}")
        try:
            resolved.unlink()
        except FileNotFoundError:
            continue
        logging.warning("removed leftover torrent file directly: %s", resolved)
        prune_empty_parents(resolved.parent, root, boundaries)


def delete_torrent_and_data(
    client: QbittorrentClient, torrent: dict[str, Any], root: Path
) -> bool:
    """Delete a task and confirm its tracked data is gone.

    Returns True when the local filesystem fallback was needed.
    """
    raise_if_stop_requested()
    torrent_hash = str(torrent.get("hash", ""))
    tracked_paths, boundaries = resolve_tracked_content_paths(client, torrent, root)
    if not tracked_paths:
        logging.warning(
            "no existing tracked files were resolved for %r; relying on qBittorrent deletion",
            torrent.get("name"),
        )

    client.delete_with_files(torrent_hash)
    raise_if_stop_requested()
    if not wait_for_torrent_removal(client, torrent_hash):
        raise RuntimeError(
            f"qBittorrent did not remove torrent task {torrent_hash} within "
            f"{TORRENT_REMOVE_TIMEOUT_SECONDS} seconds"
        )

    leftovers = wait_for_content_removal(tracked_paths)
    used_fallback = bool(leftovers)
    if leftovers:
        logging.error(
            "qBittorrent removed task %s but left %d tracked file(s); using safe local fallback",
            torrent_hash,
            len(leftovers),
        )
        remove_leftover_files(leftovers, root, boundaries)
        leftovers = remaining_paths(leftovers)
        if leftovers:
            raise RuntimeError(
                "downloaded data still exists after fallback: "
                + ", ".join(str(path) for path in leftovers[:5])
            )
    return used_fallback


def free_percent(path: Path) -> float:
    usage = shutil.disk_usage(path)
    return usage.free / usage.total * 100


def wait_for_space_update(path: Path, previous_percentage: float) -> float:
    """Wait briefly for an asynchronous torrent deletion to reach the filesystem."""
    raise_if_stop_requested()
    deadline = time.monotonic() + SPACE_UPDATE_TIMEOUT_SECONDS
    percentage = free_percent(path)
    while percentage <= previous_percentage and time.monotonic() < deadline:
        raise_if_stop_requested()
        time.sleep(SPACE_UPDATE_POLL_SECONDS)
        percentage = free_percent(path)
    raise_if_stop_requested()
    return percentage


def reclaim(args: argparse.Namespace) -> None:
    raise_if_stop_requested()
    root = Path(args.path).resolve()
    if not root.is_dir():
        raise RuntimeError(f"volume path is not a directory: {root}")
    percentage = free_percent(root)
    logging.info("free space on %s: %.2f%%", root, percentage)
    if percentage > args.min_free_percent:
        return

    client = QbittorrentClient(args.url, args.username, args.password)
    client.login()
    raise_if_stop_requested()
    now = time.time()
    inactive_seconds = args.inactive_hours * 3600
    candidates: list[tuple[float, dict[str, Any]]] = []
    for torrent in client.torrents():
        raise_if_stop_requested()
        if not is_brushing_torrent(torrent, args.category, args.tags):
            continue
        progress = torrent.get("progress")
        if not isinstance(progress, (int, float)) or progress < 1.0:
            continue
        if torrent.get("state") not in SEEDING_STATES:
            continue

        last_activity = lru_timestamp(torrent)
        raw_content_path = torrent.get("content_path", "")
        content_path = map_qbit_path(raw_content_path) if isinstance(raw_content_path, str) else ""
        torrent_hash = torrent.get("hash", "")
        if last_activity is None or not torrent_hash or now - last_activity < inactive_seconds:
            continue
        if not is_inside(content_path, root):
            logging.warning("skipping %r: content path is outside %s (%s)", torrent.get("name"), root, content_path)
            continue
        candidates.append((last_activity, torrent))

    if not candidates:
        logging.warning("free space is below %.2f%%, but no inactive torrents qualify", args.min_free_percent)
        return

    logging.warning("free space is below %.2f%%; %d inactive completed brushing torrent(s) qualify", args.min_free_percent, len(candidates))
    for last_activity, torrent in sorted(candidates, key=lambda item: item[0]):
        raise_if_stop_requested()
        percentage = free_percent(root)
        if percentage > args.min_free_percent:
            logging.info("free space has recovered to %.2f%%; stopping deletion", percentage)
            break
        age_hours = (now - last_activity) / 3600
        name = torrent.get("name", torrent["hash"])
        if args.dry_run:
            logging.warning("DRY RUN: would delete %r (inactive %.1f hours)", name, age_hours)
        else:
            percentage_before_deletion = percentage
            used_fallback = delete_torrent_and_data(client, torrent, root)
            deletion_method = "qBittorrent API + local fallback" if used_fallback else "qBittorrent API"
            logging.warning(
                "confirmed deletion of %r and its downloaded files via %s (inactive %.1f hours)",
                name,
                deletion_method,
                age_hours,
            )
            percentage = wait_for_space_update(root, percentage_before_deletion)
            logging.info("free space after deleting %r: %.2f%%", name, percentage)
            if percentage > args.min_free_percent:
                logging.info("free space has recovered to %.2f%%; stopping deletion", percentage)
                break


def request_stop(_signum: int, _frame: Any) -> None:
    global STOP
    STOP = True
    raise StopRequested("stop requested by signal")


def main() -> int:
    args = parse_args()
    if not 0 < args.min_free_percent < 100:
        raise SystemExit("--min-free-percent must be between 0 and 100")
    if args.inactive_hours < 0 or args.interval_hours <= 0:
        raise SystemExit("--inactive-hours must be non-negative and --interval-hours must be positive")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)

    try:
        while not STOP:
            try:
                reclaim(args)
            except StopRequested:
                logging.info("stop requested; ending space reclamation")
                break
            except Exception as exc:  # Keep the hourly monitor alive after a transient API/mount error.
                logging.exception("check failed: %s", exc)
                if args.once:
                    return 1
            if STOP or args.once:
                break
            deadline = time.monotonic() + args.interval_hours * 3600
            while not STOP:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                time.sleep(min(5, remaining))
    except StopRequested:
        logging.info("stop requested; ending space reclamation")
    return 0


if __name__ == "__main__":
    sys.exit(main())
