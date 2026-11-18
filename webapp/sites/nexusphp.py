"""NexusPHP pages normalized independently from their upstream implementation.

DOM references (not copied implementation): xiaomlove/nexusphp, GPL-2.0,
commit 4393aea9c039de17dc3900e03c2c4b1199470339, include/functions.php and
public/{torrents,details,userdetails}.php. See tests/fixtures/nexusphp/README.md.
"""

from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from bs4 import BeautifulSoup, NavigableString, Tag

from ..cancellation import CancellationToken
from ..diagnostics import fact_diagnostics
from ..drivers.base import SiteDriver, TorrentCandidate
from ..drivers.browser import BrowserResponse, HeadlessBrowser
from ..drivers.torrent_metadata import torrent_info_hashes
from ..errors import ApiError, WebAppError

_SIZE = re.compile(r"([\d,.]+)\s*([KMGTPE]?i?B)\b", re.I)
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?")
_PROMOTIONS = {
    "free": ("FREE", 0.0, 1.0), "pro_free": ("FREE", 0.0, 1.0),
    "twoupfree": ("FREE_2X", 0.0, 2.0), "pro_free2up": ("FREE_2X", 0.0, 2.0),
    "twoup": ("_2X", 1.0, 2.0), "pro_2up": ("_2X", 1.0, 2.0),
    "halfdown": ("PERCENT_50", 0.5, 1.0), "pro_50pctdown": ("PERCENT_50", 0.5, 1.0),
    "twouphalfdown": ("_2X_PERCENT_50", 0.5, 2.0),
    "pro_50pctdown2up": ("_2X_PERCENT_50", 0.5, 2.0),
    "thirtypercent": ("PERCENT_30", 0.3, 1.0),
    "pro_30pctdown": ("PERCENT_30", 0.3, 1.0),
}


@dataclass
class _SiteThrottle:
    lock: Any = field(default_factory=threading.Lock)
    last_request: float = 0.0


_THROTTLES: dict[str, _SiteThrottle] = {}
_THROTTLES_LOCK = threading.Lock()


class SiteLoginRequired(ApiError):
    def __init__(self):
        super().__init__("NexusPHP 登录已失效，请更新此站点的 Cookie", upstream_status=401)


class SiteChallengeRequired(ApiError):
    def __init__(self):
        super().__init__("NexusPHP 需要人工完成验证，请在浏览器中登录后更新 Cookie")


class SiteRateLimited(ApiError):
    def __init__(self):
        super().__init__("NexusPHP 请求受到限流，请稍后重试", 429, upstream_status=429)


class SiteStructureChanged(ApiError):
    def __init__(self, page: str):
        super().__init__(f"NexusPHP {page}页面结构无法识别，请检查站点适配")


def parse_size(value: str) -> int | None:
    match = _SIZE.search(value)
    if not match:
        return None
    try:
        amount = Decimal(match[1].replace(",", ""))
        unit = match[2].upper().replace("I", "")
        exponent = ("B", "KB", "MB", "GB", "TB", "PB", "EB").index(unit)
        return int(amount * (1024 ** exponent)) if amount >= 0 else None
    except (InvalidOperation, ValueError):
        return None


def _number(value: str) -> int | float | None:
    match = re.search(r"\d[\d,]*(?:\.\d+)?", value)
    if not match:
        return None
    result = float(match[0].replace(",", ""))
    return int(result) if result.is_integer() else result


def _date(value: str, zone: ZoneInfo) -> datetime | None:
    match = _DATE.search(value)
    if not match:
        return None
    try:
        parsed = datetime.fromisoformat(match[0].replace("Z", "+00:00"))
        return (parsed.replace(tzinfo=zone) if parsed.tzinfo is None else parsed).astimezone(timezone.utc)
    except ValueError:
        return None


def _id_from_link(href: str, page: str) -> str | None:
    parts = urlsplit(href)
    if parts.path.rsplit("/", 1)[-1] != page:
        return None
    value = parse_qs(parts.query).get("id", [""])[0].strip()
    return value if value and len(value) <= 128 else None


def _after(node: Tag | None) -> str:
    if node is None:
        return ""
    parts = []
    for sibling in node.next_siblings:
        if isinstance(sibling, Tag) and sibling.name in {"font", "strong", "br"}:
            break
        parts.append(str(sibling) if isinstance(sibling, NavigableString) else sibling.get_text(" ", strip=True))
    return " ".join(parts).strip()


