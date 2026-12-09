#!/usr/bin/env bash
# =============================================================================
# 智能运维监控平台 —— 交付包打包脚本
# -----------------------------------------------------------------------------
# 作用：将应用源码（../code，已剔除运行时数据/缓存/容器文件）与部署工具（本目录）
#       打成一个自包含的可分发归档，便于交付与离线运维。
#
# 产物： dist/ops-platform-deploy-<VERSION>.tar.gz
# 解包后： <dir>/ops-deploy/install.sh …… 直接 ./install.sh install 即可。
#
# 说明： 全程不使用 rm -rf，避免误删；app/ 通过 rsync --delete 增量维护。
# =============================================================================
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PKG_NAME="$(basename "$SCRIPT_DIR")"          # ops-deploy
PARENT="$(dirname "$SCRIPT_DIR")"
SRC="$SCRIPT_DIR/../code"
OUT="$PARENT/dist"
VER="$(cat "$SCRIPT_DIR/VERSION" 2>/dev/null | tr -d '[:space:]' | head -1)"
[ -n "$VER" ] || VER="0.0.0"
NAME="ops-platform-deploy-$VER"

echo "[pack] 版本: $VER"

# 1) 将应用源码干净同步进 ops-deploy/app（rsync --delete 自动清理陈旧文件，无需 rm）
APP="$SCRIPT_DIR/app"
mkdir -p "$APP"
if command -v rsync >/dev/null 2>&1; then
  rsync -a --delete \
    --exclude='/data' --exclude='__pycache__' --exclude='*.pyc' --exclude='._*' \
    --exclude='.genie' --exclude='.ops.*' \
    --exclude='docker-compose.yml' --exclude='docker-compose.dataflow.yml' \
    --exclude='Dockerfile' --exclude='.dockerignore' --exclude='DOCKER部署说明.md' \
    "$SRC/" "$APP/"
else
  cp -Rf "$SRC/service" "$SRC/web" "$SRC/server.py" "$SRC/requirements.txt" "$APP/" 2>/dev/null || true
fi
find "$APP" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
echo "[pack] 应用代码已准备: $APP ($(du -sh "$APP" 2>/dev/null | cut -f1))"

# 2) 确保脚本可执行
chmod +x "$SCRIPT_DIR/install.sh" "$SCRIPT_DIR/start.sh" "$SCRIPT_DIR/pack.sh" "$SCRIPT_DIR/scripts/"*.sh 2>/dev/null || true

# 3) 直接从父目录打包（排除版本库/缓存），无需临时目录删除
mkdir -p "$OUT"
rm -f "$OUT/$NAME.tar.gz" 2>/dev/null || true
COPYFILE_DISABLE=1 tar -czf "$OUT/$NAME.tar.gz" -C "$PARENT" \
  --exclude="$PKG_NAME/.git" \
  --exclude='__pycache__' \
  --exclude='*.pyc' \
  --exclude='._*' \
  --exclude='.ops.*' \
  --exclude='.genie' \
  --exclude='.DS_Store' \
  "$PKG_NAME"

echo "[pack] 已生成交付包: $OUT/$NAME.tar.gz ($(du -sh "$OUT/$NAME.tar.gz" 2>/dev/null | cut -f1))"
echo "[pack] 归档内容预览:"
LIST="$OUT/.listing.$$"
tar -tzf "$OUT/$NAME.tar.gz" > "$LIST"
sed 's/^/        /' "$LIST" | head -50 || true
rm -f "$LIST" 2>/dev/null || true
echo "[pack] 完成。交付时请将此 tar.gz 拷贝到目标服务器，解包后执行:"
echo "        tar -xzf $NAME.tar.gz && cd $NAME/ops-deploy && ./install.sh install"
