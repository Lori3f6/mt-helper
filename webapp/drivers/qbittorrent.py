"""qBittorrent Web API driver."""

from __future__ import annotations

import json
import math
import time
import urllib.parse
from pathlib import Path
from typing import Any
from uuid import uuid4

from ..cancellation import CancellationToken
from ..errors import ApiError, TorrentAlreadyExists, WebAppError
from ..formatting import to_int
from .base import BTClient, ClientStatus, TorrentTask
from .http import UrlSession
from .torrent_metadata import torrent_info_hashes


class QBittorrentDriver(BTClient):
    """qBittorrent API v2 implementation.

    The old method names remain as compatibility aliases because the brush
    service and external scripts already use them.
    """

    def __init__(
        self,
        settings: dict[str, Any],
        cancellation: CancellationToken | None = None,
    ) -> None:
        base_url = str(settings.get("qbit_url", "")).strip().rstrip("/")
        if not base_url:
            raise WebAppError("请先设置 qBittorrent WebUI 地址")
        if not urllib.parse.urlparse(base_url).scheme:
            base_url = f"http://{base_url}"
        self.base_url = base_url
        self.username = str(settings.get("qbit_username", "")).strip()
        self.password = str(settings.get("qbit_password", "")).strip()
        self.api_key = str(settings.get("qbit_api_key", "")).strip()
        user_agent = str(
            settings.get("common_user_agent") or settings.get("user_agent") or ""
        ).strip()
        self.session = UrlSession(
            bool(settings.get("qbit_verify_cert", True)),
            cookies=True,
            user_agent=user_agent,
            cancellation=cancellation,
        )

    def _url(self, endpoint: str, query: dict[str, Any] | None = None) -> str:
        result = f"{self.base_url}/api/v2/{endpoint.lstrip('/')}"
        if query:
            result += "?" + urllib.parse.urlencode(query)
        return result

    def _headers(self) -> dict[str, str]:
        headers = {"Referer": f"{self.base_url}/"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _request(
        self,
        method: str,
        endpoint: str,
        *,
        query: dict[str, Any] | None = None,
        form: dict[str, Any] | None = None,
    ) -> str:
        _status, body = self.session.request(
            method,
            self._url(endpoint, query),
            form=form,
            headers=self._headers(),
        )
        return body

    def login(self) -> str:
        if self.api_key:
            # API-key authentication is stateless and does not support the
            # auth/login endpoint. Authenticate with a normal API request.
            version = self._request("GET", "app/version").strip()
            return version or "已连接"

        try:
            version = self._request("GET", "app/version").strip()
            return version or "已连接"
        except ApiError as exc:
            if exc.status != 502 or "HTTP 401" not in exc.message and "HTTP 403" not in exc.message:
                raise

            # Anonymous access is supported on some servers. Only fall back
            # to form login when a complete username/password pair is set;
            # otherwise preserve the original authorization error.
            if not (self.username and self.password):
                raise

        result = self._request(
            "POST",
            "auth/login",
            form={"username": self.username, "password": self.password},
        ).strip()
        if result.lower() != "ok.":
            raise ApiError("qBittorrent 登录失败，请检查用户名和密码", 502)
        return self._request("GET", "app/version").strip() or "已连接"

    def test_connection(self) -> ClientStatus:
        return ClientStatus(version=self.login())

    def tasks(self) -> list[dict[str, Any]]:
        data = self._json(self._request("GET", "torrents/info"))
        if not isinstance(data, list):
            raise ApiError("qBittorrent 返回的任务列表格式无效")
        return [item for item in data if isinstance(item, dict)]

    def task_peer_stats(self, hashes: list[str]) -> dict[str, dict[str, int]]:
        selected = list(
            dict.fromkeys(
                str(value).strip().lower()
                for value in hashes
                if str(value).strip() not in {"", "all"} and "|" not in str(value)
            )
        )
        if not selected:
            return {}
        data = self._json(
            self._request(
                "GET", "torrents/info", query={"hashes": "|".join(selected)}
            )
        )
        if not isinstance(data, list):
            raise ApiError("qBittorrent 返回的任务人数格式无效")
        return {
            str(item.get("hash", "")).strip().lower(): {
                "seeders": max(0, to_int(item.get("num_seeds"))),
                "peers": max(0, to_int(item.get("num_leechs"))),
            }
            for item in data
            if isinstance(item, dict) and str(item.get("hash", "")).strip()
        }

    def transfer_info(self) -> dict[str, Any]:
        data = self._json(self._request("GET", "transfer/info"))
        if not isinstance(data, dict):
            raise ApiError("qBittorrent 返回的全局传输状态格式无效")
        return data

    def list_tasks(self) -> list[dict[str, Any]]:
        return self.tasks()

    def torrent_trackers(self, torrent_hash: str) -> list[dict[str, Any]]:
        data = self._json(self._request("GET", "torrents/trackers", query={"hash": torrent_hash}))
        if not isinstance(data, list):
            raise ApiError("qBittorrent 返回的 tracker 列表格式无效")
        return [item for item in data if isinstance(item, dict)]

    def torrent_properties(self, torrent_hash: str) -> dict[str, Any]:
        data = self._json(
            self._request("GET", "torrents/properties", query={"hash": torrent_hash})
        )
        if not isinstance(data, dict):
            raise ApiError("qBittorrent 返回的种子属性格式无效")
        return data

    def content_removed_at(self, torrent_name: str, requested_at: float) -> float | None:
        """Libtorrent's content-removed event is distinct from removing its task."""
        data = self._json(self._request(
            "GET", "log/main", query={"normal": "true", "info": "false",
                                       "warning": "false", "critical": "false",
                                       "last_known_id": -1},
        ))
        if not isinstance(data, list):
            raise ApiError("qBittorrent 返回的日志格式无效")
        expected = f'Torrent content removed. Torrent: "{torrent_name}"'
        matches = []
        for entry in data:
            if not isinstance(entry, dict) or entry.get("message") != expected:
                continue
            stamp = entry.get("timestamp")
            if (isinstance(stamp, (int, float)) and not isinstance(stamp, bool)
                    and math.isfinite(stamp) and int(requested_at) <= stamp <= time.time()):
                matches.append(float(stamp))
        return max(matches) if matches else None

    def find_task(
        self,
        name: str,
        *,
        prefix: str = "",
        attempts: int = 8,
        interval_seconds: float = 0.5,
    ) -> dict[str, Any] | None:
        """Wait for qBittorrent to expose a newly added task.

        The add endpoint returns only a status string. qBittorrent may expose
        the task a short time later, so callers must not identify it from one
        immediate task-list request.
        """

        expected_name = str(name)
        expected_prefix = str(prefix)
        total_attempts = max(1, int(attempts))
        for attempt in range(total_attempts):
            tasks = self.tasks()
            exact = [task for task in tasks if str(task.get("name", "")) == expected_name]
            if len(exact) == 1:
                return exact[0]
            if not exact and expected_prefix:
                prefixed = [
                    task for task in tasks if str(task.get("name", "")).startswith(expected_prefix)
                ]
                if len(prefixed) == 1:
                    return prefixed[0]
            if attempt + 1 < total_attempts:
                time.sleep(max(0.0, float(interval_seconds)))
        return None

    def categories(self) -> dict[str, Any]:
        data = self._json(self._request("GET", "torrents/categories"))
        if not isinstance(data, dict):
            raise ApiError("qBittorrent 返回的分类格式无效")
        return data

    def list_categories(self) -> dict[str, Any]:
        return self.categories()

    def add_torrent(
        self,
        url: str,
        category: str,
        tags: str,
        rename: str,
        save_path: str = "",
    ) -> str:
        form = {
            "urls": url,
            "category": category,
            "tags": tags,
            "rename": rename,
            "paused": "false",
            "sequentialDownload": "true",
            "firstLastPiecePrio": "true",
        }
        if save_path.strip():
            form["savepath"] = save_path.strip()
        return self._request(
            "POST",
            "torrents/add",
            form=form,
        ).strip()

    def add_torrent_url(
        self,
        url: str,
        category: str,
        tags: str,
        rename: str,
        save_path: str = "",
    ) -> str:
        return self.add_torrent(url, category, tags, rename, save_path)

    def free_space(self) -> int:
        data = self._json(self._request("GET", "sync/maindata"))
        server_state = data.get("server_state") if isinstance(data, dict) else None
        value = server_state.get("free_space_on_disk") if isinstance(server_state, dict) else None
        try:
            return int(value)
        except (TypeError, ValueError) as exc:
            raise ApiError("qBittorrent 未返回有效的剩余空间") from exc

    def get_free_disk_space(self) -> int:
        return self.free_space()

    def get_status(self) -> ClientStatus:
        return ClientStatus(free_space_bytes=self.free_space())

    def add_torrent_file(
        self,
        path: Path,
        category: str,
        tags: str,
        rename: str,
        save_path: str = "",
    ) -> str:
        try:
            torrent_bytes = path.read_bytes()
        except OSError as exc:
            raise WebAppError(f"无法读取种子文件：{path}") from exc
        hashes = torrent_info_hashes(torrent_bytes)
        existing = self._find_existing_torrent(hashes)
        if existing:
            raise TorrentAlreadyExists(existing)
        boundary = f"----mteam-helper-{uuid4().hex}".encode("ascii")
        chunks: list[bytes] = []

        def add_field(name: str, value: str) -> None:
            chunks.extend(
                [
                    b"--" + boundary + b"\r\n",
                    f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("utf-8"),
                    value.encode("utf-8"),
                    b"\r\n",
                ]
            )

        add_field("category", category)
        add_field("tags", tags)
        if save_path:
            add_field("savepath", save_path)
        add_field("rename", rename)
        add_field("paused", "false")
        add_field("sequentialDownload", "true")
        add_field("firstLastPiecePrio", "true")
        filename = path.name.replace('"', "_")
        chunks.extend(
            [
                b"--" + boundary + b"\r\n",
                f'Content-Disposition: form-data; name="torrents"; filename="{filename}"\r\n'.encode(
                    "utf-8"
                ),
                b"Content-Type: application/x-bittorrent\r\n\r\n",
                torrent_bytes,
                b"\r\n--" + boundary + b"--\r\n",
            ]
        )
        try:
            _status, response = self.session.request_bytes(
                "POST",
                self._url("torrents/add"),
                body=b"".join(chunks),
                headers={
                    **self._headers(),
                    "Content-Type": f"multipart/form-data; boundary={boundary.decode('ascii')}",
                },
            )
        except ApiError as exc:
            if exc.upstream_status != 409:
                raise
            # Another site or client may have added it after the initial check.
            existing = self._find_existing_torrent(hashes)
            if existing:
                raise TorrentAlreadyExists(existing) from exc
            raise ApiError(
                "qBittorrent 拒绝添加种子（HTTP 409），未发现相同哈希的现有任务；"
                "请查看 qBittorrent 日志中的添加失败原因",
                upstream_status=409,
            ) from exc
        return response.decode("utf-8", errors="replace").strip()

    def _find_existing_torrent(self, hashes: set[str]) -> dict[str, Any] | None:
        tasks = self._json(self._request(
            "GET", "torrents/info", query={"hashes": "|".join(sorted(
                value for value in hashes if len(value) == 40
            ))},
        ))
        if not isinstance(tasks, list):
            raise ApiError("qBittorrent 返回的任务列表格式无效")
        return next((task for task in tasks if isinstance(task, dict) and any(
            str(task.get(key, "")).lower() in hashes
            for key in ("hash", "infohash_v1", "infohash_v2")
        )), None)

    def set_category(self, torrent_hash: str, category: str) -> None:
        self._request(
            "POST",
            "torrents/setCategory",
            form={"hashes": torrent_hash, "category": category},
        )

    def delete(self, torrent_hash: str, delete_files: bool) -> None:
        self._request(
            "POST",
            "torrents/delete",
            form={"hashes": torrent_hash, "deleteFiles": "true" if delete_files else "false"},
        )

    def delete_torrent(self, torrent_hash: str, delete_files: bool) -> None:
        self.delete(torrent_hash, delete_files)

    def pause_torrents(self, torrent_hashes: list[str]) -> None:
        if torrent_hashes:
            self._request("POST", "torrents/pause", form={"hashes": "|".join(torrent_hashes)})

    def resume_torrents(self, torrent_hashes: list[str]) -> None:
        if torrent_hashes:
            self._request("POST", "torrents/resume", form={"hashes": "|".join(torrent_hashes)})

    def reannounce_torrent(self, torrent_hash: str) -> None:
        torrent_hash = str(torrent_hash).strip()
        if torrent_hash:
            self.reannounce_torrents([torrent_hash])

    def reannounce_torrents(self, torrent_hashes: list[str]) -> None:
        hashes = list(
            dict.fromkeys(str(value).strip() for value in torrent_hashes if str(value).strip())
        )
        if hashes:
            self._request(
                "POST",
                "torrents/reannounce",
                form={"hashes": "|".join(hashes)},
            )

    @staticmethod
    def normalize_task(task: dict[str, Any]) -> TorrentTask:
        """Map qBittorrent's task object without using it as project state."""

        def integer(*keys: str) -> int:
            for key in keys:
                try:
                    return int(task.get(key) or 0)
                except (TypeError, ValueError):
                    continue
            return 0

        try:
            progress = float(task.get("progress", 0) or 0)
        except (TypeError, ValueError):
            progress = 0.0
        return TorrentTask(
            info_hash=str(task.get("hash", "")),
            name=str(task.get("name", "")),
            category=str(task.get("category", "")),
            tags=str(task.get("tags", "")),
            state=str(task.get("state", "")),
            progress=progress,
            size_bytes=integer("size"),
            downloaded_bytes=integer("downloaded", "completed"),
            uploaded_bytes=integer("uploaded"),
            download_speed=integer("dlspeed"),
            upload_speed=integer("upspeed"),
            added_at_unix=float(task.get("added_on", 0) or 0),
            completion_at_unix=float(task.get("completion_on", 0) or 0),
            raw=task,
        )

    @staticmethod
    def _json(body: str) -> Any:
        try:
            return json.loads(body)
        except json.JSONDecodeError as exc:
            raise ApiError("qBittorrent 返回了无法解析的 JSON") from exc


def find_added_task(
    client: Any,
    name: str,
    *,
    prefix: str = "",
) -> dict[str, Any] | None:
    """Find a task after an add operation, with a test-double fallback.

    The fallback keeps callers compatible with small fake BT clients used by
    tests and by integrations that only implement the normalized task API.
    The qBittorrent driver uses its delayed polling implementation above.
    """

    if isinstance(client, QBittorrentDriver):
        return client.find_task(name, prefix=prefix)
    tasks = client.tasks()
    exact = [task for task in tasks if str(task.get("name", "")) == str(name)]
    if len(exact) == 1:
        return exact[0]
    if not exact and prefix:
        prefixed = [task for task in tasks if str(task.get("name", "")).startswith(str(prefix))]
        if len(prefixed) == 1:
            return prefixed[0]
    return None


# Keep a short spelling available to code that does not need the vendor name.
QBitClient = QBittorrentDriver