def _labeled(doc: BeautifulSoup, labels: set[str]) -> str:
    for node in doc.select("strong, b, td.rowhead"):
        label = node.get_text(" ", strip=True).strip(" :：\xa0").lower()
        if label not in labels:
            continue
        if node.name == "td":
            sibling = node.find_next_sibling("td")
            return sibling.get_text(" ", strip=True) if sibling else ""
        return _after(node)
    return ""


def _promotion(root: Tag, zone: ZoneInfo) -> tuple[str, float | None, float | None, str, str]:
    """Read only a torrent's own heading; free text in descriptions is not evidence."""
    markers = []
    for node in root.find_all(True):
        for name in node.get("class", []):
            if name.lower() in _PROMOTIONS:
                markers.append((node, _PROMOTIONS[name.lower()]))
    # Conflicting badges are ambiguous; do not silently select the free one.
    known = {marker for _node, marker in markers}
    if len(known) != 1:
        return "", None, None, "", "unknown"
    discount, download, upload = next(iter(known))
    dates = []
    deadline_label = re.compile(r"剩余|剩餘|截止|到期|will\s+end|expires?", re.I)
    for node in root.find_all(True):
        for attribute in ("title", "data-promotion-until", "data-expire-at", "onmouseover"):
            value = node.get(attribute)
            if value:
                surrounding = node.parent.get_text(" ", strip=True) if node.parent else ""
                if attribute == "title" and not deadline_label.search(surrounding):
                    continue
                parsed = _date(str(value), zone)
                if parsed:
                    dates.append(parsed)
    for node in root.find_all(["font", "span"]):
        text = node.get_text(" ", strip=True)
        if deadline_label.search(text) and (direct := _date(text, zone)):
            dates.append(direct)
    if dates:
        return discount, download, upload, min(dates).isoformat(), "expires_at"
    evidence = " ".join(
        " ".join([node.get_text(" ", strip=True), str(node.get("title", ""))])
        for node, _marker in markers
    ).lower()
    if re.search(r"永久(?:免费|免費)|(?:permanent(?:ly)?\s+free)|never\s+expires", evidence):
        return discount, download, upload, "", "unlimited"
    return discount, download, upload, "", "unknown"


