"""M-Team API and RSS site driver."""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any

from ..cancellation import CancellationToken
from ..errors import ApiError, WebAppError
from .base import MagicDriver, SiteDriver, TorrentCandidate
from .http import UrlSession
from .mteam_quota import MTeamQuota
from .retry_after import retry_after_seconds
from ..settings_schema import resolve_database_path

LOGGER = logging.getLogger(__name__)

DEFAULT_MTEAM_WEB_ORIGIN = os.environ.get("MT_WEB_ORIGIN", "https://kp.m-team.cc").rstrip("/")

MTEAM_CATEGORY_DATA = {
    "100": "电影",
    "423": "PC游戏",
    "427": "电子書",
    "401": "电影/SD",
    "434": "Music(无损)",
    "403": "影剧/综艺/SD",
    "404": "纪录",
    "405": "动画",
    "407": "运动",
    "419": "电影/HD",
    "422": "软件",
    "402": "影剧/综艺/HD",
    "448": "TV遊戲",
    "105": "影剧/综艺",
    "442": "有聲書",
    "438": "影剧/综艺/BD",
    "444": "紀錄",
    "451": "教育影片",
    "406": "演唱",
    "420": "电影/DVDiSo",
    "435": "影剧/综艺/DVDiSo",
    "110": "Music",
    "409": "Misc(其他)",
    "421": "电影/Blu-Ray",
    "439": "电影/Remux",
    "447": "遊戲",
    "449": "動漫",
    "450": "其他",
    "115": "AV(有码)",
    "120": "AV(无码)",
    "445": "IV",
    "446": "H-ACG",
    "410": "AV(有码)/HD Censored",
    "429": "AV(无码)/HD Uncensored",
    "424": "AV(有码)/SD Censored",
    "430": "AV(无码)/SD Uncensored",
    "426": "AV(无码)/DVDiSo Uncensored",
    "437": "AV(有码)/DVDiSo Censored",
    "431": "AV(有码)/Blu-Ray Censored",
    "432": "AV(无码)/Blu-Ray Uncensored",
    "436": "AV(网站)/0Day",
    "425": "IV(写真影集)",
    "433": "IV(写真图集)",
    "411": "H-游戏",
    "412": "H-动漫",
    "413": "H-漫画",
    "440": "AV(Gay)/HD",
}

# M-Team's discount names are kept as site data.  The brush policy decides
# which discounts are eligible; this table only normalizes their economics.
DISCOUNT_MULTIPLIERS: dict[str, tuple[float, float]] = {
    "NORMAL": (1.0, 1.0),
    "FREE": (0.0, 1.0),
    "_2X_FREE": (0.0, 2.0),
    "FREE_2X": (0.0, 2.0),
    "PERCENT_25": (0.25, 1.0),
    "PERCENT_50": (0.50, 1.0),
    "_2X_PERCENT_50": (0.50, 2.0),
    "FREE_2X_PERCENT_50": (0.50, 2.0),
    "PERCENT_75": (0.75, 1.0),
}


