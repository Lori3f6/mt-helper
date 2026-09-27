#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VERSION="${1:-$(tr -d '[:space:]' < "$PROJECT_ROOT/VERSION")}"
REMOTE_HOST="${REMOTE_HOST:-}"
REMOTE_DIR="${REMOTE_DIR:-}"
if [[ -z "$REMOTE_HOST" || -z "$REMOTE_DIR" ]]; then
  echo "错误：部署前必须设置 REMOTE_HOST 和 REMOTE_DIR。" >&2
  echo "示例：REMOTE_HOST=user@example.com REMOTE_DIR=/opt/mt-helper-web ./deploy_remote.sh" >&2
  exit 2
fi

"$PROJECT_ROOT/build_web_release.sh" "$VERSION"
PACKAGE_NAME="mt-helper-web-$VERSION"
printf -v REMOTE_DIR_QUOTED '%q' "$REMOTE_DIR"
REMOTE_STAGE="$(ssh -- "$REMOTE_HOST" "umask 077; mkdir -p -- $REMOTE_DIR_QUOTED && mktemp -d -- $REMOTE_DIR_QUOTED/.deploy.XXXXXX")"
printf -v REMOTE_ARCHIVE_QUOTED '%q' "$REMOTE_STAGE/release.tar.gz"
ssh -- "$REMOTE_HOST" "umask 077; cat > $REMOTE_ARCHIVE_QUOTED" < "$PROJECT_ROOT/dist/$PACKAGE_NAME.tar.gz"
printf -v REMOTE_ARGS ' %q' "$REMOTE_DIR" "$REMOTE_STAGE" "$PACKAGE_NAME"
ssh -- "$REMOTE_HOST" "bash -s --$REMOTE_ARGS" <<'REMOTE'
set -euo pipefail
remote_dir="$1"
stage="$2"
package="$3"
trap 'rm -rf -- "$stage"' EXIT
remote_dir="$(cd "$remote_dir" && pwd)"
tar -xzf "$stage/release.tar.gz" -C "$stage"
release="$stage/$package"
# Use the incoming maintenance code to back up older releases as well.
cd "$release"
python3 - "$release" "$remote_dir" <<'PY'
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path

release, target = (Path(value).resolve() for value in sys.argv[1:])
os.environ["WEB_SETTINGS_PATH"] = str(target / "data" / "web_settings.json")
os.environ["WEB_BRUSH_DATABASE_PATH"] = str(target / "data" / "brush_state.sqlite3")
from webapp.maintenance import backup_data
from webapp.process_lock import ProcessLease

# Never replace modules while this release's scheduler is still running.
with ProcessLease(os.environ["WEB_BRUSH_DATABASE_PATH"]):
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    backup = backup_data(target / f"data_backup_{stamp}")
    print(f"数据已备份：{backup}")
    for source in release.iterdir():
        if source.name in {"data", "webapp"}:
            continue
        destination = target / source.name
        if source.is_dir():
            shutil.copytree(source, destination, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        else:
            shutil.copy2(source, destination)
    # Keep the previous source for rollback and remove obsolete module files.
    previous = target / f"webapp_previous_{stamp}"
    if (target / "webapp").exists():
        (target / "webapp").rename(previous)
    shutil.copytree(release / "webapp", target / "webapp",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    # Remove retired entry points left by upgrades from older archives. Preserve
    # the exact files for rollback without leaving runnable scripts at old paths.
    retired = target / f"retired_code_{stamp}"
    for relative in ("start_brush.sh", "loop_brush.sh", "mteam/brush.py",
                     "telegram/mt_helper_bak.py", "reannounce.py",
                     "qbittorrent/tasks_cleanup.py", "qbittorrent/run_tasks_cleanup.sh",
                     "telegram/mt_helper.py", "telegram/daily_news_dayu.py",
                     "mteam/rss_monitor.py", "qbittorrent/speeds_set_download.py",
                     "qbittorrent/speeds_set_upload.py", "qbittorrent/speeds_set_manual.py",
                     "qbittorrent/qbit_error_autostart.py",
                     "qbittorrent/qbittorrent_space_reclaimer.py", "requirements.txt"):
        source = target / relative
        if source.is_file() and source.resolve().is_relative_to(target):
            retired.mkdir(mode=0o700, exist_ok=True)
            destination = retired / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            source.rename(destination)
    (target / "start_web.sh").chmod(0o755)
PY
REMOTE

echo "已安装 $VERSION。请安装 requirements-web.txt 中的依赖，再启动 start_web.sh。"
echo "部署要求先停止原服务；脚本不会自动停止或重新启动服务。"
