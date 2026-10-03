"""Prepare a local virtual environment before launching the source/tar installation.

Invoked directly by start_web.sh; imports only the Python standard library and
does not load application configuration or start workers during preparation.
"""

from __future__ import annotations

import argparse
import fcntl
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENV = ROOT / ".venv"
CACHE = ROOT / ".bootstrap-cache"
REQUIREMENTS = ROOT / "requirements-web.txt"

ENVIRONMENT_PROBE = """
import pathlib, sqlite3, ssl, sys
assert sys.version_info >= (3, 11)
assert sys.prefix != sys.base_prefix
assert pathlib.Path(sys.prefix).resolve() == pathlib.Path(sys.argv[1]).resolve()
"""
DEPENDENCY_PROBE = r"""
import importlib.metadata, pathlib, re, sqlite3, ssl, sys
for line in pathlib.Path(sys.argv[1]).read_text(encoding='utf-8').splitlines():
    line = line.split('#', 1)[0].strip()
    if not line:
        continue
    # Runtime requirements are pinned; reject unsupported syntax explicitly.
    match = re.fullmatch(r'([A-Za-z0-9_.-]+)\s*==\s*([A-Za-z0-9_.+!-]+)', line)
    if not match:
        raise RuntimeError('requirements-web.txt 必须使用 package==version 固定版本')
    assert importlib.metadata.version(match[1]) == match[2], match[1]
import webauthn
"""


BROWSER_PROBE = """
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    page.set_content('<title>bootstrap</title>')
    assert page.title() == 'bootstrap'
    browser.close()
"""



class BootstrapError(Exception):
    """An actionable setup failure, without starting the application."""


def announce(message: str) -> None:
    print(f"[启动] {message}", flush=True)


