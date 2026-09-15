#!/usr/bin/env bash
set -u

# 在同一个循环中依次执行空间回收、错误任务恢复和 M-Team 刷流。

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BRUSH_SCRIPT="$PROJECT_ROOT/start_brush.sh"
RECLAIMER_SCRIPT="$PROJECT_ROOT/qbittorrent/qbittorrent_space_reclaimer.py"
AUTOSTART_SCRIPT="$PROJECT_ROOT/qbittorrent/qbit_error_autostart.py"

# 外层循环默认保持原 loop_brush.sh 的 120 秒间隔。
SLEEP_INTERVAL=120
RUN_ONCE=false

# 空间回收默认值。路径和阈值采用本次整合指定的参数。
RECLAIMER_PATH="/media/ST2000/"
MIN_FREE_PERCENT="15"
INACTIVE_HOURS="4"
RECLAIMER_INTERVAL_HOURS="0.1"
DRY_RUN=false

# 两个 qBittorrent 辅助功能共用同一套连接参数。
QBIT_URL_VALUE="${QBIT_URL:-http://127.0.0.1:8080}"
QBIT_USERNAME_VALUE="${QBIT_USERNAME:-}"
QBIT_PASSWORD_VALUE="${QBIT_PASSWORD:-}"
QBIT_API_KEY_VALUE="${QBIT_API_KEY:-}"

usage() {
  cat <<'EOF'
用法:
  ./loop_brush.sh [选项]

循环选项（同时保留 qbit_error_autostart.py 的原参数语义）:
  --interval SECONDS          每轮间隔秒数（默认: 120）
  --once                      只执行一轮后退出

自动删除/空间回收选项:
  --path PATH                 需要监控的磁盘路径
                              （默认: /media/ST2000/）
  --min-free-percent PERCENT  可用空间低于或等于此百分比时清理（默认: 15）
  --inactive-hours HOURS      只删除超过此时长无传输的已完成刷流任务（默认: 4）
  --interval-hours HOURS      保留的原参数；单次模式下由外层 --interval 统一调度
  --dry-run                   只显示会删除的任务，不实际删除

qBittorrent 连接选项（两个辅助功能共用）:
  --url URL                   WebUI 地址（默认: http://127.0.0.1:18080）
  --username USERNAME         WebUI 用户名（默认读取 QBIT_USERNAME）
  --password PASSWORD         WebUI 密码（默认读取 QBIT_PASSWORD，未设置则为空）
  --api-key API_KEY           错误任务恢复功能使用的 API Key

其他:
  -h, --help                  显示帮助

示例:
  ./loop_brush.sh --path /media/ST2000/ --min-free-percent 15
  ./loop_brush.sh --interval 60 --username "$QBIT_USERNAME" --password "$QBIT_PASSWORD"
  ./loop_brush.sh --once --dry-run
EOF
}

require_value() {
  if [[ $# -lt 2 ]]; then
    echo "错误：选项 $1 需要一个值" >&2
    usage >&2
    exit 2
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --interval)
      require_value "$@"
      SLEEP_INTERVAL="$2"
      shift 2
      ;;
    --once)
      RUN_ONCE=true
      shift
      ;;
    --path)
      require_value "$@"
      RECLAIMER_PATH="$2"
      shift 2
      ;;
    --min-free-percent)
      require_value "$@"
      MIN_FREE_PERCENT="$2"
      shift 2
      ;;
    --inactive-hours)
      require_value "$@"
      INACTIVE_HOURS="$2"
      shift 2
      ;;
    --interval-hours)
      require_value "$@"
      RECLAIMER_INTERVAL_HOURS="$2"
      shift 2
      ;;
    --url)
      require_value "$@"
      QBIT_URL_VALUE="$2"
      shift 2
      ;;
    --username)
      require_value "$@"
      QBIT_USERNAME_VALUE="$2"
      shift 2
      ;;
    --password)
      require_value "$@"
      QBIT_PASSWORD_VALUE="$2"
      shift 2
      ;;
    --api-key)
      require_value "$@"
      QBIT_API_KEY_VALUE="$2"
      shift 2
      ;;
    --dry-run)
      DRY_RUN=true
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "错误：未知选项 $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ ! "$SLEEP_INTERVAL" =~ ^0*[1-9][0-9]*$ ]]; then
  echo "错误：--interval 必须是大于或等于 1 的整数秒数" >&2
  exit 2
