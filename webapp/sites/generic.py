"""RSS-only tracker policy and client; no account API is assumed."""

from __future__ import annotations

import hashlib
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit

from ..drivers.base import SiteDriver, TorrentCandidate
from ..drivers.http import UrlSession
from ..errors import ApiError
from .base import CandidateDecision


def _torrent_size(content: bytes) -> int:
    """Read only torrent lengths from bencode, with bounded nesting."""
    def read(pos: int, depth: int = 0) -> tuple[Any, int]:
        if pos >= len(content) or depth > 32:
            raise ValueError("invalid torrent metadata")
        marker = content[pos:pos + 1]
        if marker == b"i":
            end = content.index(b"e", pos + 1)
            return int(content[pos + 1:end]), end + 1
        if marker in {b"l", b"d"}:
            result: Any = [] if marker == b"l" else {}
            pos += 1
            while content[pos:pos + 1] != b"e":
                value, pos = read(pos, depth + 1)
                if marker == b"l":
                    result.append(value)
                else:
                    key = value
                    value, pos = read(pos, depth + 1)
                    result[key] = value
            return result, pos + 1
        colon = content.index(b":", pos)
        length = int(content[pos:colon])
        start = colon + 1
        return content[start:start + length], start + length

    try:
        data, _ = read(0)
        info = data[b"info"]
        if b"files" in info:
            return sum(int(item[b"length"]) for item in info[b"files"])
        return int(info[b"length"])
    except (ValueError, IndexError, KeyError, TypeError) as exc:
        raise ApiError("RSS 种子文件没有有效的大小信息") from exc


def parse_generic_rss(xml_text: str) -> list[dict[str, Any]]:
    from ..brushing.rss import parse_datetime

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ApiError("RSS 内容不是有效 XML") from exc
    items = []
    for entry in root.findall(".//item"):
        enclosure = entry.find("enclosure")
        url = (enclosure.get("url", "") if enclosure is not None else "").strip()
        if not url:
            link = (entry.findtext("link") or "").strip()
            if urlsplit(link).path.lower().endswith(".torrent"):
                url = link
        if urlsplit(url).scheme not in {"http", "https"}:
            continue
        # Prefer the site's identity; rotating passkeys/tokens must not create new IDs.
        guid = (entry.findtext("guid") or "").strip()
        link = (entry.findtext("link") or "").strip()
        identifier = ""
        for reference in (link, guid, url):
            query = parse_qs(urlsplit(reference).query)
            identifier = next((query[key][0] for key in ("id", "torrentid", "torrent_id") if query.get(key)), "")
            if identifier:
                break
        if not identifier:
            reference = guid or link or url
            parsed = urlsplit(reference)
            # URL-shaped GUIDs can also contain credentials; do not retain their query.
            secret_keys = {"passkey", "authkey", "auth", "token", "key", "apikey", "api_key", "signature", "expires"}
            safe_query = urlencode(sorted((key, value) for key, value in parse_qsl(parsed.query)
                                          if key.lower() not in secret_keys))
            stable = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, safe_query, "")) if parsed.scheme else reference
            identifier = "rss-" + hashlib.sha256(stable.encode()).hexdigest()[:24]
        items.append({
            "id": identifier,
            "title": (entry.findtext("title") or "未命名种子").strip(),
            "publish_time": parse_datetime(entry.findtext("pubDate")),
            "size": int(enclosure.get("length", "0") or 0) if enclosure is not None and str(enclosure.get("length", "0") or "0").isdigit() else None,
            "torrent_url": url,
        })
    return items


