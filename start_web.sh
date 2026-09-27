#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA_PATH="$PROJECT_ROOT/data"
: "${WEB_SETTINGS_PATH:=$DATA_PATH/web_settings.json}"
: "${WEB_BRUSH_DATABASE_PATH:=$(dirname "$WEB_SETTINGS_PATH")/brush_state.sqlite3}"
export WEB_SETTINGS_PATH WEB_BRUSH_DATABASE_PATH
mkdir -p "$DATA_PATH"

if [[ -x "$PROJECT_ROOT/.venv/bin/python" ]]; then
  PYTHON="$PROJECT_ROOT/.venv/bin/python"
else
  PYTHON="$(command -v python3 || true)"
fi

if [[ -z "$PYTHON" ]]; then
  echo "错误：找不到 Python，请先创建项目虚拟环境。" >&2
  exit 1
fi

cd "$PROJECT_ROOT"
exec "$PYTHON" -m webapp serve "$@"
