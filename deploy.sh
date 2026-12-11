#!/usr/bin/env bash
#
# 智能运维监控平台 —— 自动化部署脚本
# ------------------------------------------------------------------
# 作用：将源码目录 code/ 同步到运行目录 ops_publish/，并以 Python 标准库
#       内置 HTTP 服务启动 / 停止 / 重启运维监控平台（无需任何第三方依赖）。
#
# 用法：
#   ./deploy.sh build              仅同步源码到运行目录（不启动）
#   ./deploy.sh start [--port N]   同步并后台启动服务（默认端口读 $PORT，否则 8080）
#   ./deploy.sh stop               停止服务
#   ./deploy.sh restart [--port N] 重启服务
#   ./deploy.sh status             查看运行状态
#   ./deploy.sh logs [N]           查看最近 N 行日志（默认 50）
#
# 说明：
#   - 运行目录 ops_publish/ 的 data/ 为运行时数据（SQLite / 数据湖），同步时
#     会被排除，不会覆盖已有数据。
#   - 端口：优先取命令行 --port，其次取环境变量 PORT，最后回落 8080。
#   - 依赖：仅 Python 3 标准库；requirements.txt 为注释版，无需 pip install。
#   - 部署到 WorkBuddy 托管地址（对外访问）请用 WorkBuddy 的「发布」动作，
#     本脚本负责本地 / 服务器上的可复现部署与服务进程管理。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$SCRIPT_DIR/code"
DST="$SCRIPT_DIR/ops_publish"
PIDFILE="$DST/.ops.pid"
LOGFILE="$DST/.ops.log"
PORT="${PORT:-8080}"

# ---- 解析 --port / --help ----
for ((i=1; i<=$#; i++)); do
  case "${!i}" in
    --port) ((i++)); PORT="${!i}";;
    --help|-h) sed -n '3,22p' "${BASH_SOURCE[0]}"; exit 0;;
  esac
done

cmd="${1:-start}"

log() { printf '\033[32m[deploy]\033[0m %s\n' "$*"; }
err() { printf '\033[31m[deploy]\033[0m %s\n' "$*" >&2; }

require_python() {
  if ! command -v python3 >/dev/null 2>&1; then
    err "未检测到 python3，请先安装 Python 3.8+"; exit 1
  fi
  python3 - <<'PY'
import sys
if sys.version_info < (3, 8):
    import sys as s; s.exit(1)
PY
  if [ $? -ne 0 ]; then err "Python 版本过低，需要 3.8 及以上"; exit 1; fi
}

# 同步源码到运行目录（保留运行时 data/）
sync_src() {
  if [ ! -d "$SRC" ]; then err "源码目录不存在: $SRC"; exit 1; fi
  mkdir -p "$DST"
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --delete --exclude='/data/' --exclude='/var/' --exclude='/logs/' --exclude='/start.sh' --exclude='__pycache__' --exclude='*.pyc' \
      --exclude='docker-compose.yml' --exclude='docker-compose.dataflow.yml' --exclude='Dockerfile' \
      --exclude='.ops.*' --exclude='*.genie' \
      "$SRC/" "$DST/"
  else
    # 无 rsync 时退化为 cp（保留目标 data/ 不被覆盖）
    cp -Rf "$SRC/service" "$DST/" 2>/dev/null || true
    cp -Rf "$SRC/web"    "$DST/" 2>/dev/null || true
    cp -f  "$SRC/server.py" "$SRC/requirements.txt" "$DST/" 2>/dev/null || true
    find "$DST" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
  fi
  log "源码已同步到运行目录: $DST (端口将使用 $PORT)"
}

is_running() { [ -f "$PIDFILE" ] && kill -0 "$(cat "$PIDFILE")" 2>/dev/null; }

do_build() { require_python; sync_src; }

do_start() {
  require_python; sync_src
  if is_running; then log "服务已在运行 (PID $(cat "$PIDFILE"))"; return 0; fi
  cd "$DST"
  PORT="$PORT" nohup python3 server.py >"$LOGFILE" 2>&1 &
  echo $! >"$PIDFILE"
  echo "$PORT" >"$DST/.ops.port"
  # 等待健康检查
  for _ in $(seq 1 40); do
    if curl -sf "http://localhost:$PORT/api/health" >/dev/null 2>&1; then
      log "服务已启动: http://localhost:$PORT/  (PID $(cat "$PIDFILE"))"; return 0
    fi
    sleep 0.4
  done
  err "服务启动超时，请查看日志: $LOGFILE"; tail -20 "$LOGFILE" >&2; exit 1
}

do_stop() {
  if ! is_running; then log "服务未运行"; return 0; fi
  PID="$(cat "$PIDFILE")"
  kill "$PID" 2>/dev/null || true
  for _ in $(seq 1 20); do kill -0 "$PID" 2>/dev/null || break; sleep 0.3; done
  kill -9 "$PID" 2>/dev/null || true
  rm -f "$PIDFILE"
  log "服务已停止"
}

do_status() {
  if is_running; then
    local rp=8080; [ -f "$DST/.ops.port" ] && rp="$(cat "$DST/.ops.port")"
    log "运行中 (PID $(cat "$PIDFILE")), 端口 $rp"
  else
    log "未运行"
  fi
}

do_logs() { local n="${2:-50}"; [ -f "$LOGFILE" ] && tail -n "$n" "$LOGFILE" || err "无日志文件"; }

case "$cmd" in
  build)   do_build;;
  start)   do_start;;
  stop)    do_stop;;
  restart) do_stop; do_start;;
  status)  do_status;;
  logs)    do_logs "$@";;
  *) err "未知命令: $cmd"; sed -n '3,22p' "${BASH_SOURCE[0]}"; exit 1;;
esac
