#!/usr/bin/env bash
# =============================================================================
# 端到端集成演示（DevOps E012 · 项目经理 P002 验收用）
#
# 打通：实时通道(WP-03) → Gold(alert_top10) → 数据服务层(WP-06) → 大屏(E011)
#   1) 运行实时通道，产出 Gold 聚合 gold_alert_top10.json
#   2) 构建并启动 API 网关，Gold 数据源指向实时输出文件
#   3) 调用指标 API 验证实时数据已贯通（含缓存 HIT 演示）
#   4) 给出大屏接入方式与可观测采集入口
#
# 用法：
#   ./run_e2e.sh            # 跑通端到端并打印验证结果，最后驻留服务
#   ./run_e2e.sh stop       # 停止后台服务
# =============================================================================
set -e
cd "$(dirname "$0")/.."            # 切到 code/ 目录
ROOT="$(pwd)"
BIN="$ROOT/bin/service"
PID_FILE="/tmp/dp_e2e.pid"
PORT="${PORT:-8081}"
API_KEY="${API_KEY:-demo-key}"
PYTHON="${PYTHON:-python3}"
GOLD_FILE="$ROOT/realtime/gold_alert_top10.json"

build() {
  echo "[e2e] 构建数据服务层（go build ./service）..."
  (cd "$ROOT" && go build -o "$BIN" ./service)
  echo "[e2e] 构建完成 -> $BIN"
}

run_realtime() {
  echo "[e2e] 运行实时通道（WP-03）产出 Gold 聚合..."
  (cd "$ROOT/realtime" && "$PYTHON" realtime_pipeline.py >/dev/null 2>&1)
  if [ -f "$GOLD_FILE" ]; then
    echo "[e2e] Gold 输出: $GOLD_FILE ($(wc -c < "$GOLD_FILE") bytes)"
  else
    echo "[e2e] 错误：实时通道未产出 Gold 文件"; exit 1
  fi
}

start() {
  [ -x "$BIN" ] || build
  if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
    echo "[e2e] 服务已在运行 (pid $(cat "$PID_FILE"))"; return 0
  fi
  echo "[e2e] 启动 API 网关 :$PORT，Gold 数据源=实时文件..."
  PORT="$PORT" API_KEY="$API_KEY" GOLD_SOURCE="file:$GOLD_FILE" PERIOD="2026-10" \
    "$BIN" >/tmp/dp_e2e.log 2>&1 &
  echo $! > "$PID_FILE"
  sleep 2
  if kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
    echo "[e2e] 服务已启动 pid=$(cat "$PID_FILE")"
  else
    echo "[e2e] 启动失败，日志:"; cat /tmp/dp_e2e.log; exit 1
  fi
}

verify() {
  echo "[e2e] 验证 ①：指标 API（应返回实时 Gold 的按系统聚合）"
  curl -fsS "http://localhost:$PORT/api/v1/metrics/alert_top10?apikey=$API_KEY" | python3 -c "import sys,json; d=json.load(sys.stdin); print('  code=%s, source=%s'%(d['code'], d['data']['source'])); [print('   ', i['name'], i['value']) for i in d['data']['top'][:5]]"
  echo "[e2e] 验证 ②：部门健康度"
  curl -fsS "http://localhost:$PORT/api/v1/metrics/dept_health?apikey=$API_KEY" | python3 -c "import sys,json; d=json.load(sys.stdin); [print('   ', x['dept'], x['score']) for x in d['data']['items']]"
  echo "[e2e] 验证 ③：缓存加速（第二次命中 X-Cache: HIT）"
  curl -s -D - -o /dev/null "http://localhost:$PORT/api/v1/metrics/alert_top10?apikey=$API_KEY" | grep -i "x-cache" || true
}

stop() {
  if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
    kill "$(cat "$PID_FILE")" && echo "[e2e] 已停止服务"
  else
    echo "[e2e] 未发现运行中的服务"
  fi
  rm -f "$PID_FILE"
}

case "${1:-e2e}" in
  e2e)
    run_realtime; start; verify
    echo "[e2e] 端到端贯通完成。大屏接入：浏览器打开 file://$ROOT/web/dashboard.html 后点“刷新（接 API）”。"
    echo "[e2e] 驻留服务中，Ctrl+C 退出或执行 ./run_e2e.sh stop"
    trap 'stop' INT TERM
    wait "$(cat "$PID_FILE")" 2>/dev/null || true
    ;;
  stop) stop ;;
  *) echo "用法: $0 [e2e|stop]"; exit 1 ;;
esac
