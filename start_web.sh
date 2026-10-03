#!/usr/bin/env bash
set -euo pipefail

# Bootstrap prepares Python dependencies and verifies headless Chromium before serving.

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BOOTSTRAP_PYTHON=""
if [[ -n "${MT_HELPER_PYTHON:-}" ]]; then
  PYTHON_CANDIDATES=("$MT_HELPER_PYTHON")
else
  PYTHON_CANDIDATES=(python3 python3.14 python3.13 python3.12 python3.11 python "$PROJECT_ROOT/.venv/bin/python")
fi
for candidate in "${PYTHON_CANDIDATES[@]}"; do
  candidate_path="$(command -v "$candidate" 2>/dev/null || true)"
  if [[ -n "$candidate_path" ]] && "$candidate_path" -I -c 'import sqlite3, ssl, sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
    BOOTSTRAP_PYTHON="$candidate_path"
    break
  fi
done

if [[ -z "$BOOTSTRAP_PYTHON" ]]; then
  echo "错误：需要包含 SSL 和 SQLite 的 Python 3.11+。可用 MT_HELPER_PYTHON=/路径/python 指定解释器。" >&2
  exit 1
fi

exec "$BOOTSTRAP_PYTHON" -I "$PROJECT_ROOT/webapp/bootstrap.py" "$@"
