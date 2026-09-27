"""Supported command entry point; automation commands control the running service."""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

from .errors import WebAppError
from .maintenance import backup_data, runtime_paths
from .version import get_version


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="mt-helper 服务、任务控制与数据维护")
    result.add_argument("--version", action="version", version=get_version())
    result.add_argument("--data-dir", type=Path, help="本地服务与维护命令使用的数据目录")
    result.add_argument(
        "--url",
        default=os.environ.get("MT_HELPER_URL", "http://127.0.0.1:8765"),
        help="正在运行的网页服务地址",
    )
    result.add_argument(
        "--api-key-file", type=Path, help="服务 API key 文件；也可设置 MT_HELPER_API_KEY"
    )
    result.add_argument(
        "--timeout", type=float, default=60, help="网页 API 请求超时秒数（默认 60）"
    )
    commands = result.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="启动唯一的网页与后台调度服务")
    serve.add_argument("--host")
    serve.add_argument("--port", type=int)
    for name in ("brush", "magic"):
        command = commands.add_parser(name, help=f"通过 API 控制 {name} 服务")
        actions = ["status", "start", "stop", "run"] + (["refresh"] if name == "magic" else [])
        command.add_argument("action", choices=actions)
    tasks = commands.add_parser("tasks", help="通过 API 操作下载任务")
    tasks.add_argument("action", choices=["reannounce"])
    tasks.add_argument("hashes", nargs="+")
    backup = commands.add_parser("backup", help="备份设置、认证和 SQLite，可在服务运行时执行")
    backup.add_argument("--destination", type=Path, required=True, help="新的备份目录")
    legacy = commands.add_parser("import-legacy", help="停服后显式导入旧刷流状态")
    legacy.add_argument("--source", type=Path, required=True)
    return result


def control_request(args):
    key = (
        args.api_key_file.read_text(encoding="utf-8").strip()
        if args.api_key_file
        else os.environ.get("MT_HELPER_API_KEY", "").strip()
    )
    action = "trigger" if args.command == "magic" and args.action == "run" else args.action
    endpoint = f"/api/{args.command}/{action}"
    method = "GET" if action == "status" else "POST"
    body = {"hashes": args.hashes} if args.command == "tasks" else {}
    headers = {"Content-Type": "application/json"}
    if key:
        headers["X-API-Key"] = key
    request = urllib.request.Request(
        args.url.rstrip("/") + endpoint,
        method=method,
        headers=headers,
        data=None if method == "GET" else json.dumps(body).encode(),
    )
    try:
        with urllib.request.urlopen(request, timeout=args.timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        try:
            message = json.load(exc).get("error", f"HTTP {exc.code}")
        except (ValueError, AttributeError):
            message = f"HTTP {exc.code}"
        finally:
            exc.close()
        raise WebAppError(str(message), exc.code) from exc
    except TimeoutError as exc:
        raise WebAppError("等待网页服务超时；请先查看任务状态，避免重复提交操作") from exc
    except urllib.error.URLError as exc:
        raise WebAppError("无法连接网页服务，请先运行 start_web.sh，并检查 --url") from exc


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    if not 0 < args.timeout < float("inf"):
        parser().error("--timeout 必须是有限正数")
    if args.data_dir:
        data = args.data_dir.expanduser().resolve()
        os.environ["WEB_SETTINGS_PATH"] = str(data / "web_settings.json")
        os.environ["WEB_BRUSH_DATABASE_PATH"] = str(data / "brush_state.sqlite3")
    try:
        if args.command == "serve":
            from .server import main as serve

            options = []
            if args.host is not None:
                options.extend(["--host", args.host])
            if args.port is not None:
                options.extend(["--port", str(args.port)])
            serve(options)
            return 0
        if args.command == "backup":
            result = {"backup": str(backup_data(args.destination))}
        elif args.command == "import-legacy":
            from .process_lock import ProcessLease
            from .storage.database import Database
            from .storage.legacy import import_legacy_brush_state

            _settings, database = runtime_paths()
            with ProcessLease(database):
                count = import_legacy_brush_state(Database(database), args.source)
            result = {"imported": count}
        else:
            result = control_request(args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (WebAppError, OSError, ValueError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
