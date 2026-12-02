#!/usr/bin/env bash
# =============================================================================
# 智能运维监控平台 —— 一键容器化部署脚本
# -----------------------------------------------------------------------------
# 作用：在本目录（ops-deploy/）构建镜像并拉起服务，开箱即用。
#
# 用法：
#   ./docker-start.sh                  # 构建 + 启动（默认 SQLite 后端）
#   ./docker-start.sh --mysql          # 附带 MySQL 后端（自动叠加 mysql 服务）
#   ./docker-start.sh --port 9090      # 指定宿主机发布端口
#   ./docker-start.sh --no-build      # 不重新构建（使用已有镜像）
#   ./docker-start.sh --down          # 停止并移除容器（数据卷保留）
#   ./docker-start.sh --logs          # 跟踪日志
#   HOST_PORT=9090 OPS_ADMIN_PASSWORD='New@123' ./docker-start.sh
#
# 说明：
#   · 镜像标签取自本目录 VERSION 文件（默认 1.0.0）
#   · 运行配置可放 .env（见 ops.env.example）；也可命令行环境变量注入
#   · 数据持久化在 Docker 命名卷（ops_data / ops_logs / mysql_data），重启不丢
# =============================================================================
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"

# 镜像标签
VERSION="$(cat VERSION 2>/dev/null | tr -d '[:space:]' | head -1)"
[ -n "$VERSION" ] || VERSION="1.0.0"
export VERSION

COMPOSE="docker compose"
MYSQL=0
BUILD="--build"
ACTION="up"
DETACH="-d"
export HOST_PORT="${HOST_PORT:-8080}"

while [ $# -gt 0 ]; do
  case "$1" in
    --mysql)    MYSQL=1; shift;;
    --no-build) BUILD=""; shift;;
    --port)     HOST_PORT="$2"; export HOST_PORT; shift 2;;
    --down)     ACTION="down"; shift;;
    --logs)     ACTION="logs"; shift;;
    -h|--help)  sed -n '2,28p' "${BASH_SOURCE[0]}"; exit 0;;
    *) shift;;
  esac
done

# 组合 compose 文件
FILES="-f docker-compose.yml"
if [ "$MYSQL" = "1" ]; then
  FILES="$FILES -f docker-compose.mysql.yml"
fi

if [ "$ACTION" = "down" ]; then
  echo "[docker-start] 停止并移除容器（数据卷保留）…"
  $COMPOSE $FILES down
  exit 0
fi

if [ "$ACTION" = "logs" ]; then
  $COMPOSE $FILES logs -f
  exit 0
fi

echo "[docker-start] 构建并启动智能运维监控平台 (mysql=$MYSQL, host_port=$HOST_PORT)…"
$COMPOSE $FILES up $DETACH $BUILD

if [ "$DETACH" = "-d" ]; then
  echo "[docker-start] 完成。访问地址： http://localhost:$HOST_PORT/"
  echo "[docker-start] 查看状态： docker compose $FILES ps"
  echo "[docker-start] 查看日志： ./docker-start.sh --logs"
fi
