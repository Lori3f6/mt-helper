#!/usr/bin/env bash
set -euo pipefail

# 启动 qBittorrent 智能清理脚本的 shell 启动脚本
# 该脚本会每分钟执行一次 tasks_cleanup.py，并传入必要环境变量

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PARENT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

# 优先使用上一级目录 M-team-genie-main 的虚拟环境 Python
if [ -x "$PARENT_DIR/venv/bin/python" ]; then
  PYTHON="$PARENT_DIR/venv/bin/python"
elif [ -x "$PARENT_DIR/.venv/bin/python" ]; then
  PYTHON="$PARENT_DIR/.venv/bin/python"
else
  PYTHON="python3"
  echo "[WARN] 未找到上一级目录的虚拟环境，使用系统 python3 作为后备。"
fi

# ========== 必要环境变量 ==========
# 请根据自己的 qBittorrent Web UI 配置修改以下值
export QBIT_HOST="http://localhost"
export QBIT_PORT="58080"
: "${QBIT_USERNAME:=}"
: "${QBIT_PASSWORD:=}"
export QBIT_USERNAME
export QBIT_PASSWORD

# ========== 可选配置 ==========
# 如果 qBittorrent Web UI 使用 HTTPS 且证书无效，请设置为 false
export QBIT_VERIFY_CERT="True"

# 如果希望先测试而不执行实际删除操作，可改为 True
export DRY_RUN="True"

# Telegram 通知配置（可选）
export TG_BOT_TOKEN_MONITOR=""
export TG_CHAT_ID=""

# 任务分类/标签自定义（可选）
export BRUSHING_CATEGORIES="刷流"
export BRUSHING_TAGS="刷流"
# export NON_BRUSHING_CATEGORIES="keep,collection,archive,电影,电视剧,音乐,纪录片,动漫,儿童,其他,成人,音乐视频"
# export NON_BRUSHING_TAGS="personal,archive_manual"
# export FREELEECH_TAGS="freeleech,FL,FreeLeech"

# 监控数据保存路径（相对于本脚本工作目录）
export MONITOR_FILE_PATH="mteam/delete_record_data.json"

# 日志等级，可选: DEBUG, INFO, WARNING, ERROR
export LOG_LEVEL="INFO"

# ========== 运行循环 ==========
cd "$SCRIPT_DIR"

echo "[$(date '+%F %T')] 启动 qBittorrent 清理脚本，工作目录: $SCRIPT_DIR"

echo "按 Ctrl+C 停止。"
while true; do
  echo "[$(date '+%F %T')] 开始执行 tasks_cleanup.py"
  "$PYTHON" "tasks_cleanup.py"
  echo "[$(date '+%F %T')] 执行完成，等待 60 秒后下一次运行。"
  sleep 60
 done
