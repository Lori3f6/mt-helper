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

PACKAGE_NAME="mt-helper-web-$VERSION"
ARCHIVE_FILE="$PACKAGE_NAME.tar.gz"
LOCAL_ARCHIVE="$PROJECT_ROOT/dist/$ARCHIVE_FILE"

# 1. 每次部署前重新构建部署包，避免重复使用旧压缩包
echo "正在重新构建发布包..."
"$PROJECT_ROOT/build_web_release.sh" "$VERSION"

echo "=== 开始远程安全部署 mt-helper-web v$VERSION ==="
echo "目标主机：$REMOTE_HOST"
echo "目标路径：$REMOTE_DIR"

# 2. 确保远端目标目录存在
ssh "$REMOTE_HOST" "bash -c 'mkdir -p $REMOTE_DIR'"

# 3. 如果远端已存在 data 目录，强制先做时间戳备份
ssh "$REMOTE_HOST" "bash -s" << EOF
  if [ -d "$REMOTE_DIR/data" ]; then
    BACKUP_DIR="$REMOTE_DIR/data_backup_\$(date +%Y%m%d_%H%M%S)"
    echo "正在备份远端已有 data 目录至 \$BACKUP_DIR..."
    cp -Rp "$REMOTE_DIR/data" "\$BACKUP_DIR"
  fi
EOF

# 4. 上传部署包到远端
echo "正在上传 $ARCHIVE_FILE 到远端..."
scp "$LOCAL_ARCHIVE" "$REMOTE_HOST:$REMOTE_DIR/$ARCHIVE_FILE"

# 5. 在远端安全解包（使用 --exclude 保护 data/ 下的所有文件，绝不覆盖已有配置与数据库）
echo "正在远端安全解包安装（已开启 data 目录保护）..."
ssh "$REMOTE_HOST" "bash -s" << EOF
  cd "$REMOTE_DIR" && \
  tar -xzvf "$ARCHIVE_FILE" --strip-components=1 --exclude='data/*' && \
  mkdir -p data && \
  chmod +x start_web.sh
EOF

echo "=========================================="
echo "🎉 部署完成！用户数据已受到全自动保护。"
echo "=========================================="