class NexusPHPDriver(SiteDriver):
    """Authenticated NexusPHP list, detail and account reads via headless Chromium."""

    def __init__(self, values: dict[str, Any], cancellation: CancellationToken | None = None):
        self.base_url = str(values.get("nexusphp_url") or "").strip().rstrip("/") + "/"
        cookie = str(values.get("nexusphp_cookie") or "").strip()
        if not self.base_url.strip("/") or not cookie:
            raise WebAppError("请先填写 NexusPHP 站点地址和 Cookie")
        try:
            self.zone = ZoneInfo(str(values.get("nexusphp_timezone") or "Asia/Shanghai"))
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise WebAppError("NexusPHP 时区无效；Windows 请确认已安装 tzdata") from exc
        self.cookie_saver = None
        self.login_failure_callback = None
        self.saved_cookie = False
        self.persisted_cookie = ""
        self.original_cookie = cookie
        self.auto_refresh_cookie = bool(values.get("nexusphp_auto_refresh_cookie", True))
        self._session_verified = False
        self.cancellation = cancellation
        self.delay = max(0.0, float(values.get("nexusphp_request_delay_seconds", 3)))
        throttle_key = str(values.get("current_site_id") or self.base_url)
        with _THROTTLES_LOCK:
            self._throttle = _THROTTLES.setdefault(throttle_key, _SiteThrottle())
        list_path = str(values.get("nexusphp_torrents_path") or "torrents.php")
        installation_path = urlsplit(self.base_url).path.rstrip("/")
        if (installation_path and list_path.startswith("/") and not list_path.startswith("//")
                and not list_path.startswith(installation_path + "/")):
            list_path = list_path.lstrip("/")
        self.list_url = self._url(list_path)
        self.browser = HeadlessBrowser(
            self.base_url, cookie, timeout=float(values.get("nexusphp_timeout_seconds", 30)),
            user_agent=str(values.get("common_user_agent") or ""),
            proxy_url=str(values.get("nexusphp_proxy_url") or ""), cancellation=cancellation,
        )
        self._items: dict[str, dict[str, Any]] = {}
        self._details: dict[str, str] = {}
        self._downloads: dict[str, str] = {}

    def _url(self, path: str) -> str:
        result = urljoin(self.base_url, path)
        expected, actual = urlsplit(self.base_url), urlsplit(result)
        def origin(parts):
            return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)
        if origin(actual) != origin(expected) or actual.username is not None:
            raise WebAppError("NexusPHP 列表和下载链接必须属于配置的站点")
        return result

    def _read(self, path: str, *, rendered: bool = True) -> BrowserResponse:
        url = self._url(path)
        while not self._throttle.lock.acquire(timeout=0.1):
            if self.cancellation:
                self.cancellation.raise_if_cancelled()
        try:
            remaining = self.delay - (time.monotonic() - self._throttle.last_request)
            if self.cancellation:
                self.cancellation.wait(max(0, remaining))
            elif remaining > 0:
                time.sleep(remaining)
            self._throttle.last_request = time.monotonic()
        finally:
            self._throttle.lock.release()
        if rendered:
            self._session_verified = False
        response = self.browser.request(url, rendered=rendered)
        self._url(response.url)
        if response.status >= 400:
            self._session_verified = False
        if response.status == 429:
            raise SiteRateLimited()
        if response.status == 401:
            self._login_required()
        if response.status >= 400:
            if rendered:
                self._document(response)
            raise ApiError("NexusPHP 页面请求失败", upstream_status=response.status)
        if urlsplit(response.url).path.rsplit("/", 1)[-1] in {"login.php", "takelogin.php"}:
            self._session_verified = False
            self._login_required()
        if rendered:
            try:
                doc = self._document(response)
                self._session_verified = any(
                    _id_from_link(str(node.get("href", "")), "userdetails.php")
                    for node in doc.select("#info_block a[href]")
                )
            except Exception:
                self._session_verified = False
                raise
        return response

    def _login_required(self) -> None:
        self._session_verified = False
        if self.login_failure_callback:
            try:
                self.login_failure_callback()
            except Exception:
                pass  # A push failure must not replace the authentication error.
        raise SiteLoginRequired()

    def _document(self, response: BrowserResponse) -> BeautifulSoup:
        doc = BeautifulSoup(response.html, "html.parser")
        if doc.select_one("input[type=password], form[action*='takelogin.php']"):
            self._login_required()
        if doc.select_one("#challenge-form, .cf-turnstile, .g-recaptcha, iframe[src*='captcha']"):
            raise SiteChallengeRequired()
        title = doc.title.get_text(" ", strip=True).lower() if doc.title else ""
        if any(text in title for text in ("just a moment", "verify you are human", "安全验证", "人机验证")):
            raise SiteChallengeRequired()
        return doc

    def list_candidates(self) -> list[dict[str, Any]]:
        response = self._read(self.list_url)
        doc = self._document(response)
        table = doc.select_one("table.torrents")
        if table is None:
            text = doc.get_text(" ", strip=True).lower()
            if doc.select_one("#info_block") and any(marker in text for marker in (
                "没有种子", "沒有種子", "nothing found!", "no torrents :(",
            )):
                self._items = {}
                return []
            raise SiteStructureChanged("种子列表")
        rows = [row for row in table.find_all("tr") if row.find_parent("table") is table]
        columns = {}
        if rows:
            for index, cell in enumerate(rows[0].find_all(["td", "th"], recursive=False)):
                for name in ("size", "time", "seeders", "leechers"):
                    if cell.select_one(f"img.{name}, img[alt='{name}']"):
                        columns[name] = index
        items = {}
        for row in rows[1:]:
            links = [(link, _id_from_link(str(link.get("href", "")), "details.php"))
                     for link in row.select("table.torrentname a[href], a[href*='details.php']")]
            link, identifier = next(((link, key) for link, key in links if key), (None, None))
            if not identifier:
                continue
            self._details[identifier] = self._url(urljoin(response.url, str(link["href"])))
            cells = row.find_all(["td", "th"], recursive=False)

            def cell_for(name):
                index = columns.get(name, len(cells))
                return cells[index] if index < len(cells) else None

            size_cell, time_cell = cell_for("size"), cell_for("time")
            published = None
            if time_cell:
                dates = [str(node.get("title", "")) for node in time_cell.select("[title]")]
                dates.append(time_cell.get_text(" ", strip=True))
                published = next((value for text in dates if (value := _date(text, self.zone))), None)
            items[identifier] = {
                "id": identifier, "title": str(link.get("title") or link.get_text(" ", strip=True)),
                "size": parse_size(size_cell.get_text(" ", strip=True)) if size_cell else None,
                "publish_time": published,
            }
        self._items = items
        return list(items.values())

    def get_torrent(self, torrent_id: str) -> TorrentCandidate:
        torrent_id = str(torrent_id)
        response = self._read(self._details.get(torrent_id) or "details.php?" + urlencode({"id": torrent_id}))
        doc = self._document(response)
        heading = doc.select_one("h1#top")
        download = next((link for link in doc.select("a[href]")
                         if _id_from_link(str(link["href"]), "download.php") == torrent_id), None)
        if download is None and heading is not None:
            # Some NexusPHP sites use an opaque authenticated download token.
            # Accept it only on the requested detail page and only when every
            # token link identifies one unique, same-origin download resource.
            detail_id = _id_from_link(response.url, "details.php")
            token_links = []
            for link in doc.select("a[href]"):
                parts = urlsplit(str(link["href"]))
                query = parse_qs(parts.query)
                if parts.path.rsplit("/", 1)[-1] == "download.php" and query.get("downhash"):
                    if query.get("id", [torrent_id])[0] != torrent_id:
                        continue
                    token_links.append((self._url(urljoin(response.url, str(link["href"]))), link))
            if detail_id == torrent_id and len({url for url, _link in token_links}) == 1:
                download = token_links[0][1]
        if heading is None or download is None:
            raise SiteStructureChanged("种子详情")
        self._downloads[torrent_id] = self._url(urljoin(response.url, str(download["href"])))
        title = self._items.get(torrent_id, {}).get("title") or " ".join(
            str(part).strip() for part in heading.contents if isinstance(part, NavigableString)
        ).strip()
        if not title:
            title = download.get_text(" ", strip=True).removesuffix(".torrent")
        size_text = _labeled(doc, {"大小", "size"})
        size = parse_size(size_text)
        if size is None:
            size = self._items.get(torrent_id, {}).get("size")
        peers = doc.select_one("#peercount")
        peer_text = peers.get_text(" ", strip=True) if peers else ""
        seeders = re.search(r"([\d,]+)\s*(?:个做种者|個做種者|seeders?\b)", peer_text, re.I)
        leechers = re.search(r"([\d,]+)\s*(?:个下载者|個下載者|leechers?\b)", peer_text, re.I)
        discount, down, up, end, end_status = _promotion(heading, self.zone)
        raw = {}
        classes = sorted({name.lower() for node in heading.find_all(True)
                          for name in node.get('class', []) if name.lower() in _PROMOTIONS})
        # A verified, valid NexusPHP detail page without promotion badges is
        # normally charged. Conflicting badges and unverified pages stay unknown.
        if down is None and not classes and self._session_verified:
            discount, down, up, end, end_status = "NORMAL", 1.0, 1.0, "", "unknown"
        if down is None:
            raw['promotion_diagnostics'] = fact_diagnostics(
                '缺少免费信息，无法确认种子免费', 'UnknownPromotion', {
                    'adapter': type(self).__name__, 'torrent_id': torrent_id,
                    'detail_path': urlsplit(response.url).path, 'http_status': response.status,
                    'session_verified': self._session_verified,
                    'promotion_scope': 'h1#top', 'recognized_marker_classes': classes,
                    'heading_child_tags': [node.name for node in heading.find_all(True)][:30],
                    'cause': 'conflicting_promotion_markers' if classes else 'no_recognized_promotion_marker',
                    'explanation': ('标题内优惠标记互相冲突，不能确认优惠。' if classes else
                                    '种子标题没有已识别的优惠标记；未将无标记种子推定为普通或免费。'),
                },
            )
        published = self._items.get(torrent_id, {}).get("publish_time")
        if not published:
            row = download.find_parent("tr")
            if row:
                published = _date(row.get_text(" ", strip=True), self.zone)
        return TorrentCandidate(
            torrent_id=torrent_id, name=title, size_bytes=size,
            discount=discount, download_multiplier=down, upload_multiplier=up,
            seeders=int(seeders[1].replace(",", "")) if seeders else None,
            leechers=int(leechers[1].replace(",", "")) if leechers else None,
            published_at=published.isoformat() if published else "",
            discount_end_at=end, discount_end_status=end_status,
            raw=raw,
        )

    def fetch_torrent(self, candidate: TorrentCandidate) -> bytes:
        if candidate.torrent_id not in self._downloads:
            self.get_torrent(candidate.torrent_id)
        response = self._read(self._downloads[candidate.torrent_id], rendered=False)
        if "html" in response.content_type.lower() or response.content.lstrip().startswith(b"<"):
            self._session_verified = False
            self._document(response)
            raise SiteStructureChanged("种子下载")
        if len(response.content) > 16 * 1024 * 1024:
            raise ApiError("NexusPHP 种子文件超过 16 MiB 限制")
        torrent_info_hashes(response.content)
        return response.content

    def get_account_status(self) -> dict[str, Any]:
        response = self._read(self.list_url)
        doc = self._document(response)
        info = doc.select_one("#info_block")
        link = next((node for node in info.select("a[href]")
                     if _id_from_link(str(node["href"]), "userdetails.php")), None) if info else None
        if link is None:
            raise SiteStructureChanged("账号")
        uid = _id_from_link(str(link["href"]), "userdetails.php")
        user = self._document(self._read(urljoin(response.url, str(link["href"]))))
        return self.parse_account_profile(user, info, uid, link.get_text(" ", strip=True))

    def parse_account_profile(self, user, info, uid: str, username: str) -> dict[str, Any]:
        # Query the current user's own profile, never another user linked in a torrent row.
        if not user.select_one("h1"):
            raise SiteStructureChanged("用户详情")
        result: dict[str, Any] = {
            "uid": uid, "username": username,
            "uploaded": parse_size(_labeled(user, {"上传量", "上傳量", "uploaded"})),
            "downloaded": parse_size(_labeled(user, {"下载量", "下載量", "downloaded"})),
            "bonus": _number(_labeled(user, {"魔力值", "karma points", "bonus"})),
            "share_rate": None, "uploading": None, "downloading": None,
        }
        for key, marker in (("uploaded", "color_uploaded"), ("downloaded", "color_downloaded")):
            if result[key] is None:
                result[key] = parse_size(_after(info.select_one(f".{marker}")))
        if result["bonus"] is None:
            result["bonus"] = _number(_after(info.select_one(".color_bonus")))
        ratio = _labeled(user, {"分享率", "share ratio"}) or _after(info.select_one(".color_ratio"))
        result["share_rate"] = "inf" if re.search(r"∞|\binf\b|无限|無限", ratio, re.I) else _number(ratio)
        for key, marker in (("uploading", "arrowup"), ("downloading", "arrowdown")):
            result[key] = _number(_after(info.select_one(f"img.{marker}")))
        if all(result[key] is None for key in ("uploaded", "downloaded", "bonus")):
            raise SiteStructureChanged("账号统计")
        return result

    def test_connection(self) -> dict[str, Any]:
        account = self.get_account_status()
        return {"message": "NexusPHP 无头浏览器连接与登录状态正常", "username": account["username"]}

    def close(self) -> None:
        try:
            if self.auto_refresh_cookie and self._session_verified and callable(self.cookie_saver):
                cookie = self.browser.cookie_header(path=urlsplit(self.base_url).path or "/")
                if cookie and cookie != self.original_cookie:
                    self.saved_cookie = self.cookie_saver(
                        cookie, expected_cookie=self.original_cookie, expected_url=self.base_url
                    )
                    if self.saved_cookie:
                        self.persisted_cookie = cookie
        finally:
            self.browser.close()


