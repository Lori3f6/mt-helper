#!/usr/bin/env python3
"""Automatically force-start errored qBittorrent tasks via the WebUI API."""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import logging
import os
import sys
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, Request, build_opener


# Connection credentials must be supplied through CLI options or environment variables.
DEFAULT_URL = "http://127.0.0.1:18080"
DEFAULT_USERNAME = ""
DEFAULT_PASSWORD = ""
DEFAULT_API_KEY = ""


class QBitClient:
    def __init__(self, base_url: str, username: str, password: str, api_key: str):
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.api_key = api_key
        self.opener = build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def _request(
        self,
        path: str,
        form: dict[str, str] | None = None,
        include_status: bool = False,
    ) -> str | tuple[int, str]:
        headers = {"User-Agent": "qbit-error-autostart/1.0"}
        # qBittorrent's stock WebUI API authenticates with the session cookie.
        # This header also supports WebUI proxies/extensions configured for API keys.
        if self.api_key:
            headers["X-API-Key"] = self.api_key

        data = urlencode(form).encode("utf-8") if form is not None else None
        if data is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"

        request = Request(f"{self.base_url}{path}", data=data, headers=headers)
        try:
            with self.opener.open(request, timeout=20) as response:
                body = response.read().decode("utf-8", errors="replace")
                if include_status:
                    return response.status, body
                return body
        except HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"HTTP {exc.code} on {path}: {body[:300]}") from exc
        except URLError as exc:
            raise RuntimeError(f"Cannot reach qBittorrent WebUI: {exc.reason}") from exc

    def login(self) -> None:
        status, result = self._request(
            "/api/v2/auth/login",
            {"username": self.username, "password": self.password},
            include_status=True,
        )
        result = result.strip()
        # qBittorrent <= 5.1 returns 200 with "Ok."; qBittorrent 5.2 returns
        # HTTP 204 with an empty body after setting the SID cookie.
        if status == 204:
            return
        if status != 200 or result.lower() != "ok.":
            raise RuntimeError(
                f"WebUI login failed (HTTP {status}): {result or 'empty response'}"
            )

    def errored_torrents(self) -> list[dict[str, Any]]:
        response = self._request("/api/v2/torrents/info?filter=errored")
        torrents = json.loads(response)
        if not isinstance(torrents, list):
            raise RuntimeError("Unexpected response from /api/v2/torrents/info")
        return torrents

    def force_start(self, hashes: list[str]) -> None:
        if not hashes:
            return

        joined_hashes = "|".join(hashes)
        # qBittorrent calls its UI action "Force Start"; setting this flag first
        # disables queue limits for the task, then /start ensures it is resumed.
        self._request(
            "/api/v2/torrents/setForceStart",
            {"hashes": joined_hashes, "value": "true"},
        )
        self._request("/api/v2/torrents/start", {"hashes": joined_hashes})


def run_check(client: QBitClient) -> int:
    torrents = client.errored_torrents()
    hashes = [torrent.get("hash", "") for torrent in torrents if torrent.get("hash")]
    if not hashes:
        logging.info("No errored tasks found.")
        return 0

    logging.warning("Force-starting %d errored task(s):", len(hashes))
    for torrent in torrents:
        logging.warning("  %s (%s)", torrent.get("name", "<unnamed>"), torrent.get("state", "unknown"))
    client.force_start(hashes)
    logging.info("Force-start request sent for %d task(s).", len(hashes))
    return len(hashes)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Force-start qBittorrent tasks whose state is errored."
    )
    parser.add_argument(
        "--once", action="store_true", help="Run one check and then exit."
    )
    parser.add_argument(
        "--interval", type=int, default=60, help="Polling interval in seconds (default: 60)."
    )
    parser.add_argument(
        "--url", default=os.getenv("QBIT_URL", DEFAULT_URL), help="qBittorrent WebUI URL."
    )
    parser.add_argument(
        "--username", default=os.getenv("QBIT_USERNAME", DEFAULT_USERNAME), help="WebUI username."
    )
    parser.add_argument(
        "--password", default=os.getenv("QBIT_PASSWORD", DEFAULT_PASSWORD), help="WebUI password."
    )
    parser.add_argument(
        "--api-key", default=os.getenv("QBIT_API_KEY", DEFAULT_API_KEY), help="optional API key."
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.interval < 1:
        raise SystemExit("--interval must be at least 1 second")

    client = QBitClient(
        args.url,
        args.username,
        args.password,
        args.api_key,
    )
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )

    while True:
        try:
            client.login()
            run_check(client)
        except Exception as exc:  # Keep the monitor alive after a transient failure.
            logging.error("Check failed: %s", exc)
            if args.once:
                return 1

        if args.once:
            return 0
        time.sleep(args.interval)


if __name__ == "__main__":
    sys.exit(main())
