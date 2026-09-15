#!/usr/bin/env bash
set -euo pipefail

# 启动 MTeam 刷流脚本
# 运行前可直接在终端 export 环境变量，也可在本脚本中填写默认值。

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_PATH="$PROJECT_ROOT/.venv"
PYTHON_BASE="/usr/bin/python3.13"

if [[ ! -d "$VENV_PATH" ]]; then
  if [[ -x "$PYTHON_BASE" ]]; then
    echo "虚拟环境 .venv 不存在，正在使用 $PYTHON_BASE 创建 .venv ..."
    "$PYTHON_BASE" -m venv "$VENV_PATH"
  else
    echo "错误：未找到虚拟环境 .venv，且 $PYTHON_BASE 不可用。"
    echo "请先安装 Python 3，然后重新运行。"
    exit 1
  fi
fi

if [[ ! -x "$VENV_PATH/bin/python" ]]; then
  echo "错误：虚拟环境中的 Python 可执行文件不存在或不可执行。"
  exit 1
fi

source "$VENV_PATH/bin/activate"

# 必要配置：如果外部已经定义，则不会覆盖。
: "${MT_APIKEY:=}"
: "${MT_RSS_URL_BRUSH:=}"
: "${QBIT_HOST:=localhost}"
: "${QBIT_PORT:=18080}"
: "${QBIT_USERNAME:=}"
: "${QBIT_PASSWORD:=}"

export QBIT_SAVE_PATH="/downloads"
export MIN_TORRENT_SIZE_GB="0.1"
export MT_APIKEY
export MT_RSS_URL_BRUSH
export QBIT_HOST
export QBIT_PORT
export QBIT_USERNAME
export QBIT_PASSWORD

# 可选配置。取消注释并根据需求修改值。
# export TG_BOT_TOKEN_MONITOR=""
# export TG_CHAT_ID=""
# export QBIT_TAGS="刷流"
# export QBIT_CATEGORY="刷流"
# export QBIT_SAVE_PATH="/downloads"
# export MT_HOST="https://api.m-team.cc"
# export DATA_FILE_PATH="mteam/brush_data.json"
# export DISK_SPACE_LIMIT_GB="80"
export MAX_TORRENT_SIZE_GB="150"
# export MIN_TORRENT_SIZE_GB="1"
# export SEED_FREE_TIME_HOURS="8"
# export SEED_PUBLISH_BEFORE_HOURS="24"
# export DOWNLOADERS_TO_SEEDERS_RATIO="1.0"
export USE_IPV6_DOWNLOAD="True"
export MAX_UNFINISHED_DOWNLOADS="500"
export API_REQUEST_DELAY_MIN="3"
export API_REQUEST_DELAY_MAX="5"

if [[ -z "$MT_APIKEY" || -z "$MT_RSS_URL_BRUSH" || -z "$QBIT_HOST" || -z "$QBIT_USERNAME" || -z "$QBIT_PASSWORD" ]]; then
  echo "错误：必要环境变量未设置。请设置 MT_APIKEY、MT_RSS_URL_BRUSH、QBIT_HOST、QBIT_USERNAME 和 QBIT_PASSWORD。"
  echo "你可以在脚本里填入默认值，或在运行前 export 这些变量。"
  exit 1
fi

cd "$PROJECT_ROOT"
"$VENV_PATH/bin/python" mteam/brush.py --save_torrent_at "$HOME/downloads/mteam-torrents"
# "$VENV_PATH/bin/python" reannounce.py