fi
SLEEP_INTERVAL=$((10#$SLEEP_INTERVAL))

if [[ ! -x "$BRUSH_SCRIPT" ]]; then
  echo "错误：无法找到或执行 $BRUSH_SCRIPT" >&2
  exit 1
fi

for helper_script in "$RECLAIMER_SCRIPT" "$AUTOSTART_SCRIPT"; do
  if [[ ! -f "$helper_script" ]]; then
    echo "错误：找不到辅助脚本 $helper_script" >&2
    exit 1
  fi
done

if [[ -n "${PYTHON_BIN:-}" ]]; then
  PYTHON_EXECUTABLE="$PYTHON_BIN"
elif [[ -x "$PROJECT_ROOT/.venv/bin/python" ]]; then
  PYTHON_EXECUTABLE="$PROJECT_ROOT/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PYTHON_EXECUTABLE="$(command -v python3)"
else
  echo "错误：找不到 Python；请设置 PYTHON_BIN 或创建项目 .venv" >&2
  exit 1
fi

RECLAIMER_ARGS=(
  --once
  --path "$RECLAIMER_PATH"
  --min-free-percent "$MIN_FREE_PERCENT"
  --inactive-hours "$INACTIVE_HOURS"
  --interval-hours "$RECLAIMER_INTERVAL_HOURS"
  --url "$QBIT_URL_VALUE"
  --username "$QBIT_USERNAME_VALUE"
  --password "$QBIT_PASSWORD_VALUE"
)
if [[ "$DRY_RUN" == true ]]; then
  RECLAIMER_ARGS+=(--dry-run)
fi

AUTOSTART_ARGS=(
  --once
  --interval "$SLEEP_INTERVAL"
  --url "$QBIT_URL_VALUE"
  --username "$QBIT_USERNAME_VALUE"
  --password "$QBIT_PASSWORD_VALUE"
  --api-key "$QBIT_API_KEY_VALUE"
)

run_step() {
  local label="$1"
  shift

  echo ""
  echo "▶ $label"
  "$@"
  local status=$?
  if [[ $status -ne 0 ]]; then
    echo "⚠️  $label 执行失败（退出码: ${status}）；本轮继续执行后续功能" >&2
  else
    echo "✅ $label 执行完成"
  fi
}

STOP_REQUESTED=false
trap 'STOP_REQUESTED=true' INT TERM

echo "================================"
echo "启动 MTeam 刷流循环脚本"
echo "执行间隔: $SLEEP_INTERVAL 秒 ($((SLEEP_INTERVAL / 60)) 分钟)"
echo "空间监控: ${RECLAIMER_PATH}（最低可用空间: ${MIN_FREE_PERCENT}%）"
if [[ "$DRY_RUN" == true ]]; then
  echo "空间回收: DRY RUN（不会实际删除）"
fi
echo "================================"

iteration=0

while [[ "$STOP_REQUESTED" == false ]]; do
  iteration=$((iteration + 1))
  start_time=$(date '+%Y-%m-%d %H:%M:%S')

  echo ""
  echo "================================================================================"
  echo "[循环 #$iteration] 开始执行时间: $start_time"
  echo "================================================================================"

  # 先腾出空间，再恢复错误任务，最后寻找并添加新种子。
  run_step "检查磁盘空间并自动回收" \
    "$PYTHON_EXECUTABLE" "$RECLAIMER_SCRIPT" "${RECLAIMER_ARGS[@]}"
  if [[ "$STOP_REQUESTED" == true ]]; then
    break
  fi

  run_step "自动恢复 qBittorrent 错误任务" \
    "$PYTHON_EXECUTABLE" "$AUTOSTART_SCRIPT" "${AUTOSTART_ARGS[@]}"
  if [[ "$STOP_REQUESTED" == true ]]; then
    break
  fi

  run_step "执行 MTeam 刷流" bash "$BRUSH_SCRIPT"

  finish_time=$(date '+%Y-%m-%d %H:%M:%S')
  echo ""
  echo "================================================================================"
  echo "✅ 第 #$iteration 轮执行完成"
  echo "完成时间: $finish_time"

  if [[ "$RUN_ONCE" == true || "$STOP_REQUESTED" == true ]]; then
    echo "================================================================================"
    break
  fi

  next_run_timestamp=$(($(date '+%s') + SLEEP_INTERVAL))
  next_run_time=$(date -r "$next_run_timestamp" '+%Y-%m-%d %H:%M:%S' 2>/dev/null || date -d "@$next_run_timestamp" '+%Y-%m-%d %H:%M:%S' 2>/dev/null || echo "$((SLEEP_INTERVAL / 60)) 分钟后")
  echo "等待间隔: $SLEEP_INTERVAL 秒"
  echo "下一次运行: $next_run_time"
  echo "================================================================================"
  echo ""
  echo "⏳ 等待 $SLEEP_INTERVAL 秒后继续执行下一轮..."
  sleep "$SLEEP_INTERVAL" &
  wait $!
done

echo "已停止 MTeam 刷流循环脚本"
