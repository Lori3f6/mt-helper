#!/usr/bin/env bash
set -euo pipefail

PROJECT_DIR="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

# 只清理 Python 和测试工具生成的缓存，不处理 tmp/ 下的运行时文件。
find "$PROJECT_DIR" -type d \( -name '__pycache__' -o -name '.pytest_cache' \) \
  -prune -exec rm -rf -- {} +

find "$PROJECT_DIR" -type f \( -name '*.pyc' -o -name '*.pyo' \) -delete

printf '测试缓存已清理：%s\n' "$PROJECT_DIR"
