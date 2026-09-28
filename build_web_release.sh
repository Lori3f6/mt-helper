#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VERSION="${1:-$(tr -d '[:space:]' < "$PROJECT_ROOT/VERSION")}"

if [[ ! "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+([.-][0-9A-Za-z.-]+)?$ ]]; then
  echo "错误：版本号格式不正确：$VERSION" >&2
  exit 2
fi

PACKAGE_NAME="mt-helper-web-$VERSION"
DIST_PATH="$PROJECT_ROOT/dist"
STAGE_PATH="$(mktemp -d "${TMPDIR:-/tmp}/mt-helper-web-release.XXXXXX")"
PACKAGE_PATH="$STAGE_PATH/$PACKAGE_NAME"

cleanup() {
  rm -rf "$STAGE_PATH"
}
trap cleanup EXIT

mkdir -p "$PACKAGE_PATH/data" "$PACKAGE_PATH/docs" "$DIST_PATH"
cp -R "$PROJECT_ROOT/webapp" "$PACKAGE_PATH/webapp"
cp "$PROJECT_ROOT/start_web.sh" "$PROJECT_ROOT/README_WEB.md" \
  "$PROJECT_ROOT/requirements-web.txt" "$PROJECT_ROOT/pyproject.toml" \
  "$PROJECT_ROOT/README.md" "$PROJECT_ROOT/CHANGELOG.md" \
  "$PROJECT_ROOT/PROJECT_COMPONENTS.md" "$PROJECT_ROOT/MIGRATION.md" \
  "$PROJECT_ROOT/DEPLOYMENT.md" "$PROJECT_ROOT/MILESTONES.md" \
  "$PROJECT_ROOT/Dockerfile" "$PROJECT_ROOT/docker-compose.yml" "$PACKAGE_PATH/"
cp "$PROJECT_ROOT/docs/SPACE_ACCOUNTING.md" "$PACKAGE_PATH/docs/"
printf '%s\n' "$VERSION" > "$PACKAGE_PATH/VERSION"
cp "$PROJECT_ROOT/Dockerfile" "$PROJECT_ROOT/docker-compose.yml" "$PROJECT_ROOT/deploy_remote.sh" "$DIST_PATH/"
touch "$PACKAGE_PATH/data/.gitkeep"

find "$PACKAGE_PATH/webapp" -type d -name __pycache__ -prune -exec rm -rf {} +
find "$PACKAGE_PATH/webapp" -type f \( -name '*.pyc' -o -name '*.pyo' \) -delete

ARCHIVE_PATH="$DIST_PATH/$PACKAGE_NAME.tar.gz"
CHECKSUM_PATH="$ARCHIVE_PATH.sha256"
rm -f "$ARCHIVE_PATH" "$CHECKSUM_PATH"
tar -C "$STAGE_PATH" -czf "$ARCHIVE_PATH" "$PACKAGE_NAME"
(cd "$DIST_PATH" && sha256sum "$(basename "$ARCHIVE_PATH")" > "$(basename "$CHECKSUM_PATH")")

echo "已生成：$ARCHIVE_PATH"
echo "校验文件：$CHECKSUM_PATH"
