#!/usr/bin/env bash
# =============================================================================
# 运行 / 演示脚本（DevOps E012）
#
# 一键演示“数据服务层 + 前端大屏 + 可观测”自洽闭环：
#   1) 构建 code/service（纯标准库 Go）
#   2) 后台启动 API 网关（:8080）
#   3) 调用指标 API 自检
#   4) 打开前端大屏 dashboard.html（离线静态示例）
#   5) 运行可观测采集（四指标）
#
# 用法：
#   ./run.sh            # 启动并驻留，Ctrl+C 退出时清理
#   ./run.sh stop       # 停止后台服务
#   ./run.sh observe    # 仅运行可观测采集
# =============================================================================
set -e
cd "$(dirname "$0")/.."            # 切到 code/ 目录
ROOT="$(pwd)"
SVC_DIR="$ROOT/service"
BIN="$ROOT/bin/service"
PID_FILE="/tmp/dp_service.pid"
PORT="${PORT:-8080}"
API_KEY="${API_KEY:-demo-key}"

build() {
  echo "[run] 构建数据服务层（go build ./service）..."
  (cd "$ROOT" && go build -o "$BIN" ./service)
  echo "[run] 构建完成 -> $BIN"
}

start() {
  if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
    echo "[run] 服务已在运行 (pid $(cat "$PID_FILE"))"; return 0
  fi
  [ -x "$BIN" ] || build
  echo "[run] 启动 API 网关 :$PORT ..."
  PORT="$PORT" API_KEY="$API_KEY" "$BIN" >/tmp/dp_service.log 2>&1 &
  echo $! > "$PID_FILE"
  sleep 2
  if kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
    echo "[run] 服务已启动 pid=$(cat "$PID_FILE")"
  else
    echo "[run] 启动失败，日志：" ; cat /tmp/dp_service.log ; exit 1
  fi
}

smoke() {
  echo "[run] 指标 API 自检..."
  curl -fsS "http://localhost:$PORT/api/v1/metrics/alert_top10?apikey=$API_KEY" | head -c 400
  echo
  curl -fsS "http://localhost:$PORT/api/v1/metrics/dept_health?apikey=$API_KEY" | head -c 200
  echo
}

open_web() {
  echo "[run] 打开前端大屏（离线静态示例）：file://$ROOT/web/dashboard.html"
  if command -v open >/dev/null 2>&1; then
    open "$ROOT/web/dashboard.html" || true
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$ROOT/web/dashboard.html" || true
  else
    echo "[run] 请手动打开：$ROOT/web/dashboard.html"
  fi
}

observe() {
  echo "[run] 运行可观测采集（新鲜度/质量/失败率/成本）..."
  bash "$ROOT/ops/observability/collect_metrics.sh"
}

stop() {
  if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
    kill "$(cat "$PID_FILE")" && echo "[run] 已停止服务"
  else
    echo "[run] 未发现运行中的服务"
  fi
  rm -f "$PID_FILE"
}

case "${1:-demo}" in
  demo)
    build; start; smoke; observe; open_web
    echo "[run] 演示已就绪。Ctrl+C 退出；或执行 ./run.sh stop 停止服务。"
    # 前台挂起，捕获退出信号清理
    trap 'stop' INT TERM
    wait "$(cat "$PID_FILE")" 2>/dev/null || true
    ;;
  stop) stop ;;
  observe) observe ;;
  build) build ;;
  start) start ;;
  *) echo "用法: $0 [demo|start|stop|observe|build]"; exit 1 ;;
esac