class MTeamsDriver(SiteDriver, MagicDriver):
    """Typed boundary around the M-Team API used by this project."""

    _lock = threading.Lock()
    _last_request_at = 0.0
    _cooldown_until = 0.0
    _min_interval_seconds = 2.0  # 最小请求间隔：2秒，防止高频请求触发 WAF/IP 封禁

    @classmethod
    def set_cooldown(cls, seconds: float = 900.0) -> None:
        cls._cooldown_until = max(cls._cooldown_until, time.monotonic() + seconds)

    @classmethod
    def check_cooldown(cls, cancellation=None) -> None:
        while (remaining := cls._cooldown_until - time.monotonic()) > 0:
            if cancellation:
                cancellation.wait(min(remaining, 60))
            else:
                time.sleep(min(remaining, 60))

    @classmethod
    def throttle(cls, cancellation: CancellationToken | None = None) -> None:
        if cancellation:
            cancellation.raise_if_cancelled()
        cls.check_cooldown(cancellation)
        while not cls._lock.acquire(timeout=0.1):
            if cancellation:
                cancellation.raise_if_cancelled()
        try:
            now = time.monotonic()
            elapsed = now - cls._last_request_at
            if elapsed < cls._min_interval_seconds:
                delay = cls._min_interval_seconds - elapsed
                if cancellation:
                    cancellation.wait(delay)
                else:
                    time.sleep(delay)
            if cancellation:
                cancellation.raise_if_cancelled()
            cls.check_cooldown(cancellation)
            cls._last_request_at = time.monotonic()
        finally:
            cls._lock.release()

    def __init__(
        self,
        settings: dict[str, Any],
        cancellation: CancellationToken | None = None,
    ) -> None:
        host = str(settings.get("mt_host", "")).strip().rstrip("/")
        if not host:
            raise WebAppError("请先设置 M-Team API 地址")
        self.host = host
        self._brush_rss_url = str(settings.get("mt_rss_url_brush") or "").strip()
        self.api_key = str(settings.get("mt_api_key", ""))
        self.use_ipv6 = bool(settings.get("use_ipv6_download", False))
        self._transport_retry_delay = max(
            2.0, float(settings.get("common_api_delay_min_seconds", 90) or 0)
        )
        self.web_origin = DEFAULT_MTEAM_WEB_ORIGIN
        self._user_id: int | None = None
        if not self.api_key:
            raise WebAppError("请先设置 M-Team API key")
        user_agent = str(
            settings.get("common_user_agent") or settings.get("user_agent") or ""
        ).strip()
        self.session = UrlSession(user_agent=user_agent, cancellation=cancellation)
        self._quota = MTeamQuota(resolve_database_path().with_name("mteam_request_quota.sqlite3"), self.api_key)
        self._download_credits: set[str] = set()
        self._download_ids: dict[str, str] = {}
        self._download_credit_lock = threading.Lock()
        from .tls_compat import MTEAM_DOWNLOAD_PINS
        self.session.download_tls_pins = MTEAM_DOWNLOAD_PINS
        self.session.before_request = self._reserve_request_quota

    def _reserve_request_quota(self, method: str, url: str, operation: str) -> None:
        self.check_cooldown(self.session.cancellation)
        self._quota.wait_for_cooldown(self.session.cancellation)
        path = urllib.parse.urlsplit(url).path.rstrip("/")
        if operation == "mteam:download":
            with self._download_credit_lock:
                if url in self._download_credits:
                    self._download_credits.remove(url)
                    return
        kind = "download" if operation == "mteam:download" else {
            "/api/torrent/detail": "detail", "/api/torrent/search": "search",
            "/api/torrent/genDlToken": "download",
        }.get(path)
        if kind:
            self._quota.acquire(kind, self.session.cancellation)
        self._quota.wait_for_cooldown(self.session.cancellation)

    @classmethod
    def cooldown_status(cls, values):
        quota = MTeamQuota(resolve_database_path().with_name("mteam_request_quota.sqlite3"), str(values.get("mt_api_key") or ""))
        status = quota.cooldown_status()
        legacy = max(0, math.ceil(cls._cooldown_until - time.monotonic()))
        if legacy > status["remaining_seconds"]:
            return {"remaining_seconds": legacy, "until_unix": time.time() + legacy, "source": "fallback"}
        return status

    def _with_cooldown_retry(self, call):
        for attempt in range(3):
            self._quota.wait_for_cooldown(self.session.cancellation)
            try:
                return call()
            except ApiError as exc:
                status = exc.upstream_status
                if status not in {403, 429, 503} and exc.retry_after is None:
                    raise
                delay = exc.retry_after if exc.retry_after is not None else 900.0
                source = "upstream" if exc.retry_after is not None else "fallback"
                self._quota.set_cooldown(delay, source)
                exc.diagnostic_evidence = {"upstream_status": status, "retry_after_seconds": delay,
                                           "cooldown_source": source, "attempt": attempt + 1,
                                           "retry_headers": dict(self.session.last_retry_headers)}
                LOGGER.warning("mteam_cooldown account=%s evidence=%s",
                               self._quota.account[:12], exc.diagnostic_evidence)
                if attempt == 2 or (status != 429 and exc.retry_after is None):
                    raise

    def _request(self, endpoint, payload, *, form=False):
        return self._with_cooldown_retry(lambda: self._request_once(endpoint, payload, form=form))

    def _request_once(
        self,
        endpoint: str,
        payload: dict[str, Any],
        *,
        form: bool = False,
    ) -> dict[str, Any]:
        self.throttle(self.session.cancellation)
        _status, body = self.session.request(
            "POST",
            f"{self.host}/{endpoint.lstrip('/')}",
            form=payload if form else None,
            json_body=None if form else payload,
            operation=f"mteam:{endpoint}",
            # These POST endpoints only read data. Mutations/token generation
            # must never be replayed automatically after a transport failure.
            retry_transient=endpoint.strip("/") in {"api/torrent/detail", "api/torrent/search"},
            retry_delay=self._transport_retry_delay,
            headers={
                "x-api-key": self.api_key,
                "Origin": self.web_origin,
                "Referer": f"{self.web_origin}/",
            },
        )
        try:
            data = json.loads(body)
        except json.JSONDecodeError as exc:
            raise ApiError("M-Team 返回了无法解析的 JSON") from exc
        if not isinstance(data, dict):
            raise ApiError("M-Team 返回格式无效")
        msg = str(data.get("message", ""))
        limited = (str(data.get("code", "")) in {"429", "TOO_MANY_REQUESTS"}
                   or any(word in msg.upper() for word in ("TOO MANY", "BAN", "LIMIT"))
                   or any(word in msg for word in ("請求過於頻繁", "请求过于频繁", "配額", "配额")))
        if msg.upper() != "SUCCESS" or limited:
            raise ApiError(
                f"M-Team API {endpoint} 返回错误：{data.get('message', '未知错误')}", 502,
                upstream_status=429 if limited else None,
                retry_after=retry_after_seconds(self.session.last_retry_headers, data) if limited else None,
            )
        return data

    @classmethod
    def _mark_transport_cooldown(cls, exc: ApiError) -> None:
        message = str(getattr(exc, "message", exc))
        if any(f"HTTP {status}" in message for status in (403, 429, 503)):
            cls.set_cooldown(exc.retry_after if exc.retry_after is not None else 900.0)

    def test_api(self) -> dict[str, Any]:
        data = self._request(
            "api/torrent/search",
            {"mode": "normal", "keyword": "test", "categories": [], "pageNumber": 1, "pageSize": 1},
        )
        result_data = data.get("data") if isinstance(data.get("data"), dict) else {}
        return {"message": "M-Team API 连接和 key 验证成功", "total": result_data.get("total", 0)}

    def test_connection(self) -> dict[str, Any]:
        return self.test_api()

    def detail(self, torrent_id: str) -> dict[str, Any]:
        data = self._request("api/torrent/detail", {"id": torrent_id}, form=True)
        details = data.get("data")
        if not isinstance(details, dict):
            raise ApiError("M-Team 种子详情格式无效")
        return details

    def list_candidates(self) -> list[dict[str, Any]]:
        from ..sites.mteam_rss import parse_rss_items

        return parse_rss_items(self.get_rss(self._brush_rss_url)[1])

    def get_torrent(self, torrent_id: str) -> TorrentCandidate:
        return self.normalize_torrent(torrent_id, self.detail(torrent_id))

    def fetch_torrent(self, candidate: TorrentCandidate) -> bytes:
        return self.download_torrent(self.download_url(candidate.torrent_id))

    def download_url(self, torrent_id: str) -> str:
        data = self._request("api/torrent/genDlToken", {"id": torrent_id}, form=True)
        token_url = data.get("data")
        if not isinstance(token_url, str) or not token_url:
            raise ApiError("M-Team 未返回下载链接")
        parsed = urllib.parse.urlsplit(token_url)
        query = urllib.parse.parse_qs(parsed.query)
        query["useHttps"] = ["true"]
        query["type"] = ["ipv6" if self.use_ipv6 else "ipv4"]
        host_parts = urllib.parse.urlsplit(self.host)
        url = urllib.parse.urlunsplit(
            (
                parsed.scheme or host_parts.scheme,
                parsed.netloc or host_parts.netloc,
                parsed.path,
                urllib.parse.urlencode(query, doseq=True),
                parsed.fragment,
            )
        )
        # Budget is reserved before generating a short-lived download token.
        # The first GET uses that credit; retries reserve another attempt.
        with self._download_credit_lock:
            self._download_credits.add(url)
            self._download_ids[url] = torrent_id
        return url

    def get_download_url(self, torrent_id: str) -> str:
        return self.download_url(torrent_id)

    def get_rss(self, url: str) -> tuple[int, str]:
        return self._with_cooldown_retry(lambda: self._get_rss_once(url))

    def _get_rss_once(self, url: str) -> tuple[int, str]:
        self.throttle(self.session.cancellation)
        return self.session.request(
            "GET",
            url.strip(),
            operation="mteam:rss",
            headers={
                "x-api-key": self.api_key,
                "Origin": self.web_origin,
                "Referer": f"{self.web_origin}/",
            },
            timeout=45,
        )

    def download_torrent(self, url: str, timeout: int = 60) -> bytes:
        torrent_id = self._download_ids.get(url)
        attempts = 0
        def download():
            nonlocal url, attempts
            if attempts and torrent_id:
                url = self.download_url(torrent_id)
            attempts += 1
            return self._download_torrent_once(url, timeout)
        return self._with_cooldown_retry(download)

    def _download_torrent_once(self, url: str, timeout: int = 60) -> bytes:
        self.throttle(self.session.cancellation)
        _status, content = self.session.request_bytes(
            "GET",
            url,
            headers={
                "Accept": "application/x-bittorrent,application/octet-stream;q=0.9,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                "Origin": self.web_origin,
                "Referer": f"{self.web_origin}/",
                "x-api-key": self.api_key,
            },
            timeout=timeout,
            operation="mteam:download",
        )
        return content

    def search(
        self,
        keyword: str,
        page: int = 1,
        page_size: int = 10,
        *,
        discount: str = "",
        mode: str = "normal",
        sort_field: str = "",
        sort_direction: str = "",
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "mode": mode,
            "keyword": keyword,
            "categories": [],
            "pageNumber": page,
            "pageSize": min(200, page_size),
        }
        if discount:
            payload["discount"] = discount
        if sort_field:
            payload["sortField"] = sort_field
        if sort_direction:
            payload["sortDirection"] = sort_direction
        data = self._request(
            "api/torrent/search",
            payload,
        )
        result_data = data.get("data")
        if not isinstance(result_data, dict):
            return {"items": [], "total": 0, "page": page, "total_pages": 0}
        raw_items = result_data.get("data", [])
        items: list[dict[str, Any]] = []
        if isinstance(raw_items, list):
            for item in raw_items:
                if not isinstance(item, dict):
                    continue
                status = item.get("status") if isinstance(item.get("status"), dict) else {}
                candidate = self.normalize_torrent(str(item.get("id", "")), item)
                category_id = str(item.get("category", ""))
                items.append(
                    {
                        "id": str(item.get("id", "")),
                        "name": item.get("name") or item.get("smallDescr") or "未知标题",
                        "small_descr": item.get("smallDescr") or "",
                        "size": item.get("size", 0),
                        "category": MTEAM_CATEGORY_DATA.get(category_id, f"分类ID:{category_id}"),
                        "category_id": category_id,
                        "discount": candidate.discount,
                        "seeders": status.get("seeders", item.get("seeders", 0)),
                        "leechers": status.get("leechers", item.get("leechers", 0)),
                        "created_at": item.get("createdDate") or item.get("publishDate") or "",
                        "discount_end_at": candidate.discount_end_at,
                        "raw": item,
                    }
                )
        total = int(result_data.get("total", len(items)) or 0)
        result_page_size = int(result_data.get("pageSize", page_size) or page_size)
        total_pages = int(result_data.get("totalPages", 0) or 0)
        if total_pages <= 0 and total > 0 and result_page_size > 0:
            total_pages = math.ceil(total / result_page_size)
        return {
            "items": items,
            "total": total,
            "page": result_data.get("pageNumber", page),
            "page_size": result_page_size,
            "total_pages": total_pages,
        }

    def active_examinations(self) -> list[dict[str, Any]]:
        data = self._request("api/examine/getMyActiveList", {})
        raw_items = data.get("data")
        if raw_items is None:
            return []
        if not isinstance(raw_items, list):
            raise ApiError("M-Team 考核任务返回格式无效")
        return [self._examination_view(item) for item in raw_items if isinstance(item, dict)]

    def get_active_examinations(self) -> list[dict[str, Any]]:
        return self.active_examinations()

    def get_magic_bonus(self) -> dict[str, Any]:
        """Return the raw magic calculation response from M-Team."""

        return self._request("api/tracker/mybonus", {})

    def search_magic_candidates(
        self,
        discount: str,
        page: int = 1,
        page_size: int = 200,
    ) -> dict[str, Any]:
        return self.search(
            "",
            page,
            page_size,
            discount=discount,
            mode="all",
            sort_field="CREATED_DATE",
            sort_direction="DESC",
        )

    def get_user_torrents(self, page: int = 1, page_size: int = 200) -> dict[str, Any]:
        """Return the raw user seeding list used to audit the local formula."""

        user_id = self._current_user_id()
        return self._request(
            "api/member/getUserTorrentList",
            {
                "pageNumber": max(1, int(page)),
                "pageSize": min(200, max(1, int(page_size))),
                "userid": user_id,
                "type": "SEEDING",
            },
        )

    def _mteam_io_member_post(self, endpoint: str, uid: int | str) -> dict[str, Any]:
        member_id = str(uid).strip()
        if not member_id:
            raise ApiError("M-Team 账号查询缺少用户 ID")

        boundary = "----WebKitFormBoundary" + os.urandom(12).hex()
        fields = (
            ("uid", member_id),
            ("_timestamp", str(int(time.time() * 1000))),
        )
        body = (
            "".join(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
                for name, value in fields
            )
            + f"--{boundary}--\r\n"
        )

        self.throttle(self.session.cancellation)
        _status, response_body = self._with_cooldown_retry(lambda: self.session.request_bytes(
            "POST",
            f"https://api.m-team.io/api/{endpoint.lstrip('/')}",
            body=body.encode("utf-8"),
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "x-api-key": self.api_key,
                "Origin": self.web_origin,
                "Referer": f"{self.web_origin}/",
            },
            timeout=15,
        ))
        try:
            response = json.loads(response_body.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            raise ApiError("M-Team 账号接口返回了无法解析的 JSON") from exc
        if not isinstance(response, dict) or str(response.get("message", "")).upper() != "SUCCESS":
            raise ApiError("M-Team 账号接口查询失败")
        return response

    def get_member_profile(self, uid: int | str) -> dict[str, Any]:
        """Fetch the member profile through the M-Team API host."""
        response = self._mteam_io_member_post("member/profile", uid)
        profile = response.get("data")
        if not isinstance(profile, dict):
            raise ApiError("M-Team 账号资料返回格式无效")
        return profile

    def get_member_profile_uid(self, uid: int | str) -> str:
        """Return the UID from the M-Team API host's member profile."""

        profile = self.get_member_profile(uid)
        member_id = profile.get("id") or profile.get("userId") or profile.get("userid")
        if not member_id:
            raise ApiError("M-Team 账号资料缺少用户 ID")
        return str(member_id)

    def get_active_clients(self, uid: int | str) -> list[dict[str, Any]]:
        """Return the current peer clients and their addresses for a member."""

        response = self._mteam_io_member_post("tracker/clientList", uid)
        rows = response.get("data")
        if not isinstance(rows, list):
            raise ApiError("M-Team 活动客户端列表返回格式无效")

        return [
            {
                "agent": str(row.get("agent") or ""),
                "ip": str(row.get("ip") or ""),
                "ipv6": str(row.get("ipv6") or ""),
                "ip_seedbox": self._flag_value(row.get("ipSeedbox")),
                "ipv6_seedbox": self._flag_value(row.get("ipv6Seedbox")),
            }
            for row in rows
            if isinstance(row, dict)
        ]

    @staticmethod
    def _flag_value(value: Any) -> bool:
        if value is None:
            return False
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            value = value.strip().lower()
            if value in {"true", "yes", "y"}:
                return True
        try:
            return float(value) != 0
        except (TypeError, ValueError):
            return False

    def _profile_data(self) -> dict[str, Any]:
        profile = self._request("api/member/profile", {}).get("data")
        if not isinstance(profile, dict):
            raise ApiError("M-Team 账号资料返回格式无效")
        return profile

    def _current_user_id(self) -> int:
        if self._user_id is not None:
            return self._user_id
        profile = self._profile_data()
        raw_user_id = profile.get("id") or profile.get("userId") or profile.get("userid")
        try:
            user_id = int(raw_user_id)
        except (TypeError, ValueError) as exc:
            raise ApiError("M-Team 账号资料缺少用户 ID") from exc
        if user_id <= 0:
            raise ApiError("M-Team 账号资料中的用户 ID 无效")
        self._user_id = user_id
        return user_id

    def account_info(self) -> dict[str, Any]:
        profile = self._profile_data()
        member_count = profile.get("memberCount")
        if not isinstance(member_count, dict):
            raise ApiError("M-Team 账号统计返回格式无效")

        peer_status = self._request("api/tracker/myPeerStatus", {}).get("data")
        if not isinstance(peer_status, dict):
            raise ApiError("M-Team 当前活动返回格式无效")

        member_id = profile.get("id") or profile.get("userId") or profile.get("userid")
        profile_uid: str | None = None
        extended_profile: dict[str, Any] = {}
        active_clients: list[dict[str, Any]] | None = None
        if member_id:
            try:
                extended_profile = self.get_member_profile(member_id)
                extended_uid = (
                    extended_profile.get("id")
                    or extended_profile.get("userId")
                    or extended_profile.get("userid")
                )
                profile_uid = str(extended_uid) if extended_uid else None
            except Exception:
                profile_uid = None
            try:
                active_clients = self.get_active_clients(profile_uid or member_id)
            except Exception:
                # Optional endpoints should not hide basic metrics when unavailable.
                active_clients = None

        uploaded = self._number_value(member_count, "uploaded")
        downloaded = self._number_value(member_count, "downloaded")
        share_rate = member_count.get("shareRate")
        if downloaded == 0 and uploaded is not None and uploaded > 0:
            share_rate = "inf"
        elif share_rate is not None:
            share_rate = str(share_rate)

        result = {
            "username": str(profile.get("username") or ""),
            "uid": str(profile_uid or member_id or ""),
            "bonus": self._number_value(member_count, "bonus"),
            "share_rate": share_rate,
            "uploaded": uploaded,
            "downloaded": downloaded,
            "uploading": self._number_value(peer_status, "seeder", "seeders", "uploading"),
            "downloading": self._number_value(peer_status, "leecher", "leechers", "downloading"),
        }
        if active_clients is not None:
            result["active_clients"] = active_clients
        return result

    def get_account_status(self) -> dict[str, Any]:
        return self.account_info()

    def torrent_candidate(self, torrent_id: str, details: dict[str, Any]) -> TorrentCandidate:
        return self.normalize_torrent(torrent_id, details)

    @staticmethod
    def normalize_torrent(torrent_id: str, details: dict[str, Any], *, now=None) -> TorrentCandidate:
        from ..brushing.rss import parse_datetime
        from datetime import datetime, timezone

        status = details.get("status") if isinstance(details.get("status"), dict) else {}
        reported_discount = str(status.get("discount") or details.get("discount") or "").upper()
        reported_multipliers = DISCOUNT_MULTIPLIERS.get(reported_discount, (None, None))
        def number(key):
            raw = status.get(key, details.get(key))
            if raw is None or raw == "":
                return None
            try:
                return max(0, int(raw))
            except (TypeError, ValueError):
                return None
        reported_end = status.get("discountEndTime", details.get("discountEndTime"))
        discount_end = parse_datetime(reported_end)
        # M-Team's level-1 topping grants free download independently of the
        # ordinary discount. Its deadline is reported as toppingEndTime, while
        # discountEndTime may be null even for a time-limited free torrent.
        topping_free = str(status.get("toppingLevel") or "") == "1"
        topping_end = parse_datetime(status.get("toppingEndTime")) if topping_free else None
        # Site-wide/category events are independent of the torrent's own
        # discount. The API attaches the applicable promotionRule to status.
        rule = status.get("promotionRule")
        rule = rule if isinstance(rule, dict) else {}
        rule_discount = str(rule.get("discount") or "").upper()
        rule_multipliers = DISCOUNT_MULTIPLIERS.get(rule_discount, (None, None))
        rule_start, rule_end = parse_datetime(rule.get("startTime")), parse_datetime(rule.get("endTime"))
        observed = parse_datetime(now) if now is not None else datetime.now(timezone.utc)
        def scope_ids(value):
            if isinstance(value, dict):
                value = value.get("id")
            if isinstance(value, (list, tuple)):
                return set().union(*(scope_ids(item) for item in value))
            return {str(value)} if value is not None else set()
        scope_matches = all(
            not rule.get(key) or bool(scope_ids(rule[key]) & scope_ids(details.get(field)))
            for key, field in (("categories", "category"), ("teams", "team"))
        )
        rule_free = (rule_multipliers[0] == 0 and rule.get("enabled") is not False and scope_matches
                     and (not rule.get("startTime") or rule_start is not None)
                     and (not rule.get("endTime") or rule_end is not None)
                     and (rule_start is None or rule_start <= observed)
                     and (rule_end is None or observed < rule_end))
        reported_free = reported_multipliers[0] == 0
        discount = (
            "_2X_FREE" if max(reported_multipliers[1] or 1, rule_multipliers[1] if rule_free else 1) == 2 else "FREE"
        ) if topping_free or rule_free else reported_discount
        multipliers = DISCOUNT_MULTIPLIERS.get(discount, reported_multipliers)
        free_deadlines = [
            end for end in (discount_end if reported_free else None, topping_end, rule_end if rule_free else None) if end
        ]
        if reported_free and (status.get("discountUnlimited") is True or status.get("discountPermanent") is True):
            end, expiry = "", "unlimited"
        elif free_deadlines:
            end = max(free_deadlines).isoformat()
            expiry = "expires_at"
        elif reported_free and reported_end is None and not topping_free and (
            "discountEndTime" in status or "discountEndTime" in details
        ) and status.get("promotionRule") is None and status.get("mallSingleFree") is None:
            # An explicit null for an ordinary free discount has no deadline.
            end, expiry = "", "unlimited"
        elif discount_end and not topping_free:
            end, expiry = discount_end.isoformat(), "expires_at"
        else:
            end, expiry = str(reported_end or ""), "unknown"
        return TorrentCandidate(
            torrent_id=str(torrent_id), name=str(details.get("smallDescr") or details.get("name") or "未知名称"),
            size_bytes=number("size"), discount=discount,
            download_multiplier=multipliers[0], upload_multiplier=multipliers[1],
            seeders=number("seeders"), leechers=number("leechers"),
            published_at=str(details.get("createdDate") or details.get("publishDate") or ""),
            discount_end_at=end, discount_end_status=expiry,
            raw={"reported_discount": reported_discount,
                 "promotion_source": "promotionRule" if rule_free else "topping" if topping_free else "discount",
                 "promotion_rule_end": rule_end.isoformat() if rule_free and rule_end else ""},
        )

    @staticmethod
    def discount_multipliers(discount: Any) -> tuple[float, float]:
        return DISCOUNT_MULTIPLIERS.get(str(discount or "").upper(), (1.0, 1.0))

    @staticmethod
    def _examination_view(item: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": str(item.get("id", "")),
            "title": str(item.get("title") or "新手考核"),
            "description": str(item.get("descr") or item.get("description") or ""),
            "status": str(item.get("status") or ""),
            "created_at": str(item.get("createdDate") or item.get("created_at") or ""),
            "start_at": str(item.get("startDate") or item.get("start_at") or ""),
            "end_at": str(item.get("endDate") or item.get("end_at") or ""),
            "upload_target": MTeamsDriver._number_value(item, "uploadTarget", "upload_target"),
            "download_target": MTeamsDriver._number_value(
                item, "downloadTarget", "download_target"
            ),
            "bonus_target": MTeamsDriver._number_value(item, "bonusTarget", "bonus_target"),
            "uploaded": MTeamsDriver._number_value(item, "uploaed", "uploaded", "upload"),
            "downloaded": MTeamsDriver._number_value(item, "downloaed", "downloaded", "download"),
            "bonuses": MTeamsDriver._number_value(item, "bonuses", "bonus"),
        }

    @staticmethod
    def _number_value(item: dict[str, Any], *keys: str) -> int | float | None:
        for key in keys:
            value = item.get(key)
            if value is None or value == "":
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            return int(number) if number.is_integer() else number
        return None

    @staticmethod
    def _int_value(item: dict[str, Any], *keys: str) -> int:
        value = MTeamsDriver._number_value(item, *keys)
        return int(value or 0)

    @staticmethod
    def test_rss(url: str) -> dict[str, Any]:
        if not url.strip():
            raise WebAppError("请先填写 RSS 地址")
        session = UrlSession()
        try:
            _status, body = session.request("GET", url.strip(), timeout=30)
        except ApiError as exc:
            MTeamsDriver._mark_transport_cooldown(exc)
            raise
        try:
            root = ET.fromstring(body)
        except ET.ParseError as exc:
            raise ApiError("RSS 返回内容不是有效 XML") from exc
        count = len(root.findall(".//item"))
        return {"message": "RSS 读取成功", "items": count}


# Compatibility name used by the existing web layer and tests.
MTeamClient = MTeamsDriver