class GenericRSSClient(SiteDriver):
    def __init__(self, values: dict[str, Any], cancellation=None) -> None:
        self._rss_url = str(values.get("generic_rss_url") or values.get("rss_url") or "").strip()
        self.session = UrlSession(
            bool(values.get("qbit_verify_cert", True)),
            user_agent=str(values.get("common_user_agent") or ""),
            cancellation=cancellation,
        )
        self._items: dict[str, dict[str, Any]] = {}
        self._torrent_bytes: dict[str, bytes] = {}

    def list_candidates(self) -> list[dict[str, Any]]:
        self.get_rss(self._rss_url)
        return [{key: item[key] for key in ("id", "title", "publish_time", "size")} for item in self._items.values()]

    def test_connection(self) -> dict[str, Any]:
        return {"message": "RSS 连接成功", "total": len(self.list_candidates())}

    def get_torrent(self, torrent_id: str) -> TorrentCandidate:
        details = self.detail(torrent_id)
        return TorrentCandidate(torrent_id=str(torrent_id), name=details["name"], size_bytes=details["size"])

    def fetch_torrent(self, candidate: TorrentCandidate) -> bytes:
        return self.download_torrent(self.download_url(candidate.torrent_id))

    def close(self) -> None:
        self._items.clear()
        self._torrent_bytes.clear()

    def get_rss(self, url: str) -> tuple[int, str]:
        response = self.session.request("GET", url, timeout=45)
        self._items = {item["id"]: item for item in parse_generic_rss(response[1])}
        return response

    def detail(self, torrent_id: str) -> dict[str, Any]:
        item = self._items.get(str(torrent_id))
        if item is None:
            raise ApiError("RSS 候选已不在当前订阅中")
        url = item["torrent_url"]
        _, content = self.session.request_bytes("GET", url, timeout=60)
        size = _torrent_size(content)
        if size <= 0:
            raise ApiError("种子大小必须大于零")
        self._torrent_bytes[url] = content
        return {"name": item["title"], "size": size, "torrent_url": url}

    def download_url(self, torrent_id: str) -> str:
        return self._items[str(torrent_id)]["torrent_url"]

    def download_torrent(self, url: str, timeout: int = 60) -> bytes:
        content = self._torrent_bytes.pop(url, None)
        if content is not None:
            return content
        return self.session.request_bytes("GET", url, timeout=timeout)[1]


@dataclass(frozen=True)
class GenericSite:
    site_id: str
    label: str
    adapter_type: str = "generic"
    supports_account: bool = False
    supports_examinations: bool = False
    supports_magic: bool = False
    supports_active_clients: bool = False
    supports_retention: bool = False

    def matches_task(self, task: dict[str, Any], values: dict[str, Any]) -> bool:
        tag = str(values.get("brush_tags") or "").strip()
        return tag in {item.strip() for item in str(task.get("tags") or "").split(",")}

    def missing_brush_configuration(self, values: dict[str, Any]) -> list[str]:
        return [] if str(values.get("generic_rss_url") or "").strip() else ["RSS 地址"]

    def brush_rss_url(self, values: dict[str, Any]) -> str:
        return str(values.get("generic_rss_url") or "").strip()

    def parse_brush_rss(self, xml_text: str) -> list[dict[str, Any]]:
        return parse_generic_rss(xml_text)

    def account_configured(self, values: dict[str, Any]) -> bool:
        return False

    def account_cache_key(self, values: dict[str, Any]) -> tuple[str, ...]:
        return (self.site_id,)

    def normalize_candidate(self, torrent_id: str, details: dict[str, Any]) -> TorrentCandidate:
        return TorrentCandidate(
            torrent_id=str(torrent_id), name=str(details.get("name") or "未命名种子"),
            size_bytes=int(details["size"]) if details.get("size") is not None else None,
        )

    def discount_is_free(self, discount: str) -> bool | None:
        # RSS alone does not establish any promotion. Historical explicit labels
        # can still be interpreted conservatively at the persistence boundary.
        label = str(discount).upper()
        if label in {"FREE", "_2X_FREE", "FREE_2X"}:
            return True
        if label in {"NORMAL", "PERCENT_25", "PERCENT_50", "PERCENT_75"}:
            return False
        return None

    def create_discount_refresh(self, runtime: Any) -> None:
        return None

    def evaluate_candidate(
        self, candidate: TorrentCandidate, values: dict[str, Any], now: datetime
    ) -> CandidateDecision:
        from ..brushing.rules import evaluate_candidate

        return evaluate_candidate(candidate, values, now)
