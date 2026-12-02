#!/usr/bin/env bash
# 统一数据服务平台（门户）一键启动脚本
# 启动后浏览器打开 http://localhost:8080/  （默认账号 admin / Admin@123）
set -e
cd "$(dirname "$0")/.."
export PATH="$PATH:/Users/loganyang/.local/go/bin"
PORT="${PORT:-8080}"
echo "[run_portal] 编译统一数据服务平台 ..."
go build -o bin/service ./service
echo "[run_portal] 启动于端口 $PORT (Ctrl+C 停止)"
PORT=$PORT ./bin/service