@dataclass(frozen=True)
class NexusPHPPolicy:
    site_id: str
    label: str
    adapter_type: str = "nexusphp"
    supports_account: bool = True
    supports_examinations: bool = False
    supports_magic: bool = False
    supports_active_clients: bool = False
    supports_retention: bool = True

    def matches_task(self, task: dict[str, Any], values: dict[str, Any]) -> bool:
        tags = {tag.strip() for tag in str(task.get("tags") or "").split(",")}
        configured = {tag.strip() for tag in str(values.get("brush_tags") or "").split(",") if tag.strip()}
        return bool(tags.intersection(configured))

    def missing_brush_configuration(self, values: dict[str, Any]) -> list[str]:
        return [label for key, label in (("nexusphp_url", "NexusPHP 站点地址"),
                ("nexusphp_cookie", "NexusPHP Cookie")) if not str(values.get(key) or "").strip()]

    def account_configured(self, values: dict[str, Any]) -> bool:
        return not self.missing_brush_configuration(values)

    def account_cache_key(self, values: dict[str, Any]) -> tuple[str, ...]:
        return self.site_id, str(values.get("nexusphp_url") or ""), str(values.get("nexusphp_cookie") or "")

    def brush_rss_url(self, values: dict[str, Any]) -> str:
        return ""

    def parse_brush_rss(self, xml_text: str) -> list[dict[str, Any]]:
        from .generic import parse_generic_rss
        return parse_generic_rss(xml_text)

    def normalize_candidate(self, torrent_id: str, details: TorrentCandidate) -> TorrentCandidate:
        return details

    def discount_is_free(self, discount: str) -> bool | None:
        known = {label: down == 0 for label, down, _up in _PROMOTIONS.values()}
        known.update({"NORMAL": False, "_2X_FREE": True})
        return known.get(str(discount or "").upper())

    def create_discount_refresh(self, runtime: Any):
        from ..brushing.discounts import DiscountRefresh
        return DiscountRefresh(runtime)

    def evaluate_candidate(self, candidate: TorrentCandidate, values: dict[str, Any], now: datetime):
        from ..brushing.rules import evaluate_candidate
        return evaluate_candidate(candidate, values, now)
