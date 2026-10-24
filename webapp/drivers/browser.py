"""An isolated headless Chromium session owned by one event-loop thread.

Playwright objects never cross threads. Cancellation closes the context on its
own loop instead of cancelling a Playwright coroutine (which is unsupported).
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass
from http.cookies import SimpleCookie
from typing import Any
from urllib.parse import urlsplit

from ..cancellation import CancellationToken, OperationCancelled
from ..errors import ApiError, WebAppError


@dataclass(frozen=True)
class BrowserResponse:
    url: str
    status: int
    content: bytes
    content_type: str = ""

    @property
    def html(self) -> str:
        return self.content.decode("utf-8", errors="replace")


class HeadlessBrowser:
    """One nonpersistent, cookie-isolated browser context per adapter instance."""

    def __init__(
        self, origin: str, cookie: str, *, timeout: float = 30,
        user_agent: str = "", proxy_url: str = "",
        cancellation: CancellationToken | None = None,
    ) -> None:
        parsed = urlsplit(origin)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None:
            raise WebAppError("NexusPHP 站点地址必须是有效的 HTTP/HTTPS 地址")
        self.origin = f"{parsed.scheme}://{parsed.netloc}"
        self.timeout = max(1.0, min(float(timeout), 120.0))
        self.cancellation = cancellation
        self.user_agent = user_agent
        self.proxy_url = proxy_url.strip()
        jar = SimpleCookie()
        try:
            jar.load(cookie)
        except Exception as exc:
            raise WebAppError("NexusPHP Cookie 格式无效，请使用 Cookie 请求头内容") from exc
        if not jar:
            raise WebAppError("请先填写 NexusPHP Cookie")
        self._cookies = [
            {"name": name, "value": value.value, "url": self.origin}
            for name, value in jar.items()
        ]
        self._loop = asyncio.new_event_loop()
        self._ready = threading.Event()
        self._closing = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._playwright = None
        self._browser = None
        self._context = None
        self._page = None
        self._close_task = None
        self._release_lock = None

    def _start_thread(self) -> None:
        if self._thread is not None:
            return

        def run() -> None:
            asyncio.set_event_loop(self._loop)
            self._ready.set()
            self._loop.run_forever()
            self._loop.run_until_complete(self._loop.shutdown_asyncgens())
            self._loop.close()

        self._thread = threading.Thread(target=run, name="nexusphp-browser", daemon=True)
        self._thread.start()
        self._ready.wait()

    async def _open(self) -> None:
        if self._closing.is_set():
            raise OperationCancelled()
        if self._context is not None:
            return
        try:
            from playwright.async_api import async_playwright
        except ImportError as exc:
            raise WebAppError(
                "NexusPHP 需要 Playwright：安装项目依赖后运行 python -m playwright install chromium"
            ) from exc
        self._playwright = await async_playwright().start()
        if self._closing.is_set():
            await self._release()
            raise OperationCancelled()
        try:
            launch_options: dict[str, Any] = {"headless": True}
            if self.proxy_url:
                launch_options["proxy"] = {"server": self.proxy_url}
            self._browser = await self._playwright.chromium.launch(**launch_options)
            if self._closing.is_set():
                await self._release()
                raise OperationCancelled()
            options: dict[str, Any] = {"accept_downloads": False}
            if self.user_agent:
                options["user_agent"] = self.user_agent
            self._context = await self._browser.new_context(**options)
            await self._context.add_cookies(self._cookies)
            self._context.set_default_timeout(self.timeout * 1000)
            self._page = await self._context.new_page()
        except BaseException:
            await self._release()
            raise

    async def _release(self) -> None:
        if self._release_lock is None:
            self._release_lock = asyncio.Lock()
        async with self._release_lock:
            for name in ("_context", "_browser", "_playwright"):
                resource = getattr(self, name)
                setattr(self, name, None)
                if resource is not None:
                    try:
                        await (resource.stop() if name == "_playwright" else resource.close())
                    except Exception:
                        pass
            self._page = None

    def _interrupt(self) -> None:
        self._closing.set()
        if self._loop.is_running():
            def close_on_owner_loop() -> None:
                if self._close_task is None or self._close_task.done():
                    self._close_task = self._loop.create_task(self._release())
            self._loop.call_soon_threadsafe(close_on_owner_loop)

    async def _request(self, url: str, rendered: bool) -> BrowserResponse:
        await self._open()
        if rendered:
            response = await self._page.goto(url, wait_until="domcontentloaded")
            # Normal NexusPHP pages are server rendered; DOMContentLoaded also
            # runs their inline scripts without relying on network-idle polling.
            html = await self._page.content()
            return BrowserResponse(
                self._page.url, response.status if response else 200,
                html.encode("utf-8"), "text/html",
            )
        response = await self._context.request.get(
            url, timeout=self.timeout * 1000, headers={"Referer": self._page.url},
        )
        try:
            return BrowserResponse(
                response.url, response.status, await response.body(),
                response.headers.get("content-type", ""),
            )
        finally:
            await response.dispose()

    def request(self, url: str, *, rendered: bool = True) -> BrowserResponse:
        """Read a page or download with the same authenticated browser context."""
        with self._lock:
            if self.cancellation:
                self.cancellation.raise_if_cancelled()
            if self._closing.is_set():
                raise OperationCancelled()
            self._start_thread()
            if self.cancellation:
                self.cancellation.register(self, self._interrupt)
            try:
                future = asyncio.run_coroutine_threadsafe(self._request(url, rendered), self._loop)
                response = future.result(timeout=self.timeout + 65)
                if self.cancellation:
                    self.cancellation.raise_if_cancelled()
                return response
            except OperationCancelled:
                raise
            except Exception as exc:
                if self.cancellation:
                    self.cancellation.raise_if_cancelled()
                if isinstance(exc, WebAppError):
                    raise
                # Playwright exception messages can include URL query credentials.
                raise ApiError(
                    "NexusPHP 无头浏览器访问失败，请检查网络、Chromium 安装与站点连接"
                ) from None
            finally:
                if self.cancellation:
                    self.cancellation.unregister(self)

    def cookie_header(self, *, path: str = "/") -> str:
        """Export only cookies applicable to this origin, on their owner loop."""
        if not path.startswith("/") or path.startswith("//"):
            raise WebAppError("Cookie 刷新路径必须属于本站")
        with self._lock:
            if self._closing.is_set() or self._context is None or not self._loop.is_running():
                return ""
            async def read():
                return await self._context.cookies([self.origin + path])
            cookies = asyncio.run_coroutine_threadsafe(read(), self._loop).result(timeout=10)
            jar = SimpleCookie()
            for item in sorted(cookies, key=lambda item: len(item.get("path", "/"))):
                jar[item["name"]] = item["value"]
            return "; ".join(item.OutputString() for item in jar.values())

    def close(self) -> None:
        self._interrupt()
        with self._lock:
            if self._thread is None:
                if not self._loop.is_closed():
                    self._loop.close()
                return
            if not self._loop.is_running():
                return
            try:
                asyncio.run_coroutine_threadsafe(self._release(), self._loop).result(timeout=10)
            except Exception:
                pass
            finally:
                self._loop.call_soon_threadsafe(self._loop.stop)
                self._thread.join(timeout=10)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()