def child_environment() -> dict[str, str]:
    environment = dict(os.environ)
    for name in ("PYTHONHOME", "PYTHONPATH", "PIP_TARGET", "PIP_PREFIX", "PIP_USER"):
        environment.pop(name, None)
    # Ignore installation destinations from global pip config. Explicit index,
    # proxy and offline-wheel environment settings still work.
    environment["PIP_CONFIG_FILE"] = os.devnull
    environment["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    environment["PIP_REQUIRE_VIRTUALENV"] = "true"
    return environment


def run(command: list[str], *, quiet: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        command,
        cwd=ROOT,
        env=child_environment(),
        text=True,
        stdout=subprocess.PIPE if quiet else None,
        stderr=subprocess.STDOUT if quiet else None,
        check=False,
    )


def probe(python: Path, *arguments: str) -> bool:
    try:
        return run([str(python), "-I", *arguments], quiet=True).returncode == 0
    except OSError:
        return False


@contextmanager
def setup_lock():
    with (ROOT / ".bootstrap.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            announce("另一个启动进程正在初始化环境，等待完成…")
            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def backup_environment() -> None:
    if not VENV.exists() and not VENV.is_symlink():
        return
    destination = ROOT / f".venv.backup-{time.time_ns()}"
    VENV.rename(destination)
    announce(f"原虚拟环境已保留到 {destination.name}")


def valid_zipapp(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path) as archive:
            return "__main__.py" in archive.namelist() and archive.testzip() is None
    except (OSError, zipfile.BadZipFile, RuntimeError):
        return False


def virtualenv_zipapp() -> Path:
    import urllib.request

    CACHE.mkdir(exist_ok=True)
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    destination = CACHE / f"virtualenv-{version}.pyz"
    if valid_zipapp(destination):
        return destination
    url = f"https://bootstrap.pypa.io/virtualenv/{version}/virtualenv.pyz"
    announce("下载 PyPA virtualenv 引导包…")
    last_error = None
    for attempt in range(3):
        try:
            with tempfile.NamedTemporaryFile(dir=CACHE, suffix=".part", delete=False) as output:
                temporary = Path(output.name)
                try:
                    with urllib.request.urlopen(url, timeout=30) as response:
                        if not response.url.startswith("https://"):
                            raise BootstrapError("引导包下载必须使用 HTTPS")
                        shutil.copyfileobj(response, output)
                    output.flush()
                    if not valid_zipapp(temporary):
                        raise BootstrapError("下载的 virtualenv 引导包不完整")
                    temporary.replace(destination)
                finally:
                    temporary.unlink(missing_ok=True)
            return destination
        except (OSError, BootstrapError) as exc:
            last_error = exc
            if attempt < 2:
                announce(f"引导包下载失败，重试 {attempt + 1}/2…")
                time.sleep(2**attempt)
    raise BootstrapError(f"无法下载 virtualenv 引导包，请检查网络或 HTTPS 代理：{last_error}")


def create_environment() -> Path:
    # Use the base interpreter even if start_web.sh itself selected an existing venv.
    python = Path(getattr(sys, "_base_executable", None) or sys.executable).resolve()
    if not probe(python, "-c", "import sqlite3, ssl, sys; assert sys.version_info >= (3, 11)"):
        raise BootstrapError(
            "基础 Python 需为 3.11+，并包含 sqlite3 和 SSL；请检查 MT_HELPER_PYTHON"
        )
    backup_environment()
    announce("创建项目虚拟环境 .venv…")
    result = run([str(python), "-I", "-m", "venv", str(VENV)], quiet=True)
    executable = VENV / "bin" / "python"
    if result.returncode or not probe(executable, "-m", "pip", "--version"):
        announce("标准 venv/ensurepip 不可用，使用 virtualenv 初始化…")
        zipapp = virtualenv_zipapp()
        # This directory was created by this attempt, after preserving any old environment.
        if VENV.is_dir() and not VENV.is_symlink():
            shutil.rmtree(VENV)
        result = run(
            [
                str(python),
                "-I",
                str(zipapp),
                "--no-download",
                "--no-periodic-update",
                "--app-data",
                str(CACHE / "virtualenv"),
                "--python",
                str(python),
                str(VENV),
            ]
        )
        if result.returncode:
            raise BootstrapError("virtualenv 初始化失败，请查看上面的输出后重新运行启动脚本")
    if not probe(executable, "-c", ENVIRONMENT_PROBE, str(VENV)):
        raise BootstrapError("虚拟环境校验失败，请检查 Python 安装和项目目录权限")
    return executable


def dependencies_ready(python: Path) -> bool:
    return probe(python, "-c", DEPENDENCY_PROBE, str(REQUIREMENTS)) and probe(
        python, "-m", "pip", "check"
    )


def prepare_environment() -> Path:
    if not REQUIREMENTS.is_file():
        raise BootstrapError("缺少 requirements-web.txt，请重新获取完整项目或发布包")
    python = VENV / "bin" / "python"
    if VENV.is_symlink() or not probe(python, "-c", ENVIRONMENT_PROBE, str(VENV)):
        python = create_environment()
    if not probe(python, "-m", "pip", "--version"):
        announce("补齐虚拟环境的 pip…")
        if run([str(python), "-I", "-m", "ensurepip", "--upgrade"]).returncode:
            python = create_environment()
    if dependencies_ready(python):
        announce("虚拟环境和依赖已就绪，跳过安装")
        return python
    announce("安装项目依赖…")
    install = [
        str(python),
        "-I",
        "-m",
        "pip",
        "--require-virtualenv",
        "install",
        "--no-user",
        "--no-input",
        "--retries",
        "3",
        "--timeout",
        "30",
        "-r",
        str(REQUIREMENTS),
    ]
    if run(install).returncode:
        raise BootstrapError("依赖安装失败，请检查网络或 PIP_INDEX_URL，然后重新运行启动脚本")
    if not dependencies_ready(python):
        announce("依赖文件或版本异常，重新安装依赖…")
        if run([*install, "--force-reinstall"]).returncode or not dependencies_ready(python):
            run([str(python), "-I", "-m", "pip", "check"])
            raise BootstrapError("依赖校验未通过，请根据安装输出修复后重新启动")
    announce("依赖安装完成")
    return python


def enable_browser_libraries(directory: Path) -> None:
    if sys.platform != "linux" or not directory.is_dir():
        return
    paths = sorted({str(path.parent) for path in directory.rglob("*.so*")
                    if path.is_file()})
    if not paths:
        return
    existing = os.environ.get("LD_LIBRARY_PATH", "").split(os.pathsep)
    os.environ["LD_LIBRARY_PATH"] = os.pathsep.join(dict.fromkeys(paths + [p for p in existing if p]))


def prepare_user_browser_libraries(python: Path, directory: Path) -> None:
    if not shutil.which("apt-get") or not shutil.which("dpkg-deb"):
        raise BootstrapError(
            "Chromium 缺少系统依赖。请管理员运行 .venv/bin/python -m playwright install-deps chromium；"
            "无 sudo 自动补齐目前仅支持 Debian/Ubuntu。"
        )
    result = run([str(python), "-I", "-m", "playwright", "install-deps", "--dry-run", "chromium"], quiet=True)
    # Playwright reports the distro-specific missing package names. Only accept
    # package lines, never execute the diagnostic output as a shell command.
    packages = [line.strip() for line in (result.stdout or "").splitlines()
                if line.startswith("  ") and re.fullmatch(r"[a-z0-9][a-z0-9+.-]*", line.strip())]
    if not packages:
        raise BootstrapError("无法确定 Chromium 缺少的依赖，请管理员运行 playwright install-deps chromium")
    announce("没有免密 sudo，下载 Chromium 依赖到项目缓存（不修改系统）…")
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="browser-packages-", dir=CACHE) as temporary:
        result = subprocess.run(
            ["apt-get", "download", *packages], cwd=temporary, env=child_environment(), check=False,
        )
        if result.returncode:
            raise BootstrapError("浏览器系统依赖下载失败，请检查 apt 软件源或由管理员安装依赖")
        archives = sorted(Path(temporary).glob("*.deb"))
        if not archives:
            raise BootstrapError("未下载到浏览器依赖包")
        for archive in archives:
            if run(["dpkg-deb", "--extract", str(archive), str(directory)]).returncode:
                raise BootstrapError("浏览器依赖包解压失败")
    enable_browser_libraries(directory)


def prepare_browser(python: Path) -> None:
    libraries = CACHE / "browser-system"
    enable_browser_libraries(libraries)
    if probe(python, "-c", BROWSER_PROBE):
        announce("无头 Chromium 已就绪，跳过依赖安装")
        return
    # Install also repairs a partially missing browser cache; intact downloads
    # are reused by Playwright before diagnosing system libraries.
    announce("安装或补齐 Playwright Chromium…")
    if run([str(python), "-I", "-m", "playwright", "install", "chromium"]).returncode:
        raise BootstrapError("Chromium 安装失败，请检查网络或 PLAYWRIGHT_DOWNLOAD_HOST")
    if probe(python, "-c", BROWSER_PROBE):
        announce("无头 Chromium 已就绪")
        return
    if sys.platform == "linux":
        privileged = os.geteuid() == 0
        sudo = shutil.which("sudo")
        if not privileged and sudo:
            privileged = run([sudo, "-n", "true"], quiet=True).returncode == 0
        if privileged:
            announce("安装 Chromium 系统依赖…")
            command = [str(python), "-I", "-m", "playwright", "install-deps", "chromium"]
            if os.geteuid() != 0:
                command = [sudo, "-n", *command]
            if run(command).returncode:
                raise BootstrapError("Chromium 系统依赖安装失败，请检查软件源")
        else:
            prepare_user_browser_libraries(python, libraries)
    result = run([str(python), "-I", "-c", BROWSER_PROBE], quiet=True)
    if result.returncode:
        raise BootstrapError("无头 Chromium 启动校验失败：\n" + (result.stdout or "")[-3000:])
    announce("无头 Chromium 和系统依赖已就绪")


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(
        description="自动准备 .venv、Python 依赖与无头 Chromium，并启动网页服务。首次运行需要联网。",
        epilog="服务参数直接透传，例如 --host 127.0.0.1 --port 8765。需要 Python 3.11+。",
        allow_abbrev=False,
    )
    parser.add_argument("--prepare-only", action="store_true", help="只初始化 Python 与浏览器环境，不启动服务")
    parser.add_argument("--skip-browser", action="store_true", help="跳过浏览器准备（仅用于不使用 NexusPHP/KamePT 的部署）")
    options, server_arguments = parser.parse_known_args(arguments)
    try:
        with setup_lock():
            python = prepare_environment()
            if not options.skip_browser:
                prepare_browser(python)
        if options.prepare_only:
            announce("初始化完成，可运行 ./start_web.sh 启动服务")
            return 0
        environment = dict(os.environ)
        environment.pop("PYTHONHOME", None)
        environment.pop("PYTHONPATH", None)
        environment["VIRTUAL_ENV"] = str(VENV)
        environment["PATH"] = str(VENV / "bin") + os.pathsep + environment.get("PATH", "")
        data = ROOT / "data"
        settings = environment.get("WEB_SETTINGS_PATH") or str(data / "web_settings.json")
        environment["WEB_SETTINGS_PATH"] = settings
        environment["WEB_BRUSH_DATABASE_PATH"] = environment.get("WEB_BRUSH_DATABASE_PATH") or str(
            Path(settings).parent / "brush_state.sqlite3"
        )
        os.chdir(ROOT)
        data.mkdir(exist_ok=True)
        announce("启动网页服务…")
        os.execve(
            str(python), [str(python), "-m", "webapp", "serve", *server_arguments], environment
        )
    except (BootstrapError, OSError) as exc:
        print(f"启动失败：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n初始化已取消。", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
