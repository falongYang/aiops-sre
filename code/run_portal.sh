#!/usr/bin/env bash
# 智能运维监控平台 - 启动脚本
# 用法：
#   ./run_portal.sh            # 本地直接运行（默认 SQLite 持久化，零依赖）
#   ./run_portal.sh docker     # 通过 Docker Compose 启动（平台 + MySQL + phpMyAdmin）
#   ./run_portal.sh stop       # 停止 Docker 编排
set -e
cd "$(dirname "$0")"

case "${1:-local}" in
  local)
    PORT="${PORT:-8080}"
    echo "正在本地启动智能运维监控平台 (http://localhost:${PORT}/) ..."
    echo "持久化后端: SQLite (data/ops.db)，可在 Docker 模式下切换为 MySQL"
    exec python3 server.py
    ;;
  docker)
    echo "使用 Docker Compose 启动：平台 + MySQL 8 + phpMyAdmin"
    echo "  - 平台:    http://localhost:8080/"
    echo "  - 数据库:  mysql://root:ops123456@localhost:3306/ops"
    echo "  - 控制台:  http://localhost:8081/  (phpMyAdmin)"
    docker compose up -d --build
    ;;
  stop)
    echo "停止 Docker 编排 ..."
    docker compose down
    ;;
  *)
    echo "未知参数: $1 （支持 local | docker | stop）"
    exit 1
    ;;
esac
